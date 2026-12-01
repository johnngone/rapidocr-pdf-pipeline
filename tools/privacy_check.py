"""Audit only Git's proposed public files. Never prints matching private values.

Extra private literals may be supplied via PRIVACY_FORBIDDEN (JSON string array).
They are read in memory, not stored in the repository or audit report.
"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import struct

PUBLIC_ICONS = {
    "src/folderocr/static/favicon-16x16.png": 16,
    "src/folderocr/static/favicon-32x32.png": 32,
    "src/folderocr/static/apple-touch-icon.png": 180,
    "src/folderocr/static/icon-192.png": 192,
    "src/folderocr/static/icon-512.png": 512,
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--staged", action="store_true")
    args = parser.parse_args()
    command = (
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"]
        if args.staged
        else ["git", "ls-files", "-z"]
    )
    files = subprocess.check_output(command).decode().strip("\0").split("\0")
    patterns = {
        "email address": re.compile(
            rb"[A-Za-z0-9_.+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"
        ),
        "private local path": re.compile(
            rb"(?i)(?:[A-Z]:[\\/](?:Users|Documents|Desktop|home)[\\/]|/(?:Users|home)/[a-z0-9_.-]+/)"
        ),
        "private key": re.compile(
            rb"-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----"
        ),
        "credential": re.compile(
            rb"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[A-Z0-9]{16})"
        ),
    }
    forbidden = json.loads(os.getenv("PRIVACY_FORBIDDEN", "[]"))
    failures = []
    for name in filter(None, files):
        path = Path(name)
        if args.staged:
            data = subprocess.check_output(["git", "show", ":" + name])
        else:
            data = path.read_bytes()
        searchable = data
        if path.suffix == ".ttf":
            # Glyph instructions are arbitrary binary and can resemble an email.
            # Scan the font's actual name/metadata strings instead.
            count = struct.unpack_from(">H", data, 4)[0]
            searchable = b""
            for index in range(count):
                tag, _, offset, _ = struct.unpack_from(">4sIII", data, 12 + index * 16)
                if tag != b"name":
                    continue
                _, records, storage = struct.unpack_from(">HHH", data, offset)
                for record in range(records):
                    platform, _, _, _, length, start = struct.unpack_from(
                        ">HHHHHH", data, offset + 6 + record * 12
                    )
                    raw = data[
                        offset + storage + start : offset + storage + start + length
                    ]
                    searchable += (
                        raw.decode(
                            "utf-16-be" if platform in {0, 3} else "latin1",
                            errors="replace",
                        ).encode()
                        + b"\n"
                    )
        public_icon = name in PUBLIC_ICONS
        if public_icon:
            # Only these generated public icons may bypass the document ban.
            # Reject metadata chunks, so source paths and author tags cannot hide here.
            size = PUBLIC_ICONS[name]
            if data[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack_from(
                ">II", data, 16
            ) != (size, size):
                failures.append((name, "invalid public icon"))
            offset = 8
            while offset + 12 <= len(data):
                length = struct.unpack_from(">I", data, offset)[0]
                if data[offset + 4 : offset + 8] not in {b"IHDR", b"IDAT", b"IEND"}:
                    failures.append((name, "unexpected public icon metadata"))
                offset += length + 12
        if not public_icon and path.suffix.lower() in {
            ".pdf",
            ".jpg",
            ".jpeg",
            ".png",
            ".tif",
            ".tiff",
            ".sqlite3",
            ".log",
            ".onnx",
        }:
            failures.append((name, "document, runtime artifact, or model binary"))
        if any(
            p in {".runtime", ".models", ".venv", "artifacts", "folders", "__pycache__"}
            for p in path.parts
        ):
            failures.append((name, "private/runtime directory"))
        for reason, pattern in patterns.items():
            if pattern.search(searchable):
                failures.append((name, reason))
        for literal in forbidden:
            if (
                literal.casefold() in name.casefold()
                or literal.encode().lower() in data.lower()
            ):
                failures.append((name, "private literal"))
    if failures:
        for name, reason in failures:
            print(f"FAIL {name}: {reason}")
        raise SystemExit(1)
    print(
        f"Privacy audit passed: {len(list(filter(None, files)))} public files; no matched private content."
    )


if __name__ == "__main__":
    main()
