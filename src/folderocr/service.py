from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
import tempfile
from pathlib import Path

import psutil
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .config import Paths, Profile
from .db import ACTIVE, TERMINAL, Database
from .files import contained, fingerprint, supported
from . import resources as protection


def gpu_metrics():
    try:
        import pynvml as nv

        nv.nvmlInit()
        devices = []
        for index in range(nv.nvmlDeviceGetCount()):
            handle = nv.nvmlDeviceGetHandleByIndex(index)
            memory = nv.nvmlDeviceGetMemoryInfo(handle)
            utilization = nv.nvmlDeviceGetUtilizationRates(handle)
            name = nv.nvmlDeviceGetName(handle)
            devices.append(
                {
                    "id": index,
                    "name": name.decode() if isinstance(name, bytes) else name,
                    "memory_used_mb": round(memory.used / 1048576),
                    "memory_total_mb": round(memory.total / 1048576),
                    "utilization": utilization.gpu,
                }
            )
        driver = nv.nvmlSystemGetDriverVersion()
        return {
            "devices": devices,
            "driver": driver.decode() if isinstance(driver, bytes) else driver,
        }
    except Exception as error:
        return {"devices": [], "error": str(error)}


def kill_tree(process):
    try:
        parent = psutil.Process(process.pid)
        children = parent.children(recursive=True)
        for child in reversed(children):
            try:
                child.terminate()
            except psutil.Error:
                pass
        try:
            parent.terminate()
        except psutil.Error:
            pass
        _, alive = psutil.wait_procs(children + [parent], timeout=3)
        for child in alive:
            try:
                child.kill()
            except psutil.Error:
                pass
    except psutil.Error:
        pass


class Service:
    def __init__(self, paths: Paths, enabled=True):
        self.paths = paths
        paths.initialize()
        self.db = Database(paths.data / "state.sqlite3")
        self.enabled = enabled
        self.stopping = threading.Event()
        self.incoming = queue.Queue()
        self.observed = {}
        self.processes = {}
        self.queue_lock = threading.RLock()
        self.logs = {}
        self.observer = None
        self.thread = None
        self.gpu = {"state": "checking", "message": "Checking GPU execution"}
        self.loop_error = None
        self._metrics_process = psutil.Process()
        self._metrics_process.cpu_percent()
        self._cpu_previous = {}
        self._instance_lock = None
        self._next_cleanup = 0
        self._verified_models = None
        self._resource_tick = 0

    def start(self):
        if not self.enabled:
            self.gpu = {
                "state": "disabled",
                "message": "Background processing disabled",
            }
            return
        self._instance_lock = (self.paths.data / "service.lock").open("a+b")
        self._instance_lock.seek(0)
        self._instance_lock.write(b"0")
        self._instance_lock.flush()
        self._instance_lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._instance_lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._instance_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._instance_lock.close()
            self._instance_lock = None
            raise RuntimeError("Another service already owns this data directory")
        # Recover only jobs owned by this single container/service instance.
        for job in self.db.jobs(ACTIVE, limit=100000):
            if job.get("resource_paused") and not job["cancel_requested"]:
                continue
            if job["cancel_requested"]:
                self.db.update(job["id"], state="cancelled", stage="Cancelled")
            else:
                self.db.update(
                    job["id"], state="queued", stage="Recovering interrupted work"
                )
        for receipt in (self.paths.data / "uploads").glob("*.json"):
            try:
                value = json.loads(receipt.read_text())
                path = Path(value["path"])
                if path.exists():
                    self.db.enqueue(
                        path,
                        str(path.relative_to(self.paths.input)),
                        fingerprint(path),
                        value["profile"],
                        profile_snapshot=value.get("profile_snapshot"),
                    )
                receipt.unlink()
            except Exception:
                continue
        service = self

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event):
                if not event.is_directory and event.event_type in {
                    "created",
                    "modified",
                    "moved",
                    "closed",
                }:
                    service.incoming.put(
                        Path(getattr(event, "dest_path", "") or event.src_path)
                    )

        try:
            self.observer = Observer()
            self.observer.schedule(Handler(), str(self.paths.input), recursive=True)
            self.observer.start()
        except Exception:
            self.observer = None  # periodic reconciliation still works
        threading.Thread(
            target=self._probe_gpu, name="gpu-self-test", daemon=True
        ).start()
        self.thread = threading.Thread(
            target=self._loop, name="folder-ocr-service", daemon=True
        )
        self.thread.start()

    def stop(self):
        self.stopping.set()
        if self.observer:
            self.observer.stop()
            self.observer.join(timeout=5)
        if self.thread:
            self.thread.join(timeout=5)
        for process in list(self.processes.values()):
            kill_tree(process)
        for stream in self.logs.values():
            stream.close()
        if self._instance_lock:
            self._instance_lock.close()
            self._instance_lock = None

    def _probe_gpu(self):
        from .engine import model_status

        self._verified_models = model_status(self.paths.models, verify=True)
        devices = gpu_metrics()["devices"]
        if not devices:
            self.gpu = {
                "state": "unavailable",
                "message": "No NVIDIA GPU exposed to this container",
            }
            return
        # Probe in an isolated subprocess through the same bridge jobs use.
        client = None
        try:
            from .gpu import GPUClient

            settings = self.db.settings()
            client = GPUClient(
                Profile(name="GPU self-test"), settings.resources, self.paths
            )
            self.gpu = {
                "state": "ready",
                "message": "CUDA model self-test passed",
                "runtime": client.metadata,
            }
        except Exception as error:
            self.gpu = {"state": "unavailable", "message": str(error)}
        finally:
            if client:
                client.close()

    def observe(self, path):
        try:
            relative = path.relative_to(self.paths.input)
            if not supported(relative) or path.is_symlink() or not path.is_file():
                return
            cursor = path.parent
            while cursor != self.paths.input:
                if cursor.is_symlink():
                    return
                cursor = cursor.parent
            signature = fingerprint(path)
            previous = self.observed.get(str(path))
            if not previous or previous[0] != signature:
                self.observed[str(path)] = (signature, time.monotonic())
        except (OSError, ValueError):
            return

    def _reconcile(self):
        for directory, directories, files in os.walk(
            self.paths.input, followlinks=False
        ):
            directories[:] = [
                name
                for name in directories
                if not name.startswith(".")
                and not (Path(directory) / name).is_symlink()
            ]
            for name in files:
                self.observe(Path(directory) / name)

    def _loop(self):
        next_scan = 0
        while not self.stopping.wait(0.25):
            try:
                settings = self.db.settings()
                if time.monotonic() >= self._resource_tick:
                    self._monitor_resources()
                    self._resource_tick = time.monotonic() + 1
                if time.monotonic() >= self._next_cleanup:
                    self._cleanup_previews()
                    self._next_cleanup = time.monotonic() + 3600
                while not self.incoming.empty():
                    self.observe(self.incoming.get_nowait())
                if time.monotonic() >= next_scan:
                    self._reconcile()
                    next_scan = time.monotonic() + settings.reconcile_seconds
                self._ingest_observed()
                for job_id, process in list(self.processes.items()):
                    job = self.db.get(job_id)
                    if (
                        job["cancel_requested"]
                        and job["state"] not in {"publishing", "archiving", "completed"}
                        and process.poll() is None
                    ):
                        kill_tree(process)
                    if process.poll() is not None:
                        self.logs.pop(job_id).close()
                        del self.processes[job_id]
                        job = self.db.get(job_id)
                        if job["cancel_requested"] and job["state"] != "completed":
                            self.db.update(job_id, state="cancelled", stage="Cancelled")
                        elif job["state"] in ACTIVE and job["state"] != "queued":
                            if job.get("resource_pressure", None) or (
                                process.returncode == -9
                                and protection.oom_kills() > job["oom_count"]
                            ):
                                protection.defer(
                                    self.db,
                                    job_id,
                                    protection.ResourcePressure(
                                        "ram",
                                        "Worker stopped after memory pressure; preserving completed pages",
                                    ),
                                )
                            else:
                                self.db.update(
                                    job_id,
                                    state="failed",
                                    stage="Worker exited",
                                    error=f"Worker exited with code {process.returncode}; inspect job log",
                                )
                if not settings.paused and self.gpu["state"] != "checking":
                    from .engine import model_status

                    if (
                        self._verified_models
                        and all(self._verified_models.values())
                        and all(model_status(self.paths.models).values())
                    ):
                        self._schedule(settings)
                self.loop_error = None
            except Exception as error:
                self.loop_error = f"{type(error).__name__}: {error}"

    def _monitor_resources(self):
        limits, gpus, active = protection.capacity(), {}, []
        for job_id, process in list(self.processes.items()):
            if process.poll() is not None:
                continue
            job = self.db.get(job_id)
            try:
                parent = psutil.Process(process.pid)
                tree = [parent, *parent.children(recursive=True)]
                ram = sum(p.memory_info().rss for p in tree) / 1048576
            except psutil.Error:
                continue
            gpu = 0
            if job["actual_device"] == "gpu":
                index = job["execution"]["gpu_device"]
                if index not in gpus:
                    gpus[index] = protection.gpu_capacity(index)
                gpu = sum(gpus[index]["processes"].get(p.pid, 0) for p in tree)
            self.db.update(job_id, ram_current_mb=ram, gpu_current_mb=gpu)
            if job["state"] == "processing":
                workers = job["execution"]["ocr_workers"]
                self.db.observe_resources(
                    protection.sample_key(job, job["actual_device"]),
                    max(0, ram - 256) / workers,
                    gpu / workers,
                )
            active.append(job)
        if any(job.get("resource_pressure", None) for job in active):
            return
        for job in reversed(active):
            if job["state"] not in {"staging", "processing", "verifying"}:
                continue
            resources = protection.Resources.model_validate(job["resources"])
            kind = (
                "ram"
                if limits["ram_available_mb"] < protection.reserve_mb(resources, limits)
                else None
            )
            if not kind and job["actual_device"] == "gpu":
                gpu = gpus[job["execution"]["gpu_device"]]
                if gpu["total_mb"] and gpu["available_mb"] < max(
                    resources.gpu_reserve_mb, gpu["total_mb"] * 0.1
                ):
                    kind = "gpu"
            if kind:
                self.db.update(
                    job["id"],
                    resource_pressure={
                        "kind": kind,
                        "message": f"{kind.upper()} headroom exhausted; releasing workers and preserving checkpoints",
                    },
                    stage="Pausing for resource pressure",
                )
                break

    def _ingest_observed(self):
        with self.queue_lock:
            settings = self.db.settings()
            if settings.paused:
                return
            for name, (signature, changed) in list(self.observed.items()):
                path = Path(name)
                try:
                    if fingerprint(path) != signature:
                        self.observe(path)
                        continue
                    if time.monotonic() - changed >= settings.stable_seconds:
                        self.db.enqueue(
                            path,
                            str(path.relative_to(self.paths.input)),
                            signature,
                            folder_drop=True,
                        )
                        del self.observed[name]
                except FileNotFoundError:
                    self.observed.pop(name, None)

    def _schedule(self, settings):
        with self.queue_lock:
            settings = self.db.settings()
            if not settings.paused:
                self._schedule_locked(settings)

    def _schedule_locked(self, settings):
        gpu_running = sum(
            self.db.get(key).get("actual_device") == "gpu" for key in self.processes
        )
        for job in self.db.jobs({"queued"}, limit=100000):
            # A queued job retains its resource snapshot, including concurrency.
            limits = [
                job["resources"]["concurrency"],
                *[self.db.get(k)["resources"]["concurrency"] for k in self.processes],
            ]
            if len(self.processes) >= min(limits):
                break
            if (
                job["id"] in self.processes
                or job.get("resource_paused", False)
                or job.get("retry_at", 0) > time.time()
            ):
                continue
            wanted = job["resources"]["device"]
            actual = (
                "cpu"
                if job.get("force_cpu") or wanted == "cpu"
                else (
                    "gpu" if wanted == "gpu" or self.gpu["state"] == "ready" else "cpu"
                )
            )
            if wanted == "gpu" and self.gpu["state"] == "unavailable":
                self.db.update(
                    job["id"],
                    state="failed",
                    stage="GPU unavailable",
                    error=self.gpu["message"],
                )
                continue
            gpu_limits = [
                job["resources"]["gpu_concurrency"],
                *[
                    self.db.get(key)["resources"]["gpu_concurrency"]
                    for key in self.processes
                    if self.db.get(key).get("actual_device") == "gpu"
                ],
            ]
            if actual == "gpu" and gpu_running >= min(gpu_limits):
                continue
            if wanted == "auto" and actual == "cpu" and not job.get("fallback_reason"):
                job = self.db.update(job["id"], fallback_reason=self.gpu["message"])
            active = [self.db.get(key) for key in self.processes]
            limits = protection.capacity()
            gpu = (
                protection.gpu_capacity(job["resources"]["gpu_device"])
                if actual == "gpu"
                else {}
            )
            job["actual_device"] = actual
            selected, reason = protection.plan(
                job,
                limits,
                gpu,
                active,
                self.db.resource_sample(protection.sample_key(job, actual)),
            )
            if (
                selected is None
                and reason == "Waiting for GPU memory headroom"
                and actual == "gpu"
                and wanted == "auto"
                and not any(j["actual_device"] == "gpu" for j in active)
            ):
                if gpu["available_mb"] >= gpu["total_mb"] - max(
                    512, gpu["total_mb"] * 0.1
                ):
                    job["actual_device"], actual = "cpu", "cpu"
                    selected, reason = protection.plan(
                        job,
                        limits,
                        {},
                        active,
                        self.db.resource_sample(protection.sample_key(job, actual)),
                    )
                    job = self.db.update(
                        job["id"],
                        fallback_reason="GPU capacity below safe admission budget",
                        force_cpu=True,
                    )
            if selected is None:
                if job["stage"] != reason:
                    self.db.update(job["id"], stage=reason)
                continue
            roots = {"output": self.paths.output, "originals": self.paths.originals}
            directories = {
                self.paths.data,
                *[
                    roots[r["destination"]]
                    for kind, r in job["file_rules"].items()
                    if kind != "originals" or not job["reprocess"]
                ],
            }
            if any(
                shutil.disk_usage(path).free / 1048576
                < max(job["minimum_free_mb"], job.get("disk_required_mb", 0))
                for path in directories
            ):
                if job["stage"] != "Waiting for disk space":
                    self.db.update(job["id"], stage="Waiting for disk space")
                continue
            self.db.update(
                job["id"],
                state="staging",
                stage="Starting worker",
                actual_device=actual,
                **selected,
                resource_pressure=None,
                ram_current_mb=0,
                gpu_current_mb=0,
                oom_count=protection.oom_kills(),
            )
            env = os.environ.copy()
            env.update(
                {
                    "FOLDER_OCR_" + key.upper(): value
                    for key, value in self.paths.public().items()
                }
            )
            env.update(
                FOLDER_OCR_MODELS=str(self.paths.models),
                FOLDER_OCR_CPU_PYTHON=self.paths.cpu_python,
                FOLDER_OCR_GPU_PYTHON=self.paths.gpu_python,
                PYTHONUNBUFFERED="1",
            )
            for name in (
                "OMP_NUM_THREADS",
                "MKL_NUM_THREADS",
                "OPENBLAS_NUM_THREADS",
                "NUMEXPR_NUM_THREADS",
            ):
                env[name] = str(selected["execution"]["cpu_threads"])
            stream = (self.paths.data / "logs" / f"{job['id']}.log").open(
                "a", encoding="utf-8"
            )
            try:
                options = (
                    {"creationflags": subprocess.CREATE_NO_WINDOW}
                    if os.name == "nt"
                    else {"start_new_session": True}
                )
                process = subprocess.Popen(
                    [
                        self.paths.cpu_python,
                        "-m",
                        "folderocr.worker",
                        job["id"],
                        "--device",
                        actual,
                    ],
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    env=env,
                    **options,
                )
            except Exception as error:
                stream.close()
                self.db.update(
                    job["id"],
                    state="failed",
                    stage="Worker could not start",
                    error=str(error),
                )
                continue
            self.processes[job["id"]], self.logs[job["id"]] = process, stream
            if actual == "gpu":
                gpu_running += 1

    def clear_jobs(self, history=False):
        with self.queue_lock:
            jobs = self.db.jobs(TERMINAL if history else {"queued"}, limit=2**31 - 1)
            if not history or any(
                job["state"] != "completed" and Path(job["source"]).exists()
                for job in jobs
            ):
                settings = self.db.settings()
                settings.paused = True
                self.db.save_settings(settings)
            removed = 0
            for job in jobs:
                if job["id"] in self.processes:
                    continue
                work = contained(self.paths.data, "work/" + job["id"])
                if work.exists():
                    shutil.rmtree(work)
                for root, name in (
                    (self.paths.data / "logs", job["id"] + ".log"),
                    (self.paths.data / "previews", job["id"] + "-source.pdf"),
                ):
                    contained(
                        self.paths.data, str((root / name).relative_to(self.paths.data))
                    ).unlink(missing_ok=True)
                for folder in (self.paths.data / "previews").iterdir():
                    if folder.is_dir() and not folder.is_symlink():
                        owner = folder / "job-id"
                        if (
                            owner.is_file()
                            and not owner.is_symlink()
                            and owner.read_text() == job["id"]
                        ):
                            shutil.rmtree(
                                contained(self.paths.data, "previews/" + folder.name)
                            )
                self.db.delete_job(job["id"])
                self.observed.pop(job["source"], None)
                removed += 1
            return removed

    def _cleanup_previews(self):
        import re

        # Only known preview files in app-created UUID folders, never recursive
        # deletion or traversal through symlinks in user-mounted storage.
        root = self.paths.data / "previews"
        cutoff = time.time() - 86400
        for folder in root.iterdir():
            if folder.is_symlink() or folder.stat().st_mtime >= cutoff:
                continue
            try:
                if folder.is_dir() and re.fullmatch(r"[a-f0-9]{32}", folder.name):
                    for child in folder.iterdir():
                        if (
                            child.name
                            in {
                                "before-optimize.pdf",
                                "preview.pdf",
                                "before.png",
                                "after.png",
                                "working.png",
                                "job-id",
                            }
                            and child.is_file()
                            and not child.is_symlink()
                        ):
                            child.unlink()
                    folder.rmdir()
                elif folder.is_file() and re.fullmatch(
                    r"[a-f0-9]{32}-source.pdf", folder.name
                ):
                    folder.unlink()
            except OSError:
                continue

    def metrics(self):
        processes = [self._metrics_process]
        try:
            processes += self._metrics_process.children(recursive=True)
        except psutil.Error:
            pass
        rss, cpu = 0, 0
        now, samples = time.monotonic(), {}
        for process in processes:
            try:
                rss += process.memory_info().rss
                times = process.cpu_times()
                sample = (now, times.user + times.system)
                before = self._cpu_previous.get(process.pid)
                if before:
                    cpu += max(
                        0, (sample[1] - before[1]) / max(0.001, now - before[0]) * 100
                    )
                samples[process.pid] = sample
            except psutil.Error:
                pass
        self._cpu_previous = samples
        return {
            "memory_mb": round(rss / 1048576),
            "cpu_percent": round(cpu, 1),
            "logical_cpus": os.cpu_count(),
            "gpu": gpu_metrics(),
            "gpu_self_test": self.gpu,
        }

    def health(self):
        from .engine import model_status

        checks, errors = {}, []
        for name, value in self.paths.public().items():
            directory = Path(value)
            try:
                with tempfile.NamedTemporaryFile(
                    prefix=".folderocr-check-", dir=directory, delete=True
                ) as stream:
                    stream.write(b"ok")
                    stream.flush()
                checks[name] = {
                    "writable": True,
                    "free_mb": shutil.disk_usage(directory).free // 1048576,
                }
                if checks[name]["free_mb"] < self.db.settings().minimum_free_mb:
                    errors.append(f"{name} is below the minimum free-space setting")
            except OSError as error:
                checks[name] = {"writable": False, "error": str(error)}
                errors.append(f"{name} is not writable")
        models = (
            self._verified_models
            if self._verified_models is not None
            else model_status(self.paths.models)
        )
        if not all(models.values()):
            errors.append("Bundled OCR models are missing")
        if self.loop_error:
            errors.append(self.loop_error)
        try:
            with self.db.connection() as con:
                if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    errors.append("Database integrity check failed")
        except Exception:
            errors.append("Database is unavailable")
        return {
            "ok": not errors,
            "errors": errors,
            "paths": checks,
            "models": models,
            "gpu": self.gpu,
            "watcher": self.observer is not None,
            "reconciliation": True,
        }
