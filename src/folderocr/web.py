from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile, File, Form, Body
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .config import Paths, Profile, Settings, NamingPreview
from .db import ACTIVE, TERMINAL
from .files import SUPPORTED, atomic_json, contained, fingerprint, publish
from .service import Service
from .resources import capacity

PACKAGE = Path(__file__).parent


def create_app(paths: Paths | None = None, background=True):
    paths = paths or Paths()
    service = Service(paths, enabled=background)
    preview_lock = asyncio.Semaphore(1)
    pdf_lock = threading.RLock()

    @asynccontextmanager
    async def lifespan(app):
        service.start()
        yield
        service.stop()

    app = FastAPI(title="PDF Folder OCR", version="0.6.1", lifespan=lifespan)
    app.state.service = service
    app.mount("/static", StaticFiles(directory=PACKAGE / "static"), name="static")
    templates = Jinja2Templates(directory=PACKAGE / "templates")

    @app.middleware("http")
    async def local_origin(request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
            if request.headers.get("sec-fetch-site") == "cross-site" or (
                origin and origin != expected
            ):
                return JSONResponse(
                    {"detail": "Use the dashboard's own origin for changes"},
                    status_code=403,
                )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return JSONResponse({"detail": str(error)}, status_code=422)

    def get_job(job_id):
        value = service.db.get(job_id)
        if not value:
            raise HTTPException(404, "Job not found")
        return value

    def original_source(job):
        for path in (
            job.get("archive"),
            str(
                paths.work / job["id"] / ("source" + Path(job["source"]).suffix.lower())
            ),
            job["source"],
        ):
            if path and Path(path).is_file():
                if Path(path).suffix.lower() == ".7z":
                    from .archives import extract

                    restored = contained(
                        paths.work,
                        job["id"] + "/review-source" + Path(job["relative"]).suffix,
                    )
                    if not restored.exists():
                        restored.parent.mkdir(parents=True, exist_ok=True)
                        with pdf_lock:
                            extract(Path(path), restored)
                    return restored
                return Path(path)
        raise HTTPException(404, "Source is not currently available")

    def page_record(job, number):
        if number < 1 or number > job["total_pages"]:
            raise HTTPException(404, "Page not found")
        checkpoint = paths.work / job["id"] / f"page-{number:06}.json"
        if checkpoint.exists():
            return json.loads(checkpoint.read_text(encoding="utf-8"))
        output = job.get("outputs", {}).get("json")
        if output and Path(output).exists():
            return json.loads(Path(output).read_text(encoding="utf-8"))["pages"][
                number - 1
            ]
        raise HTTPException(409, "This page has not finished processing")

    def open_source(job):
        import pymupdf as fitz

        source = original_source(job)
        if source.suffix.lower() == ".pdf":
            return fitz.open(source)
        normalized = paths.data / "previews" / (job["id"] + "-source.pdf")
        if not normalized.exists():
            from .pdf import image_to_pdf

            image_to_pdf(source, normalized, job["image_dpi"])
        return fitz.open(normalized)

    @app.get("/", response_class=HTMLResponse)
    @app.get("/history", response_class=HTMLResponse)
    @app.get("/settings", response_class=HTMLResponse)
    def index(request: Request):
        view = request.url.path.strip("/") or "home"
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "view": view,
                "nav_view": view,
            },
        )

    @app.get("/review/{job_id}", response_class=HTMLResponse)
    def review(request: Request, job_id: str):
        job = get_job(job_id)
        return templates.TemplateResponse(
            request=request,
            name="review.html",
            context={"job": job, "nav_view": "history"},
        )

    @app.get("/healthz")
    def health():
        value = service.health()
        return JSONResponse(value, status_code=200 if value["ok"] else 503)

    @app.get("/api/status")
    def status():
        return {
            "settings": service.db.settings().model_dump(),
            "profiles": service.db.profiles(),
            "paths": paths.public(),
            "health": service.health(),
            "metrics": service.metrics(),
            "capacity": capacity(),
        }

    @app.get("/api/jobs")
    def jobs(history: bool = False, limit: int = 100):
        return service.db.jobs(
            TERMINAL if history else ACTIVE, limit=max(1, min(limit, 1000))
        )

    @app.post("/api/jobs/clear")
    def clear_jobs(history: bool = False):
        try:
            with pdf_lock:
                return {"removed": service.clear_jobs(history)}
        except OSError as error:
            raise HTTPException(
                409, f"Cleanup failed; retry to finish: {error}"
            ) from error

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        return get_job(job_id)

    @app.post("/api/queue/pause")
    def pause_queue(paused: bool = Body(embed=True)):
        with service.queue_lock:
            settings = service.db.settings()
            settings.paused = paused
            service.db.save_settings(settings)
        return {"paused": paused}

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        with service.queue_lock:
            value = get_job(job_id)
            if value["state"] in {"publishing", "archiving"}:
                raise HTTPException(
                    409,
                    "Publishing/archiving must finish to protect the original; pause the queue instead",
                )
            if value["state"] in TERMINAL:
                raise HTTPException(409, "Job is already finished")
            changes = {"cancel_requested": True}
            if value["state"] == "queued":
                changes.update(state="cancelled", stage="Cancelled")
            return service.db.update(job_id, **changes)

    @app.post("/api/jobs/{job_id}/resume")
    def resume_resources(job_id: str):
        with service.queue_lock:
            value = get_job(job_id)
            if job_id in service.processes:
                raise HTTPException(409, "Worker is still stopping; try again shortly")
            waiting = (
                value.get("resource_paused")
                or value["stage"].startswith("Waiting")
                or value.get("retry_at", 0)
            )
            if value["state"] != "queued" or not waiting:
                raise HTTPException(
                    409, "Only resource-waiting or paused documents can be resumed"
                )
            return service.db.update(
                job_id,
                resources=service.db.settings().resources.model_dump(),
                minimum_free_mb=service.db.settings().minimum_free_mb,
                execution=None,
                resource_retries=0,
                resource_paused=False,
                resource_pressure=None,
                resource_adjustments={},
                ram_required_mb=0,
                disk_required_mb=0,
                retry_at=0,
                force_cpu=False,
                fallback_reason=None,
                stage="Queued to resume from checkpoints",
            )

    @app.post("/api/jobs/{job_id}/retry")
    async def retry(request: Request, job_id: str):
        body = await request.json() if await request.body() else {}
        with service.queue_lock:
            value = get_job(job_id)
            if value["state"] not in {"failed", "cancelled"}:
                raise HTTPException(409, "Only failed/cancelled jobs can be retried")
            if job_id in service.processes:
                raise HTTPException(409, "Worker is still stopping; try again shortly")
            source = Path(value["source"])
            if not value.get("source_hash") and (
                not source.exists() or fingerprint(source) != value["fingerprint"]
            ):
                raise HTTPException(
                    409, "Input changed; let the watcher ingest its new version"
                )
            if body:
                key = body.get("profile") or service.db.settings().default_profile
                profiles = service.db.profiles()
                if key not in profiles:
                    raise HTTPException(422, "Unknown profile")
                selected = Profile.model_validate(
                    body.get("profile_options") or profiles[key]
                ).model_dump()
                if selected != value["profile"] or key != value["profile_id"]:
                    if (
                        not source.exists()
                        or fingerprint(source) != value["fingerprint"]
                    ):
                        raise HTTPException(
                            409,
                            "Input changed or missing; cannot retry with different settings",
                        )
                    new = service.db.enqueue(
                        source,
                        value["relative"],
                        value["fingerprint"],
                        key,
                        reprocess=value.get("reprocess", False),
                        profile_snapshot=selected,
                        retry=True,
                    )
                    if not new:
                        raise HTTPException(
                            409, "That source is already being processed"
                        )
                    service.db.update(
                        job_id,
                        state="superseded",
                        stage="Retried with different settings",
                    )
                    return new
            return service.db.update(
                job_id,
                state="queued",
                stage="Queued for retry",
                error=None,
                cancel_requested=False,
                resources=service.db.settings().resources.model_dump(),
                force_cpu=False,
                fallback_reason=None,
                execution=None,
                resource_retries=0,
                resource_paused=False,
                resource_pressure=None,
                resource_adjustments={},
                retry_at=0,
                ram_required_mb=0,
                disk_required_mb=0,
                attempt=value["attempt"] + 1,
            )

    @app.post("/api/jobs/{job_id}/reprocess")
    async def reprocess(request: Request, job_id: str):
        body = await request.json()
        with service.queue_lock:
            value = get_job(job_id)
            if value["state"] != "completed":
                raise HTTPException(
                    409, "Reprocess uses a completed job's archived original"
                )
            source = Path(value["archive"])
            if not source.is_file():
                raise HTTPException(
                    409, "Archived original is missing; restore it before reprocessing"
                )
            new = service.db.enqueue(
                source,
                value["relative"],
                fingerprint(source),
                body.get("profile"),
                reprocess=True,
                profile_snapshot=body.get("profile_options"),
            )
            if not new:
                raise HTTPException(409, "That original is already being processed")
            return new

    @app.get("/api/jobs/{job_id}/log", response_class=Response)
    def log(job_id: str):
        get_job(job_id)
        path = paths.data / "logs" / f"{job_id}.log"
        text = (
            path.read_text(encoding="utf-8", errors="replace")[-200000:]
            if path.exists()
            else "No worker log yet."
        )
        return Response(text, media_type="text/plain")

    @app.get("/api/jobs/{job_id}/download/{kind}")
    def download(job_id: str, kind: str):
        value = get_job(job_id)
        if kind == "original":
            source = original_source(value)
        elif kind == "original-archive":
            source = Path(value.get("archive") or "")
            if value["state"] != "completed" or source.suffix.lower() != ".7z":
                raise HTTPException(404, "Original 7z archive is not available")
        elif kind in {"pdf", "text", "json"}:
            source = Path(value.get("outputs", {}).get(kind, "__not_available__"))
        else:
            raise HTTPException(404)
        if not source.is_file():
            raise HTTPException(404, "Output is not available")
        media = (
            "application/pdf"
            if kind == "pdf"
            else "application/json"
            if kind == "json"
            else "text/plain"
            if kind == "text"
            else None
        )
        return FileResponse(
            source,
            filename=source.name,
            media_type=media,
            content_disposition_type="inline" if kind == "pdf" else "attachment",
        )

    @app.get("/api/jobs/{job_id}/pages/{number}")
    def page(job_id: str, number: int):
        return page_record(get_job(job_id), number)

    @app.get("/api/jobs/{job_id}/pages/{number}/source.png")
    def source_image(job_id: str, number: int, dpi: int = 150):
        value = get_job(job_id)
        if number < 1 or number > value["total_pages"]:
            raise HTTPException(404)
        with pdf_lock, open_source(value) as doc:
            pix = doc[number - 1].get_pixmap(dpi=max(72, min(dpi, 300)))
            return Response(pix.tobytes("png"), media_type="image/png")

    @app.get("/api/settings")
    def settings():
        return service.db.settings().model_dump()

    @app.put("/api/settings")
    def save_settings(value: Settings):
        service.db.save_settings(value)
        return value.model_dump()

    @app.get("/api/profiles")
    def profiles():
        return service.db.profiles()

    @app.put("/api/profiles/{profile_id}")
    def save_profile(profile_id: str, value: Profile):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", profile_id):
            raise ValueError(
                "Use letters, numbers, dashes and underscores for a profile ID"
            )
        service.db.save_profile(profile_id, value)
        return value.model_dump()

    @app.delete("/api/profiles/{profile_id}")
    def delete_profile(profile_id: str):
        try:
            selected = service.db.delete_profile(profile_id)
        except KeyError as error:
            raise HTTPException(404, "Profile does not exist") from error
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return {"selected": selected, "profiles": service.db.profiles()}

    @app.post("/api/naming/preview")
    def naming_preview(value: NamingPreview):
        from .naming import context_for, destinations

        if Path(value.relative).suffix.lower() not in SUPPORTED:
            raise ValueError(
                "Sample input must have a supported PDF or image extension"
            )
        rules = {
            key: (
                getattr(value.overrides, key) or getattr(value.rules, key)
            ).model_dump()
            for key in ("ocr", "originals")
        }
        context = context_for(value.relative, value.profile_name, "0" * 32)
        return {
            "paths": destinations(
                rules, context, value.relative, paths.output, paths.originals
            ),
            "timestamp": context["timestamp"],
        }

    @app.get("/api/config/export")
    def export():
        return JSONResponse(
            service.db.export_config(),
            headers={
                "Content-Disposition": 'attachment; filename="folder-ocr-config.json"'
            },
        )

    @app.post("/api/config/import")
    async def import_config(request: Request):
        raw = await request.body()
        if len(raw) > 1024 * 1024:
            raise HTTPException(413, "Configuration is too large")
        service.db.import_config(json.loads(raw))
        return {"ok": True}

    @app.post("/api/upload")
    async def upload(
        files: list[UploadFile] = File(...),
        profile: str = Form(...),
        profile_options: str | None = Form(None),
    ):
        if profile not in service.db.profiles():
            raise HTTPException(422, "Unknown profile")
        snapshot = (
            Profile.model_validate_json(profile_options).model_dump()
            if profile_options is not None
            else None
        )
        settings = service.db.settings()
        accepted, errors = [], []
        for file in files:
            name = file.filename or ""
            if (
                not name
                or name in {".", ".."}
                or "/" in name
                or "\\" in name
                or name.startswith(".")
                or Path(name).suffix.lower() not in SUPPORTED
            ):
                errors.append(
                    {
                        "name": name,
                        "error": "Supported types: PDF, JPEG, PNG and TIFF; use a plain filename",
                    }
                )
                await file.close()
                continue
            token = uuid.uuid4().hex
            temporary = paths.data / "uploads" / (token + ".partial")
            receipt = temporary.with_suffix(".json")
            pending = None
            try:
                size = 0
                with temporary.open("xb") as writer:
                    while chunk := await file.read(1024 * 1024):
                        size += len(chunk)
                        if size > settings.max_upload_mb * 1048576:
                            raise ValueError("File exceeds configured upload limit")
                        writer.write(chunk)
                    writer.flush()
                    os.fsync(writer.fileno())
                if not size:
                    raise ValueError("Empty upload")
                target = contained(paths.input, name)
                if target.exists():
                    target = target.with_name(
                        target.stem + "__" + token[:8] + target.suffix
                    )
                atomic_json(
                    receipt,
                    {
                        "path": str(target),
                        "profile": profile,
                        "profile_snapshot": snapshot,
                    },
                )
                # Upload staging and input may be independent filesystems.
                pending = target.with_name("." + target.name + ".upload-" + token)
                import shutil

                await asyncio.to_thread(shutil.copyfile, temporary, pending)
                with pending.open("r+b") as stream:
                    os.fsync(stream.fileno())
                with service.queue_lock:
                    # The watcher must not claim an upload with the default profile.
                    if target.exists():
                        target = target.with_name(
                            target.stem + "__" + token[:8] + target.suffix
                        )
                        atomic_json(
                            receipt,
                            {
                                "path": str(target),
                                "profile": profile,
                                "profile_snapshot": snapshot,
                            },
                        )
                    publish(pending, target)
                    job = service.db.enqueue(
                        target,
                        str(target.relative_to(paths.input)),
                        fingerprint(target),
                        profile,
                        profile_snapshot=snapshot,
                    )
                if not job:
                    raise ValueError("Input already has an active job")
                accepted.append(job)
                receipt.unlink(missing_ok=True)
            except Exception as error:
                errors.append({"name": name, "error": str(error)})
            finally:
                if pending:
                    pending.unlink(missing_ok=True)
                temporary.unlink(missing_ok=True)
                await file.close()
        return {"jobs": accepted, "errors": errors}

    @app.get("/api/events")
    async def events(request: Request):
        async def generate():
            cursor = service.db.event_id()
            yield "event: refresh\ndata: {}\n\n"
            while not await request.is_disconnected():
                changes = await asyncio.to_thread(service.db.events, cursor)
                if changes:
                    cursor = changes[-1]["id"]
                    yield f"id: {cursor}\nevent: refresh\ndata: {{}}\n\n"
                else:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def render_preview(job_id, number, profile_data):
        import pymupdf as fitz
        from .pdf import (
            native_lines,
            optimize_images,
            output_page,
            raster_for_ocr,
        )

        profile = Profile.model_validate(profile_data)
        job = get_job(job_id)
        token = uuid.uuid4().hex
        folder = paths.data / "previews" / token
        folder.mkdir()
        (folder / "job-id").write_text(job_id)
        with open_source(job) as source:
            if not 1 <= number <= len(source):
                raise ValueError("Page not found")
            page = source[number - 1]
            page.remove_rotation()
            angle = 0.0
            if profile.deskew != "off":
                working, _, angle = raster_for_ocr(
                    page,
                    profile,
                    profile.existing_text != "rebuild"
                    and bool(native_lines(page, include_hidden=True)),
                )
                # OCR-only view shows the working image without changing PDF output.
                if profile.deskew == "ocr":
                    import cv2

                    cv2.imwrite(str(folder / "working.png"), working)
            record = {"deskew_angle": angle, "added_lines": []}
            out = output_page(source, number - 1, record, profile)
            out.save(folder / "before-optimize.pdf")
            out.close()
            optimize_images(
                folder / "before-optimize.pdf", folder / "preview.pdf", profile
            )
            with fitz.open(folder / "preview.pdf") as final:
                final[0].get_pixmap(dpi=150).save(folder / "after.png")
            page.get_pixmap(dpi=150).save(folder / "before.png")
        return {
            "token": token,
            "before": f"/api/previews/{token}/before.png",
            "after": f"/api/previews/{token}/after.png",
            "working": f"/api/previews/{token}/working.png"
            if (folder / "working.png").exists()
            else None,
            "pdf": f"/api/previews/{token}/preview.pdf",
            "angle": angle,
            "bytes": (folder / "preview.pdf").stat().st_size,
            "scope": "Selected page only; not an estimate of full-document size",
        }

    @app.post("/api/jobs/{job_id}/preview")
    async def preview(request: Request, job_id: str):
        value = await request.json()
        get_job(job_id)
        if preview_lock.locked():
            raise HTTPException(409, "Another preview is currently running")
        async with preview_lock:

            def guarded():
                with pdf_lock:
                    return render_preview(
                        job_id, int(value.get("page", 1)), value["profile"]
                    )

            return await asyncio.to_thread(guarded)

    @app.get("/api/previews/{token}/{name}")
    def preview_file(token: str, name: str):
        if not re.fullmatch("[a-f0-9]{32}", token) or name not in {
            "before.png",
            "after.png",
            "working.png",
            "preview.pdf",
        }:
            raise HTTPException(404)
        path = paths.data / "previews" / token / name
        if not path.exists():
            raise HTTPException(404)
        return FileResponse(path)

    return app
