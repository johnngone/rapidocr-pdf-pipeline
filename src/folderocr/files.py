from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import shutil
import sys
import uuid
from pathlib import Path

SUPPORTED = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def sha256(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint(path: Path):
    stat = path.stat()
    return f"{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}"


def sync_dir(path: Path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    sync_dir(path.parent)


def publish(source: Path, destination: Path):
    """Atomic publication without replacing a file, including on Linux."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        rename = getattr(libc, "renameat2", None)
        if rename is not None:
            if (
                rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1)
                == 0
            ):
                sync_dir(destination.parent)
                return
            error = ctypes.get_errno()
            if error not in {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP}:
                raise OSError(error, os.strerror(error), str(destination))
    if os.name == "nt":
        os.rename(source, destination)  # Windows does not overwrite.
    else:
        os.link(source, destination)
        source.unlink()
    sync_dir(destination.parent)


def verified_copy(source: Path, destination: Path, expected: str):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if sha256(destination) == expected:
            return
        raise FileExistsError(f"Refusing to replace {destination}")
    temporary = destination.with_name(
        "." + destination.name + ".partial-" + uuid.uuid4().hex
    )
    try:
        with source.open("rb") as reader, temporary.open("xb") as writer:
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
            writer.flush()
            os.fsync(writer.fileno())
        if sha256(temporary) != expected:
            raise IOError("Copied file failed SHA-256 verification")
        publish(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def contained(root: Path, relative: str):
    value = Path(relative)
    if value.is_absolute() or any(part in {"..", ""} for part in value.parts):
        raise ValueError("Expected a relative path inside the mounted folder")
    target = root / value
    if root.resolve() not in target.resolve().parents:
        raise ValueError("Path escapes its mounted folder")
    # Do not follow any user-controlled symlink component.
    cursor = target
    while cursor != root:
        if cursor.is_symlink():
            raise ValueError("Symlink paths are not accepted")
        cursor = cursor.parent
    return target


def supported(path: Path):
    return path.suffix.lower() in SUPPORTED and not any(
        part.startswith(".") for part in path.parts
    )
