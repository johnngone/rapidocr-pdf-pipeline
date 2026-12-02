Run output compression alongside OCR after preflight, overlapping image encoding with model initialization and recognition. Keep destination, disk-space, encoder, image-structure, page-rendering, geometry, and font checks ahead of OCR. Retain the configured worker limits and wait for both branches plus final validation before publishing.

Preserve original images on pages with unsupported transparency or masks instead of failing the document. Protect mask streams and shared image resources. Record page-specific processing notes in the dashboard, output PDF Subject property, and optional JSON sidecar. PDF notes remain available when sidecars are disabled.

Keep independent OCR checkpoints and a completed compressed base for recovery. Late encoding failures retain completed OCR, and OCR failures stop concurrent compression. Display compression progress alongside OCR and freeze the OCR rate when recognition finishes.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.4` after publishing completes.
