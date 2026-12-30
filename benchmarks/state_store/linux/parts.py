"""M7.4.4 follow-up (VNODE-602): the parts of a tip flush, a boundary and ``maintain()``, timed.

Benchmark only (not in CI). The uncached-disk re-measure
(``results/linux_quiet_rerun_uncached_*.json``) found that the commit gate fails with
a reap pending, and that ``maintain()`` takes 2.4-48.5 s, but not which part of either
takes the time. This wrapper runs one probe script unchanged, in the same process, with
timers on the store's own functions, and adds what they saw to the probe's result line::

    python parts.py <probe script> <its arguments...>

``quiet_rerun.py`` runs it in place of the probe (the driver puts this path in front of
the probe's in the container command; ``parts_remeasure.sh``). Timed, per call, with
the calling thread:

* ``StateStore.flush``: the whole flush, by label (``tip``, ``boundary``, ``drain``);
* ``StateStore._reap``: the retired groups' rows deleted inside the flush (REAP_ROWS per
  flush, in the flush's transaction, on the tip path), and the rows it deleted;
* ``StateStore._collect_groups``: the group retirement; the gate's ``RvStore`` writes the
  block's UTxO overlay here too, in the same transaction;
* ``state_store.store._drop_cached``: a page drop (``posix_fadvise(DONTNEED)``);
* ``StateStore.maintain`` and, inside it, each ``_wal_checkpoint`` (mode, seconds, and
  SQLite's busy, log and checkpointed frame counts) and ``_passive_until_short``;
* ``snapshots.freeze_drep_pulser_inputs``: the boundary's pulser copies (the build).

The rest of a flush (its map writes and the commit, whose WAL ``fdatasync`` is the
storage's: compare ``probe-io``) is the flush minus its timed parts. No node code
changes: the timers wrap the functions by attribute, as the probes' own subclasses do.

``parts.json`` next to this file (written by the driver) may say ``{"sync": true}``:
then ``os.sync()`` runs first and its seconds are recorded (the case starts with no
dirty pages left over from the case before; ``sync(2)`` is system-wide, so it reaches
the host's disk from inside the container).
"""

from __future__ import annotations

import io
import json
import os
import runpy
import sys
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
EVENTS: list[dict[str, Any]] = []
_LOCK = threading.Lock()


def _record(name: str, t0: float, t1: float, **extra: Any) -> None:
    with _LOCK:
        EVENTS.append({"name": name, "thread": threading.get_ident(), "t0": t0, "t1": t1, **extra})


def _timed(name: str, fn: Any, result: Any = None) -> Any:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        out: Any = None
        try:
            out = fn(*args, **kwargs)
            return out
        finally:
            extra = result(args, kwargs, out) if result is not None else {}
            _record(name, t0, time.perf_counter(), **extra)

    wrapper.__wrapped__ = fn  # type: ignore[attr-defined]
    return wrapper


def install() -> None:
    """Timers on the store's functions (before the probe imports anything by name)."""
    from vibe.cardano.ledger.state_store import StateStore, snapshots
    from vibe.cardano.ledger.state_store import store as store_mod

    def flush_label(args: Any, kwargs: Any, _out: Any) -> dict[str, Any]:
        label = kwargs.get("label")
        return {"label": label.decode() if isinstance(label, bytes) else None}

    StateStore.flush = _timed("flush", StateStore.flush, flush_label)
    StateStore._reap = _timed(
        "reap", StateStore._reap, lambda a, k, out: {"rows": out if isinstance(out, int) else None}
    )
    StateStore._collect_groups = _timed("collect", StateStore._collect_groups)
    StateStore.maintain = _timed("maintain", StateStore.maintain, lambda a, k, out: {"done": out})
    store_mod._drop_cached = _timed("drop", store_mod._drop_cached)

    def ckpt(args: Any, kwargs: Any, out: Any) -> dict[str, Any]:
        mode = args[1] if len(args) > 1 else kwargs.get("mode")
        busy, log, done = out if isinstance(out, tuple) and len(out) == 3 else (None,) * 3
        return {"mode": mode, "busy": busy, "log": log, "checkpointed": done}

    store_mod._wal_checkpoint = _timed("checkpoint", store_mod._wal_checkpoint, ckpt)
    store_mod._passive_until_short = _timed("passive", store_mod._passive_until_short)
    snapshots.freeze_drep_pulser_inputs = _timed(
        "pulser_build", snapshots.freeze_drep_pulser_inputs
    )


def _within(outer: dict[str, Any], e: dict[str, Any]) -> bool:
    return e["thread"] == outer["thread"] and outer["t0"] <= e["t0"] and e["t1"] <= outer["t1"]


def summary(start: float) -> dict[str, Any]:
    """Each flush and maintain() call with its timed parts; times relative to ``start``."""

    def s(x: float) -> float:
        return round(x, 4)

    flushes, maints = [], []
    for e in EVENTS:
        if e["name"] == "flush":
            kids = [k for k in EVENTS if k is not e and _within(e, k)]
            parts: dict[str, float] = {}
            for k in kids:
                parts[k["name"]] = parts.get(k["name"], 0.0) + k["t1"] - k["t0"]
            reaped = sum(k.get("rows") or 0 for k in kids if k["name"] == "reap")
            total = e["t1"] - e["t0"]
            timed = sum(parts.get(n, 0.0) for n in ("reap", "collect", "drop"))
            flushes.append(
                {
                    "at_s": s(e["t0"] - start),
                    "label": e.get("label"),
                    "seconds": s(total),
                    "reap_s": s(parts.get("reap", 0.0)),
                    "reap_rows": reaped,
                    "collect_s": s(parts.get("collect", 0.0)),
                    "drop_s": s(parts.get("drop", 0.0)),
                    "checkpoint_s": s(parts.get("checkpoint", 0.0)),
                    "rest_s": s(total - timed),
                }  # fmt: skip
            )
        elif e["name"] == "maintain":
            kids = sorted(
                (k for k in EVENTS if k is not e and _within(e, k)), key=lambda k: k["t0"]
            )
            maints.append(
                {
                    "at_s": s(e["t0"] - start),
                    "seconds": s(e["t1"] - e["t0"]),
                    "done": e.get("done"),
                    "checkpoints": [
                        {
                            "mode": k["mode"],
                            "seconds": s(k["t1"] - k["t0"]),
                            "busy": k["busy"],
                            "log": k["log"],
                            "checkpointed": k["checkpointed"],
                        }
                        for k in kids
                        if k["name"] == "checkpoint"
                    ],
                    "passive_s": s(sum(k["t1"] - k["t0"] for k in kids if k["name"] == "passive")),
                    "drop_s": s(sum(k["t1"] - k["t0"] for k in kids if k["name"] == "drop")),
                }  # fmt: skip
            )
    builds = [
        {"at_s": s(e["t0"] - start), "seconds": s(e["t1"] - e["t0"])}
        for e in EVENTS
        if e["name"] == "pulser_build"
    ]
    return {"flushes": flushes, "maintain": maints, "pulser_builds": builds}


class _Tee(io.TextIOBase):
    """Stdout passed through, the last complete line kept (the probe's result)."""

    def __init__(self, real: Any) -> None:
        self.real, self.buf, self.last = real, "", ""

    def write(self, text: str) -> int:
        self.real.write(text)
        self.buf += text
        *done, self.buf = self.buf.split("\n")
        for line in done:
            if line.strip():
                self.last = line
        return len(text)

    def flush(self) -> None:
        self.real.flush()


def main() -> int:
    target, args = Path(sys.argv[1]).resolve(), sys.argv[2:]
    conf_path = HERE / "parts.json"
    conf = json.loads(conf_path.read_text()) if conf_path.is_file() else {}
    synced: dict[str, Any] = {"sync": bool(conf.get("sync"))}
    if synced["sync"]:
        t = time.perf_counter()
        os.sync()
        synced["sync_s"] = round(time.perf_counter() - t, 3)
    sys.path.insert(0, str(target.parent))  # the probes import their siblings
    install()
    sys.argv = [str(target), *args]
    tee = _Tee(sys.stdout)
    sys.stdout = tee
    load0 = round(os.getloadavg()[0], 2)
    start = time.perf_counter()
    code: Any = 0
    try:
        runpy.run_path(str(target), run_name="__main__")
    except SystemExit as e:
        code = e.code
    finally:
        sys.stdout = tee.real
    if code not in (0, None):
        return code if isinstance(code, int) else 1
    row = json.loads(tee.last) if tee.last.startswith("{") else {}
    row["parts"] = {
        **synced,
        "load_1m_start": load0,
        "load_1m_end": round(os.getloadavg()[0], 2),
        "probe": target.name,
        **summary(start),
    }
    print(json.dumps(row))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
