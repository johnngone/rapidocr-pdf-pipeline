The dashboard uses browser-default text, links, headings and form controls. Removed the forced interface font, decorative badges, custom control colors and unnecessary styling. Retained square controls, responsive spacing, keyboard focus, mobile touch targets, drag-and-drop feedback and the side-by-side document review.

The bundled PDF text-layer font remains part of searchable PDF generation; the dashboard does not load it. OCR, file handling and settings behavior are unchanged.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.2.3`. The attached Compose file and Unraid template use this version. The image digest and asset checksums identify the exact release.
