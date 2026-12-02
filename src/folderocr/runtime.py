"""Small process-safety helpers shared by the CPU and isolated GPU runtimes."""

from pathlib import Path


class ResourcePressure(RuntimeError):
    def __init__(self, kind, message, required_mb=0):
        super().__init__(kind, message, required_mb)
        self.kind, self.message, self.required_mb = kind, message, required_mb

    def __str__(self):
        return self.message


def prefer_worker_oom():
    # Prefer losing a recoverable worker over the dashboard if the kernel kills.
    try:
        Path("/proc/self/oom_score_adj").write_text("500")
    except OSError:
        pass
