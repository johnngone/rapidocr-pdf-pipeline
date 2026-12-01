Run preflight before OCR to catch predictable document and output failures early. Checks cover image masks and inline images, every page at OCR resolution, deskew/output geometry, Latin and Unicode fonts, actual image conversion/compression, available disk space, and destination writes and atomic publication. Successful preflight is checkpointed for retries; destination checks run again. This adds an upfront validation pass. Runtime failures can still occur and final output verification remains enabled.

Also includes header notifications, consistent File Management headings in Settings, simplified History navigation, and continuous document review with pages loaded on scroll.

Validation: 78 tests passed, one platform-dependent symlink test skipped on Windows; desktop/mobile browser acceptance passed for the UI changes.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.4.3` after publishing completes.
