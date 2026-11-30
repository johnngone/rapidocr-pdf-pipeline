"""Small shared-memory OCR bridge; CUDA dependencies live only in this env."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import queue
import threading
from pathlib import Path
from multiprocessing import shared_memory

import numpy as np

from .config import Profile, Resources
from .engine import Engine, GPUError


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
            text=True,
            encoding="utf-8",
            bufsize=1,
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
            self.process.stdin.write(json.dumps(value) + "\n")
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
            raise GPUError(value["error"])
        return value

    def recognize(self, image):
        image = np.ascontiguousarray(image)
        block = shared_memory.SharedMemory(create=True, size=image.nbytes)
        try:
            np.ndarray(image.shape, dtype=image.dtype, buffer=block.buf)[:] = image
            self._send(
                {"name": block.name, "shape": image.shape, "dtype": str(image.dtype)}
            )
            return self._receive()["lines"]
        finally:
            block.close()
            block.unlink()

    def close(self):
        if self.process.poll() is None:
            try:
                self._send({"stop": True})
                self.process.wait(timeout=5)
            except Exception:
                self.process.kill()
                self.process.wait()


def main():
    wire = sys.stdout
    sys.stdout = sys.stderr

    def send(value):
        wire.write(json.dumps(value) + "\n")
        wire.flush()

    try:
        value = json.loads(sys.stdin.readline())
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
        for line in sys.stdin:
            value = json.loads(line)
            if value.get("stop"):
                break
            block = (
                shared_memory.SharedMemory(
                    name=value["name"], create=False, track=False
                )
                if sys.version_info >= (3, 13)
                else shared_memory.SharedMemory(name=value["name"], create=False)
            )
            try:
                image = np.ndarray(
                    value["shape"], dtype=value["dtype"], buffer=block.buf
                )
                send({"lines": engine.recognize(image)})
            finally:
                block.close()
                # On Linux Python <=3.12, this independent process must not
                # unlink shared memory owned by the document worker on exit.
                if os.name != "nt" and sys.version_info < (3, 13):
                    from multiprocessing import resource_tracker

                    resource_tracker.unregister(block._name, "shared_memory")
    except Exception as error:
        send({"error": f"{type(error).__name__}: {error}"})
        raise SystemExit(75)


if __name__ == "__main__":
    main()
