Include the JBIG2 decoder required to recompress embedded JBIG2 images. This fixes image-conversion failures reporting `jbig2dec - not installed or not found`. The Docker build now verifies that the decoder runs.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.16` after publishing completes.
