import math
from pathlib import Path
import shutil
import sys

import numpy as np
import pikepdf
import pymupdf as fitz
import pypdfium2 as pdfium
import pytest

from folderocr.config import Profile
from folderocr.engine import GPUError
from folderocr.files import fingerprint, sha256
from folderocr.pdf import (
    add_text,
    prepare_pdf,
    affine,
    rotation_transform,
    output_page,
    save_searchable_pdf,
)
from folderocr.service import Service
from folderocr.worker import process_job
from conftest import FakeEngine, make_pdf


@pytest.mark.parametrize("angle", [0, 90, 180, 30, -35])
def test_oriented_search_geometry(tmp_path, angle):
    doc = fitz.open()
    page = doc.new_page(width=400, height=400)
    r = math.radians(angle)
    u = np.array([math.cos(r), math.sin(r)]) * 120
    v = np.array([-math.sin(r), math.cos(r)]) * 25
    p = np.array([180.0, 180.0])
    quad = np.array([p, p + u, p + u + v, p + v])
    add_text(page, [{"quad": quad.tolist(), "text": "BRAKE VALVE"}])
    dest = tmp_path / "geometry.pdf"
    doc.subset_fonts()
    save_searchable_pdf(doc, dest)
    doc.close()
    with fitz.open(dest) as check:
        assert check[0].search_for("BRAKE VALVE")
        span = check[0].get_texttrace()[0]
        actual = np.array(span["dir"])
        assert np.dot(actual, u / 120) > 0.999
    independent = pdfium.PdfDocument(dest)
    page = independent[0]
    text = page.get_textpage()
    assert "BRAKE VALVE" in text.get_text_range()
    left, bottom, right, top = text.get_charbox(0)
    center = np.array([(left + right) / 2, 400 - (top + bottom) / 2])
    # The first character belongs near the first end of this exact line,
    # including vertical, upside-down and oblique text.
    along = np.dot(center - p, u / 120)
    down = np.dot(center - p, v / 25)
    assert -2 < along < 25 and -2 < down < 27
    text.close()
    page.close()
    independent.close()


def test_form_xobject_visible_text_survives(tmp_path):
    original = fitz.open()
    p = original.new_page()
    p.insert_text((50, 50), "NATIVE FORM TEXT")
    p.insert_text((50, 90), "OLD FORM OCR", render_mode=3)
    wrapper = fitz.open()
    p = wrapper.new_page()
    p.show_pdf_page(p.rect, original, 0)
    src = tmp_path / "mixed.pdf"
    dest = tmp_path / "clean.pdf"
    wrapper.save(src)
    wrapper.close()
    original.close()
    with fitz.open(src) as d:
        before = d[0].get_pixmap().samples
    prepare_pdf(src, dest, Profile(name="Default"), 300)
    with fitz.open(dest) as d:
        assert "NATIVE FORM TEXT" in d[0].get_text()
        assert "OLD FORM OCR" not in d[0].get_text()
        assert d[0].get_pixmap().samples == before


def test_no_text_warns_and_archive_hash_matches(paths, db):
    class Empty(FakeEngine):
        def recognize(self, image):
            return []

    src = make_pdf(paths.input / "blank.pdf", image=True)
    expected = sha256(src)
    j = db.enqueue(src, src.name, fingerprint(src))
    process_job(j["id"], paths, engine_factory=Empty)
    result = db.get(j["id"])
    assert (
        result["state"] == "completed" and "no text recognized" in result["warnings"][0]
    )
    assert sha256(Path(result["archive"])) == expected


def test_disk_full_never_moves_input(paths, db, monkeypatch):
    src = make_pdf(paths.input / "document.pdf")
    j = db.enqueue(src, src.name, fingerprint(src))
    usage = shutil.disk_usage(paths.data)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _: type(usage)(usage.total, usage.total, 0)
    )
    from folderocr.resources import ResourcePressure

    with pytest.raises(ResourcePressure, match="Insufficient free space") as caught:
        process_job(j["id"], paths, engine_factory=FakeEngine)
    assert caught.value.kind == "disk"
    assert (
        src.exists()
        and not list(paths.output.iterdir())
        and not list(paths.originals.iterdir())
    )


def test_encrypted_never_moves_input(paths, db):
    temp = make_pdf(paths.data / "plain.pdf")
    src = paths.input / "encrypted.pdf"
    with pikepdf.open(temp) as d:
        d.save(src, encryption=pikepdf.Encryption(owner="owner", user="reader"))
    j = db.enqueue(src, src.name, fingerprint(src))
    with pytest.raises(Exception):
        process_job(j["id"], paths, engine_factory=FakeEngine)
    assert src.exists() and not list(paths.originals.iterdir())


def test_gpu_failure_auto_visible_and_explicit_failure(paths, db, monkeypatch):
    import folderocr.worker as worker

    src = make_pdf(paths.input / "document.pdf", image=True)
    j = db.enqueue(src, src.name, fingerprint(src))
    monkeypatch.setattr(worker, "Paths", lambda: paths)

    def unavailable(*args):
        raise GPUError("Synthetic CUDA initialization failure")

    monkeypatch.setattr(worker, "process_job", unavailable)
    monkeypatch.setattr(sys, "argv", ["worker", j["id"], "--device", "gpu"])
    with pytest.raises(SystemExit):
        worker.main()
    auto = db.get(j["id"])
    assert (
        auto["state"] == "queued"
        and auto["force_cpu"]
        and "CUDA" in auto["fallback_reason"]
    )
    resources = auto["resources"]
    resources["device"] = "gpu"
    db.update(j["id"], resources=resources)
    with pytest.raises(SystemExit):
        worker.main()
    assert db.get(j["id"])["state"] == "failed" and src.exists()


def test_restart_and_single_instance(paths, db):
    settings = db.settings()
    settings.paused = True
    db.save_settings(settings)
    src = make_pdf(paths.input / "document.pdf")
    j = db.enqueue(src, src.name, fingerprint(src))
    db.update(j["id"], state="processing")
    first = Service(paths)
    first.start()
    try:
        assert db.get(j["id"])["state"] == "queued"
        second = Service(paths)
        with pytest.raises(RuntimeError, match="already owns"):
            second.start()
    finally:
        first.stop()


def test_filename_collisions(paths, db):
    src = make_pdf(paths.input / "document.pdf")
    j = db.enqueue(src, src.name, fingerprint(src))
    old = paths.output / "document.pdf"
    old.write_bytes(b"existing output")
    reserved = db.reserve(j["id"], paths.output, paths.originals)
    assert (
        reserved["outputs"]["pdf"] != str(old)
        and old.read_bytes() == b"existing output"
    )


@pytest.mark.parametrize("extension", [".pdf", ".PDF", ".png"])
def test_nested_names_and_archive_collisions(paths, db, extension):
    relative = Path("section") / ("document" + extension)
    source = paths.input / relative
    source.parent.mkdir()
    source.write_bytes(b"source")
    old = paths.originals / "section" / ("document.original" + extension)
    old.parent.mkdir()
    old.write_bytes(b"existing original")
    job = db.enqueue(source, relative.as_posix(), fingerprint(source))
    reserved = db.reserve(job["id"], paths.output, paths.originals)
    stem = "document__" + job["id"][:8]
    pdf_extension = extension if extension.lower() == ".pdf" else ".pdf"
    assert Path(reserved["outputs"]["pdf"]) == paths.output / "section" / (
        stem + pdf_extension
    )
    assert Path(reserved["archive"]) == old.with_name(
        "document.original__" + job["id"][:8] + extension
    )
    assert old.read_bytes() == b"existing original"
    assert db.reserve(job["id"], paths.output, paths.originals) == reserved


def test_output_deskew_moves_visible_geometry(tmp_path):
    doc = fitz.open()
    p = doc.new_page(width=300, height=400)
    p.draw_rect((60, 120, 100, 160), color=None, fill=(0, 0, 0))
    angle = 4.0
    matrix, size = rotation_transform(300, 400, angle)
    out = output_page(
        doc,
        0,
        {"deskew_angle": angle, "added_lines": []},
        Profile(name="Rotate", deskew="output", deskew_angle=angle),
    )
    pix = out[0].get_pixmap()
    data = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
    y, x = np.where(data[:, :, 0] < 100)
    observed = np.array([x.mean(), y.mean()]) + 0.5
    expected = np.array(affine([[80, 140]], matrix)[0])
    assert np.linalg.norm(observed - expected) < 1.0
    out.close()
    doc.close()


def test_inline_image_conversion_fails_clearly(tmp_path):
    from folderocr.pdf import optimize_images

    doc = fitz.open()
    page = doc.new_page(width=100, height=100)
    content = doc.get_new_xref()
    doc.update_object(content, "<<>>")
    doc.update_stream(
        content,
        b"q 80 0 0 80 10 10 cm BI /W 1 /H 1 /CS /RGB /BPC 8 ID \x00\x00\x00 EI Q",
    )
    page.set_contents(content)
    source = tmp_path / "inline.pdf"
    doc.save(source)
    doc.close()
    with pytest.raises(ValueError, match="inline PDF images"):
        optimize_images(
            source,
            tmp_path / "out.pdf",
            Profile(name="Custom", image_mode="custom", color="gray8"),
        )


def test_annotation_deskew_rejects_loss(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    page.add_text_annot((50, 50), "A visible annotation")
    with pytest.raises(ValueError, match="annotation/widget"):
        output_page(
            doc,
            0,
            {"deskew_angle": 2.0, "added_lines": []},
            Profile(name="Deskew", deskew="output"),
        )
    doc.close()
