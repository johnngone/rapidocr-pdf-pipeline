Fix missed scanned text behind large native PDF-text watermarks. Replace white masking of native-text bounds with an isolated temporary rendering copy that suppresses text painting. OCR can see the underlying scan while the final PDF retains its original visible text and watermark.

The temporary renderer preserves images, vector graphics, annotations, text positioning, and text clipping, including nested PDF forms. Existing invisible OCR follows the selected final-output policy. Explicit Rebuild and Skip policies retain their existing behavior. This does not remove watermarks flattened into image pixels.

Preflight and deskew previews use the same working-image preparation as OCR. Page checkpoint identity includes the preparation revision so old masked-page results are not reused after the update.

Regression coverage includes mixed digital/scanned pages, old invisible OCR, diagonal watermarks, annotations, nested forms, inline images, and all text-clipping modes. Private source documents and diagnostic artifacts are excluded from the release.

Validation: 174 tests passed, one optional test skipped; lint and privacy checks passed.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.13` after publishing completes.
