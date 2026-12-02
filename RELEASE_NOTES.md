Add Clear history to remove finished job records, review checkpoints, previews, and worker logs from the data folder. Add Clear queue beside Pause queue to remove waiting job data and pause folder ingestion. Both controls use a two-second inline confirmation. Input files, generated output files, and archived originals remain untouched. No cleared-file tracking list is retained; resuming ingestion can pick up files still in the input folder.

Add spacing above History controls and cover cleanup, pause/resume, and confirmation behavior with automated and desktop/mobile browser checks.

Include build optimizations: use the installed browser, avoid duplicate branch/tag checks, reuse the tested image builder for publishing, split dependency/model stages, and use a bounded registry cache update. Reuse cached font/database initialization and avoid a duplicate preflight render where output geometry already supplies it.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.1` after publishing completes.
