"""Bounded process work and crash-released slots shared by document workers."""

from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from functools import lru_cache
import multiprocessing
import os
from pathlib import Path
import time


def bounded_map(
    function, items, workers=1, initializer=None, initargs=(), check=lambda: None
):
    """Yield completed work; submit at most one task per process at a time."""
    if workers == 1:
        if initializer:
            initializer(*initargs)
        for item in items:
            check()
            yield function(item)
        return
    from .resources import oom_kills

    initial_ooms = oom_kills()
    pool = ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=initializer,
        initargs=initargs,
    )
    pending, source = set(), iter(items)
    try:
        while True:
            check()
            while len(pending) < workers:
                try:
                    pending.add(pool.submit(function, next(source)))
                except StopIteration:
                    break
            if not pending:
                break
            done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            for future in done:
                yield future.result()
    except BaseException as error:
        # Python 3.12 has no public terminate_workers(). Include CUDA bridge
        # descendants; a cancelled job must not leave inference behind.
        import psutil

        for process in pool._processes.values():
            try:
                parent = psutil.Process(process.pid)
                for child in parent.children(recursive=True):
                    child.kill()
                parent.kill()
            except psutil.Error:
                pass
        if isinstance(error, BrokenProcessPool) and oom_kills() > initial_ooms:
            from .resources import ResourcePressure

            raise ResourcePressure(
                "ram",
                "A page worker was killed by the memory limit; preserving completed pages",
            ) from error
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


@lru_cache(maxsize=8)
def _database(data):
    from .db import Database

    return Database(Path(data) / "state.sqlite3")


@contextmanager
def worker_slot(data, kind, limit, job_id):
    """OS locks release even on SIGKILL; use the lowest active job snapshot."""
    if data is None:
        yield
        return
    db = _database(data)
    directory = Path(data) / "worker-slots"
    directory.mkdir(exist_ok=True)
    while True:
        from .worker import _cancel

        _cancel(db, job_id)
        active = db.jobs({"staging", "processing", "verifying"}, limit=100000)
        capacity = min(
            [
                limit,
                *[
                    (j["execution"] or j["resources"])[kind + "_workers"]
                    for j in active
                ],
            ]
        )
        for index in range(capacity):
            stream = (directory / f"{kind}-{index}.lock").open("a+b")
            try:
                if os.name == "nt":
                    import msvcrt

                    if stream.tell() == 0:
                        stream.write(b"0")
                        stream.flush()
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                stream.close()
                continue
            try:
                yield
            finally:
                stream.close()
            return
        time.sleep(0.1)
