import io
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
import pymupdf as fitz

from folderocr.config import Paths
from folderocr.db import Database


def pytest_configure(config):
    if config.option.basetemp:
        Path(config.option.basetemp).absolute().parent.mkdir(
            parents=True, exist_ok=True
        )


@pytest.fixture
def paths(tmp_path):
    value = Paths(tmp_path / "folders")
    value.initialize()
    return value


@pytest.fixture
def db(paths):
    return Database(paths.data / "state.sqlite3")


def make_pdf(path, image=False, pages=1):
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page(width=300, height=400)
        if image:
            img = Image.new("RGB", (600, 800), "white")
            ImageDraw.Draw(img).text(
                (50, 80), "RAILWAY TEST 12345", fill="black", font_size=30
            )
            buf = io.BytesIO()
            img.save(buf, "PNG")
            page.insert_image(page.rect, stream=buf.getvalue())
        else:
            page.insert_text((25, 40), "VISIBLE RAILWAY TEXT")
            page.insert_text((25, 80), "STALE HIDDEN OCR", render_mode=3)
            page.draw_line((10, 100), (280, 100), color=(1, 0, 0))
    doc.save(path)
    doc.close()
    return path


class FakeEngine:
    calls = 0
    metadata = {"device": "cpu", "models": {}, "providers": ["CPUExecutionProvider"]}

    def __init__(self, *args):
        pass

    def recognize(self, image):
        type(self).calls += 1
        return [
            {
                "text": "RAILWAY TEST 12345",
                "confidence": 0.99,
                "origin": "ocr",
                "quad": [
                    [100.0, 150.0],
                    [600.0, 150.0],
                    [600.0, 210.0],
                    [100.0, 210.0],
                ],
            }
        ]
