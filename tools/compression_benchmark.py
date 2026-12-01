"""Compare color compression without OCR. Documents and reports stay outside Git."""

import argparse
from collections import Counter
import hashlib
import html
import json
from pathlib import Path
import time

import numpy as np
import pikepdf
import pymupdf as fitz

from folderocr.config import Profile
from folderocr.pdf import optimize_images


def masks(path):
    with pikepdf.open(path) as pdf:
        return Counter(
            hashlib.sha256(obj.read_raw_bytes()).hexdigest()
            for obj in pdf.objects
            if isinstance(obj, pikepdf.Stream) and obj.get("/ImageMask", False)
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Render every page at 300 DPI before comparing codecs; retains the visible effect of masks",
    )
    args = parser.parse_args()
    source_hash = hashlib.sha256(args.source.read_bytes()).hexdigest()
    root = args.output
    root.mkdir(parents=True, exist_ok=True)
    compression_source = args.source
    if args.rebuild:
        compression_source = root / "rendered-300dpi.pdf"
        stamp = root / "rendered-source.sha256"
        if (
            not compression_source.exists()
            or not stamp.exists()
            or stamp.read_text() != source_hash
        ):
            with fitz.open(args.source) as source, fitz.open() as rebuilt:
                for index, page in enumerate(source):
                    print(
                        f"Rendering source page {index + 1}/{len(source)} at 300 DPI",
                        flush=True,
                    )
                    target = rebuilt.new_page(
                        width=page.rect.width, height=page.rect.height
                    )
                    pixmap = page.get_pixmap(
                        dpi=300, colorspace=fitz.csRGB, alpha=False
                    )
                    target.insert_image(target.rect, pixmap=pixmap)
                rebuilt.save(compression_source, deflate=True, garbage=4)
            stamp.write_text(source_hash)
    sample = root / "sample.pdf"
    with fitz.open(compression_source) as source, fitz.open() as subset:
        numbers = sorted({round(i * (len(source) - 1) / 5) for i in range(6)})
        for number in numbers:
            subset.insert_pdf(source, from_page=number, to_page=number)
        subset.save(sample, garbage=4)
    with fitz.open(sample) as doc:
        reference = [
            np.asarray(page.get_pixmap(dpi=150).pil_image()).astype(float)
            for page in doc
        ]
        doc[0].get_pixmap(dpi=150).save(root / "reference.png")
        pix = doc[0].get_pixmap(dpi=300).pil_image()
        box = (pix.width // 4, pix.height // 4, 3 * pix.width // 4, pix.height // 2)
        pix.crop(box).save(root / "reference-detail.png")
    candidates = []
    for quality in (30, 45, 60, 75):
        candidates.append(
            (
                f"rgb-jpeg-q{quality}",
                dict(color="rgb", codec="jpeg", jpeg_quality=quality),
            )
        )
    for colors in (16, 64, 256):
        for quality in (30, 45):
            candidates.append(
                (
                    f"palette{colors}-jpeg-q{quality}",
                    dict(color=f"palette{colors}", codec="jpeg", jpeg_quality=quality),
                )
            )
    for ratio in (20, 40, 80, 120, 160, 200):
        candidates.append(
            (
                f"rgb-jpeg2000-r{ratio}",
                dict(color="rgb", codec="jpeg2000", jpeg2000_ratio=ratio),
            )
        )
    candidates += [
        (
            "palette64-jpeg2000-r80",
            dict(color="palette64", codec="jpeg2000", jpeg2000_ratio=80),
        ),
        ("palette64-flate", dict(color="palette64", codec="flate")),
    ]
    previous = {}
    if (root / "results.json").exists():
        saved = json.loads((root / "results.json").read_text(encoding="utf-8"))
        if (
            saved.get("source_sha256") != source_hash
            or saved.get("rebuild", False) != args.rebuild
        ):
            raise ValueError(
                "Existing report is for a different source; choose a new output folder"
            )
        previous = {row["name"]: row for row in saved["rows"]}
    rows = []
    for name, values in candidates:
        profile = Profile(
            name=name,
            existing_text="rebuild" if args.rebuild else "replace",
            image_mode="custom",
            output_dpi=300,
            jpeg_subsampling="420",
            **values,
        )
        target = root / (name + ".pdf")
        if (
            name in previous
            and previous[name]["profile"] == profile.model_dump()
            and target.exists()
        ):
            rows.append(previous[name])
            continue
        started = time.perf_counter()
        optimize_images(sample, target, profile)
        seconds = time.perf_counter() - started
        assert masks(sample) == masks(target), "Native detail masks changed"
        errors = []
        with fitz.open(target) as doc:
            for index, page in enumerate(doc):
                image = np.asarray(page.get_pixmap(dpi=150).pil_image()).astype(float)
                errors.append(float(np.mean((image - reference[index]) ** 2)))
            doc[0].get_pixmap(dpi=150).save(root / (name + ".png"))
            doc[0].get_pixmap(dpi=300).pil_image().crop(box).save(
                root / (name + "-detail.png")
            )
        mse = float(np.mean(errors))
        row = dict(
            name=name,
            bytes=target.stat().st_size,
            seconds=round(seconds, 2),
            psnr_db=round(10 * np.log10(255**2 / max(mse, 1e-12)), 2),
            profile=profile.model_dump(),
        )
        rows.append(row)
        (root / "results.json").write_text(
            json.dumps(
                dict(
                    source_sha256=source_hash,
                    rebuild=args.rebuild,
                    sample_pages=[n + 1 for n in numbers],
                    baseline_bytes=sample.stat().st_size,
                    rows=rows,
                ),
                indent=2,
            ),
            encoding="utf-8",
        )
        print(
            f"{name}: {row['bytes']:,} bytes, {seconds:.1f}s, {row['psnr_db']} dB",
            flush=True,
        )
    rows.sort(key=lambda row: row["bytes"])
    # Validate full-document results for the smallest candidate in each lossy family.
    selected = [
        next(row for row in rows if row["name"].startswith(prefix))
        for prefix in ("rgb-jpeg-q", "palette", "rgb-jpeg2000")
    ]
    balanced = next(row for row in rows if row["name"] == "rgb-jpeg2000-r120")
    if balanced not in selected:
        selected.append(balanced)
    for row in selected:
        target = root / (row["name"] + "-full.pdf")
        if "full_bytes" in row and target.exists():
            continue
        started = time.perf_counter()
        optimize_images(
            compression_source, target, Profile.model_validate(row["profile"])
        )
        assert masks(compression_source) == masks(target)
        row.update(
            full_bytes=target.stat().st_size,
            full_seconds=round(time.perf_counter() - started, 2),
        )
        print(
            f"Full {row['name']}: {row['full_bytes']:,} bytes, {row['full_seconds']}s",
            flush=True,
        )
    result = dict(
        source_sha256=source_hash,
        rebuild=args.rebuild,
        sample_pages=[n + 1 for n in numbers],
        source_bytes=args.source.stat().st_size,
        baseline_bytes=sample.stat().st_size,
        rows=rows,
    )
    (root / "results.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    best = min(selected, key=lambda row: row["full_bytes"])
    (root / "smallest-profile.json").write_text(
        json.dumps(best["profile"], indent=2), encoding="utf-8"
    )
    body = "<h1>300 DPI color compression comparison</h1><p>Existing lower-resolution backgrounds are retained without upsampling. Native 1-bit drawing detail is preserved. No OCR was run. PSNR is measured on 150-DPI page renders and measures pixel similarity, not legibility. Detail crops are rendered at 300 DPI. Timings are local wall time.</p>"
    if args.rebuild:
        body = body.replace(
            "Existing lower-resolution backgrounds are retained without upsampling. Native 1-bit drawing detail is preserved.",
            "Every page is rebuilt at 300 DPI, compositing masks and rasterizing any native text and vectors. All candidates encode the same rendered source pixels.",
        )
    body += f"<p>Original: {args.source.stat().st_size / 1e6:.2f} MB. Sample: {sample.stat().st_size / 1e6:.2f} MB. Full-document times exclude OCR and preflight.</p>"
    body += "<table><tr><th>Parameters</th><th>Sample MB</th><th>Sample seconds</th><th>PSNR dB</th><th>Full MB</th><th>Full seconds</th></tr>"
    for row in rows:
        name = html.escape(row["name"])
        full = f"{row['full_bytes'] / 1e6:.2f}" if "full_bytes" in row else "-"
        if "full_bytes" in row:
            full = f'<a href="{name}-full.pdf">{full}</a>'
        full_time = row.get("full_seconds", "-")
        body += f'<tr><td><a href="{name}.pdf">{name}</a></td><td>{row["bytes"] / 1e6:.2f}</td><td>{row["seconds"]}</td><td>{row["psnr_db"]}</td><td>{full}</td><td>{full_time}</td></tr>'
    body += '</table><p><label>Candidate <select id="candidate">'
    for row in rows:
        name = html.escape(row["name"])
        body += f'<option value="{name}">{name}</option>'
    body += '</select></label></p><div class="compare"><div>Original<img src="reference.png"><img src="reference-detail.png"></div><div>Compressed<img id="page"><img id="detail"></div></div>'
    body += '<script>const s=document.querySelector("select");function update(){document.querySelector("#page").src=s.value+".png";document.querySelector("#detail").src=s.value+"-detail.png"}s.onchange=update;update()</script>'
    (root / "index.html").write_text(
        '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Compression comparison</title><style>body{font-family:system-ui;margin:1rem}td,th{padding:.4rem;border:1px solid}table{border-collapse:collapse}.compare{display:grid;grid-template-columns:1fr 1fr;gap:1rem}img{display:block;width:100%;margin:1rem 0}@media(max-width:700px){.compare{grid-template-columns:1fr}}</style>'
        + body,
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
