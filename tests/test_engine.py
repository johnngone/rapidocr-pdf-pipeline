import ctypes
import os
from pathlib import Path

import numpy as np
import pytest

from folderocr.engine import cuda_convolution_algorithm, orientation_crop


@pytest.mark.parametrize("width", [12, 48, 192, 193, 1001])
def test_orientation_input_preserves_center_pixels_and_short_lines(width):
    image = np.arange(48 * width * 3, dtype=np.uint32).reshape(48, width, 3)
    cropped = orientation_crop(image, (3, 48, 192))
    if width <= 192:
        assert cropped is image
    else:
        assert cropped.shape == (48, 192, 3)
        assert np.array_equal(cropped[:, 96], image[:, width // 2])
        assert np.shares_memory(cropped, image)


@pytest.mark.integration
def test_long_line_orientation_keeps_full_recognition_and_direction():
    import cv2

    from folderocr.config import Profile, Resources
    from folderocr.engine import Engine

    models = Path(os.getenv("TEST_MODELS", ".models")).absolute()
    if not models.exists():
        pytest.skip("Run prepare_models.py first")
    engine = Engine(Profile(name="Standard"), Resources(cpu_threads=2), models, "cpu")
    image = np.full((180, 1900, 3), 255, dtype=np.uint8)
    cv2.putText(
        image,
        "RAILWAY BRAKE VALVE INSPECTION AND MAINTENANCE MANUAL",
        (20, 110),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.5,
        (0, 0, 0),
        2,
    )
    for turns, direction in [(0, (1, 0)), (1, (0, -1)), (2, (-1, 0)), (3, (0, 1))]:
        lines = engine.recognize(np.ascontiguousarray(np.rot90(image, turns)))
        text = " ".join(line["text"] for line in lines)
        assert "RAILWAY" in text and "MANUAL" in text
        line = next(line for line in lines if "BRAKE" in line["text"])
        along = np.subtract(line["quad"][1], line["quad"][0])
        assert np.dot(along / np.linalg.norm(along), direction) > 0.99


@pytest.mark.parametrize(
    "major,expected", [(6, "DEFAULT"), (7, "HEURISTIC"), (8, "HEURISTIC")]
)
def test_convolution_selection_queries_configured_cuda_device(
    monkeypatch, major, expected
):
    class Driver:
        def cuInit(self, flags):
            return 0

        def cuDeviceGet(self, output, device):
            assert device == 2
            output._obj.value = device
            return 0

        def cuDeviceComputeCapability(self, out_major, out_minor, device):
            assert device.value == 2
            out_major._obj.value = major
            out_minor._obj.value = 1
            return 0

    monkeypatch.setattr(ctypes, "CDLL", lambda name: Driver())
    assert cuda_convolution_algorithm(2) == expected


def test_convolution_selection_keeps_previous_behavior_if_driver_unavailable(
    monkeypatch,
):
    def unavailable(name):
        raise OSError("No driver")

    monkeypatch.setattr(ctypes, "CDLL", unavailable)
    assert cuda_convolution_algorithm(0) == "HEURISTIC"


def test_convolution_selection_handles_cuda_initialization_error(monkeypatch):
    class Driver:
        def cuInit(self, flags):
            return 1

    monkeypatch.setattr(ctypes, "CDLL", lambda name: Driver())
    assert cuda_convolution_algorithm(0) == "HEURISTIC"


def test_gpu_memory_failure_has_actionable_message():
    import numpy as np
    import pytest
    from folderocr.engine import Engine, GPUError

    engine = object.__new__(Engine)
    engine.device = "gpu"

    def allocation_failure(image):
        raise RuntimeError(
            "Failed to allocate memory for requested buffer of size 61612032"
        )

    engine.ocr = allocation_failure
    with pytest.raises(GPUError, match="Reduce OCR workers") as caught:
        engine.recognize(np.zeros((2, 2, 3), dtype=np.uint8))
    assert isinstance(caught.value.__cause__, RuntimeError)
