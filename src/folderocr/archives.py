"""Single-file 7z originals; verify extracted bytes before removing any source."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from .files import sha256


def executable():
    command = shutil.which("7zz") or shutil.which("7z")
    if not command and os.name == "nt":
        candidate = Path(os.environ.get("ProgramFiles", "")) / "7-Zip/7z.exe"
        if candidate.is_file():
            command = str(candidate)
    if not command:
        raise ValueError("7z archiving requires the 7zz or 7z executable")
    return command


def run(arguments, check=lambda: None, **kwargs):
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen([executable(), *arguments], stderr=errors, **kwargs)
        try:
            while process.poll() is None:
                check()
                time.sleep(0.1)
            if process.returncode:
                raise IOError("7z operation failed; original retained")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def extract(archive, destination, check=lambda: None):
    destination = Path(destination)
    temporary = destination.with_name(destination.name + ".extracting")
    try:
        # Archives created by this app contain exactly one source member.
        with temporary.open("wb") as stream:
            run(["x", "-so", "-bd", "-y", "--", str(archive)], check, stdout=stream)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def verify(archive, expected, check=lambda: None):
    with tempfile.TemporaryDirectory(
        prefix="archive-verify-", dir=Path(archive).parent
    ) as folder:
        restored = extract(archive, Path(folder) / "original", check)
        if sha256(restored) != expected:
            raise IOError("7z original failed extracted SHA-256 verification")


def prepare(snapshot, archive, level, expected, check=lambda: None, member_name=None):
    if archive.exists():
        verify(archive, expected, check)
        return archive
    temporary = archive.with_name(archive.name + ".partial")
    temporary.unlink(missing_ok=True)
    try:
        with snapshot.open("rb") as source:
            run(
                [
                    "a",
                    "-t7z",
                    f"-mx={level}",
                    "-mmt=1",
                    "-bd",
                    "-y",
                    "-si" + (member_name or snapshot.name),
                    str(temporary),
                ],
                check,
                stdin=source,
                stdout=subprocess.DEVNULL,
            )
        verify(temporary, expected, check)
        os.replace(temporary, archive)
        return archive
    finally:
        temporary.unlink(missing_ok=True)
