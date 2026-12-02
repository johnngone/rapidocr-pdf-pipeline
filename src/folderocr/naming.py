"""Restricted filename templates shared by previews and job reservations."""

from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import string

from .files import contained

TOKENS = {"name", "profile", "date", "time", "datetime", "job_id", "relative_dir"}
INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
RESERVED = re.compile(r"(?i)^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)")


def safe_value(value):
    value = INVALID.sub("_", value).rstrip(" .")
    if RESERVED.match(value):
        value = "_" + value
    return value or "_"


def validate_template(template, folder=False):
    if not isinstance(template, str) or len(template) > 1024:
        raise ValueError("Templates must contain at most 1024 characters")
    if not folder and not template.strip():
        raise ValueError("Filename template cannot be empty")
    try:
        for literal, field, spec, conversion in string.Formatter().parse(template):
            if field is None:
                continue
            if field not in TOKENS or (field == "relative_dir" and not folder):
                raise ValueError(f"Unsupported template token: {field}")
            if conversion:
                raise ValueError("Template conversions are not supported")
            if spec:
                if field not in {"date", "time", "datetime"}:
                    raise ValueError("Only date/time tokens accept formatting")
                if "{" in spec or "}" in spec or re.search(r"%(?![YymdHMSfz%])", spec):
                    raise ValueError("Unsupported date/time format")
    except ValueError as error:
        raise ValueError(f"Invalid template: {error}") from error
    # Check literal paths as well as token syntax, before accepting settings.
    render(
        template,
        {
            "name": "document",
            "profile": "Profile",
            "job_id": "sample",
            "relative_dir": "section",
            "timestamp": "2026-01-02T03:04:05+00:00",
        },
        folder,
    )
    return template


def render(template, context, folder=False):
    timestamp = datetime.fromisoformat(context["timestamp"])
    defaults = {"date": "%Y-%m-%d", "time": "%H-%M-%S", "datetime": "%Y-%m-%d_%H-%M-%S"}
    pieces = []
    for literal, field, spec, conversion in string.Formatter().parse(template):
        pieces.append(literal)
        if field is None:
            continue
        if field in defaults:
            pieces.append(timestamp.strftime(spec or defaults[field]))
        else:
            pieces.append(context[field])
    value = "".join(pieces)
    if folder:
        if not value:
            return ""
        if value.startswith("/") or "\\" in value:
            raise ValueError("Subfolder must be a relative path using forward slashes")
        parts = value.split("/")
        # Empty relative_dir tokens may leave harmless extra separators.
        parts = [part for part in parts if part]
    else:
        parts = [value]
    for part in parts:
        if (
            not part
            or part in {".", ".."}
            or INVALID.search(part)
            or part.endswith((".", " "))
            or RESERVED.match(part)
        ):
            raise ValueError(
                "Generated names must be nonempty portable names without traversal or path separators"
            )
        if len(part.encode("utf-8")) > 240:
            raise ValueError("Generated path component exceeds 240 UTF-8 bytes")
    return "/".join(parts)


def context_for(relative, profile, job_id, timestamp=None):
    path = PurePosixPath(relative.replace("\\", "/"))
    if path.is_absolute() or PureWindowsPath(relative).drive or ".." in path.parts:
        raise ValueError("Input name must be relative to the input folder")
    return {
        "name": safe_value(path.stem),
        "profile": safe_value(profile),
        "job_id": job_id,
        "relative_dir": "/".join(safe_value(part) for part in path.parent.parts),
        "timestamp": timestamp or datetime.now().astimezone().isoformat(),
    }


def effective_rules(settings, profile):
    return {
        key: (getattr(profile.files, key) or getattr(settings.files, key)).model_dump()
        for key in ("ocr", "originals")
    }


def destinations(
    rules, context, relative, output, originals, suffix="", archive_source=None
):
    roots = {"output": output, "originals": originals}
    result = {}
    for kind, rule in rules.items():
        if kind == "originals" and archive_source:
            result["original"] = str(archive_source)
            continue
        folder = render(rule["subfolder"], context, True)
        name = render(rule["filename"], context) + suffix
        root = roots[rule["destination"]]
        extension = Path(relative).suffix
        if kind == "originals" and rule.get("compress_7z"):
            extension += ".7z"
        extensions = (
            {"original": extension}
            if kind == "originals"
            else {
                "pdf": extension if extension.lower() == ".pdf" else ".pdf",
                "text": ".txt",
                "json": ".json",
            }
        )
        if kind == "ocr":
            if not rule.get("save_text", True):
                extensions.pop("text")
            if not rule.get("save_json", True):
                extensions.pop("json")
        for artifact, ext in extensions.items():
            if len((name + ext).encode("utf-8")) > 255:
                raise ValueError("Generated filename exceeds 255 UTF-8 bytes")
            relative_path = str(PurePosixPath(folder) / (name + ext))
            result[artifact] = str(contained(root, relative_path))
    keys = [str(Path(path).absolute()).casefold() for path in result.values()]
    if len(keys) != len(set(keys)):
        raise ValueError(
            "OCR output and original resolve to the same file; change a destination or filename template"
        )
    return result


def validate_job_paths(job, paths):
    for target in [*job.get("outputs", {}).values(), job.get("archive")]:
        if not target:
            continue
        target = Path(target)
        for root in (paths.output, paths.originals):
            try:
                relative = target.relative_to(root)
            except ValueError:
                continue
            contained(root, str(relative))
            break
        else:
            raise ValueError("Job destination is outside the output/originals mounts")
