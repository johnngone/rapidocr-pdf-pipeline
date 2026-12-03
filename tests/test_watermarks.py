import io
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
import pikepdf
import pymupdf as fitz
import pytest

from folderocr.config import Profile
from folderocr.files import fingerprint, sha256
from folderocr.pdf import image_hashes, raster_for_ocr, text_free_pixmap
from folderocr.worker import process_job
from conftest import FakeEngine


def scanned_page(doc):
    page = doc.new_page(width=300, height=400)
    image = Image.new("RGB", (600, 800), "white")
    ImageDraw.Draw(image).text(
        (50, 80), "RAILWAY TEST 12345", fill="black", font_size=30
    )
    data = io.BytesIO()
    image.save(data, "PNG")
    page.insert_image(page.rect, stream=data.getvalue())
    page.draw_rect((20, 100, 250, 200), color=(0, 0, 1))
    return page


def watermark(page):
    point = fitz.Point(30, 300)
    page.insert_text(
        point,
        "DRAFT REFERENCE ONLY",
        fontsize=30,
        morph=(point, fitz.Matrix(45)),
        color=(1, 0, 0),
        fill_opacity=0.5,
    )
    page.insert_text((20, 250), "STALE HIDDEN OCR", render_mode=3)


@pytest.mark.parametrize("nested", [False, True])
def test_working_copy_preserves_scan_vectors_annotations_and_original(nested):
    with fitz.open() as source, fitz.open() as wrapped:
        page = scanned_page(source)
        expected = page.get_pixmap(dpi=100).samples
        watermark(page)
        if nested:
            page = wrapped.new_page(width=300, height=400)
            page.show_pdf_page(page.rect, source, 0)
        before = page.get_pixmap(dpi=100).samples
        images = image_hashes(page.parent)
        assert text_free_pixmap(page, 100).samples == expected
        assert page.get_pixmap(dpi=100).samples == before
        assert image_hashes(page.parent) == images
        assert "DRAFT" in page.get_text()

        # Annotation appearance text is separate from native page text.
        page.add_freetext_annot((30, 310, 250, 360), "ANNOTATION TEXT", fontsize=14)
        with fitz.open() as reference:
            target = scanned_page(reference)
            target.add_freetext_annot(
                (30, 310, 250, 360), "ANNOTATION TEXT", fontsize=14
            )
            assert (
                text_free_pixmap(page, 100).samples
                == target.get_pixmap(dpi=100).samples
            )


@pytest.mark.parametrize("mode", [4, 5, 6, 7])
@pytest.mark.parametrize("nested", [False, True])
def test_working_copy_retains_text_clipping(mode, nested):
    with fitz.open() as source, fitz.open() as wrapper:
        page = source.new_page(width=300, height=200)
        page.insert_text((20, 130), "CLIP", fontsize=80, render_mode=7)
        xref = page.get_contents()[0]
        content = page.read_contents().rstrip()
        assert content.endswith(b"Q")
        content = content[:-1] + b"\n0 0 1 rg 0 0 300 200 re f Q\n"
        source.update_stream(xref, content)
        expected = page.get_pixmap().samples
        source.update_stream(xref, content.replace(b"7 Tr", f"{mode} Tr".encode()))
        if nested:
            target = wrapper.new_page(width=300, height=200)
            target.show_pdf_page(target.rect, source, 0)
            page = target
        original = page.get_pixmap().samples
        assert text_free_pixmap(page, 72).samples == expected
        assert page.get_pixmap().samples == original
        pixels = np.frombuffer(expected, np.uint8).reshape(200, 300, 3)
        blue = (pixels[:, :, 0] < 100) & (pixels[:, :, 2] > 150)
        assert 500 < blue.sum() < pixels.shape[0] * pixels.shape[1] / 3


def test_working_copy_preserves_inline_images():
    with fitz.open() as doc:
        page = doc.new_page(width=100, height=100)
        page.insert_text((10, 15), "HEADER")
        reference = doc.get_new_xref()
        doc.update_object(reference, "<<>>")
        doc.update_stream(
            reference,
            b"q 80 0 0 60 10 20 cm BI /W 1 /H 1 /CS /RGB /BPC 8 ID \x00\x00\x00 EI Q",
        )
        page.set_contents(reference)
        expected = page.get_pixmap().samples
        watermark(page)
        assert text_free_pixmap(page, 72).samples == expected


def test_pipeline_keeps_watermark_and_replaces_old_ocr_without_masking_scan(paths, db):
    source = paths.input / "watermark.pdf"
    with fitz.open() as doc:
        page = scanned_page(doc)
        expected, _, _ = raster_for_ocr(page, Profile(name="Default"))
        watermark(page)
        native = doc.new_page(width=300, height=400)
        native.insert_text((20, 50), "VISIBLE DIGITAL PAGE")
        doc.save(source)
    original_hash = sha256(source)
    with fitz.open(source) as doc:
        images = image_hashes(doc)
        before = [page.get_pixmap().samples for page in doc]

    class CaptureEngine(FakeEngine):
        calls = 0

        def recognize(self, image):
            assert np.array_equal(image, expected)
            return super().recognize(image)

    job = db.enqueue(source, source.name, fingerprint(source))
    db.update(job["id"], resources={**job["resources"], "ocr_workers": 1})
    process_job(job["id"], paths, engine_factory=CaptureEngine)
    result = db.get(job["id"])
    assert result["state"] == "completed" and CaptureEngine.calls == 1
    assert sha256(Path(result["archive"])) == original_hash
    with fitz.open(result["outputs"]["pdf"]) as doc:
        assert image_hashes(doc) == images
        assert [page.get_pixmap().samples for page in doc] == before
        assert "DRAFT" in doc[0].get_text() and "RAILWAY TEST" in doc[0].get_text()
        assert "STALE HIDDEN OCR" not in doc[0].get_text()
        assert doc[1].get_text().strip() == "VISIBLE DIGITAL PAGE"
    with pikepdf.open(result["outputs"]["pdf"]) as pdf:
        assert not pdf.check_pdf_syntax()
