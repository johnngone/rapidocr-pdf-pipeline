# RapidOCR PDF Pipeline

<img src="src/folderocr/static/logo.svg" alt="RapidOCR PDF Pipeline logo" width="80" height="80">

Drop PDFs or images into a folder, receive searchable PDFs and extraction sidecars, and archive the unchanged originals after successful verification. Everything runs locally in one container, with a small desktop/mobile dashboard.

**Status:** initial release. CPU execution is covered by automated tests. The isolated CUDA runtime is experimental until validated on the intended GPU. Start with copies in separate test folders.

## Run

Use Linux amd64 with Docker. Download `compose.yaml` from a [release](https://github.com/johnngone/rapidocr-pdf-pipeline/releases), create the four `folders` subdirectories, and ensure the configured UID/GID can write to each. The data folder must be on local storage for SQLite WAL; input and output may be separate mounts.

```sh
mkdir -p folders/input folders/output folders/originals folders/data
docker compose up -d
```

Open `http://localhost:8080`. Drop files in `folders/input` or upload multiple files from the dashboard. Subdirectories are preserved in output and originals. The default waits for five unchanged seconds before queuing a folder drop.

```sh
docker pull ghcr.io/johnngone/rapidocr-pdf-pipeline:0.2.10
```

| Mount | Purpose |
| --- | --- |
| `/input` | Watched PDFs, JPEG, PNG and multipage TIFF |
| `/output` | Searchable `.pdf`, UTF-8 `.txt`, coordinate `.json` |
| `/originals` | Hash-verified originals named `name.original.ext` after success |
| `/data` | SQLite, profiles, logs, page checkpoints, previews and upload staging |

Mount four distinct, non-nested folders. Startup checks report permissions, database, model availability, free disk space and GPU execution. Folder permissions are not recursively changed. `PUID`, `PGID`, `TZ` and `UMASK` configure container identity, timezone and new-file permissions. A Docker `user:` override is also supported when all folders are writable.

The dashboard has no login and is intended for a trusted LAN. All scripts, styles, fonts and OCR models are local. It never uploads documents to an external service. Runtime settings exports and sidecars can contain your document names and configuration; treat those as private data.

## Unraid and NVIDIA

Import `unraid/rapidocr-pdf-pipeline.xml` using Unraid's Docker template mechanism. Select all four folders and the port. The default template starts on CPU without NVIDIA support.

For optional GPU access, install/configure the host's NVIDIA Driver plugin, enable Advanced View, add `--runtime=nvidia` under Extra Parameters, and set `NVIDIA_VISIBLE_DEVICES` to `all` or the chosen GPU UUID. Standard Docker uses NVIDIA Container Toolkit with `--gpus all` and the visibility variable. OCR execution settings remain in the dashboard.

The image includes CPU ONNX Runtime 1.32.0 and a separate OCR-only environment using ONNX Runtime GPU 1.20.2, CUDA 12.4 runtime libraries and cuDNN 9.10.2.21. The originally proposed 1.20.1 GPU wheel is unavailable on PyPI; the available patch release is pinned instead. They never import competing CPU/GPU ONNX packages into one interpreter. NVIDIA's [cuDNN compatibility matrix](https://docs.nvidia.com/deeplearning/cudnn/backend/v9.10.2/reference/support-matrix.html) lists support for SM 6.x with CUDA 12.4; the host driver must meet that matrix. This is compatibility evidence, not a hardware acceptance result.

Auto uses GPU after a model self-test; any CPU fallback is shown on the job. Explicit GPU mode fails with a diagnostic when CUDA cannot run. Requested settings, actual session providers and model checksums are saved in the coordinate sidecar. The ONNX arena budget is not a hard limit on total VRAM. Resource limits are snapshotted per job; newly lowered concurrency takes effect as existing workers finish.

## Profiles and image processing

Small Standard is the default: Small OCR at 300 DPI, orientation classification, confidence 0.5, original image streams and resolution preserved. Small Detailed and Medium Detailed increase detection resolution. Compact Grayscale uses 8-bit grayscale, a maximum of 300 DPI, and JPEG quality 90. Home contains the upload area, profile selector and OCR/image controls. Edits apply to uploads without saving; save the selected profile or enter a name to create another. Selecting a profile also selects it for folder drops. Queue and resource controls are global in Settings. Profiles can be exported as JSON. SQLite remains authoritative.

Image preservation, image conversion, codec and deskew are separate controls. Lossless optimization changes structure/encoding while preserving decoded pixels. Custom exposes RGB, 8-bit/16-shade grayscale, 16/256-color palettes, bilevel threshold/dithering, JPEG quality/subsampling, Flate, Group 4 and downsampling without upsampling. Reduced bit depth and resolution change the image even with a lossless codec. Unsupported embedded image masks produce a clear error instead of silently flattening a page.

Existing-text policies are replace invisible OCR, skip text-containing pages, or explicitly rebuild pages as images. Replacement filters PDF content streams, including forms, while retaining visible native text and vectors. Rare hidden runs interleaved with visible text are retained if needed to preserve positioning and reported as warnings. Rebuild deliberately rasterizes native content.

Deskew can affect only the OCR working image or the output page too. Automatic estimation is limited to Â±5Â°; manual overrides support previews. Output deskew expands the canvas. OCR runs on original-quality input before output compression. Geometry, source/output quadrilaterals and affine transforms are recorded in PDF points, with a top-left origin.

Review shows source and positioned text with page navigation, zoom, rotation, boxes and overlay. Mobile has a source/text toggle. A selected-page before/after preview applies a saved profile without queuing the document or moving its original. Compression preview sizes apply only to that page.

## Recovery and operation

The watcher receives filesystem events and reconciles recursively at startup and periodically. Temporary/hidden files and symlinks are ignored. Completed uploads join the same queue. Settings and profiles are frozen at enqueue; later changes apply to new jobs.

Each worker snapshots and hash-verifies its source. Valid page checkpoints survive restart, cancellation and retry. Outputs are validated, staged, and atomically published without overwriting existing files. A document's three output files are published individually; a publication manifest lets recovery finish an interrupted set. Completion is recorded only after the original has been copied/moved and hash-verified. An archive failure retains the input and retry resumes finalization without OCR.

Failed unchanged files remain in input and are not retried automatically. Correct the failure and use Retry, or change the input. Reprocess uses an archived original and reserves a new output version. Queue pause does not interrupt active work; cancel stops its worker. Cancellation is disabled during publishing/archiving to protect finalization.

History and per-job logs retain warnings/errors. Pages without recognized text warn rather than fail. ETA appears after three completed pages and is approximate. CPU metrics cover the application process tree; GPU metrics cover the visible devices. Free-space checks are conservative preflight checks, not a reservation of disk space.

Back up `/data` with the app stopped, plus output/originals as appropriate. JSON configuration export excludes job history. Page JSON checkpoints and worker logs remain in data after completion; large successful work PDFs are removed. Preview files expire after 24 hours, with hourly cleanup. Do not run two application instances against one data folder.

## Development and validation

Python 3.12+ is required. Create a virtual environment, then:

```sh
python -m pip install -r requirements/cpu.txt -r requirements/test.txt
python -m pip install --no-deps -e .
python tools/prepare_models.py
python -m pytest -q --basetemp artifacts/pytest
python -m playwright install chromium
python tools/browser_check.py
folder-ocr --root .runtime --models .models
```

`tools/validate_manuals.py` accepts arbitrary local PDF paths and runs complete OCR/archive, source hash, per-page pixel and independent PDFium extraction checks in an isolated `artifacts` folder. Never add private samples or reports to Git. Optional `OCR_BROWSER` selects an already-installed Chromium browser for local UI checks.

CI caches checksum-verified model downloads and cancels superseded branch runs. Docker layers separate runtime requirements from application/version changes so cached dependencies and models can be reused. The first build after a layer-layout change populates the new cache.

CI runs synthetic tests, actual CPU OCR, browser acceptance, a Linux container build, and an offline CPU upload/OCR/archive smoke test. Physical GPU acceptance and external PDF viewer behavior still require target-machine testing. Tests do not establish recognition accuracy on every drawing or guarantee language-model retrieval quality.

## Releases and privacy

Release tags use semantic versions, for example `v0.2.10`. Update the package version, `__version__`, UI version, Compose/Unraid tags and release notes together. Push a new version tag only after review. The release workflow gates publishing on tests and the CPU container check, then publishes to GHCR and creates a GitHub release with Compose, Unraid, image digest and asset checksums. Exact version tags are not intentionally overwritten; minor and `latest` tags track newer releases. Pin the published digest for immutable deployments. Image attestations include an SBOM and minimal build provenance.

For a first GHCR publication, GitHub may require setting the package visibility to **Public** to allow anonymous pulls. The workflow uses GitHub's short-lived token; no registry secret belongs in the repository. Source builds use `docker build -t rapidocr-pdf-pipeline .`.

Before every public commit, inspect `git diff --cached`, run `python tools/privacy_check.py --staged`, and review commit identity. The audit rejects email addresses, common private path patterns, credentials and document/runtime artifacts. Additional private strings can be provided in memory through `PRIVACY_FORBIDDEN` as a JSON array. `.dockerignore` uses an allowlist; `.gitignore` excludes documents, models, logs, databases and local acceptance artifacts. Automated scans supplement manual review; do not store private data in source comments or fixture names.

PDF/A certification, Office conversion, other OCR engines, regional retry heuristics and automatic RAG indexing are deferred. Text/coordinate sidecars provide a basis for later indexing.

AGPL-3.0-or-later; see `LICENSE` and `THIRD_PARTY_NOTICES.md`.
