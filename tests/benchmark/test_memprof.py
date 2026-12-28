"""vibe.tools.memprof attributes memory to the component that owns it (VNODE-15).

Benchmark tooling: lives under tests/benchmark/, which the default suite skips.
"""

from __future__ import annotations

import tracemalloc

import pytest

from vibe.tools.memprof import ComponentProfiler, deep_size

pytestmark = pytest.mark.slow


def test_deep_size_counts_shared_objects_once() -> None:
    shared = [bytes(1000)]
    seen: set[int] = set()
    a, _ = deep_size([{"x": shared}], seen)
    b, _ = deep_size([{"y": shared}], seen)
    assert a > 1000
    assert b < 1000  # the shared 1000-byte payload was charged to the first owner


def test_owner_and_site_attribution() -> None:
    was_tracing = tracemalloc.is_tracing()
    prof = ComponentProfiler(components={"here": ("test_memprof",)})
    prof.start()
    try:
        with prof.step("here"):
            big = [bytes(64) + i.to_bytes(4, "little") for i in range(20_000)]
        prof.register("here", big)
        rep = prof.report()
    finally:
        prof.stop()
    # Left on, the 25-frame trace slowed every later test in the worker.
    assert tracemalloc.is_tracing() == was_tracing
    owned = rep["by_owner"]["here"]["bytes"]
    assert owned >= 20_000 * 68
    assert rep["by_allocation_site"].get("here", 0) >= 20_000 * 68
    assert rep["steps"]["here"]["traced_delta_bytes"] >= 20_000 * 68
