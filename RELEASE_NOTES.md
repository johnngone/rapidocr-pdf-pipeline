Add concurrent OCR page processing and parallel image compression, with global Settings controls for OCR workers, compression workers, CPU threads per OCR worker, and concurrent documents. New installations default to 2 OCR workers, 3 threads each, 4 compression workers, and 1 concurrent document. Existing saved values and queued resource snapshots are retained.

Compress unique embedded images once during preflight and reuse the verified base PDF after OCR. Shared images remain shared, while recognition reads the original-quality source. Persist independently verified page checkpoints, assemble text in page order, and support review when pages finish out of order. Cancellation stops child processes and worker slots release after crashes; retries reuse valid compression and OCR checkpoints.

Update resource tooltips and documentation, and add an isolated CPU benchmark tool that records timing and memory use without changing supplied documents or live settings. Private samples and benchmark reports remain outside the repository.

Local validation: 92 automated tests passed with one platform-dependent symlink skip, desktop/mobile browser acceptance, and CPU testing in a Linux container. Rendering, text extraction, coordinates and archived hashes were checked using MuPDF and PDFium. GPU concurrency still requires hardware validation.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.0` after publishing completes.
