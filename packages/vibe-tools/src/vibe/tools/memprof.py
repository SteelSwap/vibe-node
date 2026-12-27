"""Per-component memory attribution for a running vibe-node process (VNODE-15).

Three independent views, so each one checks the others:

* **owner (reachability)**: the deep size of each component's root objects, walking
  ``gc.get_referents``; an object reachable from two components is charged to the
  first one registered, so the components add up without double counting.
* **allocation site (tracemalloc)**: traced bytes grouped by the first stack frame
  that falls in a component's source files.
* **RSS steps**: the resident set before and after each component is built, when the
  caller builds them one at a time (``step``).

Native buffers that tracemalloc cannot see (pyarrow's memory pool, sqlite's page cache,
memory-mapped files) are reported as their own rows where the library exposes them.

The comparison against the Haskell node's RSS on the same sync run belongs to the
preview soak (m7.0.13's external sampler gives the process RSS); this module gives the
breakdown inside our process.

Stdlib only. Usage::

    prof = ComponentProfiler()
    prof.start()
    try:
        with prof.step("ImmutableDB index"):
            db = open_immutable_db(...)
        prof.register("ImmutableDB index", db)
        report = prof.report()
    finally:
        prof.stop()
"""

from __future__ import annotations

import gc
import os
import subprocess
import sys
import time
import tracemalloc
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = ["DEFAULT_COMPONENTS", "ComponentProfiler", "deep_size", "rss_bytes"]

#: Component -> path fragments of the source files whose allocations it owns.
#: Order matters: the first matching component wins.
DEFAULT_COMPONENTS: dict[str, tuple[str, ...]] = {
    "ImmutableDB index": ("vibe/cardano/storage/immutable", "vibe/cardano/storage/immutable_db/"),
    "VolatileDB": ("vibe/cardano/storage/volatile_db/",),
    "LedgerDB (UTxO tables)": (
        "vibe/cardano/storage/ledger",
        "vibe/cardano/storage/ledger_db/",
    ),
    "ChainDB": ("vibe/cardano/storage/chain", "vibe/cardano/storage/chaindb"),
    "Ledger state (accounts, pools, DReps)": ("vibe/cardano/ledger/",),
    "Consensus": ("vibe/cardano/consensus/", "vibe/cardano/protocol/"),
    "Mempool": ("vibe/cardano/mempool/",),
    "Network": ("vibe/cardano/network/", "vibe/core/multiplexer/"),
    "Plutus": ("vibe/cardano/plutus/", "uplc/"),
}


def rss_bytes() -> int:
    """Current resident set size of this process (Linux ``/proc``, else ``ps``)."""
    statm = Path("/proc/self/statm")
    if statm.exists():
        return int(statm.read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    out = subprocess.run(
        ["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True, check=True
    )
    return int(out.stdout.strip()) * 1024


def _native_rows() -> dict[str, int]:
    """Allocations outside tracemalloc that a loaded library can report itself."""
    rows: dict[str, int] = {}
    pa = sys.modules.get("pyarrow")
    if pa is not None:
        rows["pyarrow memory pool"] = int(pa.total_allocated_bytes())
    return rows


def deep_size(roots: list[Any], seen: set[int]) -> tuple[int, int]:
    """(bytes, objects) reachable from ``roots`` and not yet in ``seen`` (updated).

    Modules, classes and functions are not descended into: they are code, shared by
    every component. pyarrow objects count only their Python header: their
    ``__sizeof__`` reports the Arrow buffers, which ``_native_rows`` already reports as
    the pyarrow memory pool.
    """
    import types

    skip = (types.ModuleType, type, types.FunctionType, types.BuiltinFunctionType, types.CodeType)
    total = count = 0
    stack = list(roots)
    while stack:
        o = stack.pop()
        i = id(o)
        if i in seen or isinstance(o, skip):
            continue
        seen.add(i)
        t = type(o)
        total += t.__basicsize__ if t.__module__.startswith("pyarrow") else sys.getsizeof(o)
        count += 1
        stack.extend(gc.get_referents(o))
    return total, count


@dataclass
class ComponentProfiler:
    components: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: dict(DEFAULT_COMPONENTS)
    )
    nframes: int = 25
    #: tracemalloc's own bookkeeping inflates RSS; run once with ``trace=False`` for
    #: owner sizes and RSS steps, once with ``trace=True`` for allocation sites.
    trace: bool = True
    _roots: dict[str, list[Any]] = field(default_factory=dict)
    _steps: dict[str, dict[str, float]] = field(default_factory=dict)
    _rss0: int = 0
    _started_tracing: bool = False

    def start(self) -> None:
        gc.collect()
        self._rss0 = rss_bytes()
        if self.trace and not tracemalloc.is_tracing():
            tracemalloc.start(self.nframes)
            self._started_tracing = True

    def stop(self) -> None:
        """End the tracing :meth:`start` began; a trace someone else started is left on.

        Tracing with ``nframes`` frames slows every allocation in the process until it
        stops: left on by a test, it made each later test in that pytest worker about
        14 times slower.
        """
        if self._started_tracing:
            tracemalloc.stop()
            self._started_tracing = False

    def register(self, component: str, *roots: Any) -> None:
        """Charge the objects reachable from ``roots`` to ``component``."""
        self._roots.setdefault(component, []).extend(roots)

    @contextmanager
    def step(self, component: str) -> Iterator[None]:
        """Record RSS and traced bytes around building one component."""
        gc.collect()
        r0, t0, w0 = (
            rss_bytes(),
            tracemalloc.get_traced_memory()[0],
            time.perf_counter(),
        )  # (0, 0) untraced
        n0 = sum(_native_rows().values())
        yield
        gc.collect()
        self._steps[component] = {
            "rss_delta_bytes": rss_bytes() - r0,
            "traced_delta_bytes": tracemalloc.get_traced_memory()[0] - t0,
            "native_delta_bytes": sum(_native_rows().values()) - n0,
            "seconds": round(time.perf_counter() - w0, 2),
        }

    def _site_attribution(self) -> dict[str, int]:
        snap = tracemalloc.take_snapshot()
        out: dict[str, int] = {}
        patterns = [
            (c, tuple(p.replace("/", os.sep) for p in ps)) for c, ps in self.components.items()
        ]
        for stat in snap.statistics("traceback"):
            comp = "other"
            for frame in stat.traceback:  # most recent call first
                fn = frame.filename
                hit = next((c for c, ps in patterns if any(p in fn for p in ps)), None)
                if hit is not None:
                    comp = hit
                    break
            out[comp] = out.get(comp, 0) + stat.size
        return out

    def report(self) -> dict[str, Any]:
        gc.collect()
        seen: set[int] = {id(self), id(self._roots)}
        seen.update(id(v) for v in self._roots.values())
        owner = {}
        for comp, roots in self._roots.items():
            size, objs = deep_size(roots, seen)
            owner[comp] = {"bytes": size, "objects": objs}
        traced_total = tracemalloc.get_traced_memory()[0] if tracemalloc.is_tracing() else 0
        rss = rss_bytes()
        native = _native_rows()
        owned = sum(v["bytes"] for v in owner.values()) + sum(native.values())
        grown = rss - self._rss0
        return {
            "rss_bytes": rss,
            "rss_growth_bytes": grown,
            "traced_bytes": traced_total,
            "by_owner": owner,
            "by_allocation_site": self._site_attribution() if tracemalloc.is_tracing() else {},
            "native": native,
            "steps": self._steps,
            "owned_plus_native_bytes": owned,
            # VNODE-15 acceptance: attribution within 10% of what the process grew by
            "attribution_vs_rss_growth": round(owned / grown, 3) if grown > 0 else None,
        }
