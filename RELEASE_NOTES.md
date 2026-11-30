Initial local OCR pipeline release for Linux amd64.

- Watched folders, uploads, persistent queue and verified original archiving.
- Searchable PDFs, text and coordinate sidecars; source/text review.
- Small/Medium OCR profiles, image preservation, compression and deskew controls.
- CPU and isolated experimental CUDA worker in one image.

GPU execution requires validation on the intended hardware. CPU release checks do not certify GPU compatibility. Use copies in separate test folders for initial rollout.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.1.0`. The attached image digest identifies the exact build. The attached Compose file and Unraid template use the versioned image.
