Speed up preflight image-resolution checks by reading PDF image references and placement matrices directly, avoiding repeated image decoding and pixel hashing. Preserve DPI calculations for shared images, nested forms, rotated placements, and page units, while retaining early rejection of unsupported inline images.

Record separate image-structure and page-preparation timings to make preflight costs easier to inspect. OCR models, compression settings, and existing saved profiles are unchanged.

Build Docker alongside application checks, with a gate requiring successful checks and the offline container smoke test before publishing. Keep publishing and cache upload on the same Docker runner.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.2` after publishing completes.
