from datetime import datetime
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from conftest import FakeEngine, make_pdf
from folderocr.config import FileRule, FileRules, OcrFileRule, Profile
from folderocr.db import Database
from folderocr.files import fingerprint, sha256
from folderocr.naming import context_for, destinations, render, validate_job_paths
from folderocr.web import create_app
from folderocr.worker import process_job


@pytest.mark.parametrize(
    "field,value",
    [
        ("filename", ""),
        ("filename", "../{name}"),
        ("filename", "{relative_dir}"),
        ("filename", "{missing}"),
        ("filename", "{name.__class__}"),
        ("filename", "{name[0]}"),
        ("filename", "{name!r}"),
        ("filename", "{date:%Q}"),
        ("filename", "{date:{name}}"),
        ("filename", "CON"),
        ("filename", "x:"),
        ("filename", "x."),
        ("subfolder", "../outside"),
        ("subfolder", "/absolute"),
        ("subfolder", "C:\\outside"),
        ("subfolder", "x/../y"),
    ],
)
def test_invalid_templates(field, value):
    with pytest.raises(ValidationError):
        FileRule(**{field: value})


def test_tokens_dates_and_portable_values(paths):
    context = context_for(
        "section/plan.pdf",
        "Small / Detailed",
        "abc123",
        "2026-11-30T13:02:03.123456-05:00",
    )
    assert (
        render("{datetime:%Y%m%d_%H%M%S}_{name}_{profile}", context)
        == "20261130_130203_plan_Small _ Detailed"
    )
    assert (
        render("{date}_{time}_{job_id}_{{literal}}", context)
        == "2026-11-30_13-02-03_abc123_{literal}"
    )
    assert (
        render("{date:%Y}/{date:%m}/{relative_dir}", context, True) == "2026/11/section"
    )
    rules = FileRules().model_dump()
    rules["originals"].update(destination="output", filename="original_{date}_{name}")
    result = destinations(
        rules, context, "section/plan.pdf", paths.output, paths.originals
    )
    assert Path(result["pdf"]) == paths.output / "section/plan.pdf"
    assert (
        Path(result["original"])
        == paths.output / "section/original_2026-11-30_plan.pdf"
    )
    rules["ocr"]["subfolder"] = ""
    assert (
        Path(
            destinations(
                rules, context, "section/plan.pdf", paths.output, paths.originals
            )["text"]
        )
        == paths.output / "plan.txt"
    )


def test_same_job_collision(paths, db):
    settings = db.settings()
    settings.files.originals = FileRule(destination="output")
    db.save_settings(settings)
    source = make_pdf(paths.input / "plan.pdf")
    job = db.enqueue(source, source.name, fingerprint(source))
    with pytest.raises(ValueError, match="same file"):
        db.reserve(job["id"], paths.output, paths.originals)
    assert source.exists() and not list(paths.output.iterdir())


def test_routing_snapshot_finalize_and_reprocess(paths, db, monkeypatch):
    settings = db.settings()
    settings.files.originals = FileRule(
        destination="output",
        subfolder="archives/{date:%Y}",
        filename="original_{date}_{name}",
    )
    db.save_settings(settings)
    profile = Profile(
        name="Routed",
        files={
            "ocr": {
                "destination": "originals",
                "subfolder": "processed",
                "filename": "ocr_{name}",
            }
        },
    )
    db.save_profile("routed", profile)
    source = make_pdf(paths.input / "plan.pdf")
    expected = sha256(source)
    job = db.enqueue(source, source.name, fingerprint(source), "routed")
    frozen = job["naming_context"]
    datetime.fromisoformat(frozen["timestamp"])
    settings.files.originals.filename = "changed_{name}"
    db.save_settings(settings)
    db.save_profile("routed", Profile(name="Changed"))
    import folderocr.worker as worker

    real = worker.verified_copy

    def fail_archive(src, dest, digest):
        if "archives" in dest.parts:
            raise OSError("Archive unavailable")
        return real(src, dest, digest)

    monkeypatch.setattr(worker, "verified_copy", fail_archive)
    with pytest.raises(OSError, match="Archive unavailable"):
        process_job(job["id"], paths, engine_factory=FakeEngine)
    pending = db.get(job["id"])
    assert pending["ready_outputs"] and source.exists()
    calls = FakeEngine.calls
    monkeypatch.setattr(worker, "verified_copy", real)
    process_job(job["id"], paths, engine_factory=FakeEngine)
    finished = db.get(job["id"])
    assert finished["state"] == "completed" and not source.exists()
    assert FakeEngine.calls == calls and sha256(Path(finished["archive"])) == expected
    assert (
        Path(finished["outputs"]["pdf"]) == paths.originals / "processed/ocr_plan.pdf"
    )
    assert (
        Path(finished["archive"]).name
        == f"original_{frozen['timestamp'][:10]}_plan.pdf"
    )
    assert finished["naming_context"] == frozen
    new = db.enqueue(
        Path(finished["archive"]),
        "plan.pdf",
        fingerprint(Path(finished["archive"])),
        "routed",
        reprocess=True,
    )
    process_job(new["id"], paths, engine_factory=FakeEngine)
    assert db.get(new["id"])["archive"] == finished["archive"]
    assert Path(db.get(new["id"])["outputs"]["pdf"]) == paths.output / "plan.pdf"


def test_cross_role_concurrent_reservations(paths, db):
    settings = db.settings()
    settings.files.ocr = OcrFileRule(destination="originals", filename="fixed")
    settings.files.originals = FileRule(destination="output", filename="source_{name}")
    db.save_settings(settings)
    jobs = []
    for name in ("first.pdf", "second.pdf"):
        src = make_pdf(paths.input / name)
        jobs.append(db.enqueue(src, name, fingerprint(src)))
    with ThreadPoolExecutor(2) as executor:
        results = list(
            executor.map(
                lambda job: db.reserve(job["id"], paths.output, paths.originals), jobs
            )
        )
    assert len({job["outputs"]["pdf"] for job in results}) == 2
    # An original from another job must also avoid the reserved PDF path.
    settings.files.ocr = OcrFileRule(destination="output", filename="third")
    settings.files.originals = FileRule(destination="originals", filename="fixed")
    db.save_settings(settings)
    src = make_pdf(paths.input / "third.pdf")
    job = db.enqueue(src, src.name, fingerprint(src))
    reserved = db.reserve(job["id"], paths.output, paths.originals)
    assert Path(reserved["archive"]).name == "fixed__" + job["id"][:8] + ".pdf"
    assert db.reserve(job["id"], paths.output, paths.originals) == reserved


def test_legacy_jobs_and_backup(paths, db):
    source = make_pdf(paths.input / "legacy.pdf")
    job = db.enqueue(source, source.name, fingerprint(source))
    with db.connection(True) as con:
        body = dict(job)
        body.pop("file_rules")
        body.pop("naming_context")
        con.execute("UPDATE jobs SET body=? WHERE id=?", (json.dumps(body), job["id"]))
    settings = db.settings()
    settings.files.ocr.filename = "new_{name}"
    db.save_settings(settings)
    reserved = db.reserve(job["id"], paths.output, paths.originals)
    assert Path(reserved["outputs"]["pdf"]).name == "legacy.pdf"
    # Migrate claims without renaming a legacy reservation or reviving defaults.
    with db.connection(True) as con:
        con.execute("DELETE FROM artifact_paths")
        con.execute("PRAGMA user_version=1")
    reopened = Database(db.path)
    assert reopened.reserve(job["id"], paths.output, paths.originals) == reserved
    with reopened.connection() as con:
        assert con.execute("SELECT count(*) FROM artifact_paths").fetchone()[0] == 4
    config = reopened.export_config()
    config["settings"].pop("files")
    for profile in config["profiles"].values():
        profile.pop("files")
    reopened.import_config(config)
    assert reopened.settings().files == FileRules()
    assert all(
        profile["files"] == {"ocr": None, "originals": None}
        for profile in reopened.profiles().values()
    )


def test_preview_and_symlinks(paths, db):
    with TestClient(create_app(paths, background=False)) as client:
        body = {
            "rules": FileRules().model_dump(),
            "relative": "section/plan.pdf",
            "profile_name": "Test",
        }
        response = client.post("/api/naming/preview", json=body)
        assert response.status_code == 200
        assert (
            Path(response.json()["paths"]["pdf"]) == paths.output / "section/plan.pdf"
        )
        body["relative"] = "../plan.pdf"
        assert client.post("/api/naming/preview", json=body).status_code == 422
        body["relative"] = "plan.pdf"
        body["overrides"] = {"originals": {"destination": "output"}}
        assert client.post("/api/naming/preview", json=body).status_code == 422
    outside = paths.data / "outside"
    outside.mkdir()
    link = paths.output / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    job = {"outputs": {"pdf": str(link / "plan.pdf")}, "archive": None}
    with pytest.raises(ValueError, match="escapes|Symlink"):
        validate_job_paths(job, paths)


def test_upload_preview_agreement_and_unsaved_rules(paths, db):
    profile = db.profiles()["small-standard"]
    profile["files"] = {
        "ocr": {
            "destination": "originals",
            "subfolder": "processed",
            "filename": "search_{name}",
        },
        "originals": {
            "destination": "output",
            "subfolder": "",
            "filename": "source_{name}",
        },
    }
    source = make_pdf(paths.data / "fixture.pdf")
    with TestClient(create_app(paths, background=False)) as client:
        preview = client.post(
            "/api/naming/preview",
            json={
                "rules": db.settings().files.model_dump(),
                "overrides": profile["files"],
                "relative": "upload.pdf",
                "profile_name": profile["name"],
            },
        ).json()["paths"]
        response = client.post(
            "/api/upload",
            data={
                "profile": "small-standard",
                "profile_options": json.dumps(profile),
            },
            files=[("files", ("upload.pdf", source.read_bytes(), "application/pdf"))],
        )
        assert response.status_code == 200 and not response.json()["errors"]
        job = response.json()["jobs"][0]
        assert db.profiles()["small-standard"]["files"] == {
            "ocr": None,
            "originals": None,
        }
        reserved = db.reserve(job["id"], paths.output, paths.originals)
        assert preview == {**reserved["outputs"], "original": reserved["archive"]}
        assert reserved["resources"] == db.settings().resources.model_dump()


def test_only_selected_mounts_need_free_space(paths, db, monkeypatch):
    import shutil
    from types import SimpleNamespace

    settings = db.settings()
    settings.files.originals = FileRule(destination="output", filename="source_{name}")
    db.save_settings(settings)
    source = make_pdf(paths.input / "plan.pdf")
    job = db.enqueue(source, source.name, fingerprint(source))
    real = shutil.disk_usage
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=0)
        if Path(path) == paths.originals
        else real(path),
    )
    process_job(job["id"], paths, engine_factory=FakeEngine)
    assert db.get(job["id"])["state"] == "completed"


@pytest.mark.parametrize(
    "save_text,save_json", [(True, True), (True, False), (False, True), (False, False)]
)
def test_optional_sidecars(paths, save_text, save_json):
    db = Database(paths.data / "state.sqlite3")
    settings = db.settings()
    settings.files.ocr.save_text = save_text
    settings.files.ocr.save_json = save_json
    db.save_settings(settings)
    source = make_pdf(paths.input / "document.pdf")
    job = db.enqueue(source, source.name, fingerprint(source))
    # Later settings changes cannot change this queued job's artifacts.
    settings.files.ocr.save_text = not save_text
    settings.files.ocr.save_json = not save_json
    db.save_settings(settings)
    process_job(job["id"], paths, engine_factory=FakeEngine)
    completed = db.get(job["id"])
    assert completed["state"] == "completed"
    assert set(completed["outputs"]) == {"pdf"} | ({"text"} if save_text else set()) | (
        {"json"} if save_json else set()
    )
    assert (paths.output / "document.txt").exists() == save_text
    assert (paths.output / "document.json").exists() == save_json
    with TestClient(create_app(paths, background=False)) as client:
        response = client.get(f"/api/jobs/{job['id']}/pages/1")
        assert response.status_code == 200
