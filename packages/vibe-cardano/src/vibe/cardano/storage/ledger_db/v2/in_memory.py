"""The in-memory reference backend: V2InMemory semantics with shared structure.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs,
pin ``release-ouroboros-consensus-5.5.0.0``; line numbers below refer to that file).

Haskell's InMemory handle holds a whole ``Data.Map`` per state, and a
persistent map makes ``applyDiff`` share every untouched node with the
parent state. A Python dict cannot share, so the same observable semantics
come from a *version tree*:

* one **base** dict holds the full tables at one version (the root);
* every other version holds only its **diff** against its parent (``DELETE``
  marks a removed key), so k states cost one base plus k diffs;
* a handle points at a version; ``duplicate`` makes a new handle on the same
  version (O(1)); ``duplicate_with_diffs`` adds a child version (O(diff));
* :meth:`InMemoryResources.compact_to` moves the base to the LedgerSeq anchor
  (Baker's rerooting): the diffs between the old and new root are applied to
  the base and inverted onto the old root, which nothing references once its
  handles are closed, so the garbage collector frees it.

Values are stored as given (TxOut bytes in the node) and never copied per
state. A read walks from the handle's version to the root, so it sees exactly
the tables of that version whatever happens to the others: a held handle stays
readable across commits and garbage collection, as an InMemory ``Data.Map``
does. All tree access is under one leaf lock (L3) per table.

Lifetime is reachability, as for a Haskell ``Data.Map``: versions point only
at their parents, the resources hold handles only weakly, and nothing else
holds a version, so a handle dropped without :meth:`InMemoryHandle.close`
pins nothing. Its finalizer queues a :class:`TraceLedgerTablesHandleLeaked`
(no lock, no I/O), which the next trace emits.

``CanUpgradeLedgerTables``: ``implDuplicateWithDiffs`` runs ``upgradeTables
st0 diffs`` on the whole table before ``applyDiff``. The ``upgrade(st0, st1)``
hook returns ``None`` (``orig``: the states are in one era, and the TestBlock
ledger's default) or a per-value map (``extendTables`` at an era change,
:func:`vibe.cardano.storage.ledger_db.ext_ledger.upgrade_tables` for the
Cardano ledger); every value the map changes is written into the child
version under the diffs, so the child reads as ``applyDiff (Map.map f vals)
diffs`` and the parent is unchanged. On vibe's ``CompactTxOut`` the Cardano
map is the identity (``upgradeTxOut`` keeps the bytes), so an era boundary
writes nothing; the walk over the table is the price, as Haskell's
``Map.map``. The ``decode`` hook (``SerializeTablesWithHint``; identity by
default) decodes a stored value for the read state's era. The era-boundary
golden (``tests/conformance/storage/test_ledger_db_v2_txout_upgrade.py``)
checks both against the Haskell translations of the golden ledger states.

Snapshots (m7.6.4b): ``takeHandleSnapshot`` writes the handle's whole table,
as stored, through :func:`~vibe.cardano.storage.ledger_db.snapshots.in_memory_take_handle_snapshot`;
``openStateRefFromSnapshot`` is ``loadSnapshot`` followed by a fresh handle on
the loaded table; :func:`in_memory_snapshot_manager` is the backend's
``snapshotManager``. Haskell's handle holds the resources' ``SomeHasFS``
(``Resources (SomeHasFS m)``); here the file system and the codec (the
``SerializeTablesWithHint`` instance) reach the resources through
:meth:`InMemoryResources.snapshot_manager` or
:meth:`InMemoryResources.open_state_ref_from_snapshot`, so ``mk_resources``
keeps its signature.

This backend is the model backend and the node's default (Haskell's default,
``V2InMemory``); the node's on-disk one is
:mod:`~vibe.cardano.storage.ledger_db.v2.sqlite_handle`. ``read_range``
merges a sorted overlay with a cached sorted key list of the base under the
table's leaf lock (a whole-table sort on the first range read and after
more than 4096 base changes), and that cache is outside what the memory
test measures.
"""

from __future__ import annotations

import collections
import itertools
import threading
import weakref
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import (
    Diff,
    DiskSnapshot,
    Insert,
    LedgerTablesHandle,
    SnapshotFailure,
    StateRef,
)
from vibe.cardano.storage.ledger_db.v2.backend import (
    HandleAlreadyClosed,
    HandleClosedError,
    LedgerDBV2Trace,
    TraceLedgerTablesHandleClose,
    TraceLedgerTablesHandleCreate,
    TraceLedgerTablesHandleLeaked,
)
from vibe.cardano.storage.ledger_db.v2.locks import LockLevel, ordered
from vibe.core.resource_registry import MaskedLock, masked

__all__ = [
    "InMemoryArgs",
    "InMemoryHandle",
    "InMemoryResources",
    "SnapshotsNotConfiguredError",
    "in_memory_snapshot_manager",
    "new_in_memory_ledger_tables_handle",
]

_DEL: Any = object()  # a deleted key inside a version diff
_ABSENT: Any = object()
_REBUILD_SORTED_AFTER = 4096  # pending key changes above which the sorted base is rebuilt


class _Version:
    """One logical table value: the root holds ``base``, the others ``diff`` to ``parent``."""

    __slots__ = ("__weakref__", "base", "diff", "parent", "size")

    def __init__(
        self,
        parent: _Version | None,
        diff: dict[Any, Any] | None,
        base: dict[Any, Any] | None,
        size: int,
    ) -> None:
        self.parent = parent
        self.diff = diff
        self.base = base
        self.size = size


class _Tables:
    """The version tree of one table, guarded by its leaf lock."""

    __slots__ = ("lock", "pending", "root", "sorted_keys")

    def __init__(self, values: Mapping[Any, Any]) -> None:
        base = dict(values)
        self.root = _Version(None, None, base, len(base))
        self.lock = threading.Lock()
        self.sorted_keys: list[Any] | None = None
        self.pending: set[Any] = set()

    # All methods below run with ``lock`` held.

    def lookup(self, v: _Version, key: Any) -> Any:
        while v.parent is not None:
            d = v.diff
            assert d is not None
            if key in d:
                val = d[key]
                return _ABSENT if val is _DEL else val
            v = v.parent
        assert v.base is not None
        return v.base.get(key, _ABSENT)

    def items(self, v: _Version) -> Iterator[tuple[Any, Any]]:
        """Every entry of version ``v``, in no particular order."""
        overlay = self.overlay(v)
        for k, val in overlay.items():
            if val is not _DEL:
                yield k, val
        base = self.root.base
        assert base is not None
        for k, val in base.items():
            if k not in overlay:
                yield k, val

    def child(
        self, parent: _Version, diffs: Diff, upgrade: Callable[[Any], Any] | None = None
    ) -> _Version:
        d: dict[Any, Any] = {}
        if upgrade is not None:  # ``upgradeTables``: ``Map.map`` before ``applyDiff``
            for k, val in self.items(parent):
                new = upgrade(val)
                if new is not val:
                    d[k] = new
        size = parent.size
        for k, delta in diffs.items():
            present = self.lookup(parent, k) is not _ABSENT
            if isinstance(delta, Insert):
                d[k] = delta.value
                size += 0 if present else 1
            else:
                d[k] = _DEL
                size -= 1 if present else 0
        return _Version(parent, d, None, size)

    def overlay(self, v: _Version) -> dict[Any, Any]:
        """The diffs from ``v`` up to the root, folded (nearest version wins)."""
        out: dict[Any, Any] = {}
        while v.parent is not None:
            assert v.diff is not None
            for k, val in v.diff.items():
                out.setdefault(k, val)
            v = v.parent
        return out

    def reroot(self, target: _Version) -> None:
        path: list[_Version] = []
        v = target
        while v.parent is not None:
            path.append(v)
            v = v.parent
        for node in reversed(path):
            parent = node.parent
            assert parent is not None and parent.base is not None and node.diff is not None
            base = parent.base
            inverse: dict[Any, Any] = {}
            for k, val in node.diff.items():
                old = base.get(k, _ABSENT)
                inverse[k] = _DEL if old is _ABSENT else old
                if val is _DEL:
                    base.pop(k, None)
                else:
                    base[k] = val
                if self.sorted_keys is not None:
                    self.pending.add(k)
            parent.parent, parent.diff, parent.base = node, inverse, None
            node.parent, node.diff, node.base = None, None, base
        self.root = target

    def sorted_base(self) -> list[Any]:
        base = self.root.base
        assert base is not None
        sk = self.sorted_keys
        if sk is None or len(self.pending) > _REBUILD_SORTED_AFTER:
            sk = sorted(base)
        else:
            for k in self.pending:
                i = bisect_left(sk, k)
                listed = i < len(sk) and sk[i] == k
                if k in base and not listed:
                    sk.insert(i, k)
                elif listed and k not in base:
                    del sk[i]
        self.pending.clear()
        self.sorted_keys = sk
        return sk

    def read_range(self, v: _Version, start: Any, count: int) -> dict[Any, Any]:
        overlay = self.overlay(v)
        okeys = sorted(overlay)
        bkeys = self.sorted_base()
        base = self.root.base
        assert base is not None
        i = 0 if start is None else bisect_right(bkeys, start)
        j = 0 if start is None else bisect_right(okeys, start)
        nb, no = len(bkeys), len(okeys)
        out: dict[Any, Any] = {}
        while len(out) < count and (i < nb or j < no):
            if j < no and (i >= nb or okeys[j] <= bkeys[i]):
                k = okeys[j]
                j += 1
                if i < nb and bkeys[i] == k:
                    i += 1
                val = overlay[k]
                if val is not _DEL:
                    out[k] = val
            else:
                k = bkeys[i]
                i += 1
                out[k] = base[k]
        return out


@dataclass(frozen=True, slots=True)
class InMemoryArgs:
    """Arguments of the in-memory backend (``LedgerDbBackendArgsV2`` for ``Mem``).

    ``decode(state, value)`` decodes a stored value for ``state``'s era
    (``SerializeTablesWithHint``); ``None`` returns values as stored.
    ``upgrade(st0, st1)`` is ``CanUpgradeLedgerTables``: ``None`` for ``orig``,
    else the map applied to every value by ``duplicate_with_diffs``; the
    default (no hook) never upgrades, as ``upgradeTables _ _ = id``.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Args`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:38-39), the InMemory instance.
    """

    decode: Callable[[Any, Any], Any] | None = None
    upgrade: Callable[[Any, Any], Callable[[Any], Any] | None] | None = None

    def mk_resources(
        self, tracer: Callable[[Any], None], ledger_dir: Path | None
    ) -> InMemoryResources:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.mkResources`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:48-55)."""
        return InMemoryResources(tracer, self.decode, self.upgrade)


class InMemoryHandle[L]:
    """A table handle on one version.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.newInMemoryLedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:75-103).
    """

    __slots__ = (
        "__weakref__",
        "_closed",
        "_finalizer",
        "_res",
        "_tables",
        "_version",
        "handle_id",
    )

    def __init__(self, res: InMemoryResources, tables: _Tables, version: _Version) -> None:
        self._res = res
        self._tables = tables
        self._version: _Version | None = version
        self._closed = False
        self.handle_id = res._register(self)
        # Runs if the handle is collected unclosed; references only the queue.
        self._finalizer = weakref.finalize(self, res._leaked.append, self.handle_id)

    def __repr__(self) -> str:
        return f"InMemoryHandle(id={self.handle_id}, closed={self._closed})"

    @property
    def closed(self) -> bool:
        """Whether :meth:`close` was called."""
        return self._closed

    def _live(self) -> _Version:
        v = self._version
        if self._closed or v is None:
            raise HandleClosedError(f"table handle {self.handle_id} is closed")
        return v

    def close(self) -> None:
        """Close the handle; a second close is a no-op traced as :class:`HandleAlreadyClosed`.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.close`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:89-90).
        """
        # One masked section from the close to the unregister (M7.7.12f row
        # 6c): a throw that arrives meanwhile, in the leaf section included
        # (raised as that section's own mask ends), is raised only once the
        # closed handle is unregistered and its finaliser detached. The
        # trace stays unmasked.
        with masked():
            with ordered(LockLevel.L3_LEAF, self._tables.lock):
                was_closed = self._closed
                self._closed = True
                self._version = None
            if not was_closed:
                self._finalizer.detach()
                self._res._unregister(self)
        if was_closed:
            self._res._trace(HandleAlreadyClosed(self.handle_id))
        else:
            self._res._trace(TraceLedgerTablesHandleClose(self.handle_id))

    def duplicate(self) -> InMemoryHandle[L]:
        """A new handle on the same version, O(1).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106).
        """
        with ordered(LockLevel.L3_LEAF, self._tables.lock):
            v = self._live()
        return InMemoryHandle(self._res, self._tables, v)

    def duplicate_with_diffs(
        self, state_before: L, state_after: L, diffs: Diff
    ) -> InMemoryHandle[L]:
        """A new handle on a child version: ``applyDiff (upgradeTables st0 st1 vals) diffs``.

        ``state_before`` is ``st0``, the state the diffs were computed on;
        ``state_after`` the new state (Haskell passes it as ``l blk DiffMK``,
        holding the diffs). This handle is unchanged.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implDuplicateWithDiffs`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:131-152).
        """
        hook = self._res._upgrade
        up = None if hook is None else hook(state_before, state_after)
        with ordered(LockLevel.L3_LEAF, self._tables.lock):
            child = self._tables.child(self._live(), diffs, up)
        return InMemoryHandle(self._res, self._tables, child)

    def read(self, state: L, keys: Collection[Any]) -> dict[Any, Any]:
        """The values of ``keys`` present in this version (``Map.restrictKeys``).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implRead`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:110-119).
        """
        out: dict[Any, Any] = {}
        tables = self._tables
        with ordered(LockLevel.L3_LEAF, tables.lock):
            v = self._live()
            for k in keys:
                val = tables.lookup(v, k)
                if val is not _ABSENT:
                    out[k] = val
        return self._res._decode_all(state, out)

    def read_range(self, state: L, start: Any, count: int) -> tuple[dict[Any, Any], Any]:
        """At most ``count`` entries strictly after ``start``, in key order, and the last key.

        ``Map.take count . snd . Map.split start``; the second result is the
        largest key returned, ``None`` if and only if nothing was returned.
        The merge and the sorted-base cache run under the table's leaf lock
        (model-only cost, see the module docstring).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implReadRange`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:121-129).
        """
        if count <= 0:
            return {}, None
        tables = self._tables
        with ordered(LockLevel.L3_LEAF, tables.lock):
            out = tables.read_range(self._live(), start, count)
        last = next(reversed(out)) if out else None
        return self._res._decode_all(state, out), last

    def read_all(self, state: L) -> Iterator[tuple[Any, Any]]:
        """Every entry in key order, read in batches of 100 000.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.readAll`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:126-129).
        """
        start: Any = None
        while True:
            batch, last = self.read_range(state, start, 100_000)
            yield from batch.items()
            if last is None:
                return
            start = last

    def take_handle_snapshot(self, state: L, name: str) -> int | None:
        """Write ``<name>/tables`` with this version's whole table; return its CRC-32.

        ``state`` is the hint. The values are written as stored (Haskell's
        ``readAll`` of an InMemory handle is the ``Data.Map`` itself, so no
        ``decode`` hook runs); the codec's ``encode_tables_with_hint`` orders
        them.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implTakeHandleSnapshot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:154-167).
        """
        has_fs, codec = self._res._snapshot_io()
        with ordered(LockLevel.L3_LEAF, self._tables.lock):
            values = dict(self._tables.items(self._live()))
        return sn.in_memory_take_handle_snapshot(has_fs, codec, values)(state, name)

    @property
    def tables_size(self) -> int:
        """Entries in this version, fixed when the version was made.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.tablesSize`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:135-136).
        """
        with ordered(LockLevel.L3_LEAF, self._tables.lock):
            return self._live().size


def new_in_memory_ledger_tables_handle[L](
    res: InMemoryResources, values: Mapping[Any, Any]
) -> InMemoryHandle[L]:
    """A handle on a fresh table holding ``values`` (genesis).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.newInMemoryLedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:75-103).
    """
    tables = _Tables(values)
    return InMemoryHandle(res, tables, tables.root)


class SnapshotsNotConfiguredError(Exception):
    """A snapshot was taken before the resources were given a file system and a codec.

    vibe-only: Haskell's InMemory resources are the ``SomeHasFS`` itself
    (V2/InMemory.hs:288), so the case cannot arise there.
    """


def in_memory_snapshot_manager(
    codec: sn.SnapshotCodec[Any, Any], tracer: sn.SnapshotTracer, has_fs: Any
) -> sn.SnapshotManager[StateRef[Any]]:
    """The in-memory backend's ``SnapshotManager`` over ``StateRef`` s.

    ``listSnapshots = defaultListSnapshots fs``, ``deleteSnapshotIfTemporary =
    defaultDeleteSnapshotIfTemporary fs tracer`` and ``takeSnapshot =
    implTakeSnapshot ccfg tracer fs``: the state file of ``state st``, then the
    tables through ``takeHandleSnapshot (tables st)``, then ``meta``
    (:func:`~vibe.cardano.storage.ledger_db.snapshots.take_snapshot`).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.snapshotManager`` and ``implTakeSnapshot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:173-227).
    """

    def take(suffix: str | None, st: StateRef[Any]) -> tuple[DiskSnapshot, RealPoint] | None:
        return sn.take_snapshot(
            has_fs, codec, tracer, suffix, st.state, st.tables.take_handle_snapshot
        )

    return sn.SnapshotManager(
        list_snapshots=lambda: sn.default_list_snapshots(has_fs),
        delete_snapshot_if_temporary=lambda ds: sn.default_delete_snapshot_if_temporary(
            has_fs, tracer, ds
        ),
        take_snapshot=take,
    )


class InMemoryResources:
    """The in-memory backend's resources: handle ids, the open-handle registry, the trace.

    The registry holds handles weakly (handle-style note §2.4), so it never
    keeps a version alive; tables are referenced only by their handles.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Resources`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:41-43), the InMemory instance.
    """

    def __init__(
        self,
        tracer: Callable[[LedgerDBV2Trace], None],
        decode: Callable[[Any, Any], Any] | None,
        upgrade: Callable[[Any, Any], Callable[[Any], Any] | None] | None = None,
    ) -> None:
        self._tracer = tracer
        self._decode = decode
        self._upgrade = upgrade
        self._ids = itertools.count()
        self._open: weakref.WeakValueDictionary[int, InMemoryHandle[Any]] = (
            weakref.WeakValueDictionary()
        )
        # ``withMVar`` (M7.7.12f row 6c): taken and given back masked, so a
        # throw into ``_register`` / ``_unregister`` cannot leave it held.
        self._open_lock = MaskedLock()
        # Handle ids queued by finalizers: ``deque.append`` takes no lock.
        self._leaked: collections.deque[int] = collections.deque()
        self.released = False
        # The LedgerDB's file system and snapshot codec (``Resources (SomeHasFS m)``).
        self._snap_fs: Any = None
        self._snap_codec: sn.SnapshotCodec[Any, Any] | None = None

    # --- bookkeeping ---------------------------------------------------------------

    def _register(self, h: InMemoryHandle[Any]) -> int:
        with self._open_lock:
            hid = next(self._ids)
            self._open[hid] = h
        self._trace(TraceLedgerTablesHandleCreate(hid))
        return hid

    def _unregister(self, h: InMemoryHandle[Any]) -> None:
        with self._open_lock:
            self._open.pop(h.handle_id, None)

    def _trace(self, ev: LedgerDBV2Trace) -> None:
        self._trace_leaks()
        self._tracer(ev)

    def _trace_leaks(self) -> None:
        leaked = self._leaked
        while leaked:
            try:
                hid = leaked.popleft()
            except IndexError:
                return
            self._tracer(TraceLedgerTablesHandleLeaked(hid))

    def _snapshot_io(self) -> tuple[Any, sn.SnapshotCodec[Any, Any]]:
        if self._snap_fs is None or self._snap_codec is None:
            raise SnapshotsNotConfiguredError(
                "the in-memory resources have no snapshot file system and codec"
            )
        return self._snap_fs, self._snap_codec

    def _use_snapshot_io(self, codec: sn.SnapshotCodec[Any, Any], has_fs: Any) -> None:
        self._snap_fs, self._snap_codec = has_fs, codec

    def _decode_all(self, state: Any, out: dict[Any, Any]) -> dict[Any, Any]:
        dec = self._decode
        if dec is None:
            return out
        return {k: dec(state, v) for k, v in out.items()}

    @property
    def open_handles(self) -> int:
        """vibe-only: the number of handles neither closed nor collected."""
        with self._open_lock:
            return len(self._open)

    # --- Backend methods -------------------------------------------------------------

    def release_resources(self) -> None:
        """Nothing to release in memory: emits queued leak traces and marks the resources released.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.releaseResources`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:57-58).
        """
        self._trace_leaks()
        self.released = True

    def maintenance(self) -> None:
        """No background job in memory (vibe-only hook, :meth:`Resources.maintenance`)."""
        return None

    def create_and_populate_state_ref_from_genesis[L](
        self, state: L, values: Mapping[Any, Any]
    ) -> StateRef[L]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.createAndPopulateStateRefFromGenesis`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:60-65)."""
        handle: LedgerTablesHandle[L] = new_in_memory_ledger_tables_handle(self, values)
        return StateRef(state, handle)

    def open_state_ref_from_snapshot(
        self, tracer: Any, codec: sn.SnapshotCodec[Any, Any], has_fs: Any, snapshot: DiskSnapshot
    ) -> tuple[StateRef[Any], RealPoint] | SnapshotFailure:
        """``loadSnapshot trcr ccfg shfs ds``, then a handle on the loaded table.

        The failures are ``loadSnapshot``'s, in its order
        (:func:`~vibe.cardano.storage.ledger_db.snapshots.load_snapshot`); a
        missing ``state`` or ``tables`` file raises ``FsError`` as Haskell's
        ``withFile`` throws. The new handle traces through these resources'
        tracer (``tracer`` is Haskell's V2 tracer, which is the same one).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.openStateRefFromSnapshot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:67-77), the InMemory instance (V2/InMemory.hs:301-302) and ``loadSnapshot`` (V2/InMemory.hs:231-275).
        """
        self._use_snapshot_io(codec, has_fs)
        loaded = sn.load_snapshot(has_fs, codec, snapshot)
        if not isinstance(loaded, sn.LoadedSnapshot):
            return loaded
        h: LedgerTablesHandle[Any] = new_in_memory_ledger_tables_handle(self, loaded.tables)
        return StateRef(loaded.state, h), loaded.point

    def snapshot_manager(
        self, codec: sn.SnapshotCodec[Any, Any], snap_tracer: sn.SnapshotTracer, has_fs: Any
    ) -> sn.SnapshotManager[StateRef[Any]]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.snapshotManager`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:79-86), the InMemory instance (V2/InMemory.hs:303-304)."""
        self._use_snapshot_io(codec, has_fs)
        return in_memory_snapshot_manager(codec, snap_tracer, has_fs)

    def compact_to(self, anchor: StateRef[Any]) -> None:
        """Move the base of the anchor's table to the anchor's version (rerooting), eagerly.

        Only ``anchor.tables`` is used: this backend has no account maps or
        label to commit. Every version keeps its tables; only where the full
        dict lives changes. A closed anchor handle is ignored.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), no counterpart method.
        """
        handle = anchor.tables
        if not isinstance(handle, InMemoryHandle):
            return
        tables = handle._tables
        with ordered(LockLevel.L3_LEAF, tables.lock):
            v = handle._version
            if v is not None and tables.root is not v:
                tables.reroot(v)
