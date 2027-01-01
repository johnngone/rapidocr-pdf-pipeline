from __future__ import annotations

import io
import math
import shutil
import subprocess
import tempfile
import zlib
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import pikepdf
import pymupdf as fitz
from PIL import Image, ImageOps, ImageSequence

from .config import Profile
from .vendor.invisible_text import strip_invisible_text


# EXIF orientation expressed in PDF image coordinates, where positive y is up.
JPEG_ORIENTATION_TRANSFORMS = {
    2: "-1 0 0 1 1 0",
    3: "-1 0 0 -1 1 1",
    4: "1 0 0 -1 0 1",
    5: "0 -1 -1 0 1 1",
    6: "0 -1 1 0 0 1",
    7: "0 1 1 0 0 0",
    8: "0 1 -1 0 1 0",
}


def image_to_pdf(source: Path, destination: Path, default_dpi: int, resources=None):
    from .resources import require_memory
    from .config import Resources

    with fitz.open() as doc, Image.open(source) as image:
        for frame in ImageSequence.Iterator(image):
            require_memory(
                max(64, frame.width * frame.height * 32 / 1048576),
                resources or Resources(),
            )
            dpi = frame.info.get("dpi", (default_dpi, default_dpi))
            if not isinstance(dpi, (tuple, list)):
                dpi = (dpi, dpi)
            dpi = [float(x) if 72 <= float(x) <= 1200 else default_dpi for x in dpi]
            if image.format == "JPEG":
                orientation = image.getexif().get(274, 1)
                transform = JPEG_ORIENTATION_TRANSFORMS.get(orientation)
                if orientation == 1 or (transform and frame.mode in {"RGB", "L"}):
                    width, height = frame.size
                    if orientation in {5, 6, 7, 8}:
                        width, height = height, width
                    page = doc.new_page(
                        width=width * 72 / dpi[0], height=height * 72 / dpi[1]
                    )
                    page.insert_image(page.rect, stream=source.read_bytes())
                    if transform:
                        # This new page contains only the JPEG. Orient its placement
                        # while keeping the encoded image and the page coordinates intact.
                        image_name = page.get_images()[0][7]
                        (content,) = page.get_contents()
                        page_width, page_height = page.rect.width, page.rect.height
                        scale = min(page_width / width, page_height / height)
                        placed_width, placed_height = width * scale, height * scale
                        left = (page_width - placed_width) / 2
                        bottom = (page_height - placed_height) / 2
                        doc.update_stream(
                            content,
                            (
                                f"q\n{placed_width:.6f} 0 0 {placed_height:.6f} "
                                f"{left:.6f} {bottom:.6f} cm\n"
                                f"{transform} cm\n/{image_name} Do\nQ\n"
                            ).encode("ascii"),
                        )
                    continue
            oriented = ImageOps.exif_transpose(frame)
            if oriented.mode not in {"RGB", "L", "1"}:
                if "A" in oriented.getbands():
                    background = Image.new("RGB", oriented.size, "white")
                    background.paste(oriented, mask=oriented.getchannel("A"))
                    oriented = background
                else:
                    oriented = oriented.convert("RGB")
            stream = io.BytesIO()
            oriented.save(stream, format="PNG")
            page = doc.new_page(
                width=oriented.width * 72 / dpi[0], height=oriented.height * 72 / dpi[1]
            )
            page.insert_image(page.rect, stream=stream.getvalue())
        doc.save(destination, deflate=True)


def prepare_pdf(
    source: Path, destination: Path, profile: Profile, image_dpi: int, resources=None
):
    normalized = destination.with_name("normalized.pdf")
    if source.suffix.lower() == ".pdf":
        import shutil

        shutil.copyfile(source, normalized)
    else:
        image_to_pdf(source, normalized, image_dpi, resources)
    with pikepdf.open(normalized) as pdf:
        if pdf.is_encrypted:
            raise ValueError("Encrypted PDFs must be decrypted before ingestion")
        if not len(pdf.pages):
            raise ValueError("The PDF has no pages")
        if profile.existing_text == "replace":
            for page in pdf.pages:
                strip_invisible_text(pdf, page)
            # An Adobe search index describes the old text and must not survive.
            try:
                del pdf.Root.PieceInfo.SearchIndex
            except (AttributeError, KeyError):
                pass
        pdf.save(
            destination,
            compress_streams=False,
            stream_decode_level=pikepdf.StreamDecodeLevel.none,
        )
    return normalized


def span_quad(span):
    x0, y0, x1, y1 = span["bbox"]
    u = np.asarray(span["dir"], dtype=float)
    v = np.array([-u[1], u[0]])
    corners = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
    a, b = corners @ u, corners @ v
    return [
        list(u * a.min() + v * b.min()),
        list(u * a.max() + v * b.min()),
        list(u * a.max() + v * b.max()),
        list(u * a.min() + v * b.max()),
    ]


def native_lines(page, include_hidden=False):
    lines, seen = [], set()
    for span in page.get_texttrace():
        hidden = span["type"] == 3 or span.get("opacity", 1) == 0
        if hidden and not include_hidden:
            continue
        text = "".join(
            chr(char[0]) for char in span["chars"] if 0 <= char[0] <= 0x10FFFF
        )
        key = (text, tuple(round(v, 2) for v in span["bbox"]))
        if not text.strip() or key in seen:
            continue
        seen.add(key)
        lines.append(
            {
                "text": text,
                "quad": span_quad(span),
                "confidence": None,
                "origin": "existing_ocr" if hidden else "native",
            }
        )
    return lines


def affine(quad, matrix):
    points = np.asarray(quad, dtype=float)
    return (np.column_stack([points, np.ones(len(points))]) @ np.asarray(matrix).T)[
        :, :2
    ].tolist()


def rotation_transform(width, height, angle):
    matrix = np.eye(3)
    matrix[:2] = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1)
    corners = np.asarray(
        affine([[0, 0], [width, 0], [width, height], [0, height]], matrix)
    )
    low, high = corners.min(axis=0), corners.max(axis=0)
    matrix[0, 2] -= low[0]
    matrix[1, 2] -= low[1]
    return matrix, (float(high[0] - low[0]), float(high[1] - low[1]))


def text_free_pixmap(page, dpi):
    """Suppress text paint in an isolated page, retaining text clipping and images."""
    with fitz.open() as copy:
        copy.insert_pdf(page.parent, from_page=page.number, to_page=page.number)
        with pikepdf.open(io.BytesIO(copy.tobytes())) as pdf:
            visited = set()

            def suppress_text(stream, resources):
                operations = []
                for operands, operator in pikepdf.parse_content_stream(stream):
                    if operator == pikepdf.Operator("Tr"):
                        # Modes 0..3 become invisible; 4..7 retain clipping only.
                        operands = [int(operands[0]) | 3]
                    elif operator == pikepdf.Operator("Do"):
                        obj = resources.get("/XObject", {}).get(operands[0])
                        if obj is not None and obj.get("/Subtype") == "/Form":
                            if obj.objgen not in visited:
                                visited.add(obj.objgen)
                                obj.write(
                                    suppress_text(obj, obj.get("/Resources", resources))
                                )
                    operations.append((operands, operator))
                return pikepdf.unparse_content_stream(operations)

            target = pdf.pages[0]
            target.Contents = pdf.make_stream(
                b"3 Tr\n" + suppress_text(target, target.Resources)
            )
            buffer = io.BytesIO()
            pdf.save(buffer, stream_decode_level=pikepdf.StreamDecodeLevel.none)
        with fitz.open(stream=buffer.getvalue(), filetype="pdf") as working:
            return working[0].get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)


def raster_for_ocr(page, profile: Profile, exclude_native_text=False):
    pix = (
        text_free_pixmap(page, profile.ocr_dpi)
        if exclude_native_text
        else page.get_pixmap(dpi=profile.ocr_dpi, colorspace=fitz.csRGB, alpha=False)
    )
    image = (
        np.frombuffer(pix.samples, dtype=np.uint8)
        .reshape(pix.height, pix.width, 3)[:, :, ::-1]
        .copy()
    )
    scale = np.diag([pix.width / page.rect.width, pix.height / page.rect.height, 1.0])
    angle = 0.0
    if profile.deskew != "off":
        angle = profile.deskew_angle
        if angle is None:
            from deskew import determine_skew

            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            if max(gray.shape) > 1500:
                gray = cv2.resize(
                    gray, None, fx=1500 / max(gray.shape), fy=1500 / max(gray.shape)
                )
            value = determine_skew(gray, min_angle=-5, max_angle=5)
            angle = float(value) if value is not None and abs(value) <= 5 else 0.0
        if abs(angle) > 0.01:
            rotation, size = rotation_transform(pix.width, pix.height, angle)
            image = cv2.warpAffine(
                image,
                rotation[:2],
                (math.ceil(size[0]), math.ceil(size[1])),
                borderValue=(255, 255, 255),
            )
            scale = rotation @ scale
    return image, np.linalg.inv(scale), float(angle or 0)


@lru_cache(maxsize=1)
def fonts():
    path = Path(__file__).parent / "fonts/NotoSans-Regular.ttf"
    return (
        fitz.Font(fontfile=str(path)) if path.exists() else fitz.Font("helv"),
        fitz.Font("cjk"),
    )


def add_text(page, lines, invisible=True):
    if not lines:
        return
    primary, fallback = fonts()
    existing = {font[4] for font in page.get_fonts()}
    inserted = {}
    for line in lines:
        text = line["text"].replace("\n", " ").replace("\r", " ").strip()
        if not text:
            continue
        quad = np.asarray(line["quad"], dtype=float)
        along, down = quad[1] - quad[0], quad[3] - quad[0]
        width, height = np.linalg.norm(along), np.linalg.norm(down)
        if width < 0.1 or height < 0.1 or not np.isfinite(quad).all():
            continue
        u, v = along / width, down / height
        font = (
            primary
            if all(ord(char) < 256 and primary.has_glyph(ord(char)) for char in text)
            else fallback
        )
        name = "OCRLatin" if font is primary else "OCRUnicode"
        if name not in inserted:
            # Stripping old OCR can leave a subset font with the same resource name.
            alias = name
            suffix = 1
            while alias in existing:
                alias = f"{name}_{suffix}"
                suffix += 1
            page.insert_font(
                fontname=alias, fontbuffer=font.buffer, set_simple=font is primary
            )
            inserted[name] = alias
        size = height / (font.ascender - font.descender)
        sx = width / max(font.text_length(text, fontsize=size), 0.01)
        if line.get("warning") and line["origin"] == "ocr":
            sx = min(sx, 2.0)
        point = fitz.Point(*(quad[0] + v * size * font.ascender))
        matrix = fitz.Matrix(u[0] * sx, -u[1] * sx, -v[0], v[1], 0, 0)
        page.insert_text(
            point,
            text,
            fontname=inserted[name],
            fontsize=size,
            morph=(point, matrix),
            render_mode=3 if invisible else 0,
        )


def save_searchable_pdf(doc, destination, check=lambda: None):
    for page in doc:
        check()
        contents = page.get_contents()
        if not contents:
            continue
        # Concatenate without rewriting operators, coordinates, or image data.
        stream = b"\n".join(doc.xref_stream(xref) for xref in contents)
        xref = doc.get_new_xref()
        doc.update_object(xref, "<<>>")
        doc.update_stream(xref, stream, compress=True)
        page.set_contents(xref)
    doc.save(destination, garbage=4, deflate_fonts=True, use_objstms=1)


def output_page(source, index, record, profile: Profile):
    doc = fitz.open()
    page = source[index]
    angle = record["deskew_angle"] if profile.deskew == "output" else 0
    if profile.existing_text == "rebuild":
        dpi = profile.output_dpi or profile.ocr_dpi
        pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
        target = doc.new_page(width=page.rect.width, height=page.rect.height)
        target.insert_image(target.rect, pixmap=pix)
        if angle:
            original = doc
            doc = fitz.open()
            _, size = rotation_transform(page.rect.width, page.rect.height, angle)
            target = doc.new_page(width=size[0], height=size[1])
            target.show_pdf_page(target.rect, original, 0, rotate=angle)
            original.close()
    elif angle:
        if page.first_annot or page.first_widget:
            raise ValueError(
                "Output deskew cannot preserve annotation/widget appearances on this page. Use OCR working image only or explicit Rebuild pages"
            )
        _, size = rotation_transform(page.rect.width, page.rect.height, angle)
        target = doc.new_page(width=size[0], height=size[1])
        target.show_pdf_page(target.rect, source, index, rotate=angle)
        # Arbitrary page rotation also moves link hot areas.
        for link in page.get_links():
            if link.get("kind") == fitz.LINK_URI:
                matrix, _ = rotation_transform(page.rect.width, page.rect.height, angle)
                rect = fitz.Rect(link["from"])
                transformed = np.asarray(
                    affine(
                        [
                            [rect.x0, rect.y0],
                            [rect.x1, rect.y0],
                            [rect.x1, rect.y1],
                            [rect.x0, rect.y1],
                        ],
                        matrix,
                    )
                )
                target.insert_link(
                    {
                        "kind": fitz.LINK_URI,
                        "from": fitz.Rect(
                            *transformed.min(axis=0), *transformed.max(axis=0)
                        ),
                        "uri": link["uri"],
                    }
                )
    else:
        doc.insert_pdf(source, from_page=index, to_page=index)
    add_text(doc[0], record["added_lines"])
    return doc


def _packed4(values):
    values = np.asarray(values, dtype=np.uint8)
    if values.shape[1] % 2:
        values = np.pad(values, ((0, 0), (0, 1)))
    return ((values[:, ::2] << 4) | values[:, 1::2]).tobytes()


def _openjpeg_encoder():
    encoder = shutil.which("opj_compress")
    if not encoder:
        raise ValueError(
            "4-bit grayscale JPEG 2000 requires opj_compress (OpenJPEG tools)"
        )
    return encoder


def _encode_gray4_jpeg2000(levels, ratio):
    encoder = _openjpeg_encoder()
    height, width = levels.shape
    # OpenJPEG requires fewer wavelet resolutions on small images.
    resolutions = min(6, min(width, height).bit_length())
    with tempfile.TemporaryDirectory(prefix="ocr-jpeg2000-") as directory:
        source = Path(directory) / "pixels.raw"
        target = Path(directory) / "image.j2k"
        # The raw reader takes one byte per sample for precisions up to 8 bits.
        source.write_bytes(levels.tobytes())
        result = subprocess.run(
            [
                encoder,
                "-i",
                str(source),
                "-o",
                str(target),
                "-F",
                f"{width},{height},1,4,u",
                "-I",
                "-r",
                str(ratio),
                "-n",
                str(resolutions),
                "-threads",
                "1",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode or not target.is_file():
            detail = result.stderr.strip() or result.stdout.strip()
            raise ValueError(f"4-bit JPEG 2000 encoding failed: {detail}")
        codestream = target.read_bytes()
    # The first SIZ segment declares the component count and precision.
    if codestream[:4] != b"\xff\x4f\xff\x51" or codestream[40:43] != b"\x00\x01\x03":
        raise ValueError("OpenJPEG did not produce an unsigned 4-bit grayscale image")
    return codestream


def _replace_image(pdf, obj, image, profile):
    from pikepdf import Name, Array, String, Dictionary

    mode = profile.color
    if mode == "rgb":
        image = image.convert("RGB")
    elif mode in {"gray8", "gray4"}:
        image = image.convert("L")
    elif mode.startswith("palette"):
        image = image.convert("RGB").quantize(
            colors=int(mode.removeprefix("palette")),
            dither=Image.Dither.FLOYDSTEINBERG if profile.dither else Image.Dither.NONE,
        )
    elif mode == "bilevel":
        image = image.convert("L")
        image = (
            image.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
            if profile.dither
            else image.point(lambda x: 255 if x > profile.threshold else 0, mode="1")
        )
    if image.mode not in {"RGB", "L", "P", "1"}:
        image = image.convert("RGB")
    gray4 = None
    if mode == "gray4":
        levels = image
        if profile.dither:
            palette = Image.new("P", (1, 1))
            palette.putpalette(
                [level for shade in range(16) for level in (shade * 17,) * 3]
            )
            levels = (
                image.convert("RGB")
                .quantize(palette=palette, dither=Image.Dither.FLOYDSTEINBERG)
                .convert("L")
            )
        gray4 = np.asarray(levels.point([round(value / 17) for value in range(256)]))
    codec = profile.codec
    if codec == "auto":
        codec = "g4" if image.mode == "1" else "flate"
    bpc = 8
    cs = Name.DeviceRGB if image.mode == "RGB" else Name.DeviceGray
    if codec == "jpeg":
        if gray4 is not None:
            image = Image.fromarray(gray4 * 17)
        if image.mode not in {"RGB", "L"}:
            image = image.convert("RGB" if image.mode == "P" else "L")
        buf = io.BytesIO()
        image.save(
            buf,
            format="JPEG",
            quality=profile.jpeg_quality,
            subsampling={"444": 0, "422": 1, "420": 2}[profile.jpeg_subsampling],
            optimize=True,
        )
        raw, filter_name, parms = buf.getvalue(), Name.DCTDecode, None
    elif codec == "jpeg2000" and gray4 is not None:
        raw = _encode_gray4_jpeg2000(gray4, profile.jpeg2000_ratio)
        filter_name, parms, bpc = Name.JPXDecode, None, 4
    elif codec == "jpeg2000":
        from PIL import features

        if not features.check("jpg_2000"):
            raise ValueError("JPEG2000 encoding is unavailable in this runtime")
        if image.mode not in {"RGB", "L"}:
            image = image.convert("RGB" if image.mode == "P" else "L")
        buf = io.BytesIO()
        image.save(
            buf,
            format="JPEG2000",
            quality_mode="rates",
            quality_layers=[profile.jpeg2000_ratio],
            irreversible=True,
            mct=1 if image.mode == "RGB" else 0,
        )
        raw, filter_name, parms = buf.getvalue(), Name.JPXDecode, None
    elif codec == "g4":
        if image.mode != "1":
            raise ValueError("Group 4 requires bilevel images")
        import img2pdf

        buf = io.BytesIO()
        image.save(buf, format="TIFF", compression="group4")
        with pikepdf.open(io.BytesIO(img2pdf.convert(buf.getvalue()))) as encoded:
            foreign = next(iter(encoded.pages[0].images.values()))
            raw = foreign.read_raw_bytes()
            p = foreign.get("/DecodeParms", {})
            if isinstance(p, pikepdf.Array):
                p = p[0]
            parms = Dictionary({str(k): v for k, v in p.items()})
        filter_name, bpc = Name.CCITTFaxDecode, 1
    else:
        if gray4 is not None:
            bpc = 4
            raw = _packed4(gray4)
        elif image.mode == "P":
            colors = (
                int(mode.removeprefix("palette")) if mode.startswith("palette") else 256
            )
            bpc = 4 if colors == 16 else 8
            cs = Array(
                [
                    Name.Indexed,
                    Name.DeviceRGB,
                    colors - 1,
                    String(bytes(image.getpalette()[: colors * 3])),
                ]
            )
            raw = _packed4(np.asarray(image)) if bpc == 4 else image.tobytes()
        elif image.mode == "1":
            bpc, raw = 1, image.tobytes()
        else:
            raw = image.tobytes()
        raw, filter_name, parms = (
            zlib.compress(raw, profile.flate_level),
            Name.FlateDecode,
            None,
        )
    if codec in {"jpeg", "jpeg2000"}:
        cs = Name.DeviceRGB if image.mode == "RGB" else Name.DeviceGray
    for key in ("/Decode", "/DecodeParms", "/SMask", "/Mask"):
        if key in obj:
            del obj[key]
    obj.write(raw, filter=filter_name, decode_parms=parms)
    obj.Width, obj.Height, obj.BitsPerComponent, obj.ColorSpace = (
        image.width,
        image.height,
        bpc,
        cs,
    )


def _image_scales(source, profile, placements=None):
    """Read placements from PDF operators without decoding/hashing image pixels."""
    scales = {}

    def matrix(values):
        a, b, c, d, e, f = map(float, values)
        return np.array([[a, c, e], [b, d, f], [0, 0, 1]])

    def walk(stream, resources, transform, ancestors=()):
        stack = []
        for instruction in pikepdf.parse_content_stream(stream):
            operator = str(instruction.operator)
            if operator == "INLINE IMAGE":
                raise ValueError(
                    "Custom processing of inline PDF images is unsupported. Use Preserve images or explicit Rebuild pages"
                )
            operands = instruction.operands
            if operator == "q":
                stack.append(transform.copy())
            elif operator == "Q":
                if not stack:
                    raise ValueError("Unbalanced PDF graphics state")
                transform = stack.pop()
            elif operator == "cm":
                transform = transform @ matrix(operands)
                if not np.isfinite(transform).all():
                    raise ValueError("Invalid PDF image transformation")
            elif operator == "Do":
                obj = resources.get("/XObject", {}).get(operands[0])
                if obj is None:
                    raise ValueError("Missing PDF image/form resource")
                subtype = obj.get("/Subtype")
                if subtype == pikepdf.Name.Form:
                    key = obj.objgen
                    if key in ancestors or len(ancestors) >= 64:
                        raise ValueError("Recursive PDF form resource")
                    walk(
                        obj,
                        obj.get("/Resources", resources),
                        transform @ matrix(obj.get("/Matrix", [1, 0, 0, 1, 0, 0])),
                        (*ancestors, key),
                    )
                elif subtype == pikepdf.Name.Image:
                    if placements is not None:
                        placements.setdefault(obj.objgen[0], set()).add(page_number)
                    if not profile.output_dpi:
                        continue
                    scale = min(
                        1.0,
                        max(
                            profile.output_dpi
                            * np.linalg.norm(transform[:2, 0])
                            / (72 * int(obj.Width)),
                            profile.output_dpi
                            * np.linalg.norm(transform[:2, 1])
                            / (72 * int(obj.Height)),
                        ),
                    )
                    scales[obj.objgen[0]] = max(scales.get(obj.objgen[0], 0), scale)

    with pikepdf.open(source) as pdf:
        for page_number, page in enumerate(pdf.pages, 1):
            unit = float(page.obj.get("/UserUnit", 1))
            walk(page, page.resources, np.diag([unit, unit, 1.0]))
    return scales


def _check_image(obj, scale):
    if obj.get("/ImageMask", False):
        if scale < 0.999:
            raise ValueError(
                "Downsampling a stencil image mask is unsupported; preserve resolution or use explicit Rebuild pages"
            )
        return False
    if "/SMask" in obj or "/Mask" in obj:
        raise ValueError(
            "This image uses transparency/masking. Use Preserve images or explicit Rebuild pages for this document"
        )
    return True


def image_processing_plan(source, profile):
    placements = {}
    scales = _image_scales(source, profile, placements)
    protected, skipped_pages = set(), set()
    mask_resources = set()
    with pikepdf.open(source) as pdf:
        for obj in pdf.objects:
            if (
                isinstance(obj, pikepdf.Stream)
                and obj.get("/Subtype") == pikepdf.Name.Image
            ):
                for key in ("/SMask", "/Mask"):
                    mask = obj.get(key)
                    if isinstance(mask, pikepdf.Stream):
                        mask_resources.add(mask.objgen[0])
                try:
                    _check_image(obj, scales.get(obj.objgen[0], 1.0))
                except ValueError:
                    protected.add(obj.objgen[0])
                    skipped_pages.update(placements.get(obj.objgen[0], ()))
    protected.update(mask_resources)
    # Preserve every image on the affected sheet, including shared resources.
    protected.update(
        xref for xref, pages in placements.items() if pages & skipped_pages
    )
    warnings = [
        f"Page {number}: compression skipped because of unsupported transparency/masking; original images preserved."
        for number in sorted(skipped_pages)
    ]
    shared_pages = (
        set().union(*(pages for xref, pages in placements.items() if xref in protected))
        if protected
        else set()
    )
    warnings.extend(
        f"Page {number}: shared images preserved because they are also used on a page with unsupported transparency/masking."
        for number in sorted(shared_pages - skipped_pages)
    )
    return scales, protected, warnings


def validate_image_processing(source, profile):
    if profile.image_mode == "custom" and profile.codec == "jpeg2000":
        if profile.color == "gray4":
            _openjpeg_encoder()
        else:
            from PIL import features

            if not features.check("jpg_2000"):
                raise ValueError(
                    "JPEG2000 encoding is unavailable in this Pillow build"
                )
    if profile.image_mode != "custom" or profile.existing_text == "rebuild":
        return []
    return image_processing_plan(source, profile)[2]


def _compress_image(task):
    source, xref, scale, options, target, data, job_id, workers = task
    from .parallel import worker_slot

    profile = Profile.model_validate(options)
    with worker_slot(data, "compression", workers, job_id), pikepdf.open(source) as pdf:
        obj = pdf.get_object((xref, 0))
        from .resources import ResourcePressure, require_memory
        from .config import Resources

        if job_id:
            from .parallel import _database

            job = _database(data).get(job_id)
            require_memory(
                max(64, int(obj.Width) * int(obj.Height) * 32 / 1048576),
                Resources.model_validate(job["execution"] or job["resources"]),
            )
        try:
            image = pikepdf.PdfImage(obj).as_pil_image()
            if scale < 0.999:
                image = image.resize(
                    (
                        max(1, math.ceil(image.width * scale)),
                        max(1, math.ceil(image.height * scale)),
                    ),
                    Image.Resampling.LANCZOS,
                )
            _replace_image(pdf, obj, image, profile)
            with pikepdf.Pdf.new() as encoded:
                encoded.Root.Payload = encoded.copy_foreign(obj)
                encoded.save(target)
        except (ResourcePressure, MemoryError):
            raise
        except OSError as error:
            import errno

            if error.errno in {errno.ENOMEM, errno.ENOSPC}:
                raise
            raise ValueError(
                f"Cannot transform embedded image {xref}: {error}"
            ) from error
        except Exception as error:
            raise ValueError(
                f"Cannot transform embedded image {xref}: {error}"
            ) from error
    return xref, target


def optimize_images(
    source: Path,
    destination: Path,
    profile: Profile,
    *,
    workers=1,
    data=None,
    job_id=None,
    check=lambda: None,
    progress=lambda done, total: None,
    warning=lambda message: None,
):
    import tempfile
    from contextlib import closing
    from .parallel import bounded_map

    if profile.image_mode == "preserve":
        import shutil

        shutil.copyfile(source, destination)
        return
    scales, protected = {}, set()
    if profile.image_mode == "custom":
        scales, protected, notes = image_processing_plan(source, profile)
        for message in notes:
            warning(message)
    with pikepdf.open(source) as pdf:
        if profile.image_mode == "custom":
            # Compress unique image objects, not individual pages. Shared image
            # references remain shared after encoding and final assembly.
            images = [
                obj.objgen[0]
                for obj in pdf.objects
                if isinstance(obj, pikepdf.Stream)
                and obj.get("/Subtype") == pikepdf.Name.Image
                and obj.objgen[0] not in protected
                and _check_image(obj, scales.get(obj.objgen[0], 1.0))
            ]
            progress(0, len(images))
            with tempfile.TemporaryDirectory(
                prefix="compression-", dir=source.parent
            ) as directory:
                tasks = (
                    (
                        source,
                        xref,
                        scales.get(xref, 1.0),
                        profile.model_dump(),
                        str(Path(directory) / f"{xref}.pdf"),
                        data,
                        job_id,
                        workers,
                    )
                    for xref in images
                )
                with closing(
                    bounded_map(
                        _compress_image,
                        tasks,
                        min(workers, max(1, len(images))),
                        check=check,
                    )
                ) as results:
                    for done, (xref, path) in enumerate(results, 1):
                        with pikepdf.open(path) as encoded:
                            replacement = pdf.copy_foreign(encoded.Root.Payload)
                            obj = pdf.get_object((xref, 0))
                            for key in list(obj.keys()):
                                if key not in {"/Length", "/Filter", "/DecodeParms"}:
                                    del obj[key]
                            for key, value in replacement.items():
                                if key not in {"/Length", "/Filter", "/DecodeParms"}:
                                    obj[key] = value
                            obj.write(
                                replacement.read_raw_bytes(),
                                filter=replacement.get("/Filter"),
                                decode_parms=replacement.get("/DecodeParms"),
                            )
                        Path(path).unlink()
                        progress(done, len(images))
        check()
        pdf.save(
            destination,
            compress_streams=not bool(protected),
            recompress_flate=not bool(protected),
            object_stream_mode=pikepdf.ObjectStreamMode.generate,
            min_version="1.5" if profile.codec == "jpeg2000" else "1.4",
        )


def image_hashes(doc):
    import hashlib

    references = set()
    for page in doc:
        for image in page.get_images(full=True):
            references.add(image[0])
            if image[1]:
                references.add(image[1])
    return {hashlib.sha256(doc.xref_stream_raw(x)).hexdigest() for x in references if x}
