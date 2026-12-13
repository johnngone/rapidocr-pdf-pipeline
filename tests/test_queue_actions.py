from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading

from fastapi.testclient import TestClient

from folderocr.files import fingerprint, sha256
from folderocr.web import create_app
from folderocr.worker import process_job
from conftest import FakeEngine, make_pdf


def test_upload_does_not_interrupt_active_document(paths):
    app = create_app(paths, background=False)
    db = app.state.service.db
    source = make_pdf(paths.input / "disk.pdf", image=True)
    original_hash = sha256(source)
    job = db.enqueue(source, source.name, fingerprint(source))
    db.update(job["id"], resources={**job["resources"], "ocr_workers": 1})
    started, resume = threading.Event(), threading.Event()

    class WaitingEngine(FakeEngine):
        def recognize(self, image):
            started.set()
            assert resume.wait(10)
            return super().recognize(image)

    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        processing = pool.submit(process_job, job["id"], paths, "cpu", WaitingEngine)
        try:
            assert started.wait(10)
            before = db.get(job["id"])
            draft = {**db.profiles()[job["profile_id"]], "confidence": 0.8}
            response = client.post(
                "/api/upload",
                data={
                    "profile": job["profile_id"],
                    "profile_options": json.dumps(draft),
                },
                files={"files": ("upload.pdf", source.read_bytes(), "application/pdf")},
            )
            assert response.status_code == 200
            queued = response.json()["jobs"][0]
            assert (
                queued["state"] == "queued" and queued["profile"]["confidence"] == 0.8
            )
            after = db.get(job["id"])
            for key in ("profile", "resources", "state", "cancel_requested", "attempt"):
                assert after[key] == before[key]
        finally:
            resume.set()
        processing.result(timeout=20)
    finished = db.get(job["id"])
    assert finished["state"] == "completed"
    assert sha256(Path(finished["archive"])) == original_hash
    assert db.get(queued["id"])["state"] == "queued"


def test_upload_watcher_cannot_claim_default_profile(paths, monkeypatch):
    from folderocr import web

    app = create_app(paths, background=False)
    service = app.state.service
    payload = make_pdf(paths.data / "upload.pdf").read_bytes()
    threads = []
    publish = web.publish

    def observed_publish(source, target):
        publish(source, target)
        attempted, done = threading.Event(), threading.Event()

        def claim():
            service.observe(target)
            service.observed[str(target)] = (fingerprint(target), 0)
            attempted.set()
            service._ingest_observed()
            done.set()

        thread = threading.Thread(target=claim)
        threads.append(thread)
        thread.start()
        assert attempted.wait(5)
        done.wait(0.1)

    monkeypatch.setattr(web, "publish", observed_publish)
    draft = {**service.db.profiles()["small-standard"], "confidence": 0.8}
    with TestClient(app) as client:
        response = client.post(
            "/api/upload",
            data={"profile": "small-standard", "profile_options": json.dumps(draft)},
            files={"files": ("upload.pdf", payload, "application/pdf")},
        )
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()
    assert response.status_code == 200 and not response.json()["errors"]
    assert len(service.db.jobs()) == 1
    assert service.db.jobs()[0]["profile"]["confidence"] == 0.8


def test_folder_profile_override_and_deletion_fallback(paths):
    app = create_app(paths, background=False)
    service = app.state.service

    def folder_drop(name):
        source = make_pdf(paths.input / name)
        service.observed[str(source)] = (fingerprint(source), 0)
        service._ingest_observed()
        return next(job for job in service.db.jobs() if job["relative"] == name)

    with TestClient(app) as client:
        settings = client.get("/api/settings").json()
        assert settings["folder_profile"] is None
        settings["default_profile"] = "small-detailed"
        assert client.put("/api/settings", json=settings).status_code == 200
        assert folder_drop("match.pdf")["profile_id"] == "small-detailed"

        settings["folder_profile"] = "missing"
        assert client.put("/api/settings", json=settings).status_code == 422
        settings["folder_profile"] = "medium-detailed"
        assert client.put("/api/settings", json=settings).status_code == 200
        overridden = folder_drop("override.pdf")
        assert overridden["profile_id"] == "medium-detailed"

        payload = make_pdf(paths.data / "upload.pdf").read_bytes()
        response = client.post(
            "/api/upload",
            data={"profile": "small-detailed"},
            files={"files": ("upload.pdf", payload, "application/pdf")},
        )
        assert response.status_code == 200
        assert response.json()["jobs"][0]["profile_id"] == "small-detailed"
        settings["default_profile"] = "compact-grayscale"
        assert client.put("/api/settings", json=settings).status_code == 200
        assert client.delete("/api/profiles/medium-detailed").status_code == 200
        assert client.get("/api/settings").json()["folder_profile"] is None
        assert folder_drop("fallback.pdf")["profile_id"] == "compact-grayscale"
        assert service.db.get(overridden["id"])["profile_id"] == "medium-detailed"


def test_pause_only_changes_pause_setting(paths):
    app = create_app(paths, background=False)
    db = app.state.service.db
    settings = db.settings()
    settings.resources.ocr_workers = 5
    settings.files.ocr.save_text = False
    db.save_settings(settings)
    with TestClient(app) as client:
        assert client.post("/api/queue/pause", json={"paused": True}).json() == {
            "paused": True
        }
    expected = settings.model_dump()
    expected["paused"] = True
    assert db.settings().model_dump() == expected


def test_simultaneous_retry_only_queues_once(paths):
    app = create_app(paths, background=False)
    db = app.state.service.db
    source = make_pdf(paths.input / "retry.pdf")
    job = db.enqueue(source, source.name, fingerprint(source))
    db.update(job["id"], state="failed")
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(
            pool.map(
                lambda _: client.post(f"/api/jobs/{job['id']}/retry").status_code,
                range(2),
            )
        )
    assert sorted(statuses) == [200, 409]
    assert len(db.jobs({"queued"})) == 1
    assert db.get(job["id"])["attempt"] == 2


def test_reprocess_missing_archive_reports_actionable_error(paths):
    app = create_app(paths, background=False)
    db = app.state.service.db
    source = make_pdf(paths.input / "original.pdf")
    job = db.enqueue(source, source.name, fingerprint(source))
    db.update(
        job["id"], state="completed", archive=str(paths.originals / "missing.pdf")
    )
    with TestClient(app) as client:
        response = client.post(f"/api/jobs/{job['id']}/reprocess", json={})
    assert response.status_code == 409
    assert "Archived original is missing" in response.json()["detail"]
