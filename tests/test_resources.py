from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import FakeEngine, make_pdf
from folderocr.config import Profile
from folderocr.files import fingerprint
from folderocr.resources import ResourcePressure, capacity, defer, plan
from folderocr.web import create_app
from folderocr.worker import _cancel, process_job


def queued(paths, db, **options):
    source = make_pdf(paths.input / options.pop("name", "source.pdf"), **options)
    return db.enqueue(source, source.name, fingerprint(source))


def test_capacity_respects_container_memory_cpuset_and_quota(monkeypatch):
    from folderocr import resources

    monkeypatch.setattr(
        resources.psutil,
        "virtual_memory",
        lambda: SimpleNamespace(total=16 * 1024**3, available=12 * 1024**3),
    )
    monkeypatch.setattr(resources.psutil, "cpu_count", lambda logical: 8)
    monkeypatch.setattr(
        resources.psutil,
        "Process",
        lambda: SimpleNamespace(cpu_affinity=lambda: [0, 1, 2, 3]),
    )
    files = {
        "/sys/fs/cgroup/memory.max": str(8 * 1024**3),
        "/sys/fs/cgroup/memory.current": str(6 * 1024**3),
        "/sys/fs/cgroup/cpu.max": "200000 100000",
    }

    def read(path):
        if str(path).replace("\\", "/") in files:
            return files[str(path).replace("\\", "/")]
        raise FileNotFoundError(path)

    monkeypatch.setattr(Path, "read_text", read)
    assert capacity() == {
        "cpu_cores": 2,
        "ram_total_mb": 8192,
        "ram_available_mb": 2048,
    }


def test_gpu_admission_reserves_idle_model_copies(paths, db):
    job = queued(paths, db)
    job["actual_device"] = "gpu"
    limits = {"cpu_cores": 16, "ram_total_mb": 65536, "ram_available_mb": 50000}
    gpu = {"total_mb": 6144, "available_mb": 6144}
    learned = {"ram_mb": 0, "gpu_mb": 0}
    first, reason = plan(job, limits, gpu, [], learned)
    assert not reason and first["execution"]["ocr_workers"] == 2
    assert first["execution"]["gpu_memory_mb"] == 2048
    assert job["resources"]["gpu_memory_mb"] == 1024
    active = [{**job, **first, "gpu_current_mb": 0, "ram_current_mb": 0}]
    assert plan(job, limits, gpu, active, learned)[0] is None
    assert (
        plan(
            job,
            limits,
            {"total_mb": 6144, "available_mb": 2144},
            [{**active[0], "gpu_current_mb": 4000}],
            learned,
        )[0]
        is None
    )
    assert plan(job, limits, gpu, [], learned)[0]


def test_auto_scales_cpu_and_manual_limits_are_ceilings(paths, db):
    job = queued(paths, db)
    job["actual_device"] = "cpu"
    learned = {"ram_mb": 0, "gpu_mb": 0}
    small, _ = plan(
        job,
        {"cpu_cores": 2, "ram_total_mb": 8192, "ram_available_mb": 7000},
        {},
        [],
        learned,
    )
    large, _ = plan(
        job,
        {"cpu_cores": 32, "ram_total_mb": 65536, "ram_available_mb": 60000},
        {},
        [],
        learned,
    )
    assert small["execution"]["ocr_workers"] == 1
    assert large["execution"]["ocr_workers"] > small["execution"]["ocr_workers"]
    job["resources"].update(management="manual", ocr_workers=1, compression_workers=1)
    manual, _ = plan(
        job,
        {"cpu_cores": 32, "ram_total_mb": 65536, "ram_available_mb": 60000},
        {},
        [],
        learned,
    )
    assert (
        manual["execution"]["ocr_workers"]
        == manual["execution"]["compression_workers"]
        == 1
    )
    assert (
        plan(
            job,
            {"cpu_cores": 32, "ram_total_mb": 8192, "ram_available_mb": 500},
            {},
            [],
            learned,
        )[0]
        is None
    )


def test_observed_peaks_reduce_future_parallelism(paths, db):
    job = queued(paths, db)
    job["actual_device"] = "gpu"
    limits = {"cpu_cores": 32, "ram_total_mb": 65536, "ram_available_mb": 60000}
    gpu = {"total_mb": 6144, "available_mb": 6144}
    db.observe_resources("test", 1200, 3500)
    db.observe_resources("test", 500, 1000)
    assert db.resource_sample("test") == {"ram_mb": 1200, "gpu_mb": 3500}
    selected, _ = plan(job, limits, gpu, [], db.resource_sample("test"))
    assert selected["execution"]["ocr_workers"] == 1


def test_retries_back_off_reduce_and_eventually_pause(paths, db, monkeypatch):
    from folderocr import resources

    job = queued(paths, db)
    original_profile = job["profile"]
    execution = {
        **job["resources"],
        "ocr_workers": 4,
        "compression_workers": 4,
        "recognition_batch": 8,
    }
    db.update(job["id"], execution=execution)
    monkeypatch.setattr(resources.time, "time", lambda: 1000)
    first = defer(db, job["id"], ResourcePressure("gpu", "GPU memory exhausted"))
    assert first["retry_at"] == 1010
    assert first["resource_adjustments"] == {
        "ocr_workers": 2,
        "compression_workers": 2,
        "recognition_batch": 4,
    }
    db.update(job["id"], execution={**execution, **first["resource_adjustments"]})
    second = defer(db, job["id"], ResourcePressure("gpu", "GPU memory exhausted"))
    assert second["force_cpu"] and second["retry_at"] == 1020
    defer(db, job["id"], ResourcePressure("ram", "RAM exhausted"))
    paused = defer(db, job["id"], ResourcePressure("ram", "RAM exhausted"))
    assert paused["state"] == "queued" and paused["resource_paused"]
    assert len(paused["resource_events"]) == 4 and paused["profile"] == original_profile
    assert Path(paused["source"]).exists()


def test_resource_resume_keeps_checkpoints_and_uses_current_limits(paths):
    app = create_app(paths, background=False)
    db = app.state.service.db
    job = queued(paths, db)
    db.update(job["id"], resource_paused=True, completed_pages=1)
    work = paths.work / job["id"]
    work.mkdir()
    checkpoint = work / "page-000001.json"
    checkpoint.write_text("checkpoint")
    settings = db.settings()
    settings.resources.ocr_workers = 1
    db.save_settings(settings)
    with TestClient(app) as client:
        resumed = client.post(f"/api/jobs/{job['id']}/resume").json()
    assert not resumed["resource_paused"] and resumed["completed_pages"] == 1
    assert resumed["resources"]["ocr_workers"] == 1
    assert checkpoint.read_text() == "checkpoint"


def test_pressure_checkpoint_retry_does_not_repeat_finished_page(paths, db):
    class FailsSecond(FakeEngine):
        def __init__(self, *args):
            self.pages = 0

        def recognize(self, image):
            self.pages += 1
            if self.pages == 2:
                raise ResourcePressure("gpu", "GPU memory exhausted")
            return super().recognize(image)

    job = queued(paths, db, image=True, pages=2)
    db.update(job["id"], resources={**job["resources"], "ocr_workers": 1})
    with pytest.raises(ResourcePressure) as error:
        process_job(job["id"], paths, engine_factory=FailsSecond)
    checkpoint = paths.work / job["id"] / "page-000001.json"
    before = checkpoint.read_bytes()
    defer(db, job["id"], error.value)
    calls = FakeEngine.calls
    process_job(job["id"], paths, engine_factory=FakeEngine)
    assert FakeEngine.calls == calls + 1
    assert checkpoint.read_bytes() == before
    assert db.get(job["id"])["state"] == "completed"


def test_active_pressure_yields_but_publication_is_protected(paths, db):
    job = queued(paths, db)
    db.update(
        job["id"],
        state="processing",
        resource_pressure={"kind": "ram", "message": "RAM headroom exhausted"},
    )
    with pytest.raises(ResourcePressure):
        _cancel(db, job["id"])
    db.update(job["id"], state="publishing")
    _cancel(db, job["id"])


def test_low_memory_prevents_image_decode(paths, db, monkeypatch):
    from folderocr import resources
    from folderocr.pdf import optimize_images
    import pikepdf

    source = make_pdf(paths.input / "image.pdf", image=True)
    job = db.enqueue(source, source.name, fingerprint(source))
    monkeypatch.setattr(
        resources,
        "capacity",
        lambda: {"cpu_cores": 2, "ram_total_mb": 8192, "ram_available_mb": 100},
    )
    monkeypatch.setattr(
        pikepdf.PdfImage,
        "as_pil_image",
        lambda self: pytest.fail("Must not decode without headroom"),
    )
    with pytest.raises(ResourcePressure):
        optimize_images(
            source,
            paths.data / "compressed.pdf",
            Profile(name="Custom", image_mode="custom", color="rgb", codec="jpeg"),
            data=paths.data,
            job_id=job["id"],
        )
    assert source.exists()


def resource_failure(value):
    raise ResourcePressure("ram", "Page needs more RAM", 4096)


def abrupt_exit(value):
    import os

    os._exit(9)


def test_resource_failure_survives_process_boundary():
    from folderocr.parallel import bounded_map

    with pytest.raises(ResourcePressure) as error:
        list(bounded_map(resource_failure, [1, 2], workers=2))
    assert error.value.kind == "ram" and error.value.required_mb == 4096


def test_memory_killed_pool_is_recoverable_but_unknown_crashes_are_not(monkeypatch):
    from concurrent.futures.process import BrokenProcessPool
    from folderocr import resources
    from folderocr.parallel import bounded_map

    counts = iter([0, 1])
    monkeypatch.setattr(resources, "oom_kills", lambda: next(counts))
    with pytest.raises(ResourcePressure, match="memory limit"):
        list(bounded_map(abrupt_exit, [1, 2], workers=2))
    monkeypatch.setattr(resources, "oom_kills", lambda: 0)
    with pytest.raises(BrokenProcessPool):
        list(bounded_map(abrupt_exit, [1, 2], workers=2))


def test_pressure_monitor_selects_one_document_and_protects_finalization(
    paths, monkeypatch
):
    from folderocr import resources, service as service_module

    service = create_app(paths, background=False).state.service
    db = service.db
    first = queued(paths, db, name="one.pdf")
    second = queued(paths, db, name="two.pdf")
    for job in (first, second):
        db.update(
            job["id"],
            state="processing",
            actual_device="cpu",
            execution=job["resources"],
        )
        service.processes[job["id"]] = SimpleNamespace(pid=1, poll=lambda: None)
    monkeypatch.setattr(
        resources,
        "capacity",
        lambda: {"cpu_cores": 2, "ram_total_mb": 8192, "ram_available_mb": 100},
    )
    monkeypatch.setattr(
        service_module.psutil,
        "Process",
        lambda pid: SimpleNamespace(
            pid=pid,
            children=lambda recursive: [],
            memory_info=lambda: SimpleNamespace(rss=100 * 1048576),
        ),
    )
    service._monitor_resources()
    assert not db.get(first["id"])["resource_pressure"]
    assert db.get(second["id"])["resource_pressure"]["kind"] == "ram"
    service._monitor_resources()
    assert not db.get(first["id"])["resource_pressure"]
    db.update(second["id"], state="publishing", resource_pressure=None)
    db.update(first["id"], state="archiving")
    service._monitor_resources()
    assert not db.get(second["id"])["resource_pressure"]


def test_scheduler_waits_when_memory_is_unavailable(paths, monkeypatch):
    from folderocr import resources, service as service_module

    service = create_app(paths, background=False).state.service
    job = queued(paths, service.db)
    monkeypatch.setattr(
        resources,
        "capacity",
        lambda: {"cpu_cores": 8, "ram_total_mb": 8192, "ram_available_mb": 100},
    )
    monkeypatch.setattr(
        service_module.subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("Must wait for RAM"),
    )
    service._schedule(service.db.settings())
    assert service.db.get(job["id"])["state"] == "queued"
    assert "Waiting for RAM" in service.db.get(job["id"])["stage"]


def test_backoff_and_pause_survive_service_restart(paths, monkeypatch):
    from folderocr.service import Service

    service = Service(paths)
    job = queued(paths, service.db)
    value = defer(service.db, job["id"], ResourcePressure("ram", "RAM exhausted"))
    deadline = value["retry_at"]
    monkeypatch.setattr(Service, "_probe_gpu", lambda self: None)
    monkeypatch.setattr(Service, "_loop", lambda self: None)
    service.start()
    try:
        recovered = service.db.get(job["id"])
        assert recovered["retry_at"] == deadline
        assert recovered["resource_retries"] == 1
    finally:
        service.stop()
    service.db.update(
        job["id"], resource_paused=True, stage="Paused after resource retries"
    )
    service = Service(paths)
    service.start()
    try:
        paused = service.db.get(job["id"])
        assert (
            paused["resource_paused"]
            and paused["stage"] == "Paused after resource retries"
        )
    finally:
        service.stop()


def test_cgroup_available_memory_includes_reclaimable_cache(monkeypatch):
    from folderocr import resources

    monkeypatch.setattr(
        resources.psutil,
        "virtual_memory",
        lambda: SimpleNamespace(total=16 * 1024**3, available=12 * 1024**3),
    )
    read = Path.read_text
    files = {
        "/sys/fs/cgroup/memory.max": str(8 * 1024**3),
        "/sys/fs/cgroup/memory.current": str(7 * 1024**3),
        "/sys/fs/cgroup/memory.stat": "inactive_file " + str(2 * 1024**3),
    }

    def memory_files(path, *args, **kwargs):
        name = str(path).replace("\\", "/")
        return files[name] if name in files else read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", memory_files)
    assert capacity()["ram_available_mb"] == 3072


def test_image_intake_checks_memory_before_decoding(paths, monkeypatch):
    from PIL import Image
    from folderocr import resources
    from folderocr.pdf import image_to_pdf

    source = paths.input / "image.png"
    Image.new("RGB", (100, 100), "white").save(source)
    monkeypatch.setattr(
        resources,
        "capacity",
        lambda: {"cpu_cores": 2, "ram_total_mb": 8192, "ram_available_mb": 100},
    )
    monkeypatch.setattr(
        Image.Image,
        "copy",
        lambda self: pytest.fail("Must not decode without memory headroom"),
    )
    with pytest.raises(ResourcePressure):
        image_to_pdf(source, paths.output / "image.pdf", 300)
    assert source.exists() and not list(paths.output.iterdir())


def test_waiting_job_can_apply_current_resource_settings(paths):
    app = create_app(paths, background=False)
    db = app.state.service.db
    job = queued(paths, db)
    db.update(job["id"], stage="Waiting for RAM headroom")
    settings = db.settings()
    settings.resources.ram_reserve_mb = 1024
    db.save_settings(settings)
    with TestClient(app) as client:
        response = client.post(f"/api/jobs/{job['id']}/resume")
    assert response.status_code == 200
    assert response.json()["resources"]["ram_reserve_mb"] == 1024
    assert response.json()["profile"] == job["profile"]
