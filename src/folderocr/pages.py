"""Process pages independently, keeping one OCR engine per child process."""

from multiprocessing.util import Finalize
import time

from .config import Profile, Resources
from .parallel import worker_slot

_processor = None


class PageProcessor:
    def __init__(
        self,
        source,
        profile,
        resources,
        paths,
        device,
        engine_factory=None,
        job_id=None,
    ):
        import pymupdf as fitz

        self.doc = fitz.open(source)
        self.profile = Profile.model_validate(profile)
        self.resources = Resources.model_validate(resources)
        self.paths, self.device, self.engine_factory = paths, device, engine_factory
        self.job_id = job_id
        self.engine = None

    def close(self):
        if self.engine is not None and hasattr(self.engine, "close"):
            self.engine.close()
        self.doc.close()

    def process(self, item):
        number, angle = item
        with worker_slot(
            self.paths.data if self.job_id else None,
            "ocr",
            self.resources.ocr_workers,
            self.job_id,
        ):
            return self._process(number, angle)

    def _process(self, number, angle):
        from .pdf import affine, native_lines, raster_for_ocr, rotation_transform
        from .sparse_ocr import retry_sparse_page

        timer = time.perf_counter()
        profile, page = self.profile, self.doc[number - 1]
        page.remove_rotation()
        existing = native_lines(page, include_hidden=True)
        warnings = []
        if profile.existing_text == "replace" and any(
            line["origin"] == "existing_ocr" for line in existing
        ):
            warnings.append(
                f"Page {number}: retained interleaved hidden text to preserve native text positioning"
            )
        skip = profile.existing_text == "skip" and bool(page.get_text().strip())
        if profile.existing_text != "rebuild" and existing and not page.get_images():
            skip = True
        if profile.existing_text == "rebuild":
            existing = []
        ocr_lines, ocr_seconds, render_seconds, initialization = [], 0.0, 0.0, 0.0
        metadata = {"device": "not-needed", "models": {}}
        if not skip:
            begin = time.perf_counter()
            # Reuse preflight's angle: final PDF geometry has already settled.
            working = profile.model_copy(update={"deskew_angle": angle})
            from .resources import require_memory, page_memory_mb

            require_memory(
                page_memory_mb(page.rect.width, page.rect.height, profile.ocr_dpi),
                self.resources,
            )
            image, inverse, _ = raster_for_ocr(page, working, bool(existing))
            render_seconds = time.perf_counter() - begin
            if self.engine is None:
                from .engine import Engine
                from .gpu import GPUClient

                begin = time.perf_counter()
                self.engine = (
                    self.engine_factory(
                        profile, self.resources, self.paths.models, self.device
                    )
                    if self.engine_factory
                    else GPUClient(profile, self.resources, self.paths)
                    if self.device == "gpu"
                    else Engine(profile, self.resources, self.paths.models, "cpu")
                )
                initialization = time.perf_counter() - begin
            begin = time.perf_counter()
            ocr_lines = self.engine.recognize(image)
            if not existing and not ocr_lines:
                ocr_lines, inverse = retry_sparse_page(
                    page, image, inverse, profile, self.resources, self.engine
                )
            ocr_seconds = time.perf_counter() - begin
            metadata = self.engine.metadata
            for line in ocr_lines:
                if line.get("warning"):
                    warnings.append(f"Page {number}: {line['warning']}")
                line["quad"] = affine(line["quad"], inverse)
        if not existing and not ocr_lines:
            warnings.append(f"Page {number}: no text recognized")
        matrix, size = rotation_transform(
            page.rect.width,
            page.rect.height,
            angle if profile.deskew == "output" else 0,
        )
        lines = existing + ocr_lines
        for line in lines:
            line["source_quad"] = line["quad"]
            line["quad"] = affine(line["quad"], matrix)
        return {
            "page": number,
            "source_size_pt": [page.rect.width, page.rect.height],
            "size_pt": list(size),
            "deskew_angle": angle,
            "source_to_output": matrix.tolist(),
            "lines": lines,
            "added_lines": ocr_lines,
            "ocr_seconds": ocr_seconds,
            "render_seconds": render_seconds,
            "device": metadata,
            "skipped_existing_text": skip,
            "line_count": len(lines),
            "characters": sum(len(line["text"]) for line in lines),
            "processing_seconds": time.perf_counter() - timer,
            "model_initialization_seconds": initialization,
            "warnings": warnings,
        }


def initialize(*args):
    global _processor
    _processor = PageProcessor(*args)
    Finalize(_processor, _processor.close, exitpriority=10)


def process(item):
    return _processor.process(item)
