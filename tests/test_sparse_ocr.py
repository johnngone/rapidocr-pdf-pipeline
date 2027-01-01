import json
import os
from pathlib import Path

import cv2
import numpy as np
import pymupdf as fitz
import pytest

from folderocr.config import Profile, Resources
from folderocr.files import fingerprint
from folderocr.pages import PageProcessor
from folderocr.pdf import affine, raster_for_ocr
from folderocr.sparse_ocr import heading_region, retry_sparse_page
from folderocr.worker import process_job


def test_heading_region_rejects_blank_and_margin_marks():
    image = np.full((900, 700, 3), 252, np.uint8)
    cv2.circle(image, (25, 440), 12, (10, 10, 10), -1)
    assert heading_region(image, 150) is None
    cv2.putText(
        image,
        "GLOSSARY",
        (270, 430),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.65,
        (155, 155, 155),
        1,
    )
    assert heading_region(image, 150) is not None
    for y in (230, 680):
        cv2.putText(
            image,
            "OTHER CONTENT",
            (230, y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            (30, 30, 30),
            1,
        )
    assert heading_region(image, 150) is None


@pytest.mark.parametrize(
    "source_dpi, crop_recovers, recover, calls",
    [(300, False, False, 1), (300, True, True, 1), (600, False, True, 2)],
)
def test_retry_only_rerenders_a_crop_when_scan_has_more_detail(
    source_dpi, crop_recovers, recover, calls
):
    profile = Profile(name="retry test", ocr_dpi=300)
    scan = np.full((4 * source_dpi, 3 * source_dpi, 3), 255, np.uint8)
    cv2.putText(
        scan,
        "REFERENCES",
        (source_dpi, 2 * source_dpi),
        cv2.FONT_HERSHEY_SIMPLEX,
        source_dpi / 150,
        (10, 10, 10),
        source_dpi // 120,
    )
    _, encoded = cv2.imencode(".png", scan)

    class Engine:
        inputs = []

        def recognize(self, image):
            self.inputs.append(image.shape)
            if len(self.inputs) == 1 and not crop_recovers:
                return []
            # Locate the source ink in the crop to check its transform.
            x, y, w, h = cv2.boundingRect(np.uint8(image[:, :, 0] < 128))
            return [
                dict(
                    text="REFERENCES",
                    confidence=0.98,
                    quad=[[x, y], [x + w, y], [x + w, y + h], [x, y + h]],
                )
            ]

    with fitz.open() as doc:
        page = doc.new_page(width=216, height=288)
        page.insert_image(page.rect, stream=encoded.tobytes())
        page.set_rotation(180)
        image, inverse, _ = raster_for_ocr(page, profile)
        engine = Engine()
        lines, transform = retry_sparse_page(
            page, image, inverse, profile, Resources(), engine
        )
        assert len(engine.inputs) == calls
        assert all(
            shape[0] * shape[1] < image.shape[0] * image.shape[1]
            for shape in engine.inputs
        )
        assert bool(lines) == recover
        if recover:
            points = affine(lines[0]["quad"], transform)
            source = fitz.Point(points[2]) * page.derotation_matrix
            x, y, _, _ = cv2.boundingRect(np.uint8(scan[:, :, 0] < 128))
            assert source.x == pytest.approx(x * 72 / source_dpi, abs=0.8)
            assert source.y == pytest.approx(y * 72 / source_dpi, abs=0.8)


@pytest.mark.parametrize(
    "policy,native,first_result,crop_expected",
    [
        ("replace", False, [], True),
        ("replace", False, [{"text": "12"}], False),
        ("replace", True, [], False),
        ("skip", True, [], False),
        ("rebuild", True, [], True),
    ],
)
def test_page_processor_retries_only_processed_pages_without_text(
    paths, monkeypatch, policy, native, first_result, crop_expected
):
    source = paths.input / "heading.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=216, height=288)
        image = np.full((288, 216, 3), 255, np.uint8)
        _, encoded = cv2.imencode(".png", image)
        page.insert_image(page.rect, stream=encoded.tobytes())
        if native:
            page.insert_text((30, 50), "Visible source text")
        doc.save(source)

    quad = [[10, 10], [60, 10], [60, 24], [10, 24]]

    class Engine:
        metadata = {"device": "cpu"}

        def recognize(self, _image):
            return [dict(line, quad=quad, origin="ocr") for line in first_result]

    crops = []

    def retry(_page, _image, inverse, *_args):
        crops.append(True)
        return [dict(text="Heading", quad=quad, origin="ocr")], inverse

    monkeypatch.setattr("folderocr.sparse_ocr.retry_sparse_page", retry)
    profile = Profile(name="heading test", deskew="off", existing_text=policy)
    processor = PageProcessor(
        source,
        profile.model_dump(),
        Resources().model_dump(),
        paths,
        "cpu",
        lambda *_: Engine(),
    )
    try:
        record = processor.process((1, 0))
    finally:
        processor.close()
    assert len(crops) == int(crop_expected)
    if crop_expected:
        assert record["added_lines"][0]["text"] == "Heading"


@pytest.mark.integration
def test_real_ocr_recovers_isolated_heading(paths, db):
    models = Path(os.getenv("TEST_MODELS", ".models")).absolute()
    if not models.exists():
        pytest.skip("Run prepare_models.py first")
    paths.models = models
    source = paths.input / "isolated heading.pdf"
    image = np.full((3300, 2550, 3), 255, np.uint8)
    cv2.putText(
        image,
        "REFERENCES",
        (1180, 1600),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.3,
        (20, 20, 20),
        3,
        cv2.LINE_AA,
    )
    _, encoded = cv2.imencode(".png", image)
    with fitz.open() as doc:
        page = doc.new_page(width=612, height=792)
        page.insert_image(page.rect, stream=encoded.tobytes())
        doc.save(source)

    # Downscale the full page while keeping enough ink in the crop for both runtimes.
    profile = Profile(name="Heading test", deskew="off", recognition_max_side=640)
    job = db.enqueue(
        source, source.name, fingerprint(source), profile_snapshot=profile.model_dump()
    )
    process_job(job["id"], paths)
    result = db.get(job["id"])
    assert result["state"] == "completed", result["error"]
    report = json.loads(Path(result["outputs"]["json"]).read_text(encoding="utf-8"))
    (line,) = report["pages"][0]["added_lines"]
    assert line["text"] == "REFERENCES"
    assert line["quad"][0] == pytest.approx([282, 376], abs=3)
    with fitz.open(result["outputs"]["pdf"]) as doc:
        (selection,) = doc[0].search_for("REFERENCES")
        assert selection.x0 == pytest.approx(282, abs=3)
