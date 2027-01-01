import json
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


@pytest.mark.parametrize(
    "old_aliases", [("OCRLatin",), ("OCRUnicode",), ("OCRLatin", "OCRUnicode")]
)
def test_replacing_subset_ocr_fonts_preserves_text_and_pixels(tmp_path, old_aliases):
    source, cleaned = tmp_path / "source.pdf", tmp_path / "cleaned.pdf"
    ready = tmp_path / "ready.pdf"
    samples = {
        "OCRLatin": ("Old OCR", "New searchable OCR"),
        "OCRUnicode": ("g\u2022", "\u6f22\u5b57"),
    }
    lines = [
        {
            "quad": [[20, y], [120, y], [120, y + 14], [20, y + 14]],
            "text": samples[alias][0],
        }
        for alias, y in zip(old_aliases, (20, 45))
    ]
    with fitz.open() as doc:
        page = doc.new_page()
        add_text(page, lines)
        page.insert_text((20, 85), "VISIBLE TEXT")
        pixels = page.get_pixmap().samples
        doc.subset_fonts()
        doc.save(source)

    prepare_pdf(source, cleaned, Profile(name="Default"), 300)
    with fitz.open(cleaned) as doc:
        page = doc[0]
        assert all(
            alias in {font[4] for font in page.get_fonts()} for alias in old_aliases
        )
        for line, alias in zip(lines, old_aliases):
            line["text"] = samples[alias][1]
        add_text(page, lines)
        doc.subset_fonts()
        save_searchable_pdf(doc, ready)

    with fitz.open(ready) as doc:
        page = doc[0]
        text = page.get_text()
        aliases = {font[4] for font in page.get_fonts()}
        for alias in old_aliases:
            old, new = samples[alias]
            assert new in text and old not in text
            assert f"{alias}_1" in aliases
        assert "VISIBLE TEXT" in text
        assert page.get_pixmap().samples == pixels


def prose_lines(neighbor_turn=0, middle_turn=180, middle="Words that appear reversed"):
    lines = []
    for row, (y, width, text) in enumerate(
        zip(
            (40, 57, 77),
            (250, 195, 270),
            (
                "Readable text before the middle line",
                middle,
                "Readable text after the middle line",
            ),
        )
    ):
        turn = middle_turn if row == 1 else neighbor_turn
        quad = [[20, y], [20 + width, y], [20 + width, y + 14], [20, y + 14]]
        if turn == 180:
            quad = quad[2:] + quad[:2]
        if turn == 90:
            quad = [[x + 25, line_y] for line_y, x in quad]
        lines.append(dict(text=text, quad=quad, origin="ocr"))
    return lines


@pytest.mark.parametrize(
    "neighbor_turn,middle_turn,middle,expected",
    [
        (0, 180, "Words that appear reversed", True),
        (0, 0, "The middle line reads normally", False),
        (180, 180, "All text has the same direction", False),
        (0, 90, "Sideways drafting label", False),
        (0, 180, "123456", False),
    ],
)
def test_final_ocr_audit_covers_retained_hidden_text(
    paths, db, neighbor_turn, middle_turn, middle, expected
):
    source = paths.input / "retained OCR.pdf"
    lines = prose_lines(neighbor_turn, middle_turn, middle)
    with fitz.open() as doc:
        page = doc.new_page(width=300, height=400)
        add_text(page, lines)
        doc.save(source)
    profile = Profile(name="retain OCR", existing_text="skip", deskew="off")
    job = db.enqueue(
        source, source.name, fingerprint(source), profile_snapshot=profile.model_dump()
    )
    process_job(job["id"], paths, engine_factory=FakeEngine)
    result = db.get(job["id"])
    report = json.loads(Path(result["outputs"]["json"]).read_text(encoding="utf-8"))
    assert report["pages"][0]["skipped_existing_text"]
    assert result["warnings"] == report["warnings"]
    assert sum("Page 1: OCR line looks" in item for item in result["warnings"]) == int(
        expected
    )
    with fitz.open(result["outputs"]["pdf"]) as doc:
        assert middle in doc[0].get_text()


def test_resumed_ocr_audit_covers_checkpoints_without_retrying_empty_pages(
    paths, db, monkeypatch
):
    from folderocr import pdf

    class OldEngine(FakeEngine):
        count = 0

        def recognize(self, image):
            self.count += 1
            if self.count == 1:
                return []
            return [
                dict(
                    line,
                    quad=(np.asarray(line["quad"]) * (image.shape[1] / 300)).tolist(),
                )
                for line in prose_lines()
            ]

    source = make_pdf(paths.input / "checkpointed.pdf", image=True, pages=2)
    job = db.enqueue(source, source.name, fingerprint(source))
    db.update(job["id"], resources={**job["resources"], "ocr_workers": 1})

    def interrupt(*_args, **_kwargs):
        raise OSError("Interrupted before final verification")

    with monkeypatch.context() as old:
        old.setattr(
            "folderocr.sparse_ocr.retry_sparse_page",
            lambda _p, _i, inverse, *_: ([], inverse),
        )
        old.setattr(pdf, "save_searchable_pdf", interrupt)
        with pytest.raises(OSError, match="Interrupted before final verification"):
            process_job(job["id"], paths, engine_factory=OldEngine)
    assert db.get(job["id"])["completed_pages"] == 2

    def unexpected_engine(*_args):
        pytest.fail("The valid page checkpoints should bypass OCR")

    process_job(job["id"], paths, engine_factory=unexpected_engine)
    result = db.get(job["id"])
    report = json.loads(Path(result["outputs"]["json"]).read_text(encoding="utf-8"))
    assert report["pages"][0]["lines"] == []
    assert result["warnings"] == report["warnings"]
    assert result["warnings"].count("Page 1: no text recognized") == 1
    assert sum("Page 2: OCR line looks" in item for item in result["warnings"]) == 1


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
