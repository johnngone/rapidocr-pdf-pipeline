"""Benchmark worker settings in an isolated root; never modifies supplied PDFs."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import psutil

from folderocr.config import Paths, Profile
from folderocr.db import Database
from folderocr.files import fingerprint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("sources", type=Path, nargs="+")
    parser.add_argument("--configs", default="1:4:1,2:2:2,2:3:2,3:2:2,4:1:2,2:2:4")
    args = parser.parse_args()
    # A live container's mounts must never leak into this isolated benchmark.
    for key in ("INPUT", "OUTPUT", "ORIGINALS", "DATA"):
        os.environ.pop("FOLDER_OCR_" + key, None)
    results = []
    for entry in args.configs.split(","):
        workers, threads, compression = map(int, entry.split(":"))
        for source in args.sources:
            root = args.root / f"w{workers}-t{threads}-c{compression}" / source.stem
            if root.exists():
                raise ValueError(
                    "Choose a fresh benchmark root; existing results are never overwritten"
                )
            paths = Paths(root)
            paths.initialize()
            db = Database(paths.data / "state.sqlite3")
            settings = db.settings()
            settings.minimum_free_mb = 64
            settings.resources.ocr_workers = workers
            settings.resources.compression_workers = compression
            settings.resources.cpu_threads = threads
            settings.resources.device = "cpu"
            db.save_settings(settings)
            profile = Profile(
                name="Benchmark",
                image_mode="custom",
                existing_text="rebuild",
                color="rgb",
                codec="jpeg2000",
                jpeg2000_ratio=200,
                output_dpi=300,
            )
            db.save_profile("benchmark", profile)
            copy = paths.input / "sample.pdf"
            shutil.copyfile(source, copy)
            job = db.enqueue(copy, copy.name, fingerprint(copy), "benchmark")
            stopped = threading.Event()
            peak = [0, 0]

            def monitor():
                parent = psutil.Process()
                while not stopped.wait(0.2):
                    processes = [parent, *parent.children(recursive=True)]
                    rss, count = 0, 0
                    for process in processes:
                        try:
                            rss += process.memory_info().rss
                            count += 1
                        except psutil.Error:
                            pass
                    peak[0], peak[1] = max(peak[0], rss), max(peak[1], count)

            monitor_thread = threading.Thread(target=monitor, daemon=True)
            monitor_thread.start()
            started = time.perf_counter()
            print(
                f"Starting {source.stem}: {workers} OCR x {threads} threads, {compression} compression",
                flush=True,
            )
            try:
                environment = os.environ.copy()
                environment.update(
                    {
                        "FOLDER_OCR_" + key.upper(): str(getattr(paths, key))
                        for key in ("input", "output", "originals", "data", "models")
                    }
                )
                child = subprocess.Popen(
                    [sys.executable, "-m", "folderocr.worker", job["id"]],
                    env=environment,
                )
                try:
                    if child.wait():
                        raise RuntimeError(db.get(job["id"])["error"])
                except BaseException:
                    from folderocr.service import kill_tree

                    kill_tree(child)
                    raise
            finally:
                stopped.set()
                monitor_thread.join()
            job = db.get(job["id"])
            row = dict(
                sample=source.stem,
                ocr_workers=workers,
                threads=threads,
                compression_workers=compression,
                seconds=round(time.perf_counter() - started, 2),
                pages=job["total_pages"],
                preflight=round(job.get("preflight_seconds", 0), 2),
                compression=round(job.get("compression_seconds", 0), 2),
                ocr_wall=round(job.get("ocr_wall_seconds", 0), 2),
                ocr_sum=round(job.get("ocr_seconds", 0), 2),
                model_initialization_sum=round(
                    job.get("model_initialization_seconds", 0), 2
                ),
                peak_rss_mb=round(peak[0] / 1048576),
                peak_processes=peak[1],
                output_bytes=job["output_bytes"],
                state=job["state"],
            )
            results.append(row)
            args.root.mkdir(exist_ok=True)
            (args.root / "results.json").write_text(
                json.dumps(results, indent=2), encoding="utf-8"
            )
            print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
