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


@pytest.mark.parametrize("flipped", [False, True])
@pytest.mark.parametrize(
    "candidate,confidence,resolved",
    [
        ("Round head iron rivet standard hardware", 0.98, True),
        ("Roun", 0.95, False),
        ("Round head iron rivet standard hardware", 0.60, False),
    ],
)
def test_sparse_line_retry_preserves_geometry_and_requires_confident_full_result(
    flipped, candidate, confidence, resolved
):
    from types import SimpleNamespace
    from folderocr.engine import Engine

    q = np.array([[5, 10], [311, 10], [311, 25], [5, 25]], dtype=float)
    result = SimpleNamespace(boxes=[q], txts=["Roun   "], scores=[0.74])

    class OCR:
        crop_flips = [flipped]

        def __call__(self, image):
            return result

        def crop_text_regions(self, image, boxes):
            assert np.allclose(boxes[0], q)
            return [image]

        def recognize_txt(self, crops):
            return SimpleNamespace(txts=[candidate], scores=[confidence])

    engine = object.__new__(Engine)
    engine.ocr = OCR()
    engine.device = "cpu"
    line = engine.recognize(np.zeros((30, 320, 3), dtype=np.uint8))[0]
    assert line["orientation_retry"]
    assert ("warning" not in line) == resolved
    assert line["text"] == (candidate if resolved else "Roun   ")
    assert np.allclose(
        line["quad"], q if resolved or not flipped else np.roll(q, -2, axis=0)
    )


@pytest.mark.parametrize(
    "text,quad",
    [
        ("Regular horizontal line", [[0, 0], [200, 0], [200, 15], [0, 15]]),
        ("Actual upside down text", [[200, 15], [0, 15], [0, 0], [200, 0]]),
        ("Vertical label", [[15, 0], [15, 150], [0, 150], [0, 0]]),
        ("123", [[0, 0], [20, 0], [20, 15], [0, 15]]),
        ("????", [[0, 0], [60, 0], [60, 15], [0, 15]]),
    ],
)
def test_sparse_guard_leaves_normal_scripts_and_orientations_alone(text, quad):
    from folderocr.engine import sparse_line

    assert not sparse_line(text, quad)


def test_unresolved_line_stretch_is_bounded_in_pdf():
    import pymupdf as fitz
    from folderocr.pdf import add_text

    widths = []
    for warning in [False, True]:
        doc = fitz.open()
        page = doc.new_page(width=400, height=100)
        line = dict(
            text="Roun", origin="ocr", quad=[[10, 10], [316, 10], [316, 25], [10, 25]]
        )
        if warning:
            line["warning"] = "Sparse recognition"
        add_text(page, [line], invisible=False)
        span = page.get_text("dict")["blocks"][0]["lines"][0]["spans"][0]
        widths.append(span["bbox"][2] - span["bbox"][0])
        doc.close()
    assert widths[0] > 300
    assert widths[1] < 100
