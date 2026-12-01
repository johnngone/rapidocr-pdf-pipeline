Added configurable file destinations and filename templates, with global defaults in Settings and independent OCR/originals overrides in each profile. Originals and searchable outputs can share either output mount with distinct names.

Templates support source/profile names, queue dates and times, job IDs, preserved input subdirectories and numeric date formatting. Live previews, native tooltips, built-in token help and README examples explain the controls.

Effective rules and timestamp context are frozen at enqueue. Per-artifact SQLite reservations prevent concurrent and cross-role filename collisions. Existing reserved jobs keep their paths; old backups and unreserved legacy jobs retain previous defaults. Archive hash verification, input cleanup, restart recovery and reprocessing are preserved. The resource status line has more separation below the queue controls.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.3.0` after publishing completes. The attached Compose file and Unraid template use this version.
