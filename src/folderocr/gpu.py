"""Pipe-based OCR bridge; CUDA dependencies live only in this env."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import queue
import threading
from pathlib import Path

import numpy as np

from .config import Profile, Resources
from .engine import Engine, GPUError
from .runtime import ResourcePressure


class GPUClient:
    def __init__(self, profile, resources, paths):
        environment = os.environ.copy()
        libraries = os.getenv("FOLDER_OCR_GPU_LIBS")
        if libraries:
            folders = sorted(str(p) for p in Path(libraries).glob("*/lib"))
            environment["LD_LIBRARY_PATH"] = ":".join(
                [*folders, environment.get("LD_LIBRARY_PATH", "")]
            )
        self.process = subprocess.Popen(
            [paths.gpu_python, "-m", "folderocr.gpu"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
            bufsize=-1,
            env=environment,
        )
        self.messages = queue.Queue()

        def reader():
            for line in self.process.stdout:
                self.messages.put(line)
            self.messages.put(None)

        threading.Thread(target=reader, daemon=True).start()
        try:
            self._send(
                {
                    "profile": profile.model_dump(),
                    "resources": resources.model_dump(),
                    "models": str(paths.models),
                }
            )
            reply = self._receive(timeout=120)
            self.metadata = reply["metadata"]
        except BaseException:
            self.process.kill()
            self.process.wait()
            raise

    def _send(self, value):
        try:
            self.process.stdin.write((json.dumps(value) + "\n").encode("utf-8"))
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise GPUError("GPU worker exited; inspect the job log") from error

    def _receive(self, timeout=600):
        try:
            line = self.messages.get(timeout=timeout)
        except queue.Empty as error:
            self.process.kill()
            self.process.wait()
            raise GPUError("GPU worker timed out") from error
        if not line:
            raise GPUError("GPU worker exited without a result; inspect the job log")
        value = json.loads(line)
        if "error" in value:
            if value.get("resource_kind"):
                raise ResourcePressure(value["resource_kind"], value["error"])
            raise GPUError(value["error"])
        return value

    def recognize(self, image):
        image = np.ascontiguousarray(image)
        # Send through the pipe: Docker's small /dev/shm must never limit OCR.
        self._send({"shape": image.shape, "dtype": str(image.dtype)})
        try:
            self.process.stdin.write(memoryview(image).cast("B"))
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise GPUError(
                "GPU worker exited while receiving a page; inspect the job log"
            ) from error
        return self._receive()["lines"]

    def close(self):
        if self.process.poll() is None:
            try:
                self._send({"stop": True})
                self.process.wait(timeout=5)
            except Exception:
                self.process.kill()
                self.process.wait()


def read_image(stream, value):
    image = np.empty(tuple(value["shape"]), dtype=value["dtype"])
    remaining = memoryview(image).cast("B")
    while remaining:
        count = stream.readinto(remaining)
        if not count:
            raise EOFError("Page transfer interrupted")
        remaining = remaining[count:]
    return image


def main():
    wire = sys.stdout
    sys.stdout = sys.stderr

    def send(value):
        wire.write(json.dumps(value) + "\n")
        wire.flush()

    try:
        reader = sys.stdin.buffer
        value = json.loads(reader.readline())
        resources = Resources.model_validate(value["resources"])
        for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
            os.environ[name] = str(resources.cpu_threads)
        from pathlib import Path

        engine = Engine(
            Profile.model_validate(value["profile"]),
            resources,
            Path(value["models"]),
            "gpu",
        )
        send({"metadata": engine.metadata})
        for line in reader:
            value = json.loads(line)
            if value.get("stop"):
                break
            image = read_image(reader, value)
            send({"lines": engine.recognize(image)})
    except Exception as error:
        import traceback

        traceback.print_exc(file=sys.stderr)
        send(
            {
                "error": f"{type(error).__name__}: {error}",
                "resource_kind": "ram" if isinstance(error, MemoryError) else None,
            }
        )
        raise SystemExit(75)


if __name__ == "__main__":
    from .runtime import prefer_worker_oom

    prefer_worker_oom()
    main()
