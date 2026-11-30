The application is distributed under AGPL-3.0-or-later. Dependencies and bundled assets retain their respective licenses.

- Invisible-text filtering: extracted functions from [OCRmyPDF](https://github.com/ocrmypdf/OCRmyPDF), MPL-2.0. Source attribution, upstream checksum and full license are in `src/folderocr/vendor/`. Modifications are limited to imports and packaging.
- Noto Sans: The Noto Project Authors, SIL Open Font License 1.1. Font source, checksum and full license are in `src/folderocr/fonts/`.
- RapidOCR: [RapidAI/RapidOCR](https://github.com/RapidAI/RapidOCR), Apache-2.0. The versioned public model files are downloaded during the build and verified against `src/folderocr/models/manifest.json`. Model provenance: [RapidAI model repository](https://www.modelscope.cn/models/RapidAI/RapidOCR).
- PyMuPDF and MuPDF: [Artifex](https://github.com/pymupdf/PyMuPDF), AGPL-3.0 or commercial licensing. This distribution uses the open-source terms.
- ONNX Runtime: Microsoft, MIT. CPU and GPU runtimes are isolated in separate interpreters.
- CUDA and cuDNN components: NVIDIA proprietary redistributable runtime libraries, subject to NVIDIA's applicable [CUDA license](https://docs.nvidia.com/cuda/eula/index.html) and [cuDNN license](https://docs.nvidia.com/deeplearning/cudnn/backend/latest/reference/eula.html). Inclusion is not a grant of rights beyond those terms.

Installed Python distributions include their license metadata in the image. The release includes an SBOM. No private documents, logs, runtime databases, benchmark reports or machine inventory belong in the source repository or image build context.
