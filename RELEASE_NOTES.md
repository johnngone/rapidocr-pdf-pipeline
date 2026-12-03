Fix false upside-down OCR decisions on long text lines. The bundled v2 orientation classifier now receives a central crop at its trained aspect ratio, matching the upstream RapidOCR correction, instead of an excessively squeezed full line. Text recognition still receives the complete line and its geometry remains aligned.

This applies to CPU and GPU execution when Classify line orientation is enabled. There is no additional inference pass or new setting. Existing profiles and image-processing choices are retained.

Regression coverage includes long and short classifier inputs, full-line recognition, and upright, upside-down, and both vertical reading directions. The affected document page is also checked privately; source documents and diagnostic artifacts are not included in the release.

Validation: 162 tests passed, one optional test skipped; lint and privacy checks passed.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.12` after publishing completes.
