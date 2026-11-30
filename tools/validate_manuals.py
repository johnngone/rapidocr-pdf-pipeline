"""Long CPU regression using user-supplied PDFs, never modifying the supplied files."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pymupdf as fitz
import pypdfium2 as pdfium

from folderocr.config import Paths
from folderocr.db import Database
from folderocr.files import fingerprint, sha256


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument(
        "--root", type=Path, default=Path("artifacts/manual-validation")
    )
    parser.add_argument("--models", type=Path, default=Path(".models"))
    args = parser.parse_args()
    paths = Paths(args.root.absolute())
    paths.models = args.models.absolute()
    paths.initialize()
    database = Database(paths.data / "state.sqlite3")
    settings = database.settings()
    settings.resources.device = "cpu"
    database.save_settings(settings)
    summary = []
    for number, source in enumerate(args.sources, 1):
        external_hash = sha256(source)
        sample = paths.input / (str(number) + "-" + source.name)
        shutil.copy2(source, sample)
        job = database.enqueue(sample, sample.name, fingerprint(sample))
        env = os.environ.copy()
        env.update(
            {
                "FOLDER_OCR_" + key.upper(): value
                for key, value in paths.public().items()
            }
        )
        env["FOLDER_OCR_MODELS"] = str(paths.models)
        env["OMP_NUM_THREADS"] = "4"
        env["OPENBLAS_NUM_THREADS"] = "4"
        print("START", source.name, flush=True)
        log = paths.data / "logs" / (job["id"] + ".log")
        with log.open("a", encoding="utf-8") as stream:
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "folderocr.worker",
                    job["id"],
                    "--device",
                    "cpu",
                ],
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                check=True,
            )
        result = database.get(job["id"])
        assert result["state"] == "completed", result
        assert sha256(source) == external_hash == sha256(Path(result["archive"]))
        with fitz.open(source) as before, fitz.open(result["outputs"]["pdf"]) as after:
            assert len(before) == len(after)
            for index in range(len(before)):
                a, b = (
                    before[index].get_pixmap(dpi=150),
                    after[index].get_pixmap(dpi=150),
                )
                assert a.samples == b.samples, (
                    f"Pixels changed on {source.name} page {index + 1}"
                )
        independent = pdfium.PdfDocument(result["outputs"]["pdf"])
        extracted = []
        for index in range(len(independent)):
            page = independent[index]
            textpage = page.get_textpage()
            extracted.append(len(textpage.get_text_range()))
            textpage.close()
            page.close()
        independent.close()
        entry = {
            "source": source.name,
            "sha256": external_hash,
            "pages": result["total_pages"],
            "state": result["state"],
            "elapsed": result["elapsed"],
            "ocr_seconds": result["ocr_seconds"],
            "output_bytes": result["output_bytes"],
            "pixel_identical": True,
            "pdfium_pages_with_text": sum(value > 0 for value in extracted),
            "job_id": job["id"],
        }
        summary.append(entry)
        args.root.mkdir(parents=True, exist_ok=True)
        (args.root / "validation.json").write_text(
            json.dumps(summary, indent=2), encoding="utf-8"
        )
        print("PASS", json.dumps(entry), flush=True)


if __name__ == "__main__":
    main()
