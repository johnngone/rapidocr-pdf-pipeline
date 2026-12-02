Avoid slow cuDNN heuristic convolution selection on pre-Volta CUDA devices. Query the selected device through the CUDA driver and use DEFAULT convolution selection on older devices; retain HEURISTIC for newer devices or when capability detection is unavailable. Record the selection in runtime details. Suppress repetitive compatibility-path warnings while retaining ONNX Runtime errors and application diagnostics.

Measure the live OCR page rate separately from preflight time. On resumed jobs, count newly processed pages for the current attempt instead of counting restored checkpoints as new work.

Keep existing OCR models, profile values, worker counts, recognition batch sizes, and image-processing settings unchanged. Include automated coverage for CUDA capability selection and driver errors.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.3` after publishing completes.
