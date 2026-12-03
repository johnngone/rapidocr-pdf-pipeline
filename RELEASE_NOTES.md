Fix searchable PDF size inflation caused by writing each OCR line as a separate uncompressed content stream. Final saving now combines and compresses page content, compresses embedded fonts, and packs PDF objects. This applies to every profile without adding settings.

The lossless save preserves encoded image streams, native page graphics, searchable text, and text placement. It does not rerun OCR, downsample images, or change the selected image codec.

Regression checks cover dense OCR, Unicode, empty pages, native text and vectors, compressed and uncompressed images, and horizontal, vertical, upside-down, and diagonal search geometry using MuPDF and PDFium. Validation: 156 tests passed, one optional test skipped; lint and privacy checks passed.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.11` after publishing completes.
