from concurrent.futures import ThreadPoolExecutor
import io
import subprocess
import sys

import numpy as np
import pytest

from folderocr.config import Profile, Resources
from folderocr.engine import GPUError
from folderocr.gpu import GPUClient, read_image


BRIDGE = """
import json, sys
from folderocr.gpu import read_image
reader = sys.stdin.buffer
json.loads(reader.readline())
print(json.dumps({"metadata": {"device": "test"}}), flush=True)
for line in reader:
    value = json.loads(line)
    if value.get("stop"):
        break
    image = read_image(reader, value)
    print(json.dumps({"lines": [{"shape": list(image.shape), "sum": int(image.sum())}]}), flush=True)
"""


@pytest.fixture
def bridge(paths, monkeypatch):
    popen = subprocess.Popen
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda command, **kwargs: popen([sys.executable, "-u", "-c", BRIDGE], **kwargs),
    )
    return lambda: GPUClient(Profile(name="Test"), Resources(), paths)


def test_concurrent_gpu_transfers_exceed_docker_shared_memory(bridge):
    def transfer(number):
        client = bridge()
        try:
            image = np.full((3000, 4000, 3), number, dtype=np.uint8)
            for _ in range(2):
                assert client.recognize(image) == [
                    {"shape": list(image.shape), "sum": int(image.sum())}
                ]
        finally:
            client.close()
        assert client.process.returncode == 0

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(transfer, range(3)))


def test_gpu_transfer_reports_process_exit(bridge):
    client = bridge()
    client.process.kill()
    client.process.wait()
    with pytest.raises(GPUError, match="GPU worker exited"):
        client.recognize(np.zeros((100, 100, 3), dtype=np.uint8))
    client.close()


def test_gpu_transfer_rejects_truncated_page():
    with pytest.raises(EOFError, match="interrupted"):
        read_image(io.BytesIO(b"abc"), {"shape": [2, 2, 3], "dtype": "uint8"})
