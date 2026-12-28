"""The program ``test_state_store_masked_locks`` runs: linked failures at random points of the store's locks.

M7.8.16b part b (VNODE-660), the acceptance of PR #208's question 39. Run as::

    python _store_lock_stress.py SEED RUNS ROOT

Each run opens a store in the run's own ``ResourceRegistry`` (S6's recipe: the store
allocated with ``close`` as its release, ``run_maintenance`` forked as a linked thread),
with a boundary backlog pending and a scan pinning the WAL, so that the maintenance loop
steps every few milliseconds and takes ``_maint_lock`` and ``_lock`` on each step. A linked
reader thread does point reads and scans in a tight loop (``_lock`` and the scan locks).
The registry's owner, on the main thread or on a worker, does tip-path work in a tight
loop (point reads, ``next_serial``, tip flushes, scans, ``checkpoint``). A linked thread
then fails after a random delay. The phases:

* ``loop``: nobody holds a lock for long, so the failure lands at random points of the
  acquire, the body and the release of every store lock, on the owner (as
  ``ExceptionInLinkedThread``) and on the workers (as the registry's ``AsyncCancelled``
  when it closes);
* ``wait-lock``: a registry thread holds ``_lock``; the owner waits for it;
* ``wait-scan``: a registry thread holds the scan locks for 0.3 s (a slow step); the
  owner's scan waits in ``_fetch`` when the failure arrives;
* ``wait-maint``: a registry thread, older than the maintenance loop, holds
  ``_maint_lock``; the loop's step waits for it and is cancelled first;
* ``close-waits``: the holder holds ``_maint_lock`` and the owner calls ``close``, which
  waits for it under ``_lock``; the registry's own ``close`` of the store must finish it.

Every run must end with ``ExceptionInLinkedThread`` on the owner within 2 s of the failure
(plan module 8.16's bound), with every store lock free (another thread takes and releases
each within 2 s), no maintenance driver left and the store's writer closed. A run that
hangs is reported by the watchdog (exit status 3); a broken check exits with status 4,
and a run that ends correctly but past the 2 s bound with status 5 (``OVER-BOUND``).
The last run is not caught: the process exits with status 1, as a node does
(TopLevel.hs:151-161, see ``vibe.core.resource_registry``).

ROOT is on a RAM filesystem where the machine has one (the test's ``ram_store_dir``,
``vibe.cardano.testing.ram_dir``; M7.8.16d, VNODE-761). The bounds here are about locks,
but each run opens, flushes and closes a store, and each of those pays ``fsync`` calls
(``synchronous=FULL``; an open autocommits each of its 13 schema statements). On a disk
shared with a loaded test suite an ``fsync`` took 0.44 s at the median, 0.77 s at p90 and
1.36 s at most (ext4, the devnet host, 2026-12-27), so the watchdog's 10 s caught runs
that were waiting on the disk: every stuck frame of those HUNG reports was a sqlite sync,
none a held lock. On RAM the syncs return at once; a stranded lock still hangs a run.
"""

from __future__ import annotations

import faulthandler
import os
import random
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj
from vibe.cardano.ledger.core.state.stake import StakeWithDelegation
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store.changelog import StaleVersionError
from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE
from vibe.cardano.ledger.state_store.snapshots import _materialize_snap_shot
from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry

EXIT_BOUND_S = 2.0  # plan module 8.16: a crashed node thread ends the process within 2 s
PHASES = ("loop", "loop", "loop", "wait-lock", "wait-scan", "wait-maint", "close-waits")
_GONE = (RuntimeError, StaleVersionError, sqlite3.Error)  # the store closed under a worker


def _cred(rng: random.Random) -> Any:
    return key_hash_obj(rng.randbytes(28))


def _watchdog(deadline: list[Any]) -> None:
    while time.monotonic() < deadline[0]:
        time.sleep(0.05)
    print(f"HUNG in {deadline[2]} after {time.monotonic() - deadline[1]:.2f} s", file=sys.stderr)
    faulthandler.dump_traceback(all_threads=True)
    sys.stderr.flush()
    os._exit(3)


def _broken(what: str) -> None:
    print(f"BROKEN {what}", file=sys.stderr, flush=True)
    os._exit(4)


def _over_bound(what: str) -> None:
    """A run ended correctly but later than ``EXIT_BOUND_S``: a timing failure, kept apart
    from ``BROKEN`` (a wrong outcome or a lock left held) so that a report names it.
    """
    print(f"OVER-BOUND {what}", file=sys.stderr, flush=True)
    os._exit(5)


def _free(lock: Any) -> bool:
    """Whether another thread can take and release ``lock`` within 2 s (no one holds it)."""
    done = threading.Event()

    def take() -> None:
        with lock:
            pass
        done.set()

    threading.Thread(target=take, daemon=True).start()
    return done.wait(2)


def _tip(store: StateStore, m: Any, rng: random.Random, label: bytes) -> Any:
    m = m.copy()
    for _ in range(5):
        m[_cred(rng)] = CompactCoin(rng.randrange(1, 1 << 40))
    store.flush([m], label=label)
    return m


def _backlog(store: StateStore, rng: random.Random) -> Iterator[Any]:
    """A boundary build with a scan open across it: a backlog pending, the scan returned."""
    active = {
        _cred(rng): StakeWithDelegation(
            unsafe_non_zero(CompactCoin(rng.randrange(1, 1 << 40))), KeyHash(rng.randbytes(28))
        )
        for _ in range(200)
    }
    pin = store.anchor_map(INSTANT_STAKE).ordered_items()
    next(pin)  # a reader's read transaction pins the WAL
    store.bulk_section(lambda: _materialize_snap_shot(store, active, {}))
    if not store.maintenance_pending:
        _broken("the boundary left no backlog")
    return pin


def _reader(store: StateStore, keys: list[Any], rng: random.Random) -> None:
    """A linked worker: point reads and short scans until the store closes.

    A flush on the owner makes the anchor view stale (``StaleVersionError``): take a new one.
    """
    while not store._closed:
        try:
            anchor = store.anchor_map(INSTANT_STAKE)
            for _ in range(20):
                keys[rng.randrange(len(keys))] in anchor  # noqa: B015 - a point read
            for _kv in store.anchor_map(INSTANT_STAKE).ordered_items():
                pass
        except StaleVersionError:
            continue
        except _GONE:
            return


def _hold(locks: list[Any], held: threading.Event, for_s: float | None = None) -> None:
    """A registry thread holding ``locks`` for ``for_s`` seconds, or until the registry cancels it.

    Nested ``with`` statements, not an ``ExitStack``: a ``MaskedLock`` is used in a
    ``with`` statement only (its ``__exit__`` is the bare lock's, looked up on entry).
    """
    if locks:
        with locks[0]:
            _hold(locks[1:], held, for_s)
        return
    held.set()
    end = time.monotonic() + (for_s if for_s is not None else 3600.0)
    while time.monotonic() < end:
        time.sleep(0.001)


def _owner(
    store: StateStore,
    m: Any,
    keys: list[Any],
    rng: random.Random,
    phase: str,
    scan: Iterator[Any] | None,
) -> None:
    """The registry's owner: tip-path work until the linked failure arrives."""
    if phase == "close-waits":
        store.close()  # waits for ``_maint_lock`` under ``_lock``
        _broken("close returned while the holder held _maint_lock")
    if scan is not None:  # ``wait-scan``: its next batch waits for the held scan lock
        for _kv in scan:
            pass
        _broken("the scan finished while the holder held its lock")
    i = 0
    while True:
        i += 1
        store.next_serial()
        keys[i % len(keys)] in m  # noqa: B015 - a point read (the anchor's, or the diff's)
        if i % 8 == 0:
            m = _tip(store, m, rng, b"t%d" % i)
        if i % 32 == 0:
            for _kv in store.anchor_map(INSTANT_STAKE).ordered_items():
                pass
        if i % 64 == 0:
            store.checkpoint()


def _run(root: Path, rng: random.Random, phase: str, on_main: bool, *, catch: bool = True) -> Any:
    """One run; returns (the owner's exception, seconds from the failure to the exit, store)."""
    out: dict[str, Any] = {"exc": None, "crashed": None, "end": None, "store": None}
    delay = rng.uniform(0, 0.012) if phase == "loop" else rng.uniform(0.02, 0.05)
    seed = rng.getrandbits(32)

    def crash() -> None:
        time.sleep(delay)
        out["crashed"] = time.monotonic()
        raise ZeroDivisionError("boom")

    def body() -> None:
        r = random.Random(seed)
        with with_registry() as rr:
            _key, store = rr.allocate(lambda _rid: StateStore.open(root), StateStore.close)
            out["store"] = store
            m = store.empty_map(INSTANT_STAKE)
            keys = [_cred(r) for _ in range(60)]
            for k in keys:
                m[k] = CompactCoin(r.randrange(1, 1 << 40))
            store.flush([m], label=b"v0")
            pin = _backlog(store, r)
            held = threading.Event()
            if phase in ("wait-maint", "close-waits"):  # older than the loop: cancelled after it
                rr.fork_thread("holder", lambda: _hold([store._maint_lock], held))
                assert held.wait(5)
            rr.fork_linked_thread(
                "ledgerdb-maintenance", lambda: store.run_maintenance(poll=0.002)
            )
            rr.fork_linked_thread("reader", lambda: _reader(store, keys, random.Random(seed)))
            if phase == "wait-lock":
                rr.fork_thread("holder", lambda: _hold([store._lock], held))
                assert held.wait(5)
            scan = None
            if phase == "wait-scan":  # opened first, so that the holder holds its scan lock
                scan = store.anchor_map(INSTANT_STAKE).ordered_items()
                next(scan)
                # held as long as a slow step: the scan's own release, in its ``finally``, then
                # waits for it (a release never waits on a holder that only the close ends)
                locks = list(store._scan_locks.values())
                rr.fork_thread("holder", lambda: _hold(locks, held, 0.3))
                assert held.wait(5)
            rr.fork_linked_thread("crasher", crash)
            del pin  # dropped at the close: the lease's finaliser gives the reader back
            _owner(store, m, keys, r, phase, scan)

    def guarded() -> None:
        try:
            body()
        except BaseException as exc:
            out["exc"] = exc
        out["end"] = time.monotonic()

    if not catch:
        body()  # the failure ends the process
        _broken("the last run returned")
    if on_main:
        guarded()
    else:
        worker = threading.Thread(target=guarded, name="registry-owner")
        worker.start()
        worker.join(30)
        if worker.is_alive():
            _broken("the registry owner hung")
    took = (out["end"] - out["crashed"]) if out["crashed"] is not None else float("inf")
    return out["exc"], took, out["store"]


def _check(store: StateStore, what: str) -> None:
    locks: list[tuple[str, Any]] = [("_lock", store._lock), ("_maint_lock", store._maint_lock)]
    locks += [("a scan lock", lk) for lk in list(store._scan_locks.values())]
    for name, lk in locks:
        if not _free(lk):
            _broken(f"{what}: {name} left held")
    if store._maint_drivers:
        _broken(f"{what}: a maintenance driver left registered")
    try:
        store._db.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        pass  # closed
    else:
        _broken(f"{what}: the store's writer was left open (close did not finish)")


def main(argv: list[str]) -> None:
    seed, runs, root = int(argv[1]), int(argv[2]), Path(argv[3])
    rng = random.Random(seed)
    now = time.monotonic()
    deadline: list[Any] = [now + 60, now, "setup"]
    threading.Thread(target=_watchdog, args=(deadline,), daemon=True).start()
    worst: dict[str, float] = {}
    only = os.environ.get("STRESS_PHASE")  # diagnosis: one phase only
    for run in range(runs):
        phase = rng.choice(PHASES) if only is None else only
        on_main = rng.random() < 0.5
        what = f"run {run} ({phase}, owner on {'main' if on_main else 'a worker'})"
        start = time.monotonic()
        deadline[:] = [start + 10, start, what]
        exc, took, store = _run(root / f"r{run}", rng, phase, on_main)
        if not isinstance(exc, ExceptionInLinkedThread):
            _broken(f"{what}: the owner ended with {exc!r}")
        if took >= EXIT_BOUND_S:
            _over_bound(f"{what}: {took:.2f} s from the failure to the exit")
        worst[phase] = max(worst.get(phase, 0.0), took)
        _check(store, what)
    print("WORST " + " ".join(f"{p}={t:.3f}" for p, t in sorted(worst.items())), file=sys.stderr)
    sys.stderr.flush()
    now = time.monotonic()
    deadline[:] = [now + 10, now, "the last run"]
    _run(root / "last", rng, "loop", True, catch=False)


if __name__ == "__main__":
    main(sys.argv)
