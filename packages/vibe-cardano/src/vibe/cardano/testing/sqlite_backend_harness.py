"""The conformance kit's harness for the sqlite UTxO backend, and its crash-durability child process.

:class:`SqliteHarness` drives
:class:`~vibe.cardano.storage.ledger_db.v2.sqlite_backend.SqliteTableBackend`
through :mod:`vibe.cardano.testing.table_backend_kit`, with the real objects
the kit's docstring asks a sqlite harness for:

* **crash injection** after *n* writes of a commit: the store's writer
  connection is wrapped (:class:`CrashingConnection`) so that every write
  statement it executes (each ``INSERT``/``UPDATE``/``DELETE``, each row of
  an ``executemany``, and ``COMMIT``) counts, and the armed one raises
  :class:`~vibe.cardano.storage.ledger_db.v2.reference_store.SimulatedCrash`
  before it runs. The open transaction is then abandoned (``flush`` rolls it
  back, which leaves the file as a power loss would: uncommitted WAL frames
  are never part of the database). The real-process counterpart, a
  ``SIGKILL`` at random points including inside a commit, is
  :func:`durability_child` driven by the storage tests;
* **restart** by opening a new ``StateStore`` and backend on the same file;
* **the read-transaction log** from ``set_trace_callback`` on every pooled
  reader connection: a record per ``BEGIN``, whether its first statement was
  the label read, and whether ``COMMIT`` ended it;
* **commit hooks** and the **read hook** through the backend's ``hooks``;
* **a busy section** that holds the store lock on another thread (4.4c's
  SNAP), and the registry's pre-image counts.

The kit's account rows (``LEDGER_TABLES``' ``accounts`` and
``pool_delegators``) go to stand-in key-value tables in the same file
(:data:`KIT_TABLES`), written by the same commit through ``state_parts``:
like the kit's reference model, they model the rule PR #200's typed map
tables must follow, not those tables (VNODE-597 runs the kit over them).

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), no counterpart (test harness).
"""

from __future__ import annotations

import itertools
import random
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from vibe.cardano.ledger.state_store.store import FILE_NAME, StateStore
from vibe.cardano.storage.ledger_db.api import StateRef
from vibe.cardano.storage.ledger_db.v2.backend import GenLabel, PinRegistry, TableBackend
from vibe.cardano.storage.ledger_db.v2.reference_store import ReferencePinRegistry, SimulatedCrash
from vibe.cardano.storage.ledger_db.v2.sqlite_backend import (
    READERS,
    UTXO,
    BlobTable,
    SqliteStateParts,
    SqliteTableBackend,
)
from vibe.cardano.testing.table_backend_kit import Durable, KitState, _ReadLog

__all__ = [
    "KIT_TABLES",
    "CrashingConnection",
    "SqliteHarness",
    "durability_child",
    "durability_label",
    "durability_versions",
    "kit_sqlite_state_parts",
    "read_durable",
]

KIT_TABLES = (
    UTXO,
    BlobTable("accounts", "kit_accounts"),
    BlobTable("pool_delegators", "kit_pool_delegators"),
)
"""The UTxO plus stand-ins for the kit's account rows (``LEDGER_TABLES``)."""

_WRITE_PREFIXES = ("INSERT", "UPDATE", "DELETE", "REPLACE")
_LABEL_SQL = "SELECT value FROM meta WHERE key = 'label'"


def kit_sqlite_state_parts(state: Any) -> SqliteStateParts:
    """The backend's ``state_parts`` for the kit's :class:`~vibe.cardano.testing.table_backend_kit.KitState`."""
    if not isinstance(state, KitState):
        return SqliteStateParts()
    return SqliteStateParts(rows=state.rows, groups=state.groups)


# --- crash injection ----------------------------------------------------------------


class _CrashPoints:
    """Counts write statements; the armed one raises ``SimulatedCrash`` before it runs."""

    def __init__(self) -> None:
        self._after: int | None = None
        self._lock = threading.Lock()
        self.writes = 0

    def arm(self, after: int | None) -> None:
        with self._lock:
            self._after = after

    def tick(self) -> None:
        with self._lock:
            self.writes += 1
            if self._after is None:
                return
            if self._after <= 0:
                self._after = None
                raise SimulatedCrash("power lost inside the write transaction")
            self._after -= 1


def _is_write(sql: str) -> bool:
    s = sql.lstrip().upper()
    return s.startswith(_WRITE_PREFIXES) or s == "COMMIT"


class _CrashingCursor:
    __slots__ = ("_points", "_real")

    def __init__(self, real: sqlite3.Cursor, points: _CrashPoints) -> None:
        self._real = real
        self._points = points

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        if _is_write(sql):
            self._points.tick()
        return self._real.execute(sql, params)

    def executemany(self, sql: str, seq: Any) -> sqlite3.Cursor:
        if _is_write(sql):
            seq = _ticking(seq, self._points)
        return self._real.executemany(sql, seq)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def _ticking(seq: Any, points: _CrashPoints) -> Iterator[Any]:
    for p in seq:
        points.tick()  # a crash here leaves the rows before it written, the rest not
        yield p


class CrashingConnection:
    """vibe-only: the writer connection with crash injection after *n* write statements.

    Wraps the store's ``sqlite3.Connection`` (``StateStore._db``); every
    other attribute is the real connection's.
    """

    __slots__ = ("_points", "_real")

    def __init__(self, real: sqlite3.Connection, points: _CrashPoints) -> None:
        self._real = real
        self._points = points

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        if _is_write(sql):
            self._points.tick()
        return self._real.execute(sql, params)

    def executemany(self, sql: str, seq: Any) -> sqlite3.Cursor:
        if _is_write(sql):
            seq = _ticking(seq, self._points)
        return self._real.executemany(sql, seq)

    def cursor(self) -> _CrashingCursor:
        return _CrashingCursor(self._real.cursor(), self._points)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


# --- the durable view ---------------------------------------------------------------


def read_durable(path: Path, tables: Sequence[BlobTable] = KIT_TABLES) -> Durable:
    """What a restarted process finds in the store file: label, the backend's tables, groups."""
    db = sqlite3.connect(path)
    try:
        meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
        out: dict[str, dict[bytes, bytes]] = {}
        for t in tables:
            out[t.name] = {
                bytes(k): bytes(v)
                for k, v in db.execute(f"SELECT {t.key}, {t.value} FROM {t.sql} ORDER BY {t.key}")
            }
    finally:
        db.close()
    raw = meta.get("label")
    groups = meta.get("groups")
    return Durable(
        None if raw is None else GenLabel.decode(bytes(raw)),
        out,
        () if groups is None else tuple(int(g) for g in bytes(groups).split()),
    )


# --- the harness --------------------------------------------------------------------


class _ReadRecord:
    __slots__ = ("closed", "label_read_first", "statements")

    def __init__(self) -> None:
        self.label_read_first = False
        self.statements = 0
        self.closed = False


class SqliteHarness:
    """vibe-only: :class:`~vibe.cardano.testing.table_backend_kit.TableBackendHarness` for the sqlite UTxO backend.

    Each :meth:`fresh` store lives in its own directory under ``root``. ``backend_cls``
    lets a test run the kit against a deliberately broken subclass.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), no counterpart (test harness).
    """

    name = "sqlite"

    def __init__(
        self,
        root: Path,
        *,
        batch_rows: int = 3,
        readers: int = READERS,
        make_registry: Callable[[], PinRegistry[bytes]] = ReferencePinRegistry,
        tables: Sequence[BlobTable] = KIT_TABLES,
        state_parts: Callable[[Any], SqliteStateParts] = kit_sqlite_state_parts,
        backend_cls: type[SqliteTableBackend] = SqliteTableBackend,
    ) -> None:
        self.root = Path(root)
        self.batch_rows = batch_rows
        self.readers = readers
        self.make_registry = make_registry
        self.backend_cls = backend_cls
        self.tables = tuple(tables)
        self.state_parts = state_parts
        self._dirs = itertools.count()
        self._dir: Path | None = None
        self._store: StateStore | None = None
        self._backend: SqliteTableBackend | None = None
        self._points = _CrashPoints()
        self._hooks: dict[str, Callable[[], None]] = {}
        self._log_lock = threading.Lock()
        self._log: list[_ReadRecord] = []
        self._open: dict[int, _ReadRecord] = {}

    # --- lifecycle ---------------------------------------------------------------

    @property
    def path(self) -> Path:
        assert self._dir is not None
        return self._dir / FILE_NAME

    @property
    def backend(self) -> SqliteTableBackend:
        assert self._backend is not None
        return self._backend

    def _open_backend(self) -> SqliteTableBackend:
        assert self._dir is not None
        store = StateStore.open(self._dir)
        # StateStore internal: public seam in VNODE-597 (crash injection, test harness only)
        store._db = CrashingConnection(store._db, self._points)  # type: ignore[assignment]
        self._store = store
        be = self.backend_cls(
            store,
            self.state_parts,
            tables=self.tables,
            batch_rows=self.batch_rows,
            readers=self.readers,
            make_registry=self.make_registry,
            on_reader=self._trace,
        )
        be.hooks = self._hooks
        self._backend = be
        return be

    def _close(self) -> None:
        if self._backend is not None:
            self._backend.close()
            self._backend = None
        if self._store is not None:
            self._store.close()
            self._store = None

    def close(self) -> None:
        """Close the current backend and store."""
        self._close()

    def fresh(self) -> TableBackend:
        self._close()
        self._points.arm(None)
        self._dir = self.root / f"store-{next(self._dirs)}"
        return self._open_backend()

    def restart(self) -> TableBackend:
        self._points.arm(None)
        self._close()
        return self._open_backend()

    # --- crash injection ---------------------------------------------------------

    def arm_crash(self, after_writes: int | None) -> None:
        self._points.arm(after_writes)

    @property
    def crash_type(self) -> type[BaseException]:
        return SimulatedCrash

    # --- the durable view and the read log ----------------------------------------

    def durable(self) -> Durable:
        return read_durable(self.path, self.tables)

    def _trace(self, db: sqlite3.Connection) -> None:
        key = id(db)

        def on_sql(sql: str) -> None:
            s = sql.strip()
            with self._log_lock:
                rec = self._open.get(key)
                if s == "BEGIN":
                    rec = _ReadRecord()
                    self._open[key] = rec
                    self._log.append(rec)
                    return
                if s in ("COMMIT", "ROLLBACK"):
                    if rec is not None:
                        rec.closed = True
                        del self._open[key]
                    return
                if rec is None:  # a statement outside any read transaction
                    rec = _ReadRecord()
                    rec.statements = 1
                    rec.closed = True
                    self._log.append(rec)
                    return
                if rec.statements == 0:
                    rec.label_read_first = s == _LABEL_SQL
                rec.statements += 1

        db.set_trace_callback(on_sql)

    def open_read_transactions(self) -> int:
        with self._log_lock:
            return len(self._open)

    def read_log_mark(self) -> int:
        with self._log_lock:
            return len(self._log)

    def read_log_since(self, mark: int) -> Sequence[_ReadLog]:
        with self._log_lock:
            return [_ReadLog(r.label_read_first, r.closed) for r in self._log[mark:]]

    def leaked_preimages(self, backend: TableBackend) -> int | None:
        total = getattr(backend, "retained_preimages", None)
        if total is None:
            return None
        return int(total) - int(getattr(backend, "newest_preimages", 0))

    # --- hooks and the busy section -----------------------------------------------

    def set_commit_hook(self, point: str, fn: Callable[[], None] | None) -> None:
        if point not in ("before_begin", "before_commit", "after_commit"):
            raise ValueError(f"unknown commit hook point {point!r}")
        self._set_hook(point, fn)

    def set_read_hook(self, fn: Callable[[], None] | None) -> None:
        self._set_hook("after_rows", fn)

    def _set_hook(self, point: str, fn: Callable[[], None] | None) -> None:
        if fn is None:
            self._hooks.pop(point, None)
        else:
            self._hooks[point] = fn

    @contextmanager
    def hold_busy(self, backend: TableBackend) -> Iterator[None]:
        entered, leave = threading.Event(), threading.Event()

        def hold() -> None:
            with backend.busy():  # type: ignore[attr-defined]
                entered.set()
                leave.wait()

        t = threading.Thread(target=hold, name="kit-busy", daemon=True)
        t.start()
        entered.wait()
        try:
            yield
        finally:
            leave.set()
            t.join()


# --- the SIGKILL durability child -----------------------------------------------------


def _txin(i: int) -> bytes:
    return i.to_bytes(32, "big") + (i % 7).to_bytes(2, "big")  # TxId, big-endian TxIx


def durability_versions(
    seed: int, k: int, *, start: int = 5_000, spend: int = 600, create: int = 1_200
) -> list[dict[bytes, bytes]]:
    """The UTxO of versions 0..``k``: each spends ``spend`` entries and creates ``create`` new ones."""
    rng = random.Random(seed)
    cur = {_txin(i): rng.randbytes(rng.randrange(40, 120)) for i in range(start)}
    out = [dict(cur)]
    nxt = start
    for _ in range(k):
        for key in rng.sample(sorted(cur), min(spend, len(cur))):
            del cur[key]
        for _j in range(create):
            cur[_txin(nxt)] = rng.randbytes(rng.randrange(40, 120))
            nxt += 1
        out.append(dict(cur))
    return out


def durability_label(i: int) -> GenLabel:
    """The label of version ``i`` in the durability run."""
    return GenLabel(slot=100 * i, header_hash=i.to_bytes(32, "big"), gen_no=i)


def _overlay(
    a: dict[bytes, bytes], b: dict[bytes, bytes]
) -> list[tuple[str, bytes, bytes | None]]:
    ch: dict[bytes, bytes | None] = {k: None for k in a if k not in b}
    ch.update({k: v for k, v in b.items() if a.get(k) != v})
    return [("utxo", k, v) for k, v in sorted(ch.items())]


def durability_child(argv: Sequence[str]) -> None:
    """Commit versions of :func:`durability_versions` up to k, reporting each; sleep inside chosen commits.

    ``argv``: store directory, seed, k, and the commits (comma-separated,
    may be empty) whose transaction sleeps after its last row write, so a
    ``SIGKILL`` lands mid-commit. A store that already holds version *j*
    (a restart after a kill) continues with *j* + 1. Prints ``open j``,
    then ``begin i``, ``in-txn i`` and ``done i`` (flushed) as it goes; the
    parent kills it and reopens.
    """
    d, seed, k = Path(argv[0]), int(argv[1]), int(argv[2])
    sleepy = {int(x) for x in argv[3].split(",") if x} if len(argv) > 3 else set()
    versions = durability_versions(seed, k)
    store = StateStore.open(d)
    be = SqliteTableBackend(store)
    base = be.committed()
    if base is None:
        base = be.create_and_populate_from_genesis(
            None, [("utxo", key, v) for key, v in sorted(versions[0].items())], durability_label(0)
        )
    j = base.gen_label.gen_no
    print(f"open {j}", flush=True)
    current = {"i": j}

    def in_txn() -> None:
        print(f"in-txn {current['i']}", flush=True)
        if current["i"] in sleepy:
            time.sleep(30)  # the parent kills the process here, inside the transaction

    be.hooks["before_commit"] = in_txn
    for i in range(j + 1, k + 1):
        current["i"] = i
        print(f"begin {i}", flush=True)
        base = be.commit(
            base, StateRef(None, None), _overlay(versions[i - 1], versions[i]), durability_label(i)
        )
        print(f"done {i}", flush=True)
    be.close()
    store.close()


if __name__ == "__main__":
    durability_child(sys.argv[1:])
