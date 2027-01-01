from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
from pathlib import Path

import numpy as np

from .config import Profile, Resources
from .ocr_quality import sparse_line, suspect_prose_lines


class GPUError(RuntimeError):
    pass


def orientation_crop(image, model_shape):
    height, width = image.shape[:2]
    _, model_height, model_width = model_shape
    keep_width = math.ceil(height * model_width / model_height)
    if width <= keep_width:
        return image
    left = (width - keep_width) // 2
    return image[:, left : left + keep_width]


def model_status(directory: Path, verify=False):
    manifest = json.loads((Path(__file__).parent / "models/manifest.json").read_text())
    checks = {}
    for name, metadata in manifest.items():
        path = directory / name
        checks[name] = path.exists() and path.stat().st_size == metadata["bytes"]
        if verify and checks[name]:
            checks[name] = (
                hashlib.sha256(path.read_bytes()).hexdigest() == metadata["sha256"]
            )
    return checks


def cuda_convolution_algorithm(device):
    """Avoid cuDNN's expensive heuristic path on pre-Volta GPUs."""
    import ctypes
    import os

    try:
        driver = ctypes.CDLL("nvcuda.dll" if os.name == "nt" else "libcuda.so.1")
        ordinal, major, minor = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        if driver.cuInit(0) or driver.cuDeviceGet(ctypes.byref(ordinal), device):
            return "HEURISTIC"
        if driver.cuDeviceComputeCapability(
            ctypes.byref(major), ctypes.byref(minor), ordinal
        ):
            return "HEURISTIC"
        return "DEFAULT" if major.value < 7 else "HEURISTIC"
    except (OSError, AttributeError):
        return "HEURISTIC"


class Engine:
    def __init__(
        self, profile: Profile, resources: Resources, models: Path, device: str
    ):
        from rapidocr import RapidOCR, ModelType

        class TracedRapidOCR(RapidOCR):
            def run_ocr_steps(self, img, op_record):
                result = super().run_ocr_steps(img, op_record)
                _, cls, rec, _ = result
                self.crop_flips = []
                if rec.txts is not None:
                    for i, (text, score) in enumerate(zip(rec.txts, rec.scores)):
                        if text.strip() and float(score) >= float(
                            self.cfg.Global.text_score
                        ):
                            angle, confidence = (
                                cls.cls_res[i] if cls.cls_res is not None else ("0", 0)
                            )
                            self.crop_flips.append(
                                angle == "180"
                                and float(confidence) > float(self.cfg.Cls.cls_thresh)
                            )
                return result

        names = [f"PP-OCRv6_{part}_{profile.model}.onnx" for part in ("det", "rec")]
        names.append("ch_ppocr_mobile_v2.0_cls_mobile.onnx")
        manifest = json.loads(
            (Path(__file__).parent / "models/manifest.json").read_text()
        )
        for name in names:
            path = models / name
            if (
                not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest()
                != manifest[name]["sha256"]
            ):
                raise RuntimeError(
                    f"Missing or invalid bundled model: {name}. Run tools/prepare_models.py during setup/build."
                )
        params = {
            "Global.log_level": "warning",
            "Global.text_score": profile.confidence,
            "Global.max_side_len": profile.recognition_max_side,
            "Global.use_cls": profile.orientation,
            "Det.model_type": ModelType.SMALL
            if profile.model == "small"
            else ModelType.MEDIUM,
            "Rec.model_type": ModelType.SMALL
            if profile.model == "small"
            else ModelType.MEDIUM,
            "Det.model_path": str(models / names[0]),
            "Rec.model_path": str(models / names[1]),
            "Cls.model_path": str(models / names[2]),
            "Det.limit_side_len": profile.detection_size,
            "Det.limit_type": profile.detection_limit,
            "Rec.rec_batch_num": resources.recognition_batch,
            "EngineConfig.onnxruntime.intra_op_num_threads": resources.cpu_threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            "EngineConfig.onnxruntime.use_cuda": device == "gpu",
        }
        convolution_algorithm = None
        if device == "gpu":
            import onnxruntime as ort

            convolution_algorithm = cuda_convolution_algorithm(resources.gpu_device)
            if convolution_algorithm == "DEFAULT":
                # cuDNN emits an expected warning per convolution/shape for
                # this compatibility path. Keep errors, not thousands of repeats.
                ort.set_default_logger_severity(3)

            if "CUDAExecutionProvider" not in ort.get_available_providers():
                raise GPUError(
                    "CUDAExecutionProvider is unavailable in this worker environment"
                )
            params.update(
                {
                    "EngineConfig.onnxruntime.cuda_ep_cfg.device_id": resources.gpu_device,
                    "EngineConfig.onnxruntime.cuda_ep_cfg.gpu_mem_limit": resources.gpu_memory_mb
                    * 1024
                    * 1024,
                    "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": convolution_algorithm,
                    "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_use_max_workspace": "0",
                }
            )
        try:
            self.ocr = TracedRapidOCR(params=params)
            if profile.orientation:
                classifier = self.ocr._load_cls_model()
                normalize = classifier.resize_norm_img
                # Match RapidOCR's upstream fix for the bundled v2 classifier.
                # Recognition still receives the full, unmodified line.
                classifier.resize_norm_img = lambda image: normalize(
                    orientation_crop(image, classifier.cls_image_shape)
                )
            # Initialization must include inference; provider discovery alone
            # does not establish that CUDA DLLs/kernels can execute.
            import cv2

            sample = np.full((160, 760, 3), 255, np.uint8)
            cv2.putText(
                sample,
                "GPU OCR SELF TEST 123",
                (12, 105),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.5,
                (0, 0, 0),
                3,
            )
            self.ocr(sample)
            self.providers = self._providers()
            if device == "gpu" and not any(
                "CUDAExecutionProvider" in value for value in self.providers
            ):
                raise GPUError("CUDA initialization silently fell back to CPU")
        except Exception as error:
            if device == "gpu":
                raise GPUError(str(error)) from error
            raise
        self.device = device
        self.metadata = {
            "rapidocr": importlib.metadata.version("rapidocr"),
            "onnxruntime": importlib.metadata.version(
                "onnxruntime-gpu" if device == "gpu" else "onnxruntime"
            ),
            "device": device,
            "providers": self.providers,
            "cuda_convolution_algorithm": convolution_algorithm,
            "models": {name: manifest[name]["sha256"] for name in names},
        }

    def _providers(self):
        import onnxruntime as ort

        found = []
        seen = set()

        def visit(obj, depth=0):
            if id(obj) in seen or depth > 5:
                return
            seen.add(id(obj))
            if isinstance(obj, ort.InferenceSession):
                found.append(obj.get_providers())
                return
            if hasattr(obj, "__dict__"):
                for value in vars(obj).values():
                    if not isinstance(
                        value, (str, int, float, bool, np.ndarray, type(None))
                    ):
                        visit(value, depth + 1)

        visit(self.ocr)
        return found

    def recognize(self, image):
        try:
            result = self.ocr(image)
        except Exception as error:
            if self.device == "gpu":
                if any(
                    term in str(error).lower()
                    for term in (
                        "failed to allocate memory",
                        "out of memory",
                        "cuda failure 2:",
                    )
                ):
                    raise GPUError(
                        "GPU memory allocation failed. Reduce OCR workers, concurrent GPU documents, or recognition batch size. "
                        "A restrictive ONNX arena budget can also cause this; see the worker log."
                    ) from error
                raise GPUError(str(error)) from error
            raise
        if result.boxes is None or result.txts is None:
            return []
        detected = []
        for i, (quad, text, score) in enumerate(
            zip(result.boxes, result.txts, result.scores)
        ):
            q = np.asarray(quad, dtype=float)
            width = max(np.linalg.norm(q[1] - q[0]), np.linalg.norm(q[2] - q[3]))
            height = max(np.linalg.norm(q[3] - q[0]), np.linalg.norm(q[2] - q[1]))
            if height >= 1.5 * width:
                q = np.roll(q, -1, axis=0)
            flipped = i < len(self.ocr.crop_flips) and self.ocr.crop_flips[i]
            text = str(text)
            detected.append((quad, q, text, score, flipped, sparse_line(text, q)))
        inconsistent = {}
        if any(
            flipped and sparse and score >= 0.90
            for _, _, _, score, flipped, sparse in detected
        ):
            inconsistent = suspect_prose_lines(
                [
                    {
                        "text": text,
                        "quad": np.roll(q, -2, axis=0) if flipped else q,
                        "origin": "ocr",
                    }
                    for _, q, text, _, flipped, _ in detected
                ]
            )
        lines = []
        for i, (quad, q, text, score, flipped, retried) in enumerate(detected):
            contradicted = inconsistent.get(i, False)
            original = {
                "text": str(text),
                "confidence": float(score),
                "flipped": bool(flipped),
            }
            alternate = None
            # Override a high score only if nearby prose contradicts the sparse reversed line.
            compare_orientation = (
                flipped
                and (score < 0.90 or contradicted)
                and any(c.isalpha() for c in str(text))
                and (
                    sum(c.isalpha() for c in str(text)) >= 4
                    or np.linalg.norm(q[1] - q[0]) >= 8 * np.linalg.norm(q[3] - q[0])
                )
            )
            if compare_orientation:
                crop = self.ocr.crop_text_regions(
                    image, np.asarray([quad], dtype=np.float32)
                )[0]
                pair = self.ocr.recognize_txt(
                    [crop, np.ascontiguousarray(np.rot90(crop, 2))]
                )
                retried = True
                if (
                    pair.txts
                    and len(pair.txts) == 2
                    and pair.txts[0].strip()
                    and pair.scores[0] - pair.scores[1] >= 0.12
                ):
                    alternative, confidence = pair.txts[0], pair.scores[0]
                    char_count = sum(not char.isspace() for char in alternative)
                    covers_line = (
                        not contradicted
                        or np.linalg.norm(q[1] - q[0])
                        <= 1.4 * np.linalg.norm(q[3] - q[0]) * char_count
                    )
                    if (
                        confidence >= 0.95
                        and covers_line
                        and sum(c.isalpha() for c in alternative) >= 4
                        and sum(c.isalnum() for c in alternative)
                        >= sum(c.isalnum() for c in str(text))
                        and not sparse_line(alternative, q)
                    ):
                        text, score, flipped = alternative, confidence, False
                    else:
                        alternate = {
                            "text": alternative,
                            "confidence": float(confidence),
                        }
            elif retried:
                # Re-extract the original crop; do not run detection or classification again.
                crop = self.ocr.crop_text_regions(
                    image, np.asarray([quad], dtype=np.float32)
                )
                retry = self.ocr.recognize_txt(crop)
                if (
                    retry.txts
                    and retry.scores[0] >= score
                    and not sparse_line(retry.txts[0], q)
                ):
                    text, score, flipped = retry.txts[0], retry.scores[0], False
            unresolved = sparse_line(str(text), q)
            if flipped:
                q = np.roll(q, -2, axis=0)
            lines.append(
                {
                    "text": str(text),
                    "confidence": float(score),
                    "quad": q.tolist(),
                    "origin": "ocr",
                    **({"orientation_alternate": alternate} if alternate else {}),
                    **(
                        {
                            "orientation_retry": True,
                            "orientation_original": original,
                            "orientation_changed": bool(
                                original["flipped"] != bool(flipped)
                            ),
                        }
                        if retried
                        else {}
                    ),
                    **(
                        {
                            "warning": "Sparse recognition in a long text box; display stretching limited"
                        }
                        if unresolved
                        else {}
                    ),
                }
            )
        return lines
