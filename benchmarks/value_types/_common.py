"""Shared helpers for the value-type and disk-map benchmarks (A8; VNODE-95..99, 15).

Every measurement that reports memory runs in a fresh interpreter (``run_child``) so
one candidate's garbage, interned objects and allocator arenas cannot leak into the
next one's numbers.
"""

from __future__ import annotations

import gc
import json
import os
import platform
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"


def rss_bytes() -> int:
    """Current resident set size of this process."""
    statm = Path("/proc/self/statm")
    if statm.exists():
        return int(statm.read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    out = subprocess.run(
        ["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True, check=True
    )
    return int(out.stdout.strip()) * 1024


def peak_rss_bytes() -> int:
    """Peak RSS so far (``ru_maxrss`` is bytes on macOS, KiB on Linux)."""
    import resource

    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r if sys.platform == "darwin" else r * 1024


def best_ns(fn: Callable[[], Any], n_ops: int, repeat: int = 5) -> float:
    """Best-of-``repeat`` wall time per operation in nanoseconds (GC disabled while timing)."""
    best = float("inf")
    for _ in range(repeat):
        gc.collect()
        was = gc.isenabled()
        gc.disable()
        t0 = time.perf_counter_ns()
        fn()
        dt = time.perf_counter_ns() - t0
        if was:
            gc.enable()
        best = min(best, dt / n_ops)
    return round(best, 1)


def machine() -> dict[str, Any]:
    """Generic machine description: core count and memory only, no host names."""
    mem = None
    try:
        if sys.platform == "darwin":
            mem = int(
                subprocess.run(
                    ["sysctl", "-n", "hw.memsize"], capture_output=True, text=True
                ).stdout
            )
        else:
            mem = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except Exception:  # noqa: BLE001 - informational only
        pass
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "os": platform.system(),
        "arch": platform.machine(),
        "cores": os.cpu_count(),
        "memory_gb": round(mem / 2**30) if mem else None,
    }


def run_child(
    script: Path, args: list[str], python: str | None = None, timeout: int = 1800
) -> dict:
    """Run ``script --child ...`` in a fresh interpreter and return its JSON line."""
    cmd = [python or sys.executable, str(script), "--child", *args]
    out = subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, env=os.environ.copy()
    )
    if out.returncode != 0:
        return {"error": out.stderr.strip().splitlines()[-1] if out.stderr.strip() else "failed"}
    lines = [ln for ln in out.stdout.splitlines() if ln.startswith("{")]
    return json.loads(lines[-1])


def emit(result: dict) -> None:
    """A child's single JSON result line, with the 1-minute load average at the end
    (the benchmark machine may be shared: a high load means noisier timings).
    """
    result["loadavg_1m"] = round(os.getloadavg()[0], 1)
    print(json.dumps(result), flush=True)


def write_results(name: str, payload: dict) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    payload = {"benchmark": name, "machine": machine(), **payload}
    path = RESULTS / f"{name}.json"
    path.write_text(json.dumps(payload, indent=1, sort_keys=False) + "\n")
    return path


class PeakRss:
    """Sample current RSS in a background thread; ``peak`` is the maximum seen."""

    def __init__(self, interval: float = 0.05) -> None:
        import threading

        self.interval = interval
        self.peak = rss_bytes()
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self.peak = max(self.peak, rss_bytes())

    def __enter__(self) -> PeakRss:
        self._t.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._t.join()
        self.peak = max(self.peak, rss_bytes())
