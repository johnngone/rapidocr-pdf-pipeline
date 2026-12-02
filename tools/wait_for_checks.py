"""Gate publication on parallel checks without discarding the local Docker builder."""

import json
import os
import subprocess
import time


def check_result(jobs):
    matches = [
        job for job in jobs if job["name"].split(" / ")[-1] == "Application checks"
    ]
    if len(matches) > 1:
        raise RuntimeError("Ambiguous application check jobs; refusing to publish")
    if not matches or matches[0]["status"] != "completed":
        return False
    if matches[0]["conclusion"] != "success":
        raise RuntimeError(
            "Application checks did not succeed; refusing to publish or export cache"
        )
    return True


def wait(fetch, timeout=900):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check_result(fetch()):
            print("Application checks passed")
            return
        time.sleep(5)
    raise TimeoutError("Application checks did not finish; refusing to publish")


def main():
    # Scope to this attempt so reruns cannot accept an older successful result.
    endpoint = (
        f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/runs/"
        f"{os.environ['GITHUB_RUN_ID']}/attempts/{os.environ['GITHUB_RUN_ATTEMPT']}/jobs?per_page=100"
    )

    def fetch():
        return json.loads(subprocess.check_output(["gh", "api", endpoint], timeout=30))[
            "jobs"
        ]

    wait(fetch)


if __name__ == "__main__":
    main()
