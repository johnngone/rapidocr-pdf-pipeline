> **End of life:** v0.7.0 is the final RapidOCR PDF Pipeline release. The project is deprecated in favor of [DecypherPDF](https://github.com/johnngone/DecypherPDF). The image and release assets remain available for existing installations; no further updates will be published. DecypherPDF is a separate application; use new folders and a separate database. See the repository README for migration details.

- Recover falsely flipped OCR lines when nearby prose and a stronger reading of the original crop agree. Warn when the final searchable layer contains incomplete or reversed prose.
- Retry isolated headings on pages that yield zero lines and contain no retained text. Use a higher-resolution crop when the source scan supports it.
- Preserve searchable Unicode when replacing an OCR layer that used subset fonts.

Resumed jobs reuse valid page checkpoints, including zero-text results. Reprocess a document to apply the new recognition retries to those pages. For small print on pages that already yield text, use Small Detailed or Medium Detailed.
