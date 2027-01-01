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
            return SimpleNamespace(
                txts=[candidate, "Roun"] if len(crops) == 2 else [candidate],
                scores=[confidence, 0.74] if len(crops) == 2 else [confidence],
            )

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


@pytest.mark.parametrize(
    "neighbors,candidate,upright_score,flipped_score,compare,changed",
    [
        ((0, 0), "A complete continuation line", 0.97, 0.64, True, True),
        ((0, 0), "A complete continuation line", 0.94, 0.64, True, False),
        ((0, 0), "A complete continuation line", 0.97, 0.92, True, False),
        ((0, 0), "A short reply", 0.97, 0.64, True, False),
        ((0, 0), "123456789012345678901", 0.97, 0.64, True, False),
        ((0, 0), "Word.....................", 0.97, 0.64, True, False),
        ((0, None), "A complete continuation line", 0.97, 0.64, False, False),
        ((0, 180), "A complete continuation line", 0.97, 0.64, False, False),
        ((180, 180), "A complete continuation line", 0.97, 0.64, False, False),
    ],
)
def test_high_confidence_sparse_flip_requires_neighbor_agreement_and_full_reading(
    neighbors, candidate, upright_score, flipped_score, compare, changed
):
    from types import SimpleNamespace

    from folderocr.engine import Engine

    fragment = "t1t2t3"
    boxes = [
        np.array([[10, y], [290, y], [290, y + 13], [10, y + 13]], dtype=float)
        for y in (10, 27, 46)
    ]
    for index, direction in zip((0, 2), neighbors):
        if direction is None:
            boxes[index][1:3, 0] = 30
    texts = [
        "The first full line of instructions" if neighbors[0] is not None else "14",
        fragment,
        "The next complete line of prose" if neighbors[1] is not None else "16",
    ]

    class OCR:
        crop_flips = [neighbors[0] == 180, True, neighbors[1] == 180]
        compared = False

        def __call__(self, _image):
            return SimpleNamespace(boxes=boxes, txts=texts, scores=[0.99] * 3)

        def crop_text_regions(self, image, requested):
            return [image]

        def recognize_txt(self, crops):
            if len(crops) == 2:
                self.compared = True
                return SimpleNamespace(
                    txts=[candidate, fragment], scores=[upright_score, flipped_score]
                )
            return SimpleNamespace(txts=[fragment], scores=[0.99])

    engine = object.__new__(Engine)
    engine.ocr = OCR()
    engine.device = "cpu"

    lines = engine.recognize(np.zeros((80, 320, 3), dtype=np.uint8))
    assert engine.ocr.compared == compare
    assert lines[0]["text"] == texts[0] and lines[2]["text"] == texts[2]
    assert lines[1]["text"] == (candidate if changed else fragment)
    assert ("warning" in lines[1]) != changed
    expected = boxes[1] if changed else np.roll(boxes[1], -2, axis=0)
    assert np.allclose(lines[1]["quad"], expected)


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


@pytest.mark.parametrize(
    "text,score,normal,normal_score,rotated_score,change,called",
    [
        ("Bad reading", 0.65, "Complete inspection label", 0.99, 0.66, True, True),
        ("Bad reading", 0.65, "Complete inspection label", 0.94, 0.66, False, True),
        ("Partly readable relay label", 0.65, "TEXT", 0.99, 0.60, False, True),
        ("Bad reading", 0.65, "Complete inspection label", 0.99, 0.90, False, True),
        ("Strong original", 0.97, "Different text", 0.99, 0.70, False, False),
        ("69", 0.65, "96", 0.99, 0.60, False, False),
        ("AB12", 0.65, "CD12", 0.99, 0.60, False, False),
        ("Bad reading", 0.65, "", 0.99, 0.60, False, True),
    ],
)
def test_orientation_comparison_protects_strong_numeric_and_ambiguous_results(
    text, score, normal, normal_score, rotated_score, change, called
):
    from types import SimpleNamespace
    from folderocr.engine import Engine

    q = np.array([[0, 0], [110, 0], [110, 20], [0, 20]], dtype=float)

    class OCR:
        crop_flips = [True]
        calls = 0

        def __call__(self, image):
            return SimpleNamespace(boxes=[q], txts=[text], scores=[score])

        def crop_text_regions(self, image, boxes):
            return [image]

        def recognize_txt(self, crops):
            self.calls += 1
            assert len(crops) == 2
            return SimpleNamespace(
                txts=[normal, text], scores=[normal_score, rotated_score]
            )

    e = object.__new__(Engine)
    e.ocr = OCR()
    e.device = "cpu"
    line = e.recognize(np.zeros((20, 110, 3), dtype=np.uint8))[0]
    assert bool(e.ocr.calls) == called
    assert line["text"] == (normal if change else text)
    assert np.allclose(line["quad"], q if change else np.roll(q, -2, axis=0))
    if called:
        assert line["orientation_changed"] == change
        assert line["orientation_original"] == dict(
            text=text, confidence=score, flipped=True
        )
    if called and normal and not change and normal_score - rotated_score >= 0.12:
        assert line["orientation_alternate"] == {
            "text": normal,
            "confidence": normal_score,
        }
    else:
        assert "orientation_alternate" not in line


@pytest.mark.parametrize(
    "original,candidate,changed",
    [
        ("1 #x4w44", "One complete switch assembly", True),
        ("AB12", "AB12", False),
        ("123456", "Different alphabetic label", False),
    ],
)
def test_wide_boxes_allow_truncated_text_but_do_not_replace_numeric_or_code_results(
    original, candidate, changed
):
    from types import SimpleNamespace
    from folderocr.engine import Engine

    q = np.array([[0, 0], [300, 0], [300, 20], [0, 20]], dtype=float)

    class OCR:
        crop_flips = [True]

        def __call__(self, image):
            return SimpleNamespace(boxes=[q], txts=[original], scores=[0.65])

        def crop_text_regions(self, image, boxes):
            return [image]

        def recognize_txt(self, crops):
            return SimpleNamespace(txts=[candidate, original], scores=[0.99, 0.65])

    e = object.__new__(Engine)
    e.ocr = OCR()
    e.device = "cpu"
    result = e.recognize(np.zeros((20, 300, 3), dtype=np.uint8))[0]
    assert result["text"] == (candidate if changed else original)
