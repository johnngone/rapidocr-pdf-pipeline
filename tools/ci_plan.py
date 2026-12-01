"""Run release checks once when a branch and its release tag arrive together."""

import os
from pathlib import Path
import re
import subprocess
import tomllib


def plan(ref, version, tags):
    if ref.startswith("refs/tags/"):
        tag = ref.removeprefix("refs/tags/")
        if not re.fullmatch(r"v\d+\.\d+\.\d+", tag) or tag != "v" + version:
            raise ValueError("Release tag must match the package version")
    return ref != "refs/heads/main" or "v" + version not in tags


def main():
    version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    if f'__version__ = "{version}"' not in Path("src/folderocr/__init__.py").read_text():
        raise ValueError("Package and application versions must match")
    tags = subprocess.check_output(
        ["git", "tag", "--points-at", "HEAD"], text=True
    ).splitlines()
    run = plan(os.environ["GITHUB_REF"], version, tags)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        stream.write(f"run={str(run).lower()}\nversion={version}\n")
    print("Run checks" if run else "Release workflow checks this tagged commit")


if __name__ == "__main__":
    main()
