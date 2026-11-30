Searchable PDFs keep the source PDF filename. Text and coordinate sidecars use `.txt` and `.json`; archived originals add `.original` before their extension. Image inputs become PDFs. Existing reservations retain their names for restart recovery, and filename collisions still create unique versions.

Checks cache the checksum-verified OCR models and cancel superseded branch runs. Docker dependency layers depend only on runtime requirements, and version changes no longer invalidate the model download layer. All Linux, browser and offline container checks remain enabled. The first build with the new layer layout will populate its cache.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.2.2`. The attached Compose file and Unraid template use this version. The image digest and asset checksums identify the exact release.
