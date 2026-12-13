from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FileRule(StrictModel):
    destination: Literal["output", "originals"] = "output"
    subfolder: str = "{relative_dir}"
    filename: str = "{name}"

    @field_validator("subfolder", "filename")
    @classmethod
    def valid_template(cls, value, info):
        from .naming import validate_template

        return validate_template(value, folder=info.field_name == "subfolder")


class OcrFileRule(FileRule):
    save_text: bool = True
    save_json: bool = True


class OriginalFileRule(FileRule):
    compress_7z: bool = False
    compression_level: int = Field(default=5, ge=0, le=9)


class FileRules(StrictModel):
    ocr: OcrFileRule = Field(default_factory=OcrFileRule)
    originals: OriginalFileRule = Field(
        default_factory=lambda: OriginalFileRule(
            destination="originals", filename="{name}.original"
        )
    )


class FileOverrides(StrictModel):
    ocr: OcrFileRule | None = None
    originals: OriginalFileRule | None = None


class NamingPreview(StrictModel):
    rules: FileRules
    overrides: FileOverrides = Field(default_factory=FileOverrides)
    relative: str = Field(default="section/document.pdf", min_length=1, max_length=1024)
    profile_name: str = Field(default="Profile", min_length=1, max_length=100)


class Profile(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    files: FileOverrides = Field(default_factory=FileOverrides)
    model: Literal["small", "medium"] = "small"
    ocr_dpi: int = Field(default=300, ge=100, le=1200)
    image_dpi: int | None = Field(default=None, ge=72, le=1200)
    detection_size: int = Field(default=736, ge=320, le=4096)
    detection_limit: Literal["min", "max"] = "min"
    recognition_max_side: int = Field(default=2000, ge=640, le=6000)
    confidence: float = Field(default=0.5, ge=0, le=1)
    orientation: bool = True
    existing_text: Literal["replace", "skip", "rebuild"] = "replace"
    image_mode: Literal["preserve", "lossless", "custom"] = "preserve"
    color: Literal[
        "preserve",
        "rgb",
        "gray8",
        "gray4",
        "palette16",
        "palette32",
        "palette64",
        "palette128",
        "palette256",
        "bilevel",
    ] = "preserve"
    codec: Literal["auto", "flate", "jpeg", "jpeg2000", "g4"] = "auto"
    output_dpi: int | None = Field(default=None, ge=72, le=1200)
    jpeg_quality: int = Field(default=90, ge=1, le=100)
    jpeg2000_ratio: float = Field(default=30, ge=1, le=200)
    jpeg_subsampling: Literal["444", "422", "420"] = "444"
    flate_level: int = Field(default=6, ge=1, le=9)
    dither: bool = False
    threshold: int = Field(default=180, ge=0, le=255)
    deskew: Literal["off", "ocr", "output"] = "off"
    deskew_angle: float | None = Field(default=None, ge=-5, le=5)

    @model_validator(mode="after")
    def combinations(self):
        if self.image_mode != "custom" and (
            self.color != "preserve" or self.output_dpi or self.codec != "auto"
        ):
            raise ValueError(
                "Choose Custom image processing to change color, resolution, or codec"
            )
        if self.codec == "g4" and self.color != "bilevel":
            raise ValueError("Group 4 requires 1-bit black-and-white")
        return self


class Resources(StrictModel):
    management: Literal["auto", "manual"] = "auto"
    ram_reserve_mb: int = Field(default=512, ge=128, le=1048576)
    gpu_reserve_mb: int = Field(default=512, ge=128, le=131072)
    resource_retries: int = Field(default=3, ge=0, le=10)
    retry_delay_seconds: int = Field(default=10, ge=1, le=300)
    device: Literal["auto", "cpu", "gpu"] = "auto"
    cpu_threads: int = Field(default=3, ge=1, le=256)
    ocr_workers: int = Field(default=2, ge=1, le=16)
    compression_workers: int = Field(default=4, ge=1, le=16)
    concurrency: int = Field(default=1, ge=1, le=16)
    gpu_concurrency: int = Field(default=1, ge=1, le=8)
    gpu_device: int = Field(default=0, ge=0, le=31)
    recognition_batch: int = Field(default=6, ge=1, le=128)
    gpu_memory_mb: int = Field(default=1024, ge=128, le=131072)


class Settings(StrictModel):
    files: FileRules = Field(default_factory=FileRules)
    default_profile: str = "small-standard"
    folder_profile: str | None = None
    stable_seconds: float = Field(default=5, ge=1, le=300)
    reconcile_seconds: float = Field(default=15, ge=1, le=3600)
    max_upload_mb: int = Field(default=2048, ge=1, le=131072)
    image_dpi: int = Field(default=300, ge=72, le=1200)
    minimum_free_mb: int = Field(default=256, ge=0, le=1048576)
    paused: bool = False
    resources: Resources = Field(default_factory=Resources)


class Paths:
    def __init__(self, root: Path | None = None):
        local = root or (
            Path(os.environ["FOLDER_OCR_ROOT"])
            if os.getenv("FOLDER_OCR_ROOT")
            else None
        )
        self.input = Path(
            os.getenv("FOLDER_OCR_INPUT", str(local / "input") if local else "/input")
        ).absolute()
        self.output = Path(
            os.getenv(
                "FOLDER_OCR_OUTPUT", str(local / "output") if local else "/output"
            )
        ).absolute()
        self.originals = Path(
            os.getenv(
                "FOLDER_OCR_ORIGINALS",
                str(local / "originals") if local else "/originals",
            )
        ).absolute()
        self.data = Path(
            os.getenv("FOLDER_OCR_DATA", str(local / "data") if local else "/data")
        ).absolute()
        self.work = self.data / "work"
        self.models = Path(
            os.getenv("FOLDER_OCR_MODELS", str(Path(__file__).parent / "models"))
        ).absolute()
        self.cpu_python = os.getenv("FOLDER_OCR_CPU_PYTHON", os.sys.executable)
        self.gpu_python = os.getenv("FOLDER_OCR_GPU_PYTHON", self.cpu_python)

    def initialize(self):
        roots = [self.input, self.output, self.originals, self.data]
        for i, a in enumerate(roots):
            for b in roots[i + 1 :]:
                if (
                    a.resolve() == b.resolve()
                    or a.resolve() in b.resolve().parents
                    or b.resolve() in a.resolve().parents
                ):
                    raise ValueError(
                        "Input, output, originals and data must be separate, non-nested directories"
                    )
        for path in [
            *roots,
            self.work,
            self.data / "logs",
            self.data / "uploads",
            self.data / "previews",
        ]:
            path.mkdir(parents=True, exist_ok=True)

    def public(self):
        return {
            name: str(getattr(self, name))
            for name in ("input", "output", "originals", "data")
        }


def builtin_profiles():
    return {
        "small-standard": Profile(name="Small Standard"),
        "small-detailed": Profile(
            name="Small Detailed",
            detection_size=2400,
            detection_limit="max",
            recognition_max_side=3300,
        ),
        "medium-detailed": Profile(
            name="Medium Detailed",
            model="medium",
            detection_size=2400,
            detection_limit="max",
            recognition_max_side=3300,
        ),
        "compact-grayscale": Profile(
            name="Compact Grayscale",
            image_mode="custom",
            color="gray8",
            codec="jpeg",
            output_dpi=300,
        ),
    }
