# RapidOCR PDF Pipeline

<img src="src/folderocr/static/logo.svg" alt="RapidOCR PDF Pipeline logo" width="80" height="80">

Drop PDFs or images into a folder, receive searchable PDFs and extraction sidecars, and archive the unchanged originals after successful verification. Everything runs locally in one container, with a small desktop/mobile dashboard.

> [!WARNING]
> **Deprecated — end of life: 2027-01-01.**
> This project is no longer maintained. No further features, bug fixes, dependency updates, or security releases will be provided.
> [DecypherPDF](https://github.com/johnngone/DecypherPDF) is its successor.
> The v0.7.0 image and release assets remain available for existing installations, but there is no in-place upgrade or automatic data migration.

## Successor

Use [DecypherPDF](https://github.com/johnngone/DecypherPDF). It is a separate application built from this project's processing engine. Use a new set of folders and a separate database; do not point it at an existing RapidOCR PDF Pipeline `/data` directory.

- **Docker Compose:** use the `compose.yaml` from the current DecypherPDF release and its `ghcr.io/johnngone/decypherpdf` image.
- **Unraid:** import `decypherpdf.xml` from the current DecypherPDF release.

See the DecypherPDF README and release downloads for installation and upgrade instructions.

**Legacy status:** v0.7.0 is the final release. The sections below are retained for existing installations.

## Legacy installation (v0.7.0)

These instructions are for existing RapidOCR PDF Pipeline installations only.

Use Linux amd64 with Docker. Download `compose.yaml` from the final [v0.7.0 release](https://github.com/johnngone/rapidocr-pdf-pipeline/releases/tag/v0.7.0), create the four `folders` subdirectories, and ensure the configured UID/GID can write to each. The data folder must be on local storage for SQLite WAL; input and output may be separate mounts.

```sh
mkdir -p folders/input folders/output folders/originals folders/data
docker compose up -d
```

Open `http://localhost:8080`. Drop files in `folders/input` or upload multiple files from the dashboard. Subdirectories are preserved in output and originals. The default waits for five unchanged seconds before queuing a folder drop.

```sh
docker pull ghcr.io/johnngone/rapidocr-pdf-pipeline:0.7.0
```

| Mount | Purpose |
| --- | --- |
| `/input` | Watched PDFs, JPEG, PNG and multipage TIFF |
| `/output` | Searchable `.pdf`, UTF-8 `.txt`, coordinate `.json` |
| `/originals` | Hash-verified originals named `name.original.ext` after success |
| `/data` | SQLite, profiles, logs, page checkpoints, previews and upload staging |

Mount four distinct, non-nested folders. Startup checks report permissions, database, model availability, free disk space and GPU execution. Folder permissions are not recursively changed. `PUID`, `PGID`, `TZ` and `UMASK` configure container identity, timezone and new-file permissions. The default `UMASK=0002` allows members of the configured group to modify new files (normally mode `664`) and directories (normally `775`). Set `UMASK=0022` for owner-only writes. A Docker `user:` override is also supported when all folders are writable.

The dashboard has no login and is intended for a trusted LAN. All scripts, styles, fonts and OCR models are local. It never uploads documents to an external service. Runtime settings exports and sidecars can contain your document names and configuration; treat those as private data.

## Unraid and NVIDIA

Import `unraid/rapidocr-pdf-pipeline.xml` using Unraid's Docker template mechanism. Select all four folders and the port. The default template starts on CPU without NVIDIA support.

For optional GPU access, install/configure the host's NVIDIA Driver plugin, enable Advanced View, add `--runtime=nvidia` under Extra Parameters, and set `NVIDIA_VISIBLE_DEVICES` to `all` or the chosen GPU UUID. Standard Docker uses NVIDIA Container Toolkit with `--gpus all` and the visibility variable. OCR execution settings remain in the dashboard.

The image includes CPU ONNX Runtime 1.32.0 and a separate OCR-only environment using ONNX Runtime GPU 1.20.2, CUDA 12.4 runtime libraries and cuDNN 9.10.2.21. The originally proposed 1.20.1 GPU wheel is unavailable on PyPI; the available patch release is pinned instead. They never import competing CPU/GPU ONNX packages into one interpreter. NVIDIA's [cuDNN compatibility matrix](https://docs.nvidia.com/deeplearning/cudnn/backend/v9.10.2/reference/support-matrix.html) lists support for SM 6.x with CUDA 12.4; the host driver must meet that matrix. This is compatibility evidence, not a hardware acceptance result.

Auto uses GPU after a model self-test; any CPU fallback is shown on the job. Explicit GPU mode fails with a diagnostic when CUDA cannot run. Requested settings, actual session providers and model checksums are saved in the coordinate sidecar. Pre-Volta CUDA devices use the tested DEFAULT convolution selection to avoid slow heuristic plan selection; newer devices retain HEURISTIC. The selected algorithm is recorded in runtime details. During OCR, the displayed OCR page rate excludes preflight and counts only pages processed in the current attempt. The ONNX arena budget is not a hard limit on total VRAM. Resource limits are snapshotted per job; newly lowered concurrency takes effect as existing workers finish.

## Profiles and image processing

Small Standard is the default: Small OCR at 300 DPI, orientation classification, confidence 0.5, original image streams and resolution preserved. Small Detailed and Medium Detailed increase detection resolution. Compact Grayscale uses 8-bit grayscale, a maximum of 300 DPI, and JPEG quality 90. Home contains the upload area, profile selector and OCR/image controls. Edits apply to uploads without saving. Save the selected profile or enter a name to create another.

**Settings → Queue → Folder OCR profile** controls files dropped into the watched input folder. Choose **Match dashboard profile** to use the saved profile selected on Home, or choose a separate saved profile. Deleting that separate profile restores **Match dashboard profile** for future folder drops. Existing jobs keep the profile they were queued with. Settings and profiles can be exported together as JSON.

JPEG imports with supported EXIF rotations or mirroring keep their original encoded image. The PDF applies the orientation to image placement so the displayed scan and searchable text line up. Preserve keeps the encoded JPEG in the output, and custom image settings can still convert it.

Image preservation, image conversion, codec and deskew are separate controls. Lossless optimization changes structure/encoding while preserving decoded pixels. Custom exposes RGB, 8-bit/16-shade grayscale, 16/256-color palettes, bilevel threshold/dithering, JPEG quality/subsampling, lossy JPEG 2000 with an adjustable compression ratio, Flate, Group 4 and downsampling without upsampling. Reduced bit depth and resolution change the image even with a lossless codec. Pages containing unsupported embedded image masks keep their original image streams and continue through OCR. Their compression is skipped; shared images needed by those pages are preserved too. Page-specific notes appear in the dashboard, the output PDF Subject property, and the JSON sidecar when enabled. No flattening is applied unless Rebuild pages was explicitly selected.

Line-orientation classification uses a central crop of long lines, following RapidOCR's upstream correction for the bundled v2 classifier. Recognition still receives each complete line. This prevents excessive horizontal squeezing from triggering false upside-down decisions without adding another inference pass.

When a flipped line is unusually short for its detected box, nearby prose can trigger a comparison of both readings of that line. An unresolved fragment keeps the existing stretch cap in the searchable layer. A final text-layer check reports incomplete or reversed prose in job warnings and the enabled JSON sidecar.

On a page with zero recognized lines and no retained text, OCR can retry an isolated heading crop. It can rerender that crop at up to 600 DPI when the source scan has enough detail. For small print on pages that already return text, use **Small Detailed** or **Medium Detailed** to give the detector more detail.

Final PDF saving combines page content into compressed streams and compresses embedded fonts to keep the OCR layer small. This lossless step applies to every profile and retains image streams, text placement, and page graphics.

For color scans, start with **Custom > RGB > JPEG** at a maximum of 300 DPI. Lower JPEG quality means stronger compression. **JPEG 2000 (lossy)** exposes a separate ratio from 1 to 200: higher means stronger compression and potentially less detail. The ratio refers to uncompressed image samples, not a promised PDF-size reduction. JPEG quality/subsampling do not apply to JPEG 2000; unrelated controls are disabled. Docker builds verify JPEG 2000 encoder availability, and preflight checks encoder availability and image structures before OCR. Output compression then runs concurrently with OCR, using the original-quality source for recognition and compressing images only once. Both must succeed before publishing. DPI checks read PDF placement operators without decoding image pixels; job details include separate image-structure and page-preparation timings.

**16-shade grayscale + JPEG 2000** uses OpenJPEG to write a native 4-bit channel. At the same ratio, it targets roughly half the bytes of 8-bit grayscale for the same number of pixels. For a similar size target to 8-bit ratio 100, start with 4-bit ratio 50. Standard JPEG stores 16-shade grayscale in an 8-bit channel. Palettes expand to RGB with either JPEG codec and can gain additional colors during lossy encoding. Auto still uses Flate for color and grayscale, or Group 4 for bilevel images. Existing image layers, including 1-bit detail, are preserved when supported; lower-resolution backgrounds are not upsampled to the DPI ceiling.

Run `python tools/compression_benchmark.py SOURCE.pdf artifacts/compression-comparison` for a local comparison without OCR. It compares six distributed pages, records size, encoding time and pixel similarity, and produces full-document candidates for the smallest tested RGB JPEG, reduced-color, and RGB JPEG 2000 settings, plus JPEG 2000 ratio 120 as a less aggressive reference. Open the generated `index.html` to compare previews and detail crops. PSNR is not a legibility test; review fine lines before selecting aggressive compression. Reports and source documents stay in ignored artifacts. Add `--rebuild` to compare a source with unsupported masks: every page is rendered at 300 DPI first, which preserves visible masking but rasterizes native text and vectors. The exported profile selects Rebuild pages for that comparison.

For mixed scanned/digital pages, OCR renders an isolated temporary page with native PDF text painting suppressed. The scan, vector graphics, annotations, and text clipping remain available to the renderer; broad white masks are never painted over native-text bounds. This reveals scanned print behind separate PDF-text watermarks while keeping visible native text and watermarks unchanged in the final PDF. Existing invisible OCR remains invisible in the working copy and follows the selected replacement policy in the final PDF. Watermarks already flattened into image pixels are unaffected.

Existing-text policies are replace invisible OCR, skip text-containing pages, or explicitly rebuild pages as images. Replacement filters PDF content streams, including forms, while retaining visible native text and vectors. Rare hidden runs interleaved with visible text are retained if needed to preserve positioning and reported as warnings. Rebuild deliberately rasterizes native content.

Deskew can affect only the OCR working image or the output page too. Automatic estimation is limited to +/-5 degrees; manual overrides support previews. Output deskew expands the canvas. OCR reads original-quality input independently of output compression. Geometry, source/output quadrilaterals and affine transforms are recorded in PDF points, with a top-left origin.

Open Review from History to compare source and positioned text using the main browser scrollbar, with source and text side by side. Pages load as you scroll; the page field jumps directly to a page. Zoom, rotation, boxes and overlay apply across loaded pages. Mobile has a source/text toggle. A selected-page before/after preview applies a saved profile without queuing the document or moving its original. Compression preview sizes apply only to that page.

## Workers and resources

Global Resources in Settings includes editable **OCR workers**, **Compression workers**, **CPU threads per OCR worker**, and **Concurrent documents** controls. New installations use Auto resource management with three CPU threads per OCR worker and one concurrent document. Auto sizes worker counts from available capacity; select Manual worker limits to use the editable OCR/compression counts as ceilings. OCR uses persistent child processes that take the next unfinished page. Finished pages are checkpointed independently and final text is placed in page order, even when recognition finishes out of order. Review can open the pages that are already complete.

After preflight, compression workers encode unique embedded images while OCR workers recognize pages from the original-quality source. Shared images remain shared and images are encoded only once. Independent OCR checkpoints and a completed compressed base are reused after interruption. Publication waits for both branches and final verification; a late encoding failure retains completed OCR so retry does not repeat recognition. The dashboard shows both OCR and compression progress.

Worker activity is limited across documents using crash-released OS locks under `/data/worker-slots`. The lowest admitted execution limit applies; settings changes affect newly queued jobs. Concurrent documents still limits document coordinators. CPU inference demand can approach OCR workers multiplied by CPU threads, plus compression work. Each OCR process loads separate models; GPU workers also load separate GPU sessions and their memory-arena setting is per session, not a total VRAM cap. Higher settings can increase memory use and reduce speed.

## File Management

In **Settings > File Management**, configure separate rules for **OCR outputs**
and **Originals**. Each rule has a Destination dropdown (**Output** or
**Originals**), a Subfolder template and a Filename template. The destination
names refer to the Docker mounts, not arbitrary host paths.
Under OCR outputs, uncheck **Save text (.txt)** or **Save coordinates and metadata (.json)** to omit those sidecars. Both are enabled by default. These choices follow global rules and profile overrides and are frozen when queued. PDF search and dashboard review remain available without sidecars. Both rules can use
the same mount; keep their filenames distinct.

On **Home**, File Management initially shows only **Override global settings**.
Check it to reveal the two rule groups and customize their values. Uncheck it to
inherit both global rules. Existing profiles with only one overridden group
retain inheritance for the other group until its fields are edited.
Save Current updates the profile,
and Save New creates another. Unsaved edits apply to dashboard uploads;
folder drops use the saved selected profile. Queue/resource settings stay global.

Defaults retain the existing behavior:

| Rule | Destination | Subfolder | Filename, without extension |
| --- | --- | --- | --- |
| OCR outputs | Output | `{relative_dir}` | `{name}` |
| Originals | Originals | `{relative_dir}` | `{name}.original` |

For `section/manual.pdf`, these produce `/output/section/manual.pdf`, matching
`.txt` and `.json` sidecars, and `/originals/section/manual.original.pdf`.
Extensions are added automatically: PDF inputs retain their PDF extension case,
image inputs become `.pdf`, and archived originals keep their input extension.
Sidecars always share the OCR PDF's destination and base name.

To put originals beside the OCR outputs, choose **Output** for Originals and set
its Filename to `original_{date}_{name}`. For a job queued on 2026-11-30 this
produces `/output/section/original_2026-11-30_manual.pdf`. To organize by month,
use Subfolder `{date:%Y}/{date:%m}/{relative_dir}`. Leave Subfolder blank to
flatten input subdirectories. Prefixes and suffixes are just literal text:
`OCR_{name}`, `{name}_searchable`, or `{name}.original`.

| Token | Meaning / default format |
| --- | --- |
| `{name}` | Logical input filename without its final extension |
| `{profile}` | Selected profile name |
| `{date}` | Queue date: `YYYY-MM-DD` |
| `{time}` | Queue time: `HH-MM-SS` |
| `{datetime}` | Queue timestamp: `YYYY-MM-DD_HH-MM-SS` |
| `{job_id}` | Full unique job identifier |
| `{relative_dir}` | Input subdirectories; Subfolder templates only |

Date/time tokens accept a format, for example
`original_{datetime:%Y%m%d_%H%M%S}_{name}`. Supported directives are `%Y` (year),
`%y` (short year), `%m` (month), `%d` (day), `%H` (hour), `%M` (minute), `%S`
(second), `%f` (microsecond), `%z` (UTC offset), and `%%` (percent).
Use `{{` and `}}` for literal braces. Formatting follows the container's `TZ`
at enqueue; set it before queuing documents. Templates do not execute commands
or expressions. There is no need to add `.pdf`, `.txt` or `.json` to a template.

Each box includes hover explanations and **Template help**, with the **Sample input
path** preview at the top when expanded. The preview uses draft rules and the current time; its job ID is
a placeholder. It writes no files and runs no OCR. It shows paths before any
collision suffix. Invalid tokens, unsafe paths and an original/PDF targeting
the same file are reported there. Input-name and profile tokens replace
filesystem-invalid characters with underscores. Literal template text must
already be a valid portable name; use hyphens instead of colons in times.

Jobs snapshot effective rules, profile name and timestamp at enqueue. Settings
changes, midnight, retries and restarts do not change that job's destinations.
Paths are reserved together before OCR; collisions add `__<short-job-id>` before
the extension, with a full-ID fallback. Files are never overwritten. Archive
verification must succeed before removing the unchanged input. Reprocessing
uses the stored archive and creates new outputs without moving that archive.
Existing reserved jobs retain their paths. These rules do not rename previously completed files.

The settings/profile APIs and JSON configuration export include a `files`
object with `ocr` and `originals` groups. Each global group contains
`destination` (`output` or `originals`), `subfolder`, and `filename`; a profile
group is `null` to inherit, or a complete rule. `POST /api/naming/preview`
accepts `rules`, optional `overrides`, `relative`, and `profile_name`, returning
`paths` for `pdf`, `text`, `json`, and `original`, plus the preview `timestamp`.

## Recovery and operation

The watcher receives filesystem events and reconciles recursively at startup and periodically. Temporary/hidden files and symlinks are ignored. Completed uploads join the same queue. Upload publication and admission are synchronized with the watcher so the selected profile is retained. Uploading does not restart or modify active jobs. Settings and profiles are frozen at enqueue; later changes apply to new jobs.

Before OCR, preflight checks destination writes and atomic publication, available disk space, image structures and encoder availability, every page at OCR resolution, deskew/output geometry, and text-layer fonts. Unsupported transparency/masks cause page-specific compression fallback to the source images rather than document failure. OCR and compression then run concurrently, followed by output rendering and text verification before publication. Destination checks run again on retry. Later disk, device, inference or encoding failures can still occur; originals and completed OCR checkpoints remain protected.

Each document coordinator snapshots and hash-verifies its source. Valid page checkpoints, including pages with zero recognized lines, survive restart, cancellation, retry, and this upgrade. Reprocessing creates fresh page results. Outputs are validated, staged, and atomically published without overwriting existing files. A publication manifest lets recovery finish an interrupted set. Completion is recorded only after the original has been copied/moved and hash-verified. An archive failure retains the input and retry resumes finalization without OCR.

Cancellation stops child processes; retries validate the compressed base and completed-page checkpoints before reuse. Old checkpoint formats are regenerated.

Failed unchanged files remain in input and are not retried automatically. Correct the failure and use Retry, or change the input. Reprocess uses an archived original and reserves a new output version. Queue pause does not interrupt active work; cancel stops its worker. Cancellation is disabled during publishing/archiving to protect finalization.

History and per-job logs retain warnings/errors. Pages without recognized text warn rather than fail. ETA appears after three completed pages and is approximate. CPU metrics cover the application process tree; GPU metrics cover the visible devices. Free-space checks are conservative preflight checks, not a reservation of disk space.

Back up `/data` with the app stopped, plus output/originals as appropriate. JSON configuration export excludes job history. Page JSON checkpoints and worker logs remain in data after completion; large successful work PDFs are removed. Preview files expire after 24 hours, with hourly cleanup. Do not run two application instances against one data folder.

## Development and validation

Python 3.12+ is required. For native 4-bit JPEG 2000, install OpenJPEG tools (`libopenjp2-tools` on Debian/Ubuntu) and make `opj_compress` available on PATH. The Docker image includes it. Create a virtual environment, then:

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

Run `python tools/pipeline_benchmark.py ISOLATED_ROOT SAMPLE.pdf [SAMPLE.pdf ...]` to compare worker/thread settings using copies of sample PDFs. Each document starts a fresh coordinator process, as in the live queue. It records end-to-end, preflight/compression and OCR wall times plus peak process-tree RSS. It does not change the supplied PDFs or the live app's settings. Benchmark output is private runtime data and should stay outside Git.

CI caches checksum-verified model downloads and uses the runner's installed Chrome for desktop/mobile checks. When a branch and matching release tag arrive together, the release workflow runs the full checks once. Superseded branch runs are cancelled.

Docker builds CPU dependencies, GPU dependencies and models in independent stages. Application-only changes do not invalidate GPU/model layers. A release tests the image and publishes from the same builder, reusing its local cache. A separate step updates the GHCR `buildcache` tag after validation/publication; it has a two-minute limit and cache-service errors do not fail a tested build. Pull requests read the public cache without registry write credentials. The first build after a layer-layout change populates the new cache; cold builds and registry uploads still depend on network speed.

CI runs synthetic tests, actual CPU OCR, browser acceptance, a Linux container build, and an offline CPU upload/OCR/archive smoke test. Physical GPU acceptance and external PDF viewer behavior still require target-machine testing. Tests do not establish recognition accuracy on every drawing or guarantee language-model retrieval quality.

## Releases and privacy

Release tags use semantic versions, for example `v0.6.1`. Update the package version, `__version__`, UI version, Compose/Unraid tags and release notes together. Push a new version tag only after review. Application checks and Docker building run in parallel after a shared version check. The Docker job waits for successful application checks after its CPU container smoke test, retaining the same local builder for publishing and cache upload. The release workflow gates publishing on tests and the CPU container check, then publishes to GHCR and creates a GitHub release with Compose, Unraid, image digest and asset checksums. Exact version tags are not intentionally overwritten; minor and `latest` tags track newer releases. Pin the published digest for immutable deployments. Image attestations include an SBOM and minimal build provenance.

For a first GHCR publication, GitHub may require setting the package visibility to **Public** to allow anonymous pulls. The workflow uses GitHub's short-lived token; no registry secret belongs in the repository. Source builds use `docker build -t rapidocr-pdf-pipeline .`.

Before every public commit, inspect `git diff --cached`, run `python tools/privacy_check.py --staged`, and review commit identity. The audit rejects email addresses, common private path patterns, credentials and document/runtime artifacts. Additional private strings can be provided in memory through `PRIVACY_FORBIDDEN` as a JSON array. `.dockerignore` uses an allowlist; `.gitignore` excludes documents, models, logs, databases and local acceptance artifacts. Automated scans supplement manual review; do not store private data in source comments or fixture names.

PDF/A certification, Office conversion, other OCR engines, regional retry heuristics and automatic RAG indexing are deferred. Text/coordinate sidecars provide a basis for later indexing.

AGPL-3.0-or-later; see `LICENSE` and `THIRD_PARTY_NOTICES.md`.

## Clearing jobs

Home's **Clear queue** removes waiting job records and their data; active documents continue processing. **Clear history** on History deletes finished job records, checkpoints, previews, and worker logs. Both actions clean up only inside `/data`: input files, generated PDFs/sidecars, and archived originals in the document mounts remain untouched. Clear queue also pauses folder ingestion and scheduling. Clear history pauses them when cleared jobs still have unprocessed input files. No cleared-file list is retained. Resuming the queue allows files still in the input folder to be picked up again. Both actions require a second click on the red confirmation button within two seconds. If cleanup fails, the record remains so you can retry.

Originals can optionally be archived as 7z under File Management, globally or per profile. The default is off; levels range from 0 (store) through 9 (strongest), with 5 as normal. Archiving overlaps OCR and output compression using one CPU thread to limit contention. Already compressed PDFs may barely shrink. Names retain the original extension followed by `.7z`. The archive is extracted and SHA-256 checked before the input is removed; original bytes remain unchanged inside it. Review and reprocessing extract the original into job-owned temporary storage under the data folder. Docker bundles 7z; source installations require `7zz` or `7z`.

Profile edits can be discarded with **Reset**, beside the save buttons. **Retry** and **Reprocess** use the profile last selected on Home, including unsaved edits from that tab. Different retry settings start a fresh job; unchanged settings retain recovery checkpoints. History marks unsaved profile changes as **modified** and lists the saved and selected values under **Profile modifications**. These records are captured when the job is queued.

History lists jobs by finish time, newest first, and displays timestamps in the browser local timezone. Old database reservation migration and older preflight checkpoint compatibility are no longer supported; incompatible checkpoint versions rerun preflight. Jobs require their captured naming rules and naming context.

GPU page transfers use process pipes and do not require increasing Docker shared-memory size. GPU memory allocation failures include resource-setting guidance in the dashboard; full tracebacks remain in worker logs. Auto execution retries on CPU if GPU inference fails. Multiple GPU documents can retain additional model copies in VRAM while waiting for page-worker slots.

Pause changes only the queue pause state. Pending job actions remain disabled during live updates. During upload, file selection is locked; partial failures retain only failed files for retry, and the upload progress indicator closes when the request finishes.


### Resource protection

Settings offers **Auto** resource management by default and **Manual worker limits**. Auto detects usable CPU cores, CPU affinity/quota, host/container RAM limits, and GPU memory. It chooses OCR and compression worker counts and uses an ONNX arena budget of at least 2048 MiB. Manual uses the entered worker counts as ceilings; both modes enforce memory admission. Requested job settings remain frozen; actual execution settings and resource adjustments are displayed separately.

Set minimum **RAM headroom** and **GPU headroom** in MiB. The larger of that minimum and 10% of usable memory is kept available. Admission reserves capacity for every model copy a document may load, including models waiting between pages. Aggregate model/workload memory observations improve later estimates; these observations contain no document names or job identifiers. Reservations and sampling are conservative estimates, not an operating-system RAM/VRAM cap or a guarantee against allocations by other applications.

When headroom is insufficient, documents wait in the queue. If pressure develops during processing, one document yields: workers stop, memory is released, and valid page checkpoints remain. Resource failures retry with fewer OCR/compression workers and a smaller recognition batch, with exponential cooldown from the configured initial delay up to five minutes. Auto execution can fall back to CPU after repeated GPU-memory failures. Image resolution, processing profile, and completed page results are retained. Unsupported inputs and unrelated crashes remain visible failures rather than being retried as memory problems.

The automatic resource retry count bounds recovery attempts. After it is exhausted, the document stays **paused** in the queue. Adjust global resource settings and click **Resume** to use those settings while retaining its profile and checkpoints. Resume is also available while waiting for capacity or cooldown, to explicitly apply current limits. Cooldowns, adjustments, and resource pauses survive application restarts. Publishing and archiving are protected from proactive memory yielding; disk-space failures preserve their finalization checkpoints and original input for retry. No automatic recovery deletes input, published output, or archived originals.

### Troubleshooting
Boot loop or perms issues?
Try these:
```
docker compose down
chown -R 1000:1000 ./folders/*
chmod u+rwx ./folders/*
docker compose up -d --force-recreate
```

Suspiciously sparse recognition in a long text box triggers one recognition-only retry on the original crop, bypassing line-orientation classification. A replacement must have at least the original confidence and plausible text density. Unresolved lines retain their recognition and orientation, report a warning, and have bounded text stretching in the PDF and dashboard review. Ordinary lines keep their existing processing path; genuine rotated labels remain supported. Weak classifier-flipped text can also trigger a comparison of both orientations on the same crop. Strong results and numeric-only labels are excluded. A replacement needs substantial alphabetic text, recognition confidence of at least 0.95, a margin of at least 0.12 over the opposite orientation, no reduction in letter/digit count, and plausible text density. Short mixed codes are eligible only in long boxes, and cannot replace text unless the replacement passes the same alphabetic-content check. Retried lines record the original text, confidence, and orientation in the JSON metadata. If a clearly stronger alternate falls short of the acceptance checks, the original stays searchable and the alternate is available in the review tooltip and JSON. The viewer caps glyph stretching for unresolved flips without changing PDF text placement.
