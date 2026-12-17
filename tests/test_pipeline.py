import json
import os
import shutil
import time
from pathlib import Path

import numpy as np
import pikepdf
import pymupdf as fitz
import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageOps

from folderocr.config import Profile
from folderocr.db import Database
from folderocr.files import contained, fingerprint, publish, sha256
from folderocr.pdf import (
    image_to_pdf,
    optimize_images,
    rotation_transform,
    affine,
    output_page,
    raster_for_ocr,
)
from folderocr.service import Service
from folderocr.web import create_app
from folderocr.worker import process_job, Cancelled
from conftest import make_pdf, FakeEngine


def enqueue(paths, db, image=False, pages=1, profile=None):
    source = make_pdf(paths.input / "document.pdf", image, pages)
    return db.enqueue(source, source.name, fingerprint(source), profile)


def test_native_text_and_original_preserved(paths, db):
    j = enqueue(paths, db)
    original = sha256(Path(j["source"]))
    with fitz.open(j["source"]) as d:
        pixels = d[0].get_pixmap().samples
    process_job(j["id"], paths, engine_factory=FakeEngine)
    j = db.get(j["id"])
    assert j["state"] == "completed" and not Path(j["source"]).exists()
    assert Path(j["archive"]) == paths.originals / "document.original.pdf"
    assert j["outputs"] == {
        "pdf": str(paths.output / "document.pdf"),
        "text": str(paths.output / "document.txt"),
        "json": str(paths.output / "document.json"),
    }
    assert sha256(Path(j["archive"])) == original
    with fitz.open(j["outputs"]["pdf"]) as d:
        assert d[0].get_pixmap().samples == pixels
        assert "VISIBLE RAILWAY TEXT" in d[0].get_text()
        assert "STALE HIDDEN OCR" not in d[0].get_text()
        assert len(d[0].get_drawings()) == 1
        contents = d[0].get_contents()
        assert len(contents) == 1
        assert d.xref_get_key(contents[0], "Filter")[1] == "/FlateDecode"
    independent = pdfium.PdfDocument(j["outputs"]["pdf"])
    page = independent[0]
    text = page.get_textpage()
    assert "VISIBLE RAILWAY TEXT" in text.get_text_range()
    text.close()
    page.close()
    independent.close()


@pytest.mark.parametrize("orientation", range(1, 9))
def test_jpeg_orientation_preserves_encoded_image(tmp_path, orientation):
    source = tmp_path / "original.jpg"
    target = tmp_path / "normalized.pdf"
    pixels = np.full((48, 80, 3), 255, dtype=np.uint8)
    pixels[4:20, 4:30] = (0, 0, 0)
    pixels[28:44, 44:72] = (234, 92, 50)
    image = Image.fromarray(pixels)
    exif = image.getexif()
    exif[274] = orientation
    image.save(source, exif=exif, dpi=(72, 72))
    original = source.read_bytes()
    # Compare placement independently of decoder-specific JPEG color rounding.
    with fitz.open() as reference:
        page = reference.new_page(width=image.width, height=image.height)
        page.insert_image(page.rect, stream=original)
        decoded = Image.frombytes("RGB", image.size, page.get_pixmap().samples)
        decoded.getexif()[274] = orientation
        expected = ImageOps.exif_transpose(decoded)

    image_to_pdf(source, target, 300)

    with fitz.open(target) as doc:
        page = doc[0]
        assert (page.rect.width, page.rect.height) == expected.size
        xref = page.get_images()[0][0]
        assert doc.xref_get_key(xref, "Filter")[1] == "/DCTDecode"
        assert doc.xref_stream_raw(xref) == original
        assert page.get_pixmap().samples == expected.tobytes()


def test_oriented_jpeg_ocr_keeps_image_stream(paths, db):
    source = paths.input / "landscape.jpg"
    image = Image.new("RGB", (800, 600), "white")
    exif = image.getexif()
    exif[274] = 8
    image.save(source, exif=exif)
    original = source.read_bytes()
    job = db.enqueue(source, source.name, fingerprint(source))

    process_job(job["id"], paths, engine_factory=FakeEngine)

    finished = db.get(job["id"])
    assert finished["state"] == "completed"
    assert Path(finished["archive"]).read_bytes() == original
    with fitz.open(finished["outputs"]["pdf"]) as doc:
        page = doc[0]
        assert page.rect.height > page.rect.width
        assert "RAILWAY TEST 12345" in page.get_text()
        assert doc.xref_stream_raw(page.get_images()[0][0]) == original


def test_profile_snapshot_duplicate_failed_suppression(paths, db):
    j = enqueue(paths, db)
    profile = Profile(name="Changed", ocr_dpi=600)
    db.save_profile("small-standard", profile)
    assert db.get(j["id"])["profile"]["ocr_dpi"] == 300
    db.update(j["id"], state="failed")
    assert db.enqueue(Path(j["source"]), j["relative"], j["fingerprint"]) is None
    Path(j["source"]).write_bytes(b"new")
    assert db.enqueue(Path(j["source"]), j["relative"], fingerprint(Path(j["source"])))


def test_profile_rename_delete_and_restart(paths, db):
    job = enqueue(paths, db)
    before = job["profile"]
    app = create_app(paths, background=False)
    with TestClient(app) as client:
        profile = db.profiles()["small-standard"]
        profile["name"] = "Renamed"
        assert (
            client.put("/api/profiles/small-standard", json=profile).status_code == 200
        )
        response = client.delete("/api/profiles/small-standard")
        assert response.status_code == 200
        selected = response.json()["selected"]
        assert selected != "small-standard" and selected in db.profiles()
        reopened = Database(db.path)
        assert "small-standard" not in reopened.profiles()
        assert reopened.settings().default_profile == selected
        assert reopened.get(job["id"])["profile"] == before
        assert client.delete("/api/profiles/missing").status_code == 404
        for key in list(db.profiles()):
            if key != selected:
                assert client.delete("/api/profiles/" + key).status_code == 200
        assert client.delete("/api/profiles/" + selected).status_code == 409
        assert list(Database(db.path).profiles()) == [selected]


def test_publish_never_overwrites(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"new")
    b.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        publish(a, b)
    assert b.read_bytes() == b"old" and a.read_bytes() == b"new"
    with pytest.raises(ValueError):
        contained(tmp_path, "../escape")


def test_archive_failure_retry_without_ocr(paths, db, monkeypatch):
    import folderocr.worker as worker

    j = enqueue(paths, db, image=True)
    real = worker.verified_copy

    def fail_archive(source, dest, expected):
        if paths.originals in dest.parents:
            raise OSError("Archive unavailable")
        return real(source, dest, expected)

    monkeypatch.setattr(worker, "verified_copy", fail_archive)
    with pytest.raises(OSError, match="Archive unavailable"):
        process_job(j["id"], paths, engine_factory=FakeEngine)
    j = db.get(j["id"])
    assert j["ready_outputs"] and Path(j["source"]).exists()
    calls = FakeEngine.calls
    monkeypatch.setattr(worker, "verified_copy", real)
    process_job(j["id"], paths, engine_factory=FakeEngine)
    assert db.get(j["id"])["state"] == "completed" and FakeEngine.calls == calls


def test_checkpoint_resume_and_cancel(paths, db):
    class Interrupt(FakeEngine):
        count = 0

        def recognize(self, image):
            type(self).count += 1
            if self.count == 2:
                raise RuntimeError("interrupted")
            return super().recognize(image)

    j = enqueue(paths, db, image=True, pages=2)
    db.update(j["id"], resources={**j["resources"], "ocr_workers": 1})
    with pytest.raises(RuntimeError):
        process_job(j["id"], paths, engine_factory=Interrupt)
    assert db.get(j["id"])["completed_pages"] == 1
    calls = FakeEngine.calls
    process_job(j["id"], paths, engine_factory=FakeEngine)
    assert FakeEngine.calls == calls + 1
    j = db.enqueue(
        Path(db.get(j["id"])["archive"]), "document.pdf", "reprocess", reprocess=True
    )
    db.update(j["id"], cancel_requested=True)
    with pytest.raises(Cancelled):
        process_job(j["id"], paths, engine_factory=FakeEngine)


@pytest.mark.parametrize(
    "color,codec,bits,filter_",
    [
        ("gray8", "jpeg", 8, "/DCTDecode"),
        ("palette64", "jpeg", 8, "/DCTDecode"),
        ("gray4", "jpeg", 8, "/DCTDecode"),
        ("gray4", "jpeg2000", 4, "/JPXDecode"),
        ("rgb", "jpeg2000", 8, "/JPXDecode"),
        ("palette64", "jpeg2000", 8, "/JPXDecode"),
        ("gray4", "flate", 4, "/FlateDecode"),
        ("palette16", "flate", 4, "/FlateDecode"),
        ("palette32", "flate", 8, "/FlateDecode"),
        ("palette64", "flate", 8, "/FlateDecode"),
        ("palette128", "flate", 8, "/FlateDecode"),
        ("palette256", "flate", 8, "/FlateDecode"),
        ("bilevel", "g4", 1, "/CCITTFaxDecode"),
    ],
)
def test_image_conversion(tmp_path, color, codec, bits, filter_):
    if (color, codec) == ("gray4", "jpeg2000") and not shutil.which("opj_compress"):
        pytest.skip("OpenJPEG tools are not installed")
    src, dest = tmp_path / "source.pdf", tmp_path / "out.pdf"
    make_pdf(src, image=True)
    optimize_images(
        src,
        dest,
        Profile(
            name="Custom", image_mode="custom", color=color, codec=codec, output_dpi=100
        ),
    )
    with pikepdf.open(dest) as d:
        obj = next(iter(d.pages[0].images.values()))
        assert obj.BitsPerComponent == bits and str(obj.Filter) == filter_
        if (color, codec) == ("gray4", "jpeg2000"):
            codestream = obj.read_raw_bytes()
            assert codestream[:4] == b"\xff\x4f\xff\x51"
            assert codestream[40:43] == b"\x00\x01\x03"
            assert str(obj.ColorSpace) == "/DeviceGray"
        assert obj.Width <= 417 and obj.Height <= 556
        if color.startswith("palette") and codec == "flate":
            assert int(obj.ColorSpace[2]) + 1 == int(color.removeprefix("palette"))
    with fitz.open(dest) as d:
        assert d[0].get_pixmap().width == 300
    with pdfium.PdfDocument(str(dest)) as d:
        assert d[0].render().to_pil().width == 300


def test_lossless_pixels(tmp_path):
    src, dest = tmp_path / "source.pdf", tmp_path / "out.pdf"
    make_pdf(src, image=True)
    optimize_images(src, dest, Profile(name="Lossless", image_mode="lossless"))
    with fitz.open(src) as a, fitz.open(dest) as b:
        assert a[0].get_pixmap().samples == b[0].get_pixmap().samples


@pytest.mark.parametrize("angle", [-5, 2, 5])
def test_deskew_alignment(tmp_path, angle):
    src = make_pdf(tmp_path / "source.pdf", image=True)
    with fitz.open(src) as d:
        p = d[0]
        profile = Profile(name="Deskew", deskew="output", deskew_angle=angle)
        image, inverse, actual = raster_for_ocr(p, profile)
        matrix, size = rotation_transform(p.rect.width, p.rect.height, angle)
        q = [[40.0, 40.0], [140.0, 40.0], [140.0, 60.0], [40.0, 60.0]]
        line = {
            "text": "ALIGNMENT",
            "quad": affine(q, matrix),
            "source_quad": q,
            "origin": "ocr",
            "confidence": 1.0,
        }
        out = output_page(d, 0, {"deskew_angle": angle, "added_lines": [line]}, profile)
        assert abs(out[0].rect.width - size[0]) < 0.01
        assert out[0].search_for("ALIGNMENT")
        span = next(b for b in out[0].get_text("dict")["blocks"] if "lines" in b)[
            "lines"
        ][0]["spans"][0]
        expected = np.array(affine(q, matrix))
        bbox = fitz.Rect(span["bbox"])
        assert bbox.intersects(fitz.Rect(*expected.min(axis=0), *expected.max(axis=0)))
        out.close()
        assert actual == angle and image.shape[0] > 0


@pytest.mark.parametrize("extension", [".jpg", ".png", ".tiff"])
def test_supported_images(paths, db, extension):
    source = paths.input / ("image" + extension)
    im = Image.new("RGB", (200, 300), "white")
    im.save(
        source, save_all=True, append_images=[im] if extension == ".tiff" else []
    ) if extension == ".tiff" else im.save(source)
    j = db.enqueue(source, source.name, fingerprint(source))
    process_job(j["id"], paths, engine_factory=FakeEngine)
    finished = db.get(j["id"])
    assert finished["total_pages"] == (2 if extension == ".tiff" else 1)
    assert Path(finished["outputs"]["pdf"]) == paths.output / "image.pdf"
    assert Path(finished["archive"]) == paths.originals / ("image.original" + extension)


def test_upload_settings_reprocess(paths, db):
    app = create_app(paths, background=False)
    with TestClient(app) as c:
        for route in ["/", "/history", "/settings"]:
            assert c.get(route).status_code == 200
        source = make_pdf(paths.data / "fixture.pdf")
        response = c.post(
            "/api/upload",
            data={"profile": "small-standard"},
            files=[("files", ("upload.pdf", source.read_bytes(), "application/pdf"))],
        )
        assert response.status_code == 200
        j = response.json()["jobs"][0]
        assert c.post(
            "/api/upload",
            data={"profile": "small-standard"},
            files=[("files", ("../bad.pdf", b"x"))],
        ).json()["errors"]
        process_job(j["id"], paths, engine_factory=FakeEngine)
        assert c.get("/review/" + j["id"]).status_code == 200
        assert c.get(f"/api/jobs/{j['id']}/pages/1").json()["lines"]
        assert c.get(f"/api/jobs/{j['id']}/download/pdf").content.startswith(b"%PDF")
        new = c.post(f"/api/jobs/{j['id']}/reprocess", json={}).json()
        process_job(new["id"], paths, engine_factory=FakeEngine)
        assert db.get(new["id"])["outputs"]["pdf"] != db.get(j["id"])["outputs"]["pdf"]
        assert db.get(new["id"])["archive"] == db.get(j["id"])["archive"]
        config = c.get("/api/config/export").json()
        assert c.post("/api/config/import", json=config).status_code == 200
        assert (
            c.put(
                "/api/settings",
                json=config["settings"],
                headers={"Origin": "https://untrusted.invalid"},
            ).status_code
            == 403
        )


def test_upload_profile_edits_do_not_change_global_resources(paths, db):
    settings = db.settings()
    settings.resources.cpu_threads = 3
    db.save_settings(settings)
    saved = db.profiles()["small-standard"]
    draft = {**saved, "ocr_dpi": 420, "image_dpi": 150}
    source = make_pdf(paths.data / "fixture.pdf")
    with TestClient(create_app(paths, background=False)) as client:
        response = client.post(
            "/api/upload",
            data={"profile": "small-standard", "profile_options": json.dumps(draft)},
            files={"files": ("draft.pdf", source.read_bytes(), "application/pdf")},
        )
        job = response.json()["jobs"][0]
        assert job["profile"] == draft and job["image_dpi"] == 150
        assert job["resources"]["cpu_threads"] == 3
        assert db.profiles()["small-standard"] == saved
        invalid = {**draft, "resources": {"cpu_threads": 12}}
        response = client.post(
            "/api/upload",
            data={"profile": "small-standard", "profile_options": json.dumps(invalid)},
            files={"files": ("invalid.pdf", source.read_bytes(), "application/pdf")},
        )
        assert (
            response.status_code == 422 and not (paths.input / "invalid.pdf").exists()
        )
        assert db.settings().resources.cpu_threads == 3


def test_upload_receipt_recovers_unsaved_profile(paths, db):
    settings = db.settings()
    settings.paused = True
    db.save_settings(settings)
    source = make_pdf(paths.input / "recovered.pdf")
    draft = {**db.profiles()["small-standard"], "confidence": 0.8}
    receipt = paths.data / "uploads" / "receipt.json"
    receipt.write_text(
        json.dumps(
            {
                "path": str(source),
                "profile": "small-standard",
                "profile_snapshot": draft,
            }
        ),
        encoding="utf8",
    )
    service = Service(paths)
    service.start()
    try:
        assert not receipt.exists()
        assert db.jobs()[0]["profile"] == draft
        assert db.profiles()["small-standard"]["confidence"] == 0.5
    finally:
        service.stop()


def test_watcher_stability_and_failed_no_retry(paths, db, monkeypatch):
    service = Service(paths)
    monkeypatch.setattr(service, "_schedule", lambda settings: None)
    settings = db.settings()
    settings.stable_seconds = 1
    settings.reconcile_seconds = 1
    settings.paused = True
    db.save_settings(settings)
    service.start()
    try:
        p = paths.input / "slow.pdf"
        p.write_bytes(b"a")
        time.sleep(0.65)
        p.write_bytes(b"ab")
        time.sleep(0.65)
        assert not db.jobs()
        settings.paused = False
        db.save_settings(settings)
        deadline = time.monotonic() + 5
        while not db.jobs() and time.monotonic() < deadline:
            time.sleep(0.1)
        j = db.jobs()[0]
        db.update(j["id"], state="failed")
        service._reconcile()
        time.sleep(1.4)
        assert len(db.jobs()) == 1
        (paths.input / ".partial.pdf").write_bytes(b"x")
    finally:
        service.stop()


def test_encrypted_corrupt_input_retained(paths, db):
    src = paths.input / "corrupt.pdf"
    src.write_bytes(b"corrupt")
    j = db.enqueue(src, src.name, fingerprint(src))
    with pytest.raises(Exception):
        process_job(j["id"], paths, engine_factory=FakeEngine)
    assert src.exists() and not list(paths.originals.iterdir())


@pytest.mark.integration
def test_real_ocr(paths, db):
    models = Path(os.getenv("TEST_MODELS", ".models")).absolute()
    if not models.exists():
        pytest.skip("Run prepare_models.py first")
    paths.models = models
    j = enqueue(paths, db, image=True)
    process_job(j["id"], paths)
    j = db.get(j["id"])
    assert j["state"] == "completed"
    report = json.loads(Path(j["outputs"]["json"]).read_text())
    assert any("RAILWAY" in line["text"] for line in report["pages"][0]["lines"])


@pytest.mark.parametrize("sidecars", [True, False])
def test_masked_page_preserved_and_warned_while_other_pages_compress(
    paths, db, sidecars
):
    import io

    settings = db.settings()
    settings.files.ocr.save_json = sidecars
    settings.files.ocr.save_text = sidecars
    db.save_settings(settings)
    source = paths.input / "masked.pdf"
    with fitz.open() as doc:
        for mode, color in [("RGBA", (100, 50, 20, 128)), ("RGB", (100, 50, 20))]:
            image = Image.new(mode, (100, 100), color)
            stream = io.BytesIO()
            image.save(stream, format="PNG")
            page = doc.new_page()
            page.insert_image(page.rect, stream=stream.getvalue())
        doc.save(source)
    with fitz.open(source) as before:
        masked_pixels = before[0].get_pixmap().samples
        image = before[0].get_images(full=True)[0]
        original_streams = [before.xref_stream_raw(xref) for xref in image[:2]]
    db.save_profile(
        "custom",
        Profile(name="Custom", image_mode="custom", color="gray8", codec="jpeg"),
    )
    job = db.enqueue(source, source.name, fingerprint(source), "custom")
    process_job(job["id"], paths, engine_factory=FakeEngine)
    result = db.get(job["id"])
    assert result["state"] == "completed"
    assert any("Page 1: compression skipped" in w for w in result["warnings"])
    with fitz.open(result["outputs"]["pdf"]) as final:
        assert final[0].get_pixmap().samples == masked_pixels
        image = final[0].get_images(full=True)[0]
        assert [final.xref_stream_raw(xref) for xref in image[:2]] == original_streams
        assert "Page 1: compression skipped" in final.metadata["subject"]
        assert final[0].get_text().strip()
        assert final[1].get_images(full=True)[0][5] == "DeviceGray"
    if sidecars:
        report = json.loads(Path(result["outputs"]["json"]).read_text())
        assert any("Page 1: compression skipped" in w for w in report["warnings"])
    else:
        assert set(result["outputs"]) == {"pdf"}


@pytest.mark.parametrize("failure", ["last_page_render", "font"])
def test_preflight_failures_do_not_start_ocr(paths, db, monkeypatch, failure):
    import folderocr.pdf as pdf

    job = enqueue(paths, db, image=True, pages=2)
    calls = FakeEngine.calls
    if failure == "last_page_render":
        original = pdf.raster_for_ocr

        def render(page, *args):
            if page.number == 1:
                raise ValueError("unreadable page")
            return original(page, *args)

        monkeypatch.setattr(pdf, "raster_for_ocr", render)
    else:

        def fail(*args, **kwargs):
            raise ValueError("unsupported output")

        monkeypatch.setattr(pdf, "fonts", fail)
    with pytest.raises(ValueError):
        process_job(job["id"], paths, engine_factory=FakeEngine)
    assert FakeEngine.calls == calls
    assert db.get(job["id"])["completed_pages"] == 0
    assert Path(job["source"]).exists()
    assert not list(paths.output.iterdir())
    assert not list(paths.work.glob("*/preflight-*.pdf"))


def test_preflight_destination_failure_before_ocr(paths, db, monkeypatch):
    import folderocr.worker as worker

    job = enqueue(paths, db, image=True)
    calls = FakeEngine.calls
    original = worker.publish

    def refuse(source, target):
        if target.name.startswith(".ocr-preflight-"):
            raise PermissionError("Destination does not support publishing")
        return original(source, target)

    monkeypatch.setattr(worker, "publish", refuse)
    with pytest.raises(PermissionError):
        process_job(job["id"], paths, engine_factory=FakeEngine)
    assert FakeEngine.calls == calls
    assert Path(job["source"]).exists()
    assert not list(paths.output.rglob(".ocr-preflight-*"))


@pytest.mark.parametrize("color, bits", [("palette64", 8), ("gray4", 4)])
def test_rebuild_with_jpeg2000(paths, db, color, bits):
    if color == "gray4" and not shutil.which("opj_compress"):
        pytest.skip("OpenJPEG tools are not installed")
    profile = Profile(
        name="Compressed",
        image_mode="custom",
        existing_text="rebuild",
        color=color,
        codec="jpeg2000",
        jpeg2000_ratio=80,
        output_dpi=300,
    )
    db.save_profile("compressed", profile)
    job = enqueue(paths, db, image=True, profile="compressed")
    process_job(job["id"], paths, engine_factory=FakeEngine)
    completed = db.get(job["id"])
    assert completed["state"] == "completed"
    with pikepdf.open(completed["outputs"]["pdf"]) as pdf:
        assert any(
            str(obj.get("/Filter")) == "/JPXDecode"
            and obj.get("/BitsPerComponent") == bits
            for obj in pdf.objects
            if isinstance(obj, pikepdf.Stream)
        )
    with pdfium.PdfDocument(completed["outputs"]["pdf"]) as pdf:
        pdf[0].render().to_pil()


@pytest.mark.parametrize(
    "color, message",
    [
        ("preserve", "JPEG2000 encoding is unavailable"),
        ("gray4", "requires opj_compress"),
    ],
)
def test_unavailable_jpeg2000_fails_before_ocr(paths, db, monkeypatch, color, message):
    from PIL import features

    profile = Profile(
        name="Compressed", image_mode="custom", color=color, codec="jpeg2000"
    )
    db.save_profile("compressed", profile)
    job = enqueue(paths, db, image=True, profile="compressed")
    calls = FakeEngine.calls
    monkeypatch.setattr(features, "check", lambda feature: False)
    if color == "gray4":
        monkeypatch.setattr(shutil, "which", lambda command: None)
    with pytest.raises(ValueError, match=message):
        process_job(job["id"], paths, engine_factory=FakeEngine)
    assert FakeEngine.calls == calls
    assert Path(job["source"]).exists()


def test_dpi_scan_matches_rendered_placements_without_decoding(tmp_path, monkeypatch):
    import io
    from folderocr.pdf import _image_scales

    image = Image.new("RGB", (1200, 1600), "white")
    payload = io.BytesIO()
    image.save(payload, "PNG")
    inner = fitz.open()
    page = inner.new_page(width=300, height=400)
    xref = page.insert_image(fitz.Rect(0, 0, 150, 200), stream=payload.getvalue())
    page.insert_image(fitz.Rect(150, 200, 300, 400), xref=xref)
    doc = fitz.open()
    doc.insert_pdf(inner)
    page = doc.new_page(width=600, height=800)
    page.show_pdf_page(fitz.Rect(25, 30, 500, 700), inner, 0, rotate=30)
    page.set_rotation(90)
    doc.xref_set_key(page.xref, "UserUnit", "2")
    source = tmp_path / "placements.pdf"
    doc.save(source)
    doc.close()
    inner.close()
    profile = Profile(name="Test", image_mode="custom", output_dpi=120)
    expected = {}
    with fitz.open(source) as doc:
        for page in doc:
            for info in page.get_image_info(xrefs=True):
                a, b, c, d, _, _ = info["transform"]
                scale = min(
                    1.0,
                    max(
                        120 * np.hypot(a, b) / (72 * info["width"]),
                        120 * np.hypot(c, d) / (72 * info["height"]),
                    ),
                )
                expected[info["xref"]] = max(expected.get(info["xref"], 0), scale)

    def reject(*args, **kwargs):
        raise AssertionError("Image decoding lookup must not run during DPI scanning")

    monkeypatch.setattr(fitz.Page, "get_image_info", reject)
    assert _image_scales(source, profile) == pytest.approx(expected)


def test_retry_selected_profile_and_record_modifications(paths, db):
    source = make_pdf(paths.input / "retry.pdf")
    original = db.enqueue(source, source.name, fingerprint(source))
    db.update(original["id"], state="failed", completed_pages=1)
    key = original["profile_id"]
    saved = db.profiles()[key]
    draft = {**saved, "confidence": 0.8}
    with TestClient(create_app(paths, background=False)) as client:
        response = client.post(
            f"/api/jobs/{original['id']}/retry",
            json={"profile": key, "profile_options": draft},
        )
        assert response.status_code == 200
        retried = response.json()
        assert retried["id"] != original["id"]
        assert retried["completed_pages"] == 0
        assert retried["profile"]["confidence"] == 0.8
        assert retried["profile_changes"] == {
            "confidence": {"from": saved["confidence"], "to": 0.8}
        }
        assert db.get(original["id"])["state"] == "superseded"
        assert db.profiles()[key] == saved
        db.update(retried["id"], state="failed")
        response = client.post(f"/api/jobs/{retried['id']}/retry")
        assert response.status_code == 200
        assert response.json()["id"] == retried["id"]
        assert response.json()["profile_changes"] == retried["profile_changes"]


def test_history_orders_by_finish_and_retry_clears_finish(paths, db):
    first = enqueue(paths, db)
    source = make_pdf(paths.input / "second.pdf")
    second = db.enqueue(source, source.name, fingerprint(source))
    db.update(second["id"], state="completed", finished=100)
    db.update(first["id"], state="failed", finished=200)
    assert [job["id"] for job in db.jobs({"completed", "failed"})] == [
        first["id"],
        second["id"],
    ]
    db.update(first["id"], state="queued")
    assert "finished" not in db.get(first["id"])
    db.update(first["id"], state="cancelled")
    assert db.get(first["id"])["finished"] > 200
