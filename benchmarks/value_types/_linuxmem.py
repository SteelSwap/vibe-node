"""Linux memory accounting for the store benchmarks (run inside the benchmark container).

The UTxO-store decision (A1) turns on how a memory-mapped file is charged, which only
Linux shows directly:

* per process, ``/proc/<pid>/status``: ``RssAnon`` (heap, page cache sqlite keeps
  itself, pyarrow's pool), ``RssFile`` (file pages mapped into the process: an mmap'd
  store's touched pages), ``RssShmem`` and ``VmSwap``; the same fields
  ``vibe.tools.oracle.memsampler`` reads for the soak;
* per container, the cgroup v2 ``memory.current`` and ``memory.stat`` (``anon``,
  ``file``, ``active_file``, ``inactive_file``): the page cache a ``read()``-based
  store fills is charged here even though it is in no process's RSS. ``docker
  stats`` shows ``memory.current - inactive_file`` (memsampler's
  ``docker_stats_usage_bytes``).

Also: page-cache residency of one file (``mincore`` over a private mapping that never
touches the pages), dropping a file's clean pages from the page cache without
privileges (``posix_fadvise(POSIX_FADV_DONTNEED)``), and a copy that does not leave
the copied file in the cache (for the "cold" case).

Nothing here records hardware: only memory figures of this process and its cgroup.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import threading
from pathlib import Path

CGROUP = Path("/sys/fs/cgroup")
MB = 2**20


def proc_status(pid: int | str = "self") -> dict[str, float]:
    """RssAnon / RssFile / RssShmem / VmRSS / VmSwap / VmHWM in MB (Linux only)."""
    out: dict[str, float] = {}
    try:
        text = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return out
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in ("RssAnon", "RssFile", "RssShmem", "VmRSS", "VmSwap", "VmHWM"):
            out[key] = round(int(rest.split()[0]) / 1024, 1)
    return out


def cgroup_memory() -> dict[str, float]:
    """The container's cgroup v2 memory: current, limit and the memory.stat split (MB)."""
    out: dict[str, float] = {}
    try:
        out["current"] = round(int((CGROUP / "memory.current").read_text()) / MB, 1)
        mx = (CGROUP / "memory.max").read_text().strip()
        out["max"] = -1.0 if mx == "max" else round(int(mx) / MB, 1)
        stat = {}
        for line in (CGROUP / "memory.stat").read_text().splitlines():
            k, _, v = line.partition(" ")
            stat[k] = int(v)
    except OSError:
        return out
    for k in ("anon", "file", "active_file", "inactive_file", "file_mapped", "shmem"):
        if k in stat:
            out[k] = round(stat[k] / MB, 1)
    if "current" in out and "inactive_file" in out:
        out["docker_stats"] = round(out["current"] - out["inactive_file"], 1)
    return out


def memory_events() -> dict[str, int]:
    """Cgroup ``memory.events`` counters (high, max, oom, oom_kill)."""
    try:
        return {
            k: int(v)
            for k, _, v in (
                ln.partition(" ") for ln in (CGROUP / "memory.events").read_text().splitlines()
            )
        }
    except OSError:
        return {}


def swap_activity() -> dict[str, int]:
    """Kernel-wide swap-in/out page counters (``/proc/vmstat``), for per-row deltas."""
    out = {}
    try:
        for line in Path("/proc/vmstat").read_text().splitlines():
            k, _, v = line.partition(" ")
            if k in ("pswpin", "pswpout"):
                out[k] = int(v)
    except OSError:
        pass
    return out


_libc = None


def _lib():
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        _libc.mmap.restype = ctypes.c_void_p
        _libc.mmap.argtypes = [
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_long,
        ]
        _libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        _libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]
    return _libc


def page_cache_mb(path: Path | str) -> float:
    """MB of ``path`` resident in the page cache (``mincore``; touches no page)."""
    size = os.path.getsize(path)
    if size == 0:
        return 0.0
    lib = _lib()
    fd = os.open(path, os.O_RDONLY)
    try:
        prot_read, map_shared = 1, 1
        addr = lib.mmap(None, size, prot_read, map_shared, fd, 0)
        if addr in (None, ctypes.c_void_p(-1).value):
            return -1.0
        try:
            pg = os.sysconf("SC_PAGE_SIZE")
            n = (size + pg - 1) // pg
            vec = ctypes.create_string_buffer(n)
            if lib.mincore(ctypes.c_void_p(addr), size, vec) != 0:
                return -1.0
            resident = sum(1 for b in vec.raw if b & 1)
        finally:
            lib.munmap(ctypes.c_void_p(addr), size)
    finally:
        os.close(fd)
    return round(resident * pg / MB, 1)


def _fadvise_dontneed(fd: int) -> None:
    if hasattr(os, "posix_fadvise"):  # not on macOS
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)


def drop_cache(path: Path | str) -> None:
    """Drop ``path``'s clean pages from the page cache (unprivileged)."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)  # dirty pages are not dropped; Linux allows fsync on a read-only fd
        _fadvise_dontneed(fd)
    finally:
        os.close(fd)


def cold_copy(src: Path, dst: Path, chunk: int = 64 * MB) -> None:
    """Copy ``src`` to ``dst`` leaving neither in the page cache afterwards.

    Written pages are flushed and dropped every 256 MB, so the copy never holds more
    than a few hundred MB of cache, whatever the file size.
    """
    with open(src, "rb", buffering=0) as fi, open(dst, "wb", buffering=0) as fo:
        done = 0
        while True:
            b = fi.read(chunk)
            if not b:
                break
            fo.write(b)
            done += len(b)
            if done % (4 * chunk) == 0:
                os.fsync(fo.fileno())
                _fadvise_dontneed(fo.fileno())
                _fadvise_dontneed(fi.fileno())
        os.fsync(fo.fileno())
        _fadvise_dontneed(fo.fileno())
        _fadvise_dontneed(fi.fileno())


def read_through(path: Path, chunk: int = 16 * MB) -> None:
    """Read ``path`` once (the "warm" case: its pages enter this cgroup's page cache)."""
    with open(path, "rb", buffering=0) as f:
        while f.read(chunk):
            pass


def sample(label: str, files: list[Path] | None = None) -> dict:
    """One row: process split, cgroup split, page-cache residency of the store files."""
    row: dict = {"at": label, "proc": proc_status(), "cgroup": cgroup_memory()}
    if files:
        row["page_cache_mb"] = round(sum(page_cache_mb(f) for f in files if f.exists()), 1)
    row["loadavg_1m"] = round(os.getloadavg()[0], 1)
    return row


class PeakProc:
    """Peak RssAnon / RssFile of this process and peak cgroup current, sampled at 20 Hz."""

    def __init__(self):
        self.peak = {"RssAnon": 0.0, "RssFile": 0.0, "cgroup_current": 0.0}
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _take(self):
        p = proc_status()
        c = cgroup_memory()
        self.peak["RssAnon"] = max(self.peak["RssAnon"], p.get("RssAnon", 0.0))
        self.peak["RssFile"] = max(self.peak["RssFile"], p.get("RssFile", 0.0))
        self.peak["cgroup_current"] = max(self.peak["cgroup_current"], c.get("current", 0.0))

    def _run(self):
        while not self._stop.wait(0.05):
            self._take()

    def __enter__(self):
        self._take()
        self._t.start()
        return self

    def __exit__(self, *e):
        self._stop.set()
        self._t.join()
        self._take()
