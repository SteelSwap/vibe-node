"""The in-memory reference implementation of the store seam (``TableBackend``).

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs,
pin ``release-ouroboros-consensus-5.5.0.0``) has no store layer: its
backends keep each handle's tables themselves. This module is the vibe-only
model of the store that :class:`~vibe.cardano.storage.ledger_db.v2.backend.TableBackend`
describes, for the conformance kit
(:mod:`vibe.cardano.testing.table_backend_kit`) and for property tests of
the layered handle. It is not the node's store.

Two parts:

* :class:`TxnDB` models what the sqlite backend relies on from sqlite in WAL
  mode: one writer transaction at a time (``BEGIN IMMEDIATE``) whose writes
  become visible all at once at ``COMMIT`` or not at all, readers that see the
  last committed version and never block the writer, and durability of
  exactly the committed versions. It records every transaction (kind, the
  operations, how it ended) and can crash after a given number of write
  operations (:class:`SimulatedCrash`), which discards the open transaction
  as a power loss discards the uncommitted WAL frames.
* :class:`ReferenceTableStore` implements the seam on it: one commit writes the
  UTxO overlay, the anchor state's account rows, its groups and the label in
  one write transaction, and :meth:`ReferenceTableStore.pin` pins by
  pre-images (old values kept in RAM, keyed by generation), with every read
  in short read transactions that read the label first.

How the anchor state maps to account rows and groups is a hook
(``state_parts``), because the state type is the caller's: the node's sqlite
backend reads them from the ``NewEpochState`` (#200's map views, M7.4.4c's
``FrozenGroup`` handles); the kit passes a small record.
"""

from __future__ import annotations

import collections
import threading
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.storage.ledger_db.api import StateRef
from vibe.cardano.storage.ledger_db.v2.backend import (
    BaseSupersededError,
    GenLabel,
    HandleClosedError,
    PinnedBase,
    TableBase,
)
from vibe.cardano.storage.ledger_db.v2.locks import LockLevel, ordered

__all__ = [
    "META",
    "ReadTxnRecord",
    "ReferenceTableStore",
    "SimulatedCrash",
    "StateParts",
    "TxnDB",
    "TxnRecord",
]

META = "meta"
_ABSENT: Any = object()  # a pre-image: the key did not exist in the older generation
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
            return None if v is _ABSENT else v
        with self._db._data_lock:
            return self._db._tables.get(table, {}).get(key)

    def put(self, table: str, key: bytes, value: bytes) -> None:
        self._op("put", table, key)
        self._staged.setdefault(table, {})[key] = value

    def delete(self, table: str, key: bytes) -> None:
        self._op("delete", table, key)
        self._staged.setdefault(table, {})[key] = _ABSENT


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

        The hooks (``before_begin``, ``before_commit``, ``after_commit``) let
        a test run code on another thread at those points of a commit.
        """
        self._hook("before_begin")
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
                        if v is _ABSENT:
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
    """vibe-only: what a commit writes from the anchor state besides the UTxO.

    ``rows``: (table, key, value or ``None`` to delete), standing for #200's
    account maps and delegator sets; ``groups``: the stake-snapshot and
    DRep-pulser group ids the state names (M7.4.4c).
    """

    rows: tuple[tuple[str, bytes, bytes | None], ...] = ()
    groups: tuple[int, ...] = ()


def _no_parts(_state: Any) -> StateParts:
    return StateParts()


def _rows_key(table: str) -> bytes:
    return b"rows:" + table.encode()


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

    __slots__ = ("_closed",)

    def __init__(
        self, store: ReferenceTableStore, label: GenLabel, rows: Mapping[str, int]
    ) -> None:
        super().__init__(store, label, rows)
        self._closed = False

    def _check(self) -> None:
        if self._closed:
            raise HandleClosedError(f"pin on generation {self._label.gen_no} is closed")

    def close(self) -> None:
        with ordered(LockLevel.L3_LEAF, self._store._lock):
            if self._closed:
                return
            self._closed = True
            self._store._unpin_locked(self._label.gen_no)

    def __enter__(self) -> _Pinned:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class ReferenceTableStore:
    """vibe-only: the reference ``TableBackend`` over a :class:`TxnDB`.

    Pre-images are kept twice over, both under the store's leaf lock: per
    generation (``_pre``: what a drop removes) and per key (``_chain``: the
    ascending generations that recorded a pre-image of the key), with a
    sorted index of those keys per table, so a point read costs one bisect
    per key and a range read costs its batch plus the pre-image keys inside
    the batch's key range, never every pre-image held.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), the store behind it; pins after ``V2.InMemory.newInMemoryLedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:90-103).
    """

    def __init__(
        self,
        db: TxnDB,
        state_parts: Callable[[Any], StateParts] = _no_parts,
        *,
        batch_rows: int = _BATCH,
    ) -> None:
        self.db = db
        self.batch_rows = batch_rows
        self._state_parts = state_parts
        # L3 leaf: pins, pre-images, commits in flight, the newest label
        self._lock = threading.Lock()
        self._pins: collections.Counter[int] = collections.Counter()
        self._pre: dict[int, dict[tuple[str, bytes], Any]] = {}
        self._chain: dict[str, dict[bytes, list[int]]] = {}
        self._index: dict[str, list[bytes]] = {}  # sorted keys of _chain[table]; rebuilt lazily
        self._inflight: collections.Counter[int] = collections.Counter()
        with db.read_txn() as r:
            raw = r.label()
        self._newest: GenLabel | None = None if raw is None else GenLabel.decode(raw)

    # --- inspection (the kit) ----------------------------------------------------

    @property
    def retained_preimages(self) -> int:
        """vibe-only: pre-image rows held in RAM for open pins."""
        with ordered(LockLevel.L3_LEAF, self._lock):
            n = sum(len(p) for p in self._pre.values())
            assert n == sum(len(c) for t in self._chain.values() for c in t.values())
            return n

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
        with self.db.write_txn() as w:
            if w.get(META, b"label") is not None:  # checked after BEGIN, as every commit's base
                raise ValueError("create_and_populate_from_genesis on a non-empty store")
            for table, k, v in entries:
                if w.get(table, k) is None:
                    rows[table] += 1
                w.put(table, k, v)
            self._write_parts(w, parts, rows)
            self._write_meta(w, label, rows)
        with ordered(LockLevel.L3_LEAF, self._lock):
            self._newest = label
        return _Base(self, label, rows)

    def commit(
        self,
        base: TableBase,
        anchor: StateRef[Any],
        overlay_sorted: Iterable[tuple[str, bytes, bytes | None]],
        label: GenLabel,
    ) -> TableBase:
        """ONE write transaction: overlay, the anchor state's rows and groups, the label.

        The base check reads the label inside the write transaction (the
        sqlite backend: ``meta`` after ``BEGIN IMMEDIATE``), so of two commits
        on one base only the first succeeds. The pre-images are collected
        unconditionally (the sqlite backend gets them from ``DELETE …
        RETURNING`` and the account maps' ``UPDATE`` path), because a pin may
        be taken on ``base`` while the transaction runs, and they are marked
        in flight until ``_newest`` names the new label, so no ``close`` in
        between can drop them.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), no counterpart method.
        """
        parts = self._state_parts(anchor.state)
        rows: collections.Counter[str] = collections.Counter(base.rows)
        pre: dict[tuple[str, bytes], Any] = {}
        g = label.gen_no
        with ordered(LockLevel.L3_LEAF, self._lock):
            self._inflight[g] += 1
        recorded = False
        try:
            with self.db.write_txn() as w:
                raw = w.get(META, b"label")
                newest = None if raw is None else GenLabel.decode(raw)
                if newest is None or base.gen_label != newest:
                    raise BaseSupersededError(f"commit on {base.gen_label}, newest is {newest}")
                if g <= newest.gen_no:
                    raise ValueError(f"label {label} does not follow {newest}")
                for table, k, v in overlay_sorted:
                    self._write_row(w, table, k, v, rows, pre)
                for table, k, v in parts.rows:
                    self._write_row(w, table, k, v, rows, pre)
                self._write_groups(w, parts.groups)
                self._write_meta(w, label, rows)
                # in place before COMMIT makes the label visible: a pinned reader
                # applies only the generations up to the label it read
                with ordered(LockLevel.L3_LEAF, self._lock):
                    self._add_pre_locked(g, pre)
                    recorded = True
        except BaseException:
            with ordered(LockLevel.L3_LEAF, self._lock):
                self._end_inflight_locked(g)
                if recorded:
                    self._drop_gen_locked(g)
            raise
        with ordered(LockLevel.L3_LEAF, self._lock):
            self._newest = label
            self._end_inflight_locked(g)
            self._drop_unneeded_pre_locked()  # decided only now that _newest is g
        return _Base(self, label, rows)

    def pin(self, base: TableBase) -> PinnedBase:
        """Pin by pre-images (see :meth:`~vibe.cardano.storage.ledger_db.v2.backend.TableBackend.pin`).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106), the guarantee it provides.
        """
        g = base.gen_label
        with ordered(LockLevel.L3_LEAF, self._lock):
            if g != self._newest and self._pins[g.gen_no] == 0:
                raise BaseSupersededError(f"pin of superseded, unpinned generation {g.gen_no}")
            self._pins[g.gen_no] += 1
        return _Pinned(self, g, base.rows)

    # --- internals -----------------------------------------------------------------

    def _write_row(
        self,
        w: _Writer,
        table: str,
        k: bytes,
        v: bytes | None,
        rows: collections.Counter[str],
        pre: dict[tuple[str, bytes], Any] | None,
    ) -> None:
        old = w.get(table, k)
        if pre is not None and (table, k) not in pre:
            pre[(table, k)] = _ABSENT if old is None else old
        if v is None:
            if old is not None:
                rows[table] -= 1
            w.delete(table, k)
        else:
            if old is None:
                rows[table] += 1
            w.put(table, k, v)

    def _write_parts(self, w: _Writer, parts: StateParts, rows: collections.Counter[str]) -> None:
        for table, k, v in parts.rows:
            self._write_row(w, table, k, v, rows, None)
        self._write_groups(w, parts.groups)

    def _write_groups(self, w: _Writer, groups: Iterable[int]) -> None:
        w.put(META, b"groups", " ".join(str(g) for g in sorted(set(groups))).encode())

    def _write_meta(self, w: _Writer, label: GenLabel, rows: Mapping[str, int]) -> None:
        for table, n in sorted(rows.items()):
            w.put(META, _rows_key(table), n.to_bytes(8, "big"))
        w.put(META, b"label", label.encode())

    def _add_pre_locked(self, g: int, pre: dict[tuple[str, bytes], Any]) -> None:
        self._pre[g] = pre
        for table, k in pre:
            chains = self._chain.setdefault(table, {})
            c = chains.get(k)
            if c is None:
                chains[k] = [g]
                self._index.pop(table, None)
            else:
                c.append(g)  # commits are serialised and labels increase: g is the newest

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

    def _end_inflight_locked(self, g: int) -> None:
        self._inflight[g] -= 1
        if self._inflight[g] <= 0:
            del self._inflight[g]

    def _unpin_locked(self, gen_no: int) -> None:
        self._pins[gen_no] -= 1
        if self._pins[gen_no] <= 0:
            del self._pins[gen_no]
        self._drop_unneeded_pre_locked()

    def _drop_unneeded_pre_locked(self) -> None:
        # generation j's pre-images serve only pins on generations older than j;
        # a commit in flight keeps its own (a pin on its base may be taken until
        # _newest names it)
        oldest = min(self._pins) if self._pins else None
        for j in [j for j in self._pre if oldest is None or j <= oldest]:
            if j not in self._inflight:
                self._drop_gen_locked(j)

    def _check_readable_locked(self, gen_no: int, cur: GenLabel) -> None:
        if cur.gen_no != gen_no and self._pins[gen_no] == 0:
            raise BaseSupersededError(
                f"read of generation {gen_no}: superseded by {cur.gen_no} and not pinned"
            )

    def _value_at_locked(self, table: str, k: bytes, gen_no: int, cur: int) -> Any:
        """The pre-image that gives ``k``'s value at ``gen_no`` (the oldest in (gen_no, cur]), or ``_MISSING``."""
        c = self._chain.get(table, {}).get(k)
        if c is None:
            return _MISSING
        i = bisect_right(c, gen_no)
        if i == len(c) or c[i] > cur:
            return _MISSING
        return self._pre[c[i]][(table, k)]

    def _index_locked(self, table: str) -> list[bytes]:
        idx = self._index.get(table)
        if idx is None:
            idx = sorted(self._chain.get(table, {}))
            self._index[table] = idx
        return idx

    def _get_many(self, gen_no: int, table: str, keys: Sequence[bytes]) -> dict[bytes, bytes]:
        out: dict[bytes, bytes] = {}
        with self.db.read_txn() as r:
            raw = r.label()
            assert raw is not None
            cur = GenLabel.decode(raw)
            with ordered(LockLevel.L3_LEAF, self._lock):
                self._check_readable_locked(gen_no, cur)
                pre = {k: self._value_at_locked(table, k, gen_no, cur.gen_no) for k in keys}
            for k in keys:
                v = pre[k]
                if v is _MISSING:
                    v = r.get(table, k)
                elif v is _ABSENT:
                    v = None
                if v is not None:
                    out[k] = v
        return out

    def _range_after(
        self, gen_no: int, table: str, start: bytes | None, n: int
    ) -> list[tuple[bytes, bytes]]:
        """``LIMIT n`` current rows merged with the pre-image keys up to the last of them; refilled while rows are hidden."""
        if n <= 0:
            return []
        out: list[tuple[bytes, bytes]] = []
        with self.db.read_txn() as r:
            raw = r.label()
            assert raw is not None
            cur = GenLabel.decode(raw)
            with ordered(LockLevel.L3_LEAF, self._lock):
                self._check_readable_locked(gen_no, cur)
                idx = self._index_locked(table) if cur.gen_no != gen_no else []
                pos = start
                while len(out) < n:
                    need = n - len(out)
                    rows = r.range_after(table, pos, need)
                    exhausted = len(rows) < need
                    hi = None if exhausted else rows[-1][0]
                    j = 0 if pos is None else bisect_right(idx, pos)
                    j_end = len(idx) if hi is None else bisect_right(idx, hi)
                    i = 0
                    while len(out) < n and (i < len(rows) or j < j_end):
                        if j < j_end and (i == len(rows) or idx[j] <= rows[i][0]):
                            k = idx[j]
                            j += 1
                            v: Any = None
                            if i < len(rows) and rows[i][0] == k:
                                v = rows[i][1]
                                i += 1
                            p = self._value_at_locked(table, k, gen_no, cur.gen_no)
                            if p is not _MISSING:
                                v = None if p is _ABSENT else p
                            if v is not None:
                                out.append((k, v))
                        else:
                            out.append(rows[i])
                            i += 1
                    if exhausted:
                        break
                    pos = hi
        return out
