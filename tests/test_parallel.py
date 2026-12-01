import json
import multiprocessing
import os
from pathlib import Path
import time

import pikepdf
import pymupdf as fitz
import pytest

from conftest import FakeEngine, make_pdf
from folderocr.config import Profile
from folderocr.files import fingerprint
from folderocr.parallel import bounded_map, worker_slot
from folderocr.worker import Cancelled, process_job


class UnevenEngine(FakeEngine):
    def recognize(self, image):
        time.sleep(0.04)
        return super().recognize(image)


def slow_task(value):
    time.sleep(0.05 * (4 - value))
    return value, os.getpid()


def ready(barrier):
    barrier.wait(timeout=20)


def test_bounded_processes_return_out_of_order():
    barrier = multiprocessing.get_context("spawn").Barrier(2)
    result = list(
        bounded_map(slow_task, [1, 2, 3], 2, initializer=ready, initargs=(barrier,))
    )
    assert sorted(value for value, _ in result) == [1, 2, 3]
    assert len({pid for _, pid in result}) == 2


@pytest.mark.parametrize("codec", ["auto", "jpeg2000"])
def test_parallel_pages_order_compression(paths, db, codec):
    settings = db.settings()
    assert settings.resources.ocr_workers == 2
    assert settings.resources.cpu_threads == 3
    assert settings.resources.compression_workers == 4
    assert settings.resources.concurrency == 1
    profile = Profile(
        name="Parallel",
        image_mode="custom" if codec != "auto" else "preserve",
        codec=codec,
    )
    db.save_profile("parallel", profile)
    source = make_pdf(paths.input / "pages.pdf", image=True, pages=3)
    job = db.enqueue(source, source.name, fingerprint(source), "parallel")
    process_job(job["id"], paths, engine_factory=UnevenEngine)
    completed = db.get(job["id"])
    assert completed["state"] == "completed"
    assert completed["completed_page_numbers"] == [1, 2, 3]
    report = json.loads(Path(completed["outputs"]["json"]).read_text(encoding="utf-8"))
    assert [page["page"] for page in report["pages"]] == [1, 2, 3]
    with fitz.open(completed["outputs"]["pdf"]) as doc:
        assert len(doc) == 3
        assert all("RAILWAY TEST" in page.get_text() for page in doc)
    with pikepdf.open(completed["outputs"]["pdf"]) as doc:
        # All three source pages reuse one image; compression must not clone it.
        images = [
            obj
            for obj in doc.objects
            if isinstance(obj, pikepdf.Stream)
            and obj.get("/Subtype") == pikepdf.Name.Image
        ]
        assert len(images) == 1


def test_cancel_stops_process_pool():
    checks = 0

    def cancel():
        nonlocal checks
        checks += 1
        if checks > 2:
            raise Cancelled("stop")

    before = {p.pid for p in multiprocessing.active_children()}
    with pytest.raises(Cancelled):
        list(bounded_map(slow_task, [1, 2, 3], 2, check=cancel))
    assert {p.pid for p in multiprocessing.active_children()} <= before


def slot_probe(args):
    data, job_id, output, limit = args
    with worker_slot(data, "ocr", limit, job_id):
        start = time.monotonic()
        time.sleep(0.15)
        finish = time.monotonic()
        Path(output).write_text(json.dumps([start, finish]))


def test_slots_are_shared_between_processes(paths, db):
    source = make_pdf(paths.input / "one.pdf")
    job = db.enqueue(source, source.name, fingerprint(source))
    files = [paths.data / f"slot-{n}.json" for n in range(2)]
    list(
        bounded_map(slot_probe, [(paths.data, job["id"], path, 1) for path in files], 2)
    )
    intervals = sorted(json.loads(path.read_text()) for path in files)
    assert intervals[0][1] <= intervals[1][0]


def test_slots_honor_other_documents_resource_snapshots(paths, db):
    settings = db.settings()
    settings.resources.ocr_workers = 1
    db.save_settings(settings)
    source = make_pdf(paths.input / "first.pdf")
    first = db.enqueue(source, source.name, fingerprint(source))
    db.update(first["id"], state="processing")
    settings = db.settings()
    settings.resources.ocr_workers = 2
    db.save_settings(settings)
    source = make_pdf(paths.input / "second.pdf")
    second = db.enqueue(source, source.name, fingerprint(source))
    db.update(second["id"], state="processing")
    files = [paths.data / f"document-slot-{n}.json" for n in range(2)]
    # Both callers request two slots, but the first document's snapshot allows one.
    list(
        bounded_map(
            slot_probe,
            [
                (paths.data, job["id"], path, 2)
                for job, path in zip((first, second), files)
            ],
            2,
        )
    )
    intervals = sorted(json.loads(path.read_text()) for path in files)
    assert intervals[0][1] <= intervals[1][0]


class FailSecondPage(FakeEngine):
    def __init__(self, *args):
        self.seen = 0

    def recognize(self, image):
        self.seen += 1
        if self.seen > 1:
            raise RuntimeError("interrupted inference")
        return super().recognize(image)


def test_parallel_resume_reuses_preflight_and_finished_pages(paths, db, monkeypatch):
    import folderocr.pdf as pdf

    settings = db.settings()
    settings.resources.ocr_workers = 2
    settings.resources.compression_workers = 2
    db.save_settings(settings)
    source = make_pdf(paths.input / "resume.pdf", image=True, pages=5)
    job = db.enqueue(source, source.name, fingerprint(source))
    with pytest.raises(RuntimeError, match="interrupted inference"):
        process_job(job["id"], paths, engine_factory=FailSecondPage)
    work = paths.work / job["id"]
    checkpoints = {path: path.read_bytes() for path in work.glob("page-*.json")}
    assert checkpoints
    assert source.exists()

    def repeated_compression(*args, **kwargs):
        raise AssertionError("Verified preflight compression must be reused")

    monkeypatch.setattr(pdf, "optimize_images", repeated_compression)
    process_job(job["id"], paths, engine_factory=FakeEngine)
    assert db.get(job["id"])["state"] == "completed"
    assert all(path.read_bytes() == content for path, content in checkpoints.items())


def hold_slot(data, job_id, event):
    with worker_slot(data, "ocr", 1, job_id):
        event.set()
        time.sleep(60)


def test_worker_crash_releases_slot(paths, db):
    source = make_pdf(paths.input / "crash.pdf")
    job = db.enqueue(source, source.name, fingerprint(source))
    context = multiprocessing.get_context("spawn")
    event = context.Event()
    child = context.Process(target=hold_slot, args=(paths.data, job["id"], event))
    child.start()
    try:
        assert event.wait(15)
    finally:
        child.terminate()
        child.join(10)
    # This would hang if the dead process left a stale lease.
    with worker_slot(paths.data, "ocr", 1, job["id"]):
        pass
