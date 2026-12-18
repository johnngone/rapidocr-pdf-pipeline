from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import FakeEngine, make_pdf
from folderocr.archives import executable, extract
from folderocr.config import OriginalFileRule
from folderocr.files import fingerprint, sha256
from folderocr.web import create_app
from folderocr.worker import process_job


@pytest.mark.parametrize("level", [0, 5, 9])
def test_archive_original_review_and_reprocess(paths, db, level):
    try:
        executable()
    except ValueError:
        pytest.skip("7z executable required")
    settings = db.settings()
    settings.files.originals.compress_7z = True
    settings.files.originals.compression_level = level
    settings.resources.ocr_workers = 1
    db.save_settings(settings)
    source = make_pdf(paths.input / "document.pdf")
    expected = sha256(source)
    job = db.enqueue(source, source.name, fingerprint(source))
    process_job(job["id"], paths, engine_factory=FakeEngine)
    result = db.get(job["id"])
    assert result["state"] == "completed"
    archive = Path(result["archive"])
    assert archive.name == "document.original.pdf.7z"
    assert archive.is_file() and not source.exists()
    restored = paths.data / "restored.pdf"
    extract(archive, restored)
    assert sha256(restored) == expected
    app = create_app(paths, background=False)
    with TestClient(app) as client:
        downloaded = client.get(f"/api/jobs/{job['id']}/download/original-archive")
        assert downloaded.status_code == 200
        assert downloaded.content == archive.read_bytes()
        assert archive.name in downloaded.headers["content-disposition"]
        original = client.get(f"/api/jobs/{job['id']}/download/original")
        assert original.status_code == 200 and original.content == restored.read_bytes()
        # Source rendering must extract the original rather than opening 7z as PDF.
        response = client.get(f"/api/jobs/{job['id']}/pages/1/source.png")
        assert response.status_code == 200, response.text
        new = client.post(f"/api/jobs/{job['id']}/reprocess", json={}).json()
    assert new["source_is_7z"]
    process_job(new["id"], paths, engine_factory=FakeEngine)
    assert db.get(new["id"])["state"] == "completed"
    assert Path(db.get(new["id"])["archive"]) == archive
    assert archive.exists()


def test_7z_level_validation_and_default():
    assert not OriginalFileRule().compress_7z
    with pytest.raises(ValueError):
        OriginalFileRule(compression_level=10)


def test_archive_failure_never_deletes_input(paths, db, monkeypatch):
    import folderocr.archives as archives

    try:
        executable()
    except ValueError:
        pytest.skip("7z executable required")
    settings = db.settings()
    settings.files.originals.compress_7z = True
    settings.resources.ocr_workers = 1
    db.save_settings(settings)
    source = make_pdf(paths.input / "document.pdf")
    expected = sha256(source)
    job = db.enqueue(source, source.name, fingerprint(source))

    def fail(*args, **kwargs):
        raise IOError("Archive verification failed")

    monkeypatch.setattr(archives, "verify", fail)
    with pytest.raises(IOError, match="Archive verification"):
        process_job(job["id"], paths, engine_factory=FakeEngine)
    assert sha256(source) == expected
    assert not list(paths.originals.iterdir())
