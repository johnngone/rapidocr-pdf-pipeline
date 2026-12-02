from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderocr.files import fingerprint
from folderocr.web import create_app


def queued(service, paths, name="document.pdf"):
    source = paths.input / name
    source.write_bytes(b"test input")
    return service.db.enqueue(source, name, fingerprint(source))


def test_clear_queue_keeps_files_and_active_jobs(paths):
    app = create_app(paths, background=False)
    service = app.state.service
    waiting = queued(service, paths)
    active = queued(service, paths, "active.pdf")
    service.db.update(active["id"], state="processing")
    work = paths.work / waiting["id"]
    work.mkdir()
    (work / "page.json").write_text("{}")
    log = paths.data / "logs" / (waiting["id"] + ".log")
    log.write_text("test log")
    with TestClient(app) as client:
        assert client.post("/api/jobs/clear").json() == {"removed": 1}
        assert client.post("/api/jobs/clear").json() == {"removed": 0}
    assert Path(waiting["source"]).read_bytes() == b"test input"
    assert not work.exists() and not log.exists()
    assert service.db.get(waiting["id"]) is None
    assert service.db.get(active["id"])["state"] == "processing"
    assert Path(active["source"]).exists()
    assert service.db.settings().paused
    source = Path(waiting["source"])
    service.observe(source)
    service.observed[str(source)] = (fingerprint(source), 0)
    service._ingest_observed()
    assert service.db.jobs({"queued"}) == []
    settings = service.db.settings()
    settings.paused = False
    service.db.save_settings(settings)
    service._ingest_observed()
    assert len(service.db.jobs({"queued"})) == 1
    with service.db.connection() as con:
        assert not con.execute(
            "SELECT 1 FROM sqlite_master WHERE name='cleared_inputs'"
        ).fetchone()


def test_clear_history_only_deletes_data(paths):
    app = create_app(paths, background=False)
    service = app.state.service
    job = queued(service, paths)
    output = paths.output / "document.pdf"
    original = paths.originals / "document.original.pdf"
    output.write_bytes(b"output")
    Path(job["source"]).rename(original)
    service.db.update(
        job["id"],
        state="completed",
        outputs={"pdf": str(output)},
        archive=str(original),
    )
    preview = paths.data / "previews" / ("a" * 32)
    preview.mkdir()
    (preview / "job-id").write_text(job["id"])
    (preview / "before.png").write_bytes(b"preview")
    with TestClient(app) as client:
        response = client.post("/api/jobs/clear?history=true")
        assert response.status_code == 200, response.text
    assert output.read_bytes() == b"output"
    assert original.read_bytes() == b"test input"
    assert not preview.exists()
    assert service.db.get(job["id"]) is None
    assert all(event["job_id"] != job["id"] for event in service.db.events(0))


def test_clear_failed_keeps_input_and_pauses_ingestion(paths):
    service = create_app(paths, background=False).state.service
    job = queued(service, paths)
    service.db.update(job["id"], state="failed")
    assert service.clear_jobs(history=True) == 1
    source = Path(job["source"])
    assert source.exists()
    assert service.db.settings().paused


def test_cleanup_disk_error_retains_record(paths, monkeypatch):
    service = create_app(paths, background=False).state.service
    job = queued(service, paths)

    def fail(*args, **kwargs):
        raise PermissionError("test permission failure")

    monkeypatch.setattr(Path, "unlink", fail)
    with pytest.raises(PermissionError):
        service.clear_jobs()
    assert service.db.get(job["id"]) and Path(job["source"]).exists()


def test_cleanup_never_touches_document_mounts(paths, monkeypatch):
    service = create_app(paths, background=False).state.service
    job = queued(service, paths)
    service.db.update(job["id"], state="failed")
    unlink = Path.unlink

    def guard(path, *args, **kwargs):
        assert paths.data.resolve() in path.resolve().parents
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", guard)
    assert service.clear_jobs(history=True) == 1
    assert Path(job["source"]).exists()
