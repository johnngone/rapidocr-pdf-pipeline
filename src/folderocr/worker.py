from __future__ import annotations

import argparse
import hashlib
from contextlib import closing
import json
import os
import shutil
import time
import traceback
from pathlib import Path

from .config import Paths, Profile, Resources
from .db import Database
from .files import atomic_json, fingerprint, publish, sha256, sync_dir, verified_copy
from .naming import validate_job_paths


class Cancelled(Exception):
    pass


class InputChanged(Exception):
    pass


def _cancel(db, job_id):
    job = db.get(job_id)
    if job["cancel_requested"]:
        raise Cancelled("Cancelled by user")
    if job.get("resource_pressure") and job["state"] not in {"publishing", "archiving"}:
        from .resources import ResourcePressure

        raise ResourcePressure(
            job["resource_pressure"]["kind"], job["resource_pressure"]["message"]
        )


def _log(paths, job_id, message):
    with (paths.data / "logs" / f"{job_id}.log").open("a", encoding="utf-8") as stream:
        stream.write(time.strftime("%Y-%m-%dT%H:%M:%S%z ") + message + "\n")


def archive_job(db, paths, job_id, work):
    job = db.get(job_id)
    validate_job_paths(job, paths)
    db.update(job_id, state="archiving", stage="Archiving original", error=None)
    snapshot = work / (
        "source"
        + Path(job["relative"] if job["source_is_7z"] else job["source"]).suffix.lower()
    )
    archive = Path(job["archive"])
    compressed = job["file_rules"]["originals"]["compress_7z"]
    if not job["reprocess"]:
        payload = snapshot
        if compressed:
            from .archives import prepare, verify

            payload = prepare(
                snapshot,
                work / "original.7z",
                job["file_rules"]["originals"]["compression_level"],
                job["source_hash"],
                member_name=Path(job["relative"]).name,
            )
        if not archive.exists():
            verified_copy(payload, archive, sha256(payload))
        if compressed:
            verify(archive, job["source_hash"])
        elif sha256(archive) != job["source_hash"]:
            raise IOError("Archived original failed hash verification")
        source = Path(job["source"])
        if source.exists():
            if (
                fingerprint(source) == job["fingerprint"]
                and sha256(source) == job["source_hash"]
            ):
                source.unlink()
                sync_dir(source.parent)
            else:
                warnings = list(job["warnings"])
                warnings.append(
                    "Input changed while processing; its newer version was left in the input folder"
                )
                db.update(job_id, warnings=warnings)
    elif job["source_is_7z"]:
        from .archives import verify

        verify(archive, job["source_hash"])
    elif not archive.exists() or sha256(archive) != job["source_hash"]:
        raise IOError("Original used for reprocessing changed or disappeared")
    # Recheck every published artifact before completion (also on restart).
    for kind, expected in job["published_hashes"].items():
        if sha256(Path(job["outputs"][kind])) != expected:
            raise IOError(f"Published {kind} changed before finalization")
    db.update(
        job_id,
        state="completed",
        stage="Completed",
        error=None,
        finished=time.time(),
        page=job["total_pages"],
    )
    _log(paths, job_id, "Completed; original SHA-256 verified")
    # Only task-owned intermediate files are removed; checkpoint JSON remains.
    cleanup_work(work)


def cleanup_compression(work):
    for path in work.glob("compression-*"):
        if (
            path.is_dir()
            and not path.is_symlink()
            and path.resolve().parent == work.resolve()
        ):
            shutil.rmtree(path)


def cleanup_work(work):
    cleanup_compression(work)
    for path in work.iterdir():
        if path.is_file() and (
            path.suffix in {".pdf", ".7z"} or path.name.startswith("source.")
        ):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass  # A live PDF handle on Windows is retried after close.


def preflight_job(db, paths, job, cleaned, profile, work, update):
    """Exercise input rendering and output conversion without invoking OCR."""
    import tempfile
    import pymupdf as fitz
    from .pdf import (
        add_text,
        native_lines,
        output_page,
        raster_for_ocr,
        validate_image_processing,
    )

    if job["file_rules"]["originals"]["compress_7z"]:
        from .archives import executable

        executable()
    update(stage="Preflight: checking destinations")
    validate_job_paths(job, paths)
    targets = [Path(value) for value in job["outputs"].values()]
    if not job["reprocess"]:
        targets.append(Path(job["archive"]))
    parents = {path.parent for path in targets}
    if not job["reprocess"]:
        parents.add(Path(job["source"]).parent)
    required = max(job["minimum_free_mb"] * 1024 * 1024, job["source_bytes"] * 4)
    for parent in parents | {paths.data}:
        parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(parent).free < required:
            raise OSError(
                f"Insufficient free space in {parent}; need at least {required // 1048576} MiB"
            )
        descriptor, name = tempfile.mkstemp(prefix=".ocr-preflight-", dir=parent)
        probe = Path(name)
        published = probe.with_name(probe.name + ".published")
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(b"preflight")
                stream.flush()
                os.fsync(stream.fileno())
            publish(probe, published)
        finally:
            probe.unlink(missing_ok=True)
            published.unlink(missing_ok=True)
    for target in targets:
        if target.exists():
            raise FileExistsError(f"Reserved destination already exists: {target}")

    stamp = {"version": 6, "input": sha256(cleaned), "profile": profile.model_dump()}
    receipt = work / "preflight.json"
    converted = work / "preflight-output.pdf"
    draft = work / "preflight-draft.pdf"
    if receipt.exists():
        saved = json.loads(receipt.read_text(encoding="utf-8"))
        if saved["stamp"] == stamp:
            if converted.exists() and saved.get("pdf_sha256") == sha256(converted):
                return saved
            if draft.exists() and saved.get("draft_sha256") == sha256(draft):
                return saved
    started = time.perf_counter()
    update(stage="Preflight: checking image structures")
    compression_warnings = validate_image_processing(cleaned, profile)
    update(warnings=list(dict.fromkeys([*job["warnings"], *compression_warnings])))
    structure_seconds = time.perf_counter() - started
    update(preflight_structure_seconds=structure_seconds)
    render_started = time.perf_counter()
    draft, converted = work / "preflight-draft.pdf", work / "preflight-output.pdf"
    angles = []
    try:
        with fitz.open(cleaned) as doc, fitz.open() as merged:
            update(total_pages=len(doc))
            for index, page in enumerate(doc):
                _cancel(db, job["id"])
                update(
                    stage=f"Preflight page {index + 1}/{len(doc)}",
                    preflight_page=index + 1,
                )
                try:
                    page.remove_rotation()
                    from .resources import require_memory, page_memory_mb

                    require_memory(
                        page_memory_mb(
                            page.rect.width,
                            page.rect.height,
                            max(profile.ocr_dpi, profile.output_dpi or 0),
                        ),
                        Resources.model_validate(job["execution"] or job["resources"]),
                    )
                    existing = native_lines(page, include_hidden=True)
                    angle = 0.0
                    # Rebuilding already exercises the same RGB renderer at
                    # OCR resolution. Avoid rendering those pixels twice.
                    if not (
                        profile.existing_text == "rebuild"
                        and profile.deskew == "off"
                        and (profile.output_dpi or profile.ocr_dpi) == profile.ocr_dpi
                    ):
                        image, _, angle = raster_for_ocr(
                            page,
                            profile,
                            bool(existing) and profile.existing_text != "rebuild",
                        )
                        del image
                    angles.append(angle)
                    record = {"deskew_angle": angle, "added_lines": []}
                    with output_page(doc, index, record, profile) as part:
                        merged.insert_pdf(part)
                except Exception as error:
                    raise ValueError(f"Preflight page {index + 1}: {error}") from error
            # Test both text-layer fonts without adding test text to the document.
            with fitz.open() as font_test:
                page = font_test.new_page()
                add_text(
                    page,
                    [
                        {
                            "text": "Test",
                            "quad": [[10, 10], [100, 10], [100, 30], [10, 30]],
                        }
                    ],
                )
                add_text(
                    page,
                    [
                        {
                            "text": "\u6f22",
                            "quad": [[10, 40], [40, 40], [40, 60], [10, 60]],
                        }
                    ],
                )
                font_test.tobytes()
            merged.save(draft, garbage=4, deflate=False)
        _cancel(db, job["id"])
        update(preflight_page_seconds=time.perf_counter() - render_started)
        saved = {
            "stamp": stamp,
            "angles": angles,
            "draft_sha256": sha256(draft),
            "warnings": compression_warnings,
        }
        saved["ocr_base_sha256"] = hashlib.sha256(
            (saved["draft_sha256"] + json.dumps(stamp, sort_keys=True)).encode()
        ).hexdigest()
        atomic_json(receipt, saved)
        update(preflight_seconds=time.perf_counter() - started)
        return saved
    except BaseException:
        draft.unlink(missing_ok=True)
        raise


def prepare_output(db, paths, job, profile, work, saved, update, stop):
    """Compress independently of OCR; no PyMuPDF use in this thread."""
    from .pdf import optimize_images

    converted = work / "preflight-output.pdf"
    if converted.exists() and saved.get("pdf_sha256") == sha256(converted):
        update(compression_state="completed")
        return converted
    update(compression_state="processing", compressed_images=0, total_images=0)
    started = time.perf_counter()

    def check():
        if stop.is_set():
            raise Cancelled("Output preparation stopped")
        _cancel(db, job["id"])

    optimize_images(
        work / "preflight-draft.pdf",
        converted,
        profile,
        workers=(job["execution"] or job["resources"])["compression_workers"],
        data=paths.data,
        job_id=job["id"],
        check=check,
        progress=lambda done, total: update(compressed_images=done, total_images=total),
    )
    check()
    saved = {**saved, "pdf_sha256": sha256(converted)}
    atomic_json(work / "preflight.json", saved)
    update(
        compression_seconds=time.perf_counter() - started, compression_state="completed"
    )
    return converted


def process_job(job_id: str, paths: Paths, device="cpu", engine_factory=None):
    db = Database(paths.data / "state.sqlite3")
    job = db.get(job_id)
    if not job:
        raise ValueError("Unknown job")
    validate_job_paths(job, paths)
    profile, resources = (
        Profile.model_validate(job["profile"]),
        Resources.model_validate(job["execution"] or job["resources"]),
    )
    # Apply numerical library limits before importing the PDF/OCR stack.
    for name in (
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        os.environ[name] = str(resources.cpu_threads)
    import pymupdf as fitz
    from .ocr_quality import suspect_prose_lines
    from .pdf import add_text, image_hashes, native_lines, prepare_pdf, save_searchable_pdf
    from .pages import PageProcessor, initialize, process
    from .parallel import bounded_map

    work = paths.work / job_id
    work.mkdir(parents=True, exist_ok=True)
    cleanup_compression(work)
    started = time.perf_counter()
    previous_elapsed = float(job.get("elapsed", 0))

    def update(**values):
        values["elapsed"] = previous_elapsed + time.perf_counter() - started
        values["active_tick"] = time.time()
        return db.update(job_id, **values)

    _cancel(db, job_id)
    # Saving/publishing and archiving are restartable without invoking OCR.
    if job.get("ready_outputs"):
        archive_job(db, paths, job_id, work)
        return
    manifest_path = work / "publication.json"
    if manifest_path.exists():
        publication = json.loads(manifest_path.read_text())
        for kind, target in job["outputs"].items():
            validate_job_paths(job, paths)
            destination, temporary = Path(target), Path(publication["parts"][kind])
            if destination.exists():
                if sha256(destination) != publication["hashes"][kind]:
                    raise FileExistsError(f"Publication target changed: {destination}")
            else:
                publish(temporary, destination)
        update(
            ready_outputs=True,
            published_hashes=publication["hashes"],
            warnings=publication.get("warnings", job["warnings"]),
        )
        archive_job(db, paths, job_id, work)
        return
    update(
        state="staging",
        stage="Making verified input snapshot",
        error=None,
        actual_device=device,
        started=job.get("started", time.time()),
    )
    snapshot = work / (
        "source"
        + Path(job["relative"] if job["source_is_7z"] else job["source"]).suffix.lower()
    )
    if (
        not snapshot.exists()
        or not job.get("source_hash")
        or sha256(snapshot) != job["source_hash"]
    ):
        source = Path(job["source"])
        if fingerprint(source) != job["fingerprint"]:
            raise InputChanged("Input changed before staging completed")
        required = max(job["minimum_free_mb"] * 1024 * 1024, source.stat().st_size * 4)
        roots = {"output": paths.output, "originals": paths.originals}
        write_roots = {paths.data}
        write_roots.update(
            roots[rule["destination"]]
            for kind, rule in job["file_rules"].items()
            if kind != "originals" or not job["reprocess"]
        )
        for directory in write_roots:
            if shutil.disk_usage(directory).free < required:
                from .resources import ResourcePressure

                raise ResourcePressure(
                    "disk",
                    f"Insufficient free space in {directory}; need at least {required // 1048576} MiB",
                    required / 1048576,
                )
        source_digest = sha256(source)
        snapshot.unlink(missing_ok=True)
        if job["source_is_7z"]:
            from .archives import extract

            extract(source, snapshot, lambda: _cancel(db, job_id))
            expected = sha256(snapshot)
        else:
            expected = source_digest
            verified_copy(source, snapshot, expected)
        if fingerprint(source) != job["fingerprint"] or sha256(source) != source_digest:
            snapshot.unlink(missing_ok=True)
            raise InputChanged(
                "Input changed while copying; waiting for a stable version"
            )
        job = update(source_hash=expected, source_bytes=source.stat().st_size)
    job = db.reserve(job_id, paths.output, paths.originals)
    _cancel(db, job_id)
    cleaned = work / "cleaned.pdf"
    prepared = work / "prepared.json"
    if not prepared.exists() or not cleaned.exists():
        update(stage="Inspecting PDF and existing text")
        prepare_pdf(snapshot, cleaned, profile, job["image_dpi"], resources)
        atomic_json(
            prepared,
            {"source_hash": job["source_hash"], "cleaned_hash": sha256(cleaned)},
        )
    else:
        meta = json.loads(prepared.read_text())
        if (
            meta["source_hash"] != job["source_hash"]
            or sha256(cleaned) != meta["cleaned_hash"]
        ):
            raise IOError("Prepared input checkpoint failed integrity verification")
    prepared_output = preflight_job(db, paths, job, cleaned, profile, work, update)
    base_hash = prepared_output["ocr_base_sha256"]
    doc = None
    total = len(prepared_output["angles"])
    update(state="processing", stage="Preparing OCR workers", total_pages=total)
    records, warnings, pending = (
        {},
        list(dict.fromkeys([*job["warnings"], *prepared_output.get("warnings", [])])),
        [],
    )
    processor = None
    ocr_started = time.perf_counter()

    def checkpoint_digest(record):
        return hashlib.sha256(
            json.dumps(
                {
                    key: value
                    for key, value in record.items()
                    if key != "checkpoint_sha256"
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()

    def progress(record):
        records[record["page"]] = record
        warnings.extend(record.get("warnings", []))
        ordered = sorted(records)
        update(
            page=record["page"],
            completed_pages=len(records),
            completed_page_numbers=ordered,
            warnings=list(dict.fromkeys(warnings)),
            ocr_seconds=sum(r["ocr_seconds"] for r in records.values()),
            model_initialization_seconds=sum(
                r.get("model_initialization_seconds", 0) for r in records.values()
            ),
            runtime=record["device"],
            stage=f"OCR: {len(records)}/{total} pages complete ({resources.ocr_workers} workers)",
        )

    from concurrent.futures import ThreadPoolExecutor
    import threading

    stop = threading.Event()
    output_pool = ThreadPoolExecutor(max_workers=2)
    compression = output_pool.submit(
        prepare_output, db, paths, job, profile, work, prepared_output, update, stop
    )

    original_archive = None
    if not job["reprocess"] and job["file_rules"]["originals"]["compress_7z"]:
        from .archives import prepare

        def archive_check():
            if stop.is_set():
                raise Cancelled("Archive preparation stopped")
            _cancel(db, job_id)

        original_archive = output_pool.submit(
            prepare,
            snapshot,
            work / "original.7z",
            job["file_rules"]["originals"]["compression_level"],
            job["source_hash"],
            archive_check,
            Path(job["relative"]).name,
        )

    def check_work():
        _cancel(db, job_id)
        if compression.done():
            compression.result()
        if original_archive is not None and original_archive.done():
            original_archive.result()

    try:
        for number, angle in enumerate(prepared_output["angles"], 1):
            checkpoint = work / f"page-{number:06}.json"
            record = None
            if checkpoint.exists():
                try:
                    saved = json.loads(checkpoint.read_text(encoding="utf-8"))
                    if saved.get("base_sha256") == base_hash and saved.get(
                        "checkpoint_sha256"
                    ) == checkpoint_digest(saved):
                        record = saved
                except (ValueError, KeyError):
                    pass
            if record is not None:
                progress(record)
            else:
                pending.append((number, angle))
        if pending:
            args = (
                cleaned,
                profile.model_dump(),
                resources.model_dump(),
                paths,
                device,
                engine_factory,
                job_id,
            )
            update(
                ocr_started_at=time.time(),
                ocr_initial_pages=len(records),
                ocr_finished_at=None,
            )
            worker_count = min(resources.ocr_workers, len(pending))
            if worker_count == 1:
                processor = PageProcessor(*args)
                results = bounded_map(processor.process, pending, check=check_work)
            else:
                results = bounded_map(
                    process,
                    pending,
                    worker_count,
                    initializer=initialize,
                    initargs=args,
                    check=check_work,
                )
            with closing(results):
                for record in results:
                    _cancel(db, job_id)
                    record["base_sha256"] = base_hash
                    record["checkpoint_sha256"] = checkpoint_digest(record)
                    atomic_json(work / f"page-{record['page']:06}.json", record)
                    progress(record)
        update(
            ocr_wall_seconds=time.perf_counter() - ocr_started,
            ocr_finished_at=time.time(),
        )
        if not compression.done():
            update(stage="Waiting for output compression")
        converted = compression.result()
        if original_archive is not None:
            original_archive.result()
        doc = fitz.open(converted)
        for page in doc:
            _cancel(db, job_id)
            page.get_pixmap(dpi=36, alpha=False)
        records = [records[number] for number in range(1, total + 1)]
        _cancel(db, job_id)
        update(state="verifying", stage="Adding OCR to verified compressed PDF")
        for index, record in enumerate(records):
            _cancel(db, job_id)
            add_text(doc[index], record["added_lines"])
        doc.subset_fonts()
        with fitz.open(work / "normalized.pdf") as original:
            metadata = original.metadata
            notes = prepared_output.get("warnings", [])
            if notes:
                metadata["subject"] = (
                    metadata.get("subject", "")
                    + "\nProcessing notes: "
                    + " ".join(notes)
                ).strip()
            doc.set_metadata(metadata)
            try:
                doc.set_toc(original.get_toc(simple=False))
            except Exception:
                warnings.append("Original table of contents could not be transferred")
        ready = work / "ready.pdf"
        save_searchable_pdf(doc, ready, check=lambda: _cancel(db, job_id))
        _cancel(db, job_id)
        update(stage="Verifying PDF integrity and text layer")
        with fitz.open(ready) as final:
            if len(final) != len(doc):
                raise IOError("Output page count differs from input")
            for index, (page, record) in enumerate(zip(final, records)):
                if index % 16 == 0:
                    _cancel(db, job_id)
                if record["lines"] and not page.get_text().strip():
                    raise IOError(f"Output page {index + 1} has no extractable text")
                if sum(
                    line.get("origin") in {"ocr", "existing_ocr"}
                    for line in record["lines"]
                ) >= 3:
                    lines = native_lines(page, include_hidden=True)
                    if suspect_prose_lines(
                        lines, include_reversed=True, rotation=page.rotation
                    ):
                        warnings.append(
                            f"Page {index + 1}: OCR line looks incomplete or runs backwards compared with nearby prose"
                        )
            if profile.image_mode == "preserve" and profile.existing_text != "rebuild":
                with fitz.open(work / "normalized.pdf") as before:
                    if image_hashes(before) != image_hashes(final):
                        raise IOError(
                            "Preservation verification failed: compressed image streams changed"
                        )
        import pikepdf

        with pikepdf.open(ready) as checked:
            issues = checked.check_pdf_syntax()
            if issues:
                warnings.extend("PDF check: " + text for text in issues)
        job = db.get(job_id)
        report = {
            "version": 1,
            "job_id": job_id,
            "source_name": job["relative"],
            "source_sha256": job["source_hash"],
            "profile": job["profile"],
            "requested_resources": job["resources"],
            "execution_resources": job["execution"] or job["resources"],
            "resource_events": job.get("resource_events", []),
            "actual_device": device,
            "fallback_reason": job.get("fallback_reason"),
            "units": "PDF points, top-left origin, one-based pages",
            "quad_order": "reading-oriented top-left, top-right, bottom-right, bottom-left",
            "pages": records,
            "warnings": list(dict.fromkeys(warnings)),
            "timing": {
                "ocr_seconds": sum(p["ocr_seconds"] for p in records),
                "ocr_wall_seconds": job.get("ocr_wall_seconds", 0),
                "compression_seconds": job.get("compression_seconds", 0),
                "preflight_seconds": job.get("preflight_seconds", 0),
                "processing_seconds": previous_elapsed + time.perf_counter() - started,
            },
        }
        parts, hashes = {}, {}
        for kind, destination in job["outputs"].items():
            validate_job_paths(job, paths)
            target = Path(destination)
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name("." + target.name + ".partial-" + job_id)
            temporary.unlink(missing_ok=True)
            if kind == "pdf":
                with ready.open("rb") as reader, temporary.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)
                    writer.flush()
                    os.fsync(writer.fileno())
            elif kind == "text":
                with temporary.open("x", encoding="utf-8") as writer:
                    writer.write(
                        "\n\n".join(
                            f"--- PDF PAGE {p['page']} ---\n"
                            + "\n".join(line["text"] for line in p["lines"])
                            for p in records
                        )
                    )
                    writer.flush()
                    os.fsync(writer.fileno())
            else:
                atomic_json(temporary, report)
            parts[kind], hashes[kind] = str(temporary), sha256(temporary)
        atomic_json(
            manifest_path,
            {"parts": parts, "hashes": hashes, "warnings": report["warnings"]},
        )
        update(
            state="publishing",
            stage="Publishing verified outputs",
            warnings=report["warnings"],
        )
        for kind, destination in job["outputs"].items():
            validate_job_paths(job, paths)
            publish(Path(parts[kind]), Path(destination))
        job = update(
            ready_outputs=True,
            published_hashes=hashes,
            output_bytes=Path(job["outputs"]["pdf"]).stat().st_size,
        )
        archive_job(db, paths, job_id, work)
        db.update(job_id, elapsed=previous_elapsed + time.perf_counter() - started)
    finally:
        stop.set()
        output_pool.shutdown(wait=True, cancel_futures=True)
        if processor is not None:
            processor.close()
        if doc is not None:
            doc.close()
        if db.get(job_id)["state"] == "completed":
            cleanup_work(work)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("job")
    parser.add_argument("--device", choices=["cpu", "gpu"], default="cpu")
    args = parser.parse_args()
    paths = Paths()
    db = Database(paths.data / "state.sqlite3")
    try:
        process_job(args.job, paths, args.device)
    except Cancelled as error:
        db.update(args.job, state="cancelled", stage="Cancelled", error=str(error))
    except InputChanged as error:
        db.update(
            args.job,
            state="superseded",
            stage="Waiting for changed input",
            error=str(error),
        )
    except Exception as error:
        from .engine import GPUError

        job = db.get(args.job)
        _log(paths, args.job, traceback.format_exc())
        from .resources import ResourcePressure, defer
        import errno

        pressure = error if isinstance(error, ResourcePressure) else None
        if (
            isinstance(error, MemoryError)
            or isinstance(error, OSError)
            and error.errno == errno.ENOMEM
        ):
            pressure = ResourcePressure(
                "ram", "Memory allocation failed; reducing parallelism"
            )
        elif isinstance(error, OSError) and error.errno == errno.ENOSPC:
            pressure = ResourcePressure("disk", "Disk full; waiting for free space")
        elif any(
            term in str(error).lower()
            for term in (
                "memory allocation failed",
                "failed to allocate memory",
                "cannot allocate memory",
                "std::bad_alloc",
                "out of memory",
            )
        ):
            pressure = ResourcePressure(
                "gpu" if isinstance(error, GPUError) else "ram", str(error)
            )
        elif job.get("resource_pressure"):
            pressure = ResourcePressure(
                job["resource_pressure"]["kind"], job["resource_pressure"]["message"]
            )
        if pressure:
            defer(db, args.job, pressure)
        elif isinstance(error, GPUError) and job["resources"]["device"] == "auto":
            db.update(
                args.job,
                state="queued",
                stage="GPU failed; queued on CPU",
                fallback_reason=str(error),
                force_cpu=True,
            )
        else:
            db.update(
                args.job,
                state="failed",
                failed_stage=job["state"],
                stage="Failed",
                error=f"{type(error).__name__}: {error}",
            )
        raise SystemExit(1)


if __name__ == "__main__":
    from .runtime import prefer_worker_oom

    prefer_worker_oom()
    main()
