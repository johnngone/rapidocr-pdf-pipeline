"""Resource admission, live pressure checks, and checkpoint-preserving retries."""

import math
import os
from pathlib import Path
import time

import psutil

from .config import Resources
from .runtime import ResourcePressure

MIB = 1048576


def _number(path):
    try:
        return int(Path(path).read_text().strip())
    except (OSError, ValueError):
        return None


def capacity():
    memory = psutil.virtual_memory()
    total, available = memory.total, memory.available
    for limit_path, used_path in (
        ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
        (
            "/sys/fs/cgroup/memory/memory.limit_in_bytes",
            "/sys/fs/cgroup/memory/memory.usage_in_bytes",
        ),
    ):
        limit, used = _number(limit_path), _number(used_path)
        if limit is not None and used is not None:
            try:
                stats = dict(
                    line.split()
                    for line in Path(limit_path)
                    .with_name("memory.stat")
                    .read_text()
                    .splitlines()
                )
                cache = int(
                    stats.get("inactive_file", stats.get("total_inactive_file", "0"))
                )
            except (OSError, ValueError):
                cache = 0
            total, available = (
                min(total, limit),
                min(available, max(0, limit - used + min(cache, used))),
            )
    cores = psutil.cpu_count(logical=False) or os.cpu_count() or 1
    try:
        cores = min(cores, len(psutil.Process().cpu_affinity()))
    except (AttributeError, psutil.Error):
        pass
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max":
            cores = min(cores, max(1, math.floor(int(quota) / int(period))))
    except (OSError, ValueError):
        quota = _number("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
        period = _number("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
        if quota and quota > 0 and period:
            cores = min(cores, max(1, math.floor(quota / period)))
    return {
        "cpu_cores": max(1, cores),
        "ram_total_mb": total / MIB,
        "ram_available_mb": available / MIB,
    }


def oom_kills():
    for path in (
        "/sys/fs/cgroup/memory.events",
        "/sys/fs/cgroup/memory/memory.oom_control",
    ):
        try:
            values = dict(line.split() for line in Path(path).read_text().splitlines())
            return int(values["oom_kill"])
        except (OSError, ValueError, KeyError):
            continue
    return 0


def gpu_capacity(index):
    try:
        import pynvml as nv

        nv.nvmlInit()
        handle = nv.nvmlDeviceGetHandleByIndex(index)
        memory = nv.nvmlDeviceGetMemoryInfo(handle)
        processes = {}
        try:
            processes = {
                p.pid: p.usedGpuMemory / MIB
                for p in nv.nvmlDeviceGetComputeRunningProcesses(handle)
                if p.usedGpuMemory <= memory.total
            }
        except nv.NVMLError:
            pass
        return {
            "total_mb": memory.total / MIB,
            "available_mb": memory.free / MIB,
            "processes": processes,
        }
    except Exception:
        return {"total_mb": 0, "available_mb": 0, "processes": {}}


def sample_key(job, device):
    p = job["profile"]
    return f"{device}:{p['model']}:{p['recognition_max_side']}:{p['detection_size']}"


def reserve_mb(resources, limits):
    return max(resources.ram_reserve_mb, limits["ram_total_mb"] * 0.1)


def require_memory(required_mb, resources):
    limits = capacity()
    free = limits["ram_available_mb"] - reserve_mb(resources, limits)
    if free < required_mb:
        raise ResourcePressure(
            "ram",
            f"Waiting for RAM: need {math.ceil(required_mb)} MiB plus headroom; {math.floor(max(0, free))} MiB available",
            required_mb,
        )


def page_memory_mb(width, height, dpi):
    # RGB render, masks, transforms, and a pipe copy; codecs have their own gate.
    return max(64, width * height * (dpi / 72) ** 2 * 24 / MIB)


def plan(job, limits, gpu, active, learned):
    requested = Resources.model_validate(job["resources"])
    actual = requested.model_dump()
    device = job["actual_device"]
    adjustments = job.get("resource_adjustments", {})
    cores = limits["cpu_cores"]
    busy = sum(
        j["execution"]["ocr_workers"] * j["execution"]["cpu_threads"]
        + j["execution"]["compression_workers"]
        for j in active
    )
    cpu_budget = max(1, cores - busy)
    if active and busy >= cores:
        return None, "Waiting for CPU worker capacity"
    actual["cpu_threads"] = min(requested.cpu_threads, max(1, cpu_budget - 1))
    if requested.management == "auto":
        actual["compression_workers"] = min(4, max(1, cpu_budget // 4))
        actual["ocr_workers"] = min(
            16,
            max(
                1, (cpu_budget - actual["compression_workers"]) // actual["cpu_threads"]
            ),
        )
        if device == "gpu":
            actual["gpu_memory_mb"] = max(2048, requested.gpu_memory_mb)
    for key in ("ocr_workers", "compression_workers", "recognition_batch"):
        if key in adjustments:
            actual[key] = min(actual[key], adjustments[key])
    actual["ocr_workers"] = min(
        actual["ocr_workers"],
        max(1, (cpu_budget - actual["compression_workers"]) // actual["cpu_threads"]),
    )
    actual["compression_workers"] = min(
        actual["compression_workers"], max(1, cpu_budget // 2)
    )
    worker_ram = max(
        job.get("ram_required_mb", 0),
        768 if job["profile"]["model"] == "small" else 1536,
        learned["ram_mb"] * 1.15,
    )
    encoder_ram = 128 if job["profile"]["image_mode"] == "preserve" else 512
    pending_ram = sum(
        max(0, j["reservation"]["ram_mb"] - j.get("ram_current_mb", 0)) for j in active
    )
    ram_budget = (
        limits["ram_available_mb"] - reserve_mb(requested, limits) - pending_ram
    )
    if job.get("ram_required_mb", 0) > ram_budget:
        return (
            None,
            f"Waiting for RAM: need {math.ceil(job.get('ram_required_mb', 0))} MiB plus headroom",
        )
    worker_gpu = 0
    gpu_budget = 0
    if device == "gpu":
        headroom = max(requested.gpu_reserve_mb, gpu["total_mb"] * 0.1)
        pending_gpu = sum(
            max(0, j["reservation"]["gpu_mb"] - j.get("gpu_current_mb", 0))
            for j in active
            if j["actual_device"] == "gpu"
            and j["execution"]["gpu_device"] == requested.gpu_device
        )
        gpu_budget = gpu["available_mb"] - headroom - pending_gpu
        worker_gpu = max(
            actual["gpu_memory_mb"]
            + (256 if job["profile"]["model"] == "small" else 1024),
            learned["gpu_mb"] * 1.15,
        )
        actual["ocr_workers"] = min(
            actual["ocr_workers"], math.floor(max(0, gpu_budget) / worker_gpu)
        )
        if actual["ocr_workers"] < 1:
            return None, "Waiting for GPU memory headroom"
    while (
        256
        + actual["ocr_workers"] * worker_ram
        + actual["compression_workers"] * encoder_ram
        > ram_budget
    ):
        if actual["compression_workers"] > 1:
            actual["compression_workers"] -= 1
        elif actual["ocr_workers"] > 1:
            actual["ocr_workers"] -= 1
        else:
            return None, "Waiting for RAM headroom"
    reservation = {
        "ram_mb": 256
        + actual["ocr_workers"] * worker_ram
        + actual["compression_workers"] * encoder_ram,
        "gpu_mb": actual["ocr_workers"] * worker_gpu,
    }
    return {"execution": actual, "reservation": reservation}, None


def defer(db, job_id, pressure):
    job = db.get(job_id)
    resources = Resources.model_validate(job["resources"])
    execution = job["execution"] or resources.model_dump()
    count = job.get("resource_retries", 0) + 1
    paused = count > resources.resource_retries
    adjustments = dict(job.get("resource_adjustments", {}))
    for key in ("ocr_workers", "compression_workers", "recognition_batch"):
        adjustments[key] = max(1, execution[key] // 2)
    events = job.get("resource_events", []) + [
        {
            "time": time.time(),
            "kind": pressure.kind,
            "reason": str(pressure),
            "limits": adjustments,
        }
    ]
    cpu_fallback = pressure.kind == "gpu" and count >= 2 and resources.device == "auto"
    return db.update(
        job_id,
        state="queued",
        stage="Paused after resource retries; adjust settings or resume"
        if paused
        else "Waiting to retry after resource pressure",
        error=None,
        resource_retries=count,
        resource_paused=paused,
        resource_pressure=None,
        resource_adjustments=adjustments,
        resource_events=events,
        retry_at=0
        if paused
        else time.time() + min(300, resources.retry_delay_seconds * 2 ** (count - 1)),
        ram_required_mb=max(
            job.get("ram_required_mb", 0),
            pressure.required_mb if pressure.kind == "ram" else 0,
        ),
        disk_required_mb=max(
            job.get("disk_required_mb", 0),
            pressure.required_mb if pressure.kind == "disk" else 0,
        ),
        force_cpu=job.get("force_cpu", False) or cpu_fallback,
        fallback_reason=str(pressure) if cpu_fallback else job.get("fallback_reason"),
    )
