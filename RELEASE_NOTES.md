Add lossy JPEG 2000 compression with a user-defined ratio from 1 to 200. Higher ratios mean stronger compression and potentially less detail. Profile fields include ranges and tooltips; irrelevant codec controls are disabled. Docker builds verify encoder availability, and preflight exercises compression before OCR.

Allow palette and reduced-shade input with JPEG and JPEG 2000 by expanding the reduced pixels before encoding. Lossy output can introduce additional colors. RGB JPEG remains available; Flate is labeled lossless and its tooltip explains that noisy scans can grow.

Add a local compression benchmark with sizes, timings, comparison previews and optional explicit 300-DPI page rebuilding. Private documents and reports remain outside the repository.

Validation includes MuPDF and PDFium image rendering, profile persistence in desktop/mobile browser checks, and 84 passing tests with one platform-dependent symlink skip.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.4.5` after publishing completes.
