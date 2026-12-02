Add optional lossless 7z archiving of originals under File Management, globally or through profile overrides. The default is disabled; compression levels range from 0 (store) through 9 (strongest), with level 5 as normal.

Prepare archives concurrently with OCR and image compression using one CPU thread. Preserve the original filename inside the archive and append .7z to its destination extension. Extract and verify the original SHA-256 before removing the input. Review and reprocessing support archived originals, and archive preparation failures leave inputs intact.

Bundle the 7z executable in Docker and document source-install requirements and compression tradeoffs.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.6` after publishing completes.
