"""Fetch the public, versioned model bundle. Downloads never occur during jobs."""

import argparse
import hashlib
import json
import shutil
import urllib.request
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--destination", type=Path, default=Path(".models"))
    args = parser.parse_args()
    manifest = json.loads(
        (
            Path(__file__).resolve().parents[1] / "src/folderocr/models/manifest.json"
        ).read_text()
    )
    args.destination.mkdir(parents=True, exist_ok=True)
    base = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/"
    for name, spec in manifest.items():
        dest = args.destination / name
        if (
            dest.exists()
            and hashlib.sha256(dest.read_bytes()).hexdigest() == spec["sha256"]
        ):
            continue
        route = (
            "PP-OCRv4/cls/"
            if "cls" in name
            else "PP-OCRv6/" + ("det/" if "_det_" in name else "rec/")
        )
        temporary = dest.with_suffix(".partial")
        print("Fetching", name, flush=True)
        try:
            with (
                urllib.request.urlopen(base + route + name, timeout=120) as response,
                temporary.open("wb") as writer,
            ):
                shutil.copyfileobj(response, writer)
            if (
                temporary.stat().st_size != spec["bytes"]
                or hashlib.sha256(temporary.read_bytes()).hexdigest() != spec["sha256"]
            ):
                raise ValueError("Model checksum mismatch: " + name)
            temporary.replace(dest)
        finally:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
