"""The in-memory reference implementation of the store seam (``TableBackend``) and its pin registry.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs,
pin ``release-ouroboros-consensus-5.5.0.0``) has no store layer: its
backends keep each handle's tables themselves. This module is the vibe-only
model of the store that :class:`~vibe.cardano.storage.ledger_db.v2.backend.TableBackend`
describes, for the conformance kit
(:mod:`vibe.cardano.testing.table_backend_kit`) and for property tests of
the layered handle. It is not the node's store.

Three parts:

* :class:`TxnDB` models what the sqlite backend relies on from sqlite in WAL
  mode: one writer transaction at a time (``BEGIN IMMEDIATE``) whose writes
  become visible all at once at ``COMMIT`` or not at all, readers that see the
  last committed version and never block the writer, and durability of
  exactly the committed versions. It records every transaction (kind, the
  operations, how it ended) and can crash after a given number of write
  operations (:class:`SimulatedCrash`), which discards the open transaction
  as a power loss discards the uncommitted WAL frames.
* :class:`ReferencePinRegistry` is the reference
  :class:`~vibe.cardano.storage.ledger_db.v2.backend.PinRegistry`: the
  pre-images, per generation and per key, with a sorted key index per
  table; unconditional capture, a :meth:`~ReferencePinRegistry.pin` that
  takes only the registry's leaf lock, and the newest captured generation
  kept until a newer one is captured (the in-flight protection). VNODE-597's shared
  module (VNODE-597) is checked against it by the same kit.
* :class:`ReferenceTableStore` implements the seam on both: one commit writes
  the UTxO overlay, the anchor state's rows, its groups and the label in one
  write transaction under the store lock, capturing the old rows into the
  registry before ``COMMIT``; every read is one short read transaction per
  batch that reads the label *C* with its rows, followed by the registry's
  correction for ``seen_gen = C``. It holds no pre-image structure of its
  own, and no pin or read takes the store lock.

How the anchor state maps to non-overlay rows and groups is a hook
(``state_parts``), because the state type is the caller's: the node's sqlite
backend reads them from the ``NewEpochState`` (#200's map views, M7.4.4c's
``FrozenGroup`` handles); the kit passes a small record.
"""

from __future__ import annotations

import collections
import threading
from bisect import bisect_left, bisect_right, insort
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.storage.ledger_db.api import StateRef
from vibe.cardano.storage.ledger_db.v2.backend import (
    ABSENT,
    BaseSupersededError,
    GenLabel,
    HandleClosedError,
    PinHandle,
    PinnedBase,
    PinRegistry,
    Prefix,
    PreImage,
    TableBase,
)
from vibe.cardano.storage.ledger_db.v2.locks import LockLevel, ordered

__all__ = [
    "META",
    "ReadTxnRecord",
    "ReferencePinRegistry",
    "ReferenceTableStore",
    "SimulatedCrash",
    "StateParts",
    "TxnDB",
    "TxnRecord",
]

META = "meta"
_DELETED: Any = object()  # a staged delete in the open write transaction
_MISSING: Any = object()  # no pre-image applies: the current row is the answer
_BATCH = 100_000  # rows per ``iter_all`` batch (``LedgerSeq.readAll``'s batch)


class SimulatedCrash(Exception):
    """vibe-only: the process "lost power" inside a write transaction.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (Backend.hs:36-86), no counterpart (test fault injection).
    """


@dataclass
class TxnRecord:
    """vibe-only: one write transaction as :class:`TxnDB` saw it.

    ``ops`` are ``("put" | "delete", table, key)`` in order; ``outcome`` is
    ``"commit"``, ``"rollback"``, ``"crash"`` or ``"open"``.
    """

    ops: list[tuple[str, str, bytes]] = field(default_factory=list)
    outcome: str = "open"


@dataclass
class ReadTxnRecord:
    """vibe-only: one read transaction: whether it read the label first, the rows its range reads fetched, and whether it ended."""

    label_read_first: bool = False
    statements: int = 0
    rows_fetched: int = 0
    closed: bool = False


class _Writer:
    """The open write transaction: staged writes over the committed tables."""

    __slots__ = ("_db", "_rec", "_staged")

    def __init__(self, db: TxnDB, rec: TxnRecord) -> None:
        self._db = db
        self._rec = rec
        self._staged: dict[str, dict[bytes, Any]] = {}

    def _op(self, kind: str, table: str, key: bytes) -> None:
        self._db._count_op()
        self._rec.ops.append((kind, table, key))

    def get(self, table: str, key: bytes) -> bytes | None:
        st = self._staged.get(table)
        if st is not None and key in st:
            v = st[key]
            return None if v is _DELETED else v
        with self._db._data_lock:
            return self._db._tables.get(table, {}).get(key)

    def put(self, table: str, key: bytes, value: bytes) -> None:
        self._op("put", table, key)
        self._staged.setdefault(table, {})[key] = value

    def delete(self, table: str, key: bytes) -> None:
        self._op("delete", table, key)
        self._staged.setdefault(table, {})[key] = _DELETED


class _Reader:
    """An open read transaction over one committed version (the data lock is held)."""

    __slots__ = ("_db", "_rec")

    def __init__(self, db: TxnDB, rec: ReadTxnRecord) -> None:
        self._db = db
        self._rec = rec

    def label(self) -> bytes | None:
        if self._rec.statements == 0:
            self._rec.label_read_first = True
        self._rec.statements += 1
        return self._db._tables.get(META, {}).get(b"label")

    def get(self, table: str, key: bytes) -> bytes | None:
        self._rec.statements += 1
        return self._db._tables.get(table, {}).get(key)

    def range_after(self, table: str, start: bytes | None, n: int) -> list[tuple[bytes, bytes]]:
        self._rec.statements += 1
        t = self._db._tables.get(table, {})
        keys = self._db._sorted(table)
        i = 0 if start is None else bisect_right(keys, start)
        out = [(k, t[k]) for k in keys[i : i + n]]
        self._rec.rows_fetched += len(out)
        return out


class TxnDB:
    """vibe-only: a transactional key-value database with sqlite WAL semantics, recording transactions.

    The committed tables survive a :class:`SimulatedCrash` (a new
    :class:`ReferenceTableStore` on the same ``TxnDB`` is the restarted
    process); the open transaction does not.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), no counterpart (the store under it).
    """

    def __init__(self) -> None:
        self._tables: dict[str, dict[bytes, bytes]] = {}
        self._sorted_cache: dict[str, list[bytes]] = {}
        self._data_lock = threading.Lock()  # guards _tables: held by a read txn and by COMMIT
        self._writer_lock = threading.Lock()  # BEGIN IMMEDIATE: one writer at a time
        self.writes: list[TxnRecord] = []
        self.reads: list[ReadTxnRecord] = []
        self._open_reads = 0
        self._crash_after: int | None = None
        self._count_lock = threading.Lock()
        self.hooks: dict[str, Callable[[], None]] = {}

    # --- fault injection ---------------------------------------------------------

    def arm_crash(self, after_ops: int | None) -> None:
        """Crash at the write operation after ``after_ops`` more (``COMMIT`` counts as one); ``None`` disarms."""
        with self._count_lock:
            self._crash_after = after_ops

    def _count_op(self) -> None:
        with self._count_lock:
            if self._crash_after is None:
                return
            if self._crash_after <= 0:
                self._crash_after = None
                raise SimulatedCrash("power lost inside the write transaction")
            self._crash_after -= 1

    # --- inspection --------------------------------------------------------------

    @property
    def open_read_transactions(self) -> int:
        """Read transactions begun and not yet ended."""
        with self._count_lock:
            return self._open_reads

    def durable(self) -> dict[str, dict[bytes, bytes]]:
        """A copy of every committed table (what a restarted process finds)."""
        with self._data_lock:
            return {t: dict(rows) for t, rows in self._tables.items()}

    def _sorted(self, table: str) -> list[bytes]:
        keys = self._sorted_cache.get(table)
        if keys is None:
            keys = sorted(self._tables.get(table, {}))
            self._sorted_cache[table] = keys
        return keys

    # --- transactions ------------------------------------------------------------

    def _hook(self, point: str) -> None:
        fn = self.hooks.get(point)
        if fn is not None:
            fn()

    @contextmanager
    def write_txn(self) -> Iterator[_Writer]:
        """``BEGIN IMMEDIATE`` … ``COMMIT``: all staged writes become visible together, or none.

        The hooks ``before_commit`` (after the last write) and
        ``after_commit`` (after ``COMMIT``) let a test run code at those
        points of a commit; :class:`ReferenceTableStore` fires
        ``before_begin`` itself, before it takes the store lock, and
        ``after_rows`` after a read's transaction ends.
        """
        with self._writer_lock:
            rec = TxnRecord()
            self.writes.append(rec)
            w = _Writer(self, rec)
            try:
                yield w
                self._hook("before_commit")
                self._count_op()  # COMMIT
            except SimulatedCrash:
                rec.outcome = "crash"
                raise
            except BaseException:
                rec.outcome = "rollback"
                raise
            with self._data_lock:
                for table, rows in w._staged.items():
                    t = self._tables.setdefault(table, {})
                    for k, v in rows.items():
                        if v is _DELETED:
                            t.pop(k, None)
                        else:
                            t[k] = v
                    self._sorted_cache.pop(table, None)
            rec.outcome = "commit"
            self._hook("after_commit")

    @contextmanager
    def read_txn(self) -> Iterator[_Reader]:
        """A read transaction on the last committed version; ends when the block exits."""
        rec = ReadTxnRecord()
        with self._count_lock:
            self._open_reads += 1
        self.reads.append(rec)
        try:
            with self._data_lock:
                yield _Reader(self, rec)
        finally:
            rec.closed = True
            with self._count_lock:
                self._open_reads -= 1


@dataclass(frozen=True, slots=True)
class StateParts:
    """vibe-only: what a commit writes from the anchor state besides the overlay.

    ``rows``: (table, key, value or ``None`` to delete), standing for #200's
    account maps and delegator sets (a set row's key is ``owner || member``,
    its value ``b""``); ``groups``: the stake-snapshot and DRep-pulser group
    ids the state names (M7.4.4c).
    """

    rows: tuple[tuple[str, bytes, bytes | None], ...] = ()
    groups: tuple[int, ...] = ()


def _no_parts(_state: Any) -> StateParts:
    return StateParts()


def _rows_key(table: str) -> bytes:
    return b"rows:" + table.encode()


# --- The reference pin registry -----------------------------------------------------


class _RegistryPin:
    """One pin of :class:`ReferencePinRegistry` (a :class:`~vibe.cardano.storage.ledger_db.v2.backend.PinHandle`)."""

    __slots__ = ("gen", "released")

    def __init__(self, gen: int) -> None:
        self.gen = gen
        self.released = False


class ReferencePinRegistry[V]:
    """vibe-only: the reference :class:`~vibe.cardano.storage.ledger_db.v2.backend.PinRegistry`.

    Generic over the row value ``V``: values are kept as captured and
    returned as they are, never inspected, compared or copied (``bytes`` for
    the UTxO and set rows; a typed row tuple for #200's map tables).

    Capture is unconditional, and everything runs under the registry's own
    leaf lock, so :meth:`pin`, :meth:`release` and the reads never wait for
    a commit or for a busy store (4.4c's SNAP). The in-flight protection is
    the newest captured generation: it is never dropped until a newer one is
    captured, so a commit whose last older pin closes between its capture
    and its bookkeeping (or that has no pin at all when it captures) keeps
    its pre-images for a pin the store admits on its base before the new
    label is recorded. With no pin open the registry holds at most that one
    commit's rows.

    Pre-images are kept twice over: per generation (``_pre``: what a drop
    removes) and per key (``_chain``: the ascending generations that captured
    the key), with a sorted index of those keys per table, so a point lookup
    is one bisect per key and a range merge costs the pre-image keys inside
    its range, never every pre-image held.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.newInMemoryLedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:90-103; ``implDuplicateWithDiffs`` :131-152), the retained old ``Data.Map`` it models.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()  # L3 leaf: pins, pre-images, index
        self._pins: collections.Counter[int] = collections.Counter()
        self._pre: dict[int, dict[tuple[str, bytes], PreImage[V]]] = {}
        self._chain: dict[str, dict[bytes, list[int]]] = {}
        self._index: dict[str, list[bytes]] = {}  # sorted keys of _chain[table]; rebuilt lazily
        self._newest_captured = -1  # the in-flight protection: never dropped until a newer capture

    # --- inspection (the kit) ----------------------------------------------------

    @property
    def retained_rows(self) -> int:
        """vibe-only: every pre-image row held (for open pins, plus the newest commit's)."""
        with ordered(LockLevel.L3_LEAF, self._lock):
            n = sum(len(p) for p in self._pre.values())
            assert n == sum(len(c) for t in self._chain.values() for c in t.values())
            return n

    @property
    def newest_rows(self) -> int:
        """vibe-only: the pre-image rows of the newest captured generation (kept as its in-flight protection)."""
        with ordered(LockLevel.L3_LEAF, self._lock):
            return len(self._pre.get(self._newest_captured, {}))

    # --- the PinRegistry protocol ------------------------------------------------

    def capture(self, new_gen: int, table: str, rows: Mapping[bytes, PreImage[V]]) -> None:
        """Keep ``rows`` (old values) for ``new_gen``, unconditionally; the first capture of a key wins.

        A capture for a generation newer than the newest captured makes that
        one droppable, so the pre-images no open pin needs go here too.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implDuplicateWithDiffs`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:131-152), the old ``Data.Map`` it leaves intact.
        """
        with ordered(LockLevel.L3_LEAF, self._lock):
            pre = self._pre.setdefault(new_gen, {})
            chains = self._chain.setdefault(table, {})
            for k, v in rows.items():
                if (table, k) in pre:
                    continue
                pre[(table, k)] = v
                c = chains.get(k)
                if c is None:
                    chains[k] = [new_gen]
                    self._index.pop(table, None)
                elif c[-1] < new_gen:
                    c.append(new_gen)  # commits are serialised: new_gen is the newest
                else:
                    insort(c, new_gen)
            if not pre:
                del self._pre[new_gen]
            if not chains:
                del self._chain[table]
            if new_gen > self._newest_captured:
                self._newest_captured = new_gen
                self._gc_locked()

    def pin(self, gen: int) -> PinHandle:
        """Pin ``gen``: a counter under the leaf lock; never waits for a commit or a busy store.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106).
        """
        with ordered(LockLevel.L3_LEAF, self._lock):
            self._pins[gen] += 1
        return _RegistryPin(gen)

    def pre_images(
        self, pin_gen: int, seen_gen: int, table: str, keys: Iterable[bytes]
    ) -> dict[bytes, PreImage[V]]:
        """The oldest pre-image in (``pin_gen``, ``seen_gen``] of each key that has one.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implRead`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:110-119), the answer it reproduces.
        """
        out: dict[bytes, PreImage[V]] = {}
        with ordered(LockLevel.L3_LEAF, self._lock):
            for k in keys:
                v = self._value_at_locked(table, k, pin_gen, seen_gen)
                if v is not _MISSING:
                    out[k] = v
        return out

    def merge_range(
        self,
        pin_gen: int,
        seen_gen: int,
        table: str,
        start_excl: bytes | None,
        end_or_prefix: bytes | Prefix | None,
        rows: Sequence[tuple[bytes, V]],
    ) -> list[tuple[bytes, V]]:
        """``rows`` of one key range corrected to ``pin_gen``, from the pre-image keys inside the range.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implReadRange`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:121-129), the answer it reproduces.
        """
        with ordered(LockLevel.L3_LEAF, self._lock):
            idx = self._index_locked(table)
            if isinstance(end_or_prefix, Prefix):
                p = end_or_prefix.prefix
                j = (
                    bisect_right(idx, start_excl)
                    if start_excl is not None and start_excl >= p
                    else bisect_left(idx, p)
                )
                in_range: list[bytes] = []
                while j < len(idx) and idx[j].startswith(p):
                    in_range.append(idx[j])
                    j += 1
            else:
                j = 0 if start_excl is None else bisect_right(idx, start_excl)
                j_end = len(idx) if end_or_prefix is None else bisect_right(idx, end_or_prefix)
                in_range = idx[j:j_end]
            pre = [
                (k, v)
                for k in in_range
                if (v := self._value_at_locked(table, k, pin_gen, seen_gen)) is not _MISSING
            ]
        out: list[tuple[bytes, V]] = []
        i = 0
        for k, v in pre:
            while i < len(rows) and rows[i][0] < k:
                out.append(rows[i])
                i += 1
            if i < len(rows) and rows[i][0] == k:
                i += 1  # replaced by its value at the pin, or hidden
            if v is not ABSENT:
                out.append((k, v))
        out.extend(rows[i:])
        return out

    def release(self, pin: PinHandle) -> None:
        """Release ``pin`` (idempotent) and drop the pre-images no older open pin needs.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.close`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:89-90).
        """
        with ordered(LockLevel.L3_LEAF, self._lock):
            if not isinstance(pin, _RegistryPin) or pin.released:
                return
            pin.released = True
            self._pins[pin.gen] -= 1
            if self._pins[pin.gen] <= 0:
                del self._pins[pin.gen]
            self._gc_locked()

    # --- internals -----------------------------------------------------------------

    def _gc_locked(self) -> None:
        """Drop every generation no open pin needs, except the newest captured.

        Generation *j*'s pre-images serve only pins on generations older
        than *j*. The newest captured generation stays: its commit may still
        be in flight, and the store may yet admit a pin on its base.
        """
        oldest = min(self._pins) if self._pins else None
        for j in [j for j in self._pre if oldest is None or j <= oldest]:
            if j != self._newest_captured:
                self._drop_gen_locked(j)

    def _drop_gen_locked(self, g: int) -> None:
        for table, k in self._pre.pop(g, {}):
            chains = self._chain[table]
            c = chains[k]
            c.remove(g)
            if not c:
                del chains[k]
                self._index.pop(table, None)
                if not chains:
                    del self._chain[table]

    def _value_at_locked(self, table: str, k: bytes, pin_gen: int, seen_gen: int) -> Any:
        """The pre-image that gives ``k``'s value at ``pin_gen`` (the oldest in (pin_gen, seen_gen]), or ``_MISSING``."""
        c = self._chain.get(table, {}).get(k)
        if c is None:
            return _MISSING
        i = bisect_right(c, pin_gen)
        if i == len(c) or c[i] > seen_gen:
            return _MISSING
        return self._pre[c[i]][(table, k)]

    def _index_locked(self, table: str) -> list[bytes]:
        idx = self._index.get(table)
        if idx is None:
            idx = sorted(self._chain.get(table, {}))
            self._index[table] = idx
        return idx


# --- The reference store -------------------------------------------------------------


class _Base:
    """One committed version (unpinned): reads it while it is the newest one."""

    __slots__ = ("_label", "_rows", "_store")

    def __init__(
        self, store: ReferenceTableStore, label: GenLabel, rows: Mapping[str, int]
    ) -> None:
        self._store = store
        self._label = label
        self._rows = dict(rows)

    @property
    def gen_label(self) -> GenLabel:
        return self._label

    @property
    def rows(self) -> Mapping[str, int]:
        return self._rows

    def _check(self) -> None:
        pass

    def get_many(self, table: str, keys: Sequence[bytes]) -> dict[bytes, bytes]:
        self._check()
        return self._store._get_many(self._label.gen_no, table, keys)

    def range_after(self, table: str, start: bytes | None, n: int) -> list[tuple[bytes, bytes]]:
        self._check()
        return self._store._range_after(self._label.gen_no, table, start, n)

    def iter_all(self, table: str) -> Iterator[list[tuple[bytes, bytes]]]:
        """Pages by key (``key > last``): one ``range_after`` per batch, so one short read per batch."""
        start: bytes | None = None
        batch = self._store.batch_rows
        while True:
            rows = self.range_after(table, start, batch)
            if not rows:
                return
            yield rows
            start = rows[-1][0]


class _Pinned(_Base):
    """A pin on one version; answers for it until closed."""

    __slots__ = ("_closed", "_handle")

    def __init__(
        self,
        store: ReferenceTableStore,
        label: GenLabel,
        rows: Mapping[str, int],
        handle: PinHandle,
    ) -> None:
        super().__init__(store, label, rows)
        self._handle = handle
        self._closed = False

    def _check(self) -> None:
        if self._closed:
            raise HandleClosedError(f"pin on generation {self._label.gen_no} is closed")

    def close(self) -> None:
        with ordered(LockLevel.L3_LEAF, self._store._pins_lock):
            if self._closed:
                return
            self._closed = True
            self._store._pins[self._label.gen_no] -= 1
            if self._store._pins[self._label.gen_no] <= 0:
                del self._store._pins[self._label.gen_no]
        self._store.registry.release(self._handle)

    def __enter__(self) -> _Pinned:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class ReferenceTableStore:
    """vibe-only: the reference ``TableBackend`` over a :class:`TxnDB` and a :class:`~vibe.cardano.storage.ledger_db.v2.backend.PinRegistry`.

    ``make_registry`` builds the registry (default
    :class:`ReferencePinRegistry`; VNODE-597's shared module plugs in here). The
    store keeps no pre-images itself: it counts the pins it handed out (for
    admission and for the superseded-read check) and records the newest
    label. The store lock (#200's ``StateStore._lock``) is held by a commit
    and by a busy section (4.4c's SNAP); ``try_commit`` try-locks it, and
    neither ``pin`` nor any read takes it.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), the store behind it; pins after ``V2.InMemory.newInMemoryLedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:90-103).
    """

    def __init__(
        self,
        db: TxnDB,
        state_parts: Callable[[Any], StateParts] = _no_parts,
        *,
        batch_rows: int = _BATCH,
        make_registry: Callable[[], PinRegistry[bytes]] = ReferencePinRegistry,
    ) -> None:
        self.db = db
        self.batch_rows = batch_rows
        self._state_parts = state_parts
        # the store lock (#200's StateStore._lock): held by a commit from before
        # BEGIN IMMEDIATE through its bookkeeping, and by a busy section (SNAP)
        self.lock = threading.RLock()
        self.registry = make_registry()
        self._pins_lock = threading.Lock()  # L3 leaf: the pin counts and the newest label
        self._pins: collections.Counter[int] = collections.Counter()
        with db.read_txn() as r:
            raw = r.label()
        self._newest: GenLabel | None = None if raw is None else GenLabel.decode(raw)

    # --- inspection (the kit) ----------------------------------------------------

    @property
    def retained_preimages(self) -> int | None:
        """vibe-only: pre-image rows the registry holds, if it can tell."""
        return getattr(self.registry, "retained_rows", None)

    @property
    def newest_preimages(self) -> int:
        """vibe-only: the rows of those that belong to the newest commit (its in-flight protection), if the registry tells."""
        return getattr(self.registry, "newest_rows", 0)

    @contextmanager
    def busy(self) -> Iterator[None]:
        """vibe-only: hold the store lock, as 4.4c's epoch-boundary SNAP does; a ``try_commit`` meanwhile skips."""
        with self.lock:
            yield

    # --- the seam ----------------------------------------------------------------

    def committed(self) -> TableBase | None:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.tryNewestFirst`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:586-653), the check it serves."""
        with self.db.read_txn() as r:
            raw = r.label()
            if raw is None:
                return None
            label = GenLabel.decode(raw)
            meta = self.db._tables.get(META, {})
            rows = {
                k[5:].decode(): int.from_bytes(v, "big")
                for k, v in meta.items()
                if k.startswith(b"rows:")
            }
        return _Base(self, label, rows)

    def create_and_populate_from_genesis(
        self,
        genesis_state: Any,
        entries: Iterable[tuple[str, bytes, bytes]],
        label: GenLabel,
    ) -> TableBase:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.createAndPopulateStateRefFromGenesis`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:60-65)."""
        parts = self._state_parts(genesis_state)
        rows: collections.Counter[str] = collections.Counter()
        with self.lock:
            with self.db.write_txn() as w:
                if (
                    w.get(META, b"label") is not None
                ):  # checked after BEGIN, as every commit's base
                    raise ValueError("create_and_populate_from_genesis on a non-empty store")
                for table, k, v in entries:
                    if w.get(table, k) is None:
                        rows[table] += 1
                    w.put(table, k, v)
                for table, k, v in parts.rows:
                    self._write_row(w, table, k, v, rows, None)
                self._write_groups(w, parts.groups)
                self._write_meta(w, label, rows)
            with ordered(LockLevel.L3_LEAF, self._pins_lock):
                self._newest = label
        return _Base(self, label, rows)

    def commit(
        self,
        base: TableBase,
        anchor: StateRef[Any],
        overlay_sorted: Iterable[tuple[str, bytes, bytes | None]],
        label: GenLabel,
    ) -> TableBase:
        """ONE write transaction under the store lock: overlay, the anchor state's rows and groups, the label.

        The base check reads the label inside the write transaction (the
        sqlite backend: ``meta`` after ``BEGIN IMMEDIATE``), so of two commits
        on one base only the first succeeds. The old rows of the touched keys
        go to :meth:`ReferencePinRegistry.capture`, per table, before
        ``COMMIT`` (the sqlite backend reads them with ``DELETE … RETURNING``
        and the account maps' ``UPDATE`` path), whether or not a pin is open;
        the store lock is held until the new label is recorded as the newest,
        which serialises commits and lets ``try_commit`` skip, but no pin
        waits for it.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), no counterpart method.
        """
        new = self._commit(base, anchor, overlay_sorted, label, blocking=True)
        assert new is not None
        return new

    def try_commit(
        self,
        base: TableBase,
        anchor: StateRef[Any],
        overlay_sorted: Iterable[tuple[str, bytes, bytes | None]],
        label: GenLabel,
    ) -> TableBase | None:
        """:meth:`commit` if the store lock is free now, else ``None`` (the fold is skipped).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), no counterpart method.
        """
        return self._commit(base, anchor, overlay_sorted, label, blocking=False)

    def pin(self, base: TableBase) -> PinnedBase:
        """Pin by pre-images (see :meth:`~vibe.cardano.storage.ledger_db.v2.backend.TableBackend.pin`).

        The registry counts the pin first (its leaf lock only, so this never
        waits for a commit or a busy store); the base is then accepted if it
        is the newest recorded label or already pinned. A pin accepted while
        a commit on this base is in flight is served by that commit's
        pre-images: capture is unconditional and the registry keeps the
        newest captured generation. A commit whose bookkeeping lands between
        the count and the check makes this pin lose the race (a valid order:
        the commit first, then the pin of a superseded base), never read
        wrongly.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106), the guarantee it provides.
        """
        g = base.gen_label
        handle = self.registry.pin(g.gen_no)
        with ordered(LockLevel.L3_LEAF, self._pins_lock):
            ok = g == self._newest or self._pins[g.gen_no] > 0
            if ok:
                self._pins[g.gen_no] += 1
        if not ok:
            self.registry.release(handle)
            raise BaseSupersededError(f"pin of superseded, unpinned generation {g.gen_no}")
        return _Pinned(self, g, base.rows, handle)

    # --- internals -----------------------------------------------------------------

    def _commit(
        self,
        base: TableBase,
        anchor: StateRef[Any],
        overlay_sorted: Iterable[tuple[str, bytes, bytes | None]],
        label: GenLabel,
        *,
        blocking: bool,
    ) -> TableBase | None:
        self.db._hook("before_begin")
        if not self.lock.acquire(blocking=blocking):
            return None
        try:
            parts = self._state_parts(anchor.state)
            rows: collections.Counter[str] = collections.Counter(base.rows)
            g = label.gen_no
            with self.db.write_txn() as w:
                raw = w.get(META, b"label")
                newest = None if raw is None else GenLabel.decode(raw)
                if newest is None or base.gen_label != newest:
                    raise BaseSupersededError(f"commit on {base.gen_label}, newest is {newest}")
                if g <= newest.gen_no:
                    raise ValueError(f"label {label} does not follow {newest}")
                old: dict[str, dict[bytes, PreImage[bytes]]] = {}
                for table, k, v in overlay_sorted:
                    self._write_row(w, table, k, v, rows, old)
                for table, k, v in parts.rows:
                    self._write_row(w, table, k, v, rows, old)
                self._write_groups(w, parts.groups)
                self._write_meta(w, label, rows)
                # inside the transaction, before COMMIT makes the label visible;
                # unconditional, so a pin admitted mid-commit is served
                for table, pre in old.items():
                    self.registry.capture(g, table, pre)
            with ordered(LockLevel.L3_LEAF, self._pins_lock):
                self._newest = label  # the bookkeeping, still under the store lock
            return _Base(self, label, rows)
        finally:
            self.lock.release()

    def _write_row(
        self,
        w: _Writer,
        table: str,
        k: bytes,
        v: bytes | None,
        rows: collections.Counter[str],
        old: dict[str, dict[bytes, PreImage[bytes]]] | None,
    ) -> None:
        prev = w.get(table, k)
        if old is not None:
            old.setdefault(table, {}).setdefault(k, ABSENT if prev is None else prev)
        if v is None:
            if prev is not None:
                rows[table] -= 1
            w.delete(table, k)
        else:
            if prev is None:
                rows[table] += 1
            w.put(table, k, v)

    def _write_groups(self, w: _Writer, groups: Iterable[int]) -> None:
        w.put(META, b"groups", " ".join(str(g) for g in sorted(set(groups))).encode())

    def _write_meta(self, w: _Writer, label: GenLabel, rows: Mapping[str, int]) -> None:
        for table, n in sorted(rows.items()):
            w.put(META, _rows_key(table), n.to_bytes(8, "big"))
        w.put(META, b"label", label.encode())

    def _check_pinned(self, gen_no: int, cur: GenLabel) -> None:
        with ordered(LockLevel.L3_LEAF, self._pins_lock):
            if self._pins[gen_no] == 0:
                raise BaseSupersededError(
                    f"read of generation {gen_no}: superseded by {cur.gen_no} and not pinned"
                )

    def _get_many(self, gen_no: int, table: str, keys: Sequence[bytes]) -> dict[bytes, bytes]:
        with self.db.read_txn() as r:
            raw = r.label()
            assert raw is not None
            cur = GenLabel.decode(raw)
            got = {k: r.get(table, k) for k in keys}  # one ``IN (…)`` query per chunk
        self.db._hook("after_rows")
        if cur.gen_no != gen_no:
            self._check_pinned(gen_no, cur)
            for k, v in self.registry.pre_images(gen_no, cur.gen_no, table, keys).items():
                got[k] = None if v is ABSENT else v
        return {k: v for k, v in got.items() if v is not None}

    def _range_after(
        self, gen_no: int, table: str, start: bytes | None, n: int
    ) -> list[tuple[bytes, bytes]]:
        """``LIMIT n`` current rows per short read, merged with the pre-image keys up to the last of them; refilled while rows are hidden."""
        out: list[tuple[bytes, bytes]] = []
        pos = start
        while len(out) < n:
            need = n - len(out)
            with self.db.read_txn() as r:
                raw = r.label()
                assert raw is not None
                cur = GenLabel.decode(raw)
                rows = r.range_after(table, pos, need)
            self.db._hook("after_rows")
            exhausted = len(rows) < need
            end = None if exhausted else rows[-1][0]
            if cur.gen_no != gen_no:
                self._check_pinned(gen_no, cur)
                rows = self.registry.merge_range(gen_no, cur.gen_no, table, pos, end, rows)
            out.extend(rows[:need])
            if exhausted:
                break
            pos = end
        return out
