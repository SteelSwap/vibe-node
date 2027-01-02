"""The layered table handle over the sqlite ledger store, and the backend that hands it out.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs,
pin ``release-ouroboros-consensus-5.5.0.0``), the on-disk V2 backend:
``newLSMLedgerTablesHandle`` (:214-238) with ``implDuplicate`` (:246-260),
``implDuplicateWithDiffs`` (:262-302), ``implRead`` (:304-336),
``implReadRange`` (:338-366), ``implReadAll`` (:368-379), and the
``Backend m LSM blk`` instance (:664-742). Handle-style note §3.3 is the
design; plan module 6.9d step 3 builds it.

**A handle is diff layers over a pinned store version.** The store
(:class:`~vibe.cardano.storage.ledger_db.v2.sqlite_backend.SqliteTableBackend`
on PR #200's ``StateStore``) holds one committed version of the UTxO; a
handle is a pin on such a version (:meth:`~vibe.cardano.storage.ledger_db.v2.backend.TableBackend.pin`)
plus a tuple of diff layers, oldest first, each a ``dict`` of 34-byte keys to
MemPack value bytes (``None``: deleted). Where LSM duplicates its table per
handle (``duplicateLSMTable``), ``duplicate`` shares the pin and the tuple,
and ``duplicate_with_diffs`` shares them and adds one layer, so *k* states
cost one store version plus *k* layers. Values are written as LSM writes
them, ``toTxOutBytes`` (LSM.hs:141-144) with the state after the block
(``forgetLedgerTables st1`` in the ``where`` of ``implDuplicateWithDiffs``,
LSM.hs:262-302), and read as LSM reads them, ``fromTxOutBytes`` in
the reading state's era: like LSM, no ``upgradeTables`` runs (the read-era
decode is the upgrade).

**Reads.** ``read`` walks a key's layers newest first and sends the keys no
layer answers to the pinned version in one ``get_many``; ``read_range``
merges the folded layers (key order) with the version's ``range_after``
pages; ``read_all`` is ``read_range`` in batches of 100,000 (``implReadAll``).
The pin answers for its version however many commits come after it (pin by
pre-images, :class:`~vibe.cardano.storage.ledger_db.v2.backend.PinRegistry`),
so a held handle stays readable, as an LSM table duplicate does.

**Folding** (:meth:`SqliteResources.compact_to`, the seam's vibe-only
method). The LedgerSeq anchor's layers are folded into one sorted overlay and
committed on top of the version they sit on, labelled with the anchor's tip
and the next generation (:meth:`~vibe.cardano.storage.ledger_db.v2.backend.TableBackend.try_commit`;
a busy store skips the fold, the next one catches up). Every open handle whose
layers start with exactly the anchor's layers (the anchor and its
descendants) then moves onto the new version and drops those layers; an older
handle (a forker on a state the LedgerSeq has pruned) keeps its pin on the old
version. A fold never changes an answer.

**What the store holds is a cache, not a recovery point.** The commit writes
the UTxO and the label only (no account maps or groups:
``state_parts`` defaults to none, so #200's map anchors stay at the
restored snapshot and the states' account maps keep their diffs in memory;
VNODE-597 moves them onto the same commit). On every open the LedgerDB
restores a snapshot into the store, a fresh load that replaces the store file
(:func:`~vibe.cardano.storage.ledger_db.v2.sqlite_snapshot.restore_snapshot_into_store`,
O(UTxO) on every start), or wipes it and writes the genesis UTxO, as
Haskell's ``initialize`` opens a snapshot or genesis every time. The store's
own label is never trusted on open (gap entry, storage: "the sqlite store
backend").

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM`` (LSM.hs:214-742).
"""

from __future__ import annotations

import collections
import itertools
import threading
import weakref
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import (
    Diff,
    DiskSnapshot,
    Insert,
    SnapshotFailure,
    StateRef,
)
from vibe.cardano.storage.ledger_db.v2.backend import (
    HandleAlreadyClosed,
    HandleClosedError,
    LedgerDBV2Trace,
    PinnedBase,
    TraceLedgerTablesHandleClose,
    TraceLedgerTablesHandleCreate,
    TraceLedgerTablesHandleLeaked,
)
from vibe.cardano.storage.ledger_db.v2.locks import LockLevel, ordered
from vibe.cardano.storage.ledger_db.v2.sqlite_backend import (
    UTXO,
    SqliteTableBackend,
    from_tx_in_bytes,
    from_tx_out_bytes,
    to_tx_in_bytes,
    to_tx_out_bytes,
)

__all__ = [
    "SqliteArgs",
    "SqliteHandle",
    "SqliteResources",
]

_TABLE = UTXO.name
_READ_ALL_BATCH = 100_000  # ``implReadAll``'s 100000 (LSM.hs:375-377)


class _SharedPin:
    """One pin on a store version, shared by every handle on it; closed with the last of them."""

    __slots__ = ("pin", "refs")

    def __init__(self, pin: PinnedBase) -> None:
        self.pin = pin
        self.refs = 0


class _Slot:
    """What a handle holds of the store: its version and its layers (rebased by a fold).

    The handle's finalizer holds the slot, never the handle, so a handle
    dropped without :meth:`SqliteHandle.close` still releases its pin (at the
    next trace or fold, :meth:`SqliteResources._drain_leaks`).
    """

    __slots__ = ("base", "layers", "size")

    def __init__(
        self, base: _SharedPin, layers: tuple[dict[bytes, bytes | None], ...], size: int
    ) -> None:
        self.base: _SharedPin | None = base
        self.layers = layers
        self.size = size


def _fold(layers: Iterable[Mapping[bytes, bytes | None]]) -> dict[bytes, bytes | None]:
    """The layers as one overlay, newest value per key (oldest layer first)."""
    out: dict[bytes, bytes | None] = {}
    for layer in layers:
        out.update(layer)
    return out


class SqliteHandle[L]:
    """A table handle: diff layers over a pinned version of the sqlite store.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.newLSMLedgerTablesHandle`` (LSM.hs:214-238).
    """

    __slots__ = ("__weakref__", "_closed", "_finalizer", "_res", "_slot", "handle_id")

    def __init__(self, res: SqliteResources, slot: _Slot) -> None:
        self._res = res
        self._slot = slot
        self._closed = False
        self.handle_id = res._register(self)
        # Runs if the handle is collected unclosed; references only the queue and the slot.
        self._finalizer = weakref.finalize(self, res._leaked.append, (self.handle_id, slot))

    def __repr__(self) -> str:
        return f"SqliteHandle(id={self.handle_id}, closed={self._closed})"

    @property
    def closed(self) -> bool:
        """Whether :meth:`close` was called."""
        return self._closed

    def _acquire(self) -> tuple[_SharedPin, tuple[dict[bytes, bytes | None], ...]]:
        """The handle's version (one more reference, for the read) and layers, consistently."""
        res = self._res
        with ordered(LockLevel.L3_LEAF, res._lock):
            base = self._slot.base
            if self._closed or base is None:
                raise HandleClosedError(f"table handle {self.handle_id} is closed")
            base.refs += 1
            return base, self._slot.layers

    def close(self) -> None:
        """Close the handle and release its reference to the pin; a second close is traced as :class:`HandleAlreadyClosed`.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.closeLSMTable`` (LSM.hs:195-197),
        which ``newLSMLedgerTablesHandle`` installs as ``close`` (LSM.hs:214-227).
        """
        res = self._res
        with ordered(LockLevel.L3_LEAF, res._lock):
            was_closed = self._closed
            self._closed = True
            base, self._slot.base = self._slot.base, None
            if not was_closed:
                res._open.pop(self.handle_id, None)
        if was_closed:
            res._trace(HandleAlreadyClosed(self.handle_id))
            return
        self._finalizer.detach()
        if base is not None:
            res._unref(base)
        res._trace(TraceLedgerTablesHandleClose(self.handle_id))

    def duplicate(self) -> SqliteHandle[L]:
        """A new handle on the same version and layers, O(1).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.implDuplicate`` (LSM.hs:246-260).
        """
        base, layers = self._acquire()  # the new handle keeps this reference
        return SqliteHandle(self._res, _Slot(base, layers, self._slot.size))

    def duplicate_with_diffs(
        self, state_before: L, state_after: L, diffs: Diff
    ) -> SqliteHandle[L]:
        """A new handle with one more layer: ``diffs``, values written with ``state_after``.

        ``state_before`` is unused, as in LSM (no ``upgradeTables``; the
        read-era decode is the upgrade). The size is counted against this
        handle's tables (``Map.size``, as the in-memory reference counts):
        an insert of a missing key adds one, a delete of a present key
        removes one; the ledger's diffs only ever insert new outputs and
        delete present ones, where this is LSM's ``size + ins - dels``.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.implDuplicateWithDiffs`` (LSM.hs:262-302).
        """
        res = self._res
        ek, ev = res._encode_key, res._encode_value
        layer: dict[bytes, bytes | None] = {}
        for k, delta in diffs.items():
            layer[ek(k)] = ev(state_after, delta.value) if isinstance(delta, Insert) else None
        base, layers = self._acquire()
        try:
            present = res._present(base, layers, layer.keys())
        except BaseException:
            res._unref(base)
            raise
        size = self._slot.size
        for kb, v in layer.items():
            if v is None:
                size -= 1 if kb in present else 0
            else:
                size += 0 if kb in present else 1
        return SqliteHandle(res, _Slot(base, (*layers, layer), size))

    def read(self, state: L, keys: Collection[Any]) -> dict[Any, Any]:
        """The values of ``keys`` present in this handle's tables, decoded in ``state``'s era.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.implRead`` (LSM.hs:304-336).
        """
        res = self._res
        base, layers = self._acquire()
        try:
            raw = res._lookup(base, layers, [(k, res._encode_key(k)) for k in keys])
        finally:
            res._unref(base)
        dv = res._decode_value
        return {k: dv(state, v) for k, v in raw.items()}

    def read_range(self, state: L, start: Any, count: int) -> tuple[dict[Any, Any], Any]:
        """At most ``count`` entries strictly after ``start``, in key order, and the last key.

        The second result is ``None`` if and only if nothing was returned
        (``V.unsnoc entries``).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.implReadRange`` (LSM.hs:338-366).
        """
        if count <= 0:
            return {}, None
        res = self._res
        start_b = None if start is None else res._encode_key(start)
        base, layers = self._acquire()
        try:
            rows = res._range(base, layers, start_b, count)
        finally:
            res._unref(base)
        dk, dv = res._decode_key, res._decode_value
        out = {dk(k): dv(state, v) for k, v in rows}
        return out, (dk(rows[-1][0]) if rows else None)

    def read_all(self, state: L) -> Iterator[tuple[Any, Any]]:
        """Every entry in key order, read in batches of 100 000.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.implReadAll`` (LSM.hs:368-379).
        """
        start: Any = None
        while True:
            batch, last = self.read_range(state, start, _READ_ALL_BATCH)
            yield from batch.items()
            if last is None:
                return
            start = last

    def take_handle_snapshot(self, state: L, name: str) -> int | None:
        """Write ``<name>/tables`` as the in-memory backend writes it; return its CRC-32.

        LSM saves its table as an LSM snapshot in the session directory and
        returns ``Nothing`` (LSM.hs:381-392); vibe writes the in-memory
        backend's ``tables`` file instead, so a snapshot stays restorable by
        either node (backend ``utxohd-mem``), from the merged layers and
        version in key order, values as stored
        (:func:`~vibe.cardano.storage.ledger_db.v2.sqlite_snapshot.sqlite_take_handle_snapshot`).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implTakeHandleSnapshot`` (V2/InMemory.hs:154-167), the file it writes.
        """
        from vibe.cardano.storage.ledger_db.v2.sqlite_snapshot import (
            sqlite_take_handle_snapshot,
        )

        res = self._res
        has_fs, codec = res._snapshot_io()
        base, layers = self._acquire()
        try:
            view = _MergedView(res, base, layers, self._slot.size)
            return sqlite_take_handle_snapshot(has_fs, codec, view)(state, name)
        finally:
            res._unref(base)

    @property
    def tables_size(self) -> int:
        """Entries in this handle's tables, fixed when the handle was made.

        Haskell: the ``tablesSize`` field (V2/LedgerSeq.hs:135) that
        ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.newLSMLedgerTablesHandle``
        sets (LSM.hs:214-236).
        """
        with ordered(LockLevel.L3_LEAF, self._res._lock):
            if self._closed:
                raise HandleClosedError(f"table handle {self.handle_id} is closed")
            return self._slot.size


class _MergedView:
    """The ``rows`` and ``iter_all`` of a handle's tables as stored, for the snapshot writer."""

    __slots__ = ("_base", "_layers", "_res", "rows")

    def __init__(
        self,
        res: SqliteResources,
        base: _SharedPin,
        layers: tuple[dict[bytes, bytes | None], ...],
        size: int,
    ) -> None:
        self._res, self._base, self._layers = res, base, layers
        self.rows = {_TABLE: size}

    def iter_all(self, table: str) -> Iterator[list[tuple[bytes, bytes]]]:
        assert table == _TABLE
        start: bytes | None = None
        while True:
            rows = self._res._range(self._base, self._layers, start, _READ_ALL_BATCH)
            if not rows:
                return
            yield rows
            start = rows[-1][0]


@dataclass(frozen=True, slots=True)
class SqliteArgs:
    """Arguments of the sqlite store backend (``LedgerDbBackendArgsV2`` for the on-disk backend).

    The store is ``StateStore.open(ledger_dir)``, the file
    ``<db>/ledger/ledger-state-maps.sqlite`` (``FILE_NAME``), next to the
    snapshot directories, whose names it can never take: a snapshot name
    starts with its slot number (``snapshotFromPath``, Snapshots.hs:305-315).

    ``encode_key``/``decode_key`` are ``toTxInBytes``/``fromTxInBytes`` and
    ``encode_value``/``decode_value`` ``toTxOutBytes``/``fromTxOutBytes``
    (LSM.hs:139-186); the kit passes its own for its test tables.
    ``store_codec`` is the snapshot restore's and writer's
    (:func:`~vibe.cardano.consensus.ledger.snapshot.cardano_store_snapshot_codec`
    when ``None``). ``get_tip`` gives the folded anchor's point for the store
    label (``ext_get_tip`` when ``None``). ``fold_after``: the anchor is folded
    once it has at least that many layers above its version (the seam lets a
    backend defer).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Args`` (V2/Backend.hs:38-39), the ``LSMArgs`` instance (LSM.hs:672-683).
    """

    encode_key: Callable[[Any], bytes] = to_tx_in_bytes
    decode_key: Callable[[bytes], Any] = from_tx_in_bytes
    encode_value: Callable[[Any, Any], bytes] = to_tx_out_bytes
    decode_value: Callable[[Any, bytes], Any] = from_tx_out_bytes
    store_codec: Any = None
    get_tip: Callable[[Any], Any] | None = None
    fold_after: int = 1
    make_backend: Callable[[Any], SqliteTableBackend] = field(default=SqliteTableBackend)

    def mk_resources(
        self, tracer: Callable[[Any], None], ledger_dir: Path | None
    ) -> SqliteResources:
        """Open the ledger store under ``ledger_dir`` (``<db>/ledger/``).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.mkResources`` (V2/Backend.hs:48-55), the LSM instance (LSM.hs:701-720: ``createDirectoryIfMissing`` and ``openSession``).
        """
        from vibe.cardano.ledger.state_store.store import StateStore

        if ledger_dir is None:
            raise ValueError("the sqlite store backend needs the LedgerDB's directory")
        return SqliteResources(tracer, self, StateStore.open(ledger_dir))


class SqliteResources:
    """The sqlite store backend's resources: the store, its UTxO backend, the open handles.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Resources`` (V2/Backend.hs:41-43), the ``LSMResources`` instance (LSM.hs:685-691).
    """

    def __init__(
        self, tracer: Callable[[LedgerDBV2Trace], None], args: SqliteArgs, store: Any
    ) -> None:
        self._tracer = tracer
        self._args = args
        self._encode_key = args.encode_key
        self._decode_key = args.decode_key
        self._encode_value = args.encode_value
        self._decode_value = args.decode_value
        self.store = store
        self._backend: SqliteTableBackend | None = None
        self._lock = threading.Lock()  # L3 leaf: the slots, the pin counts, the open set
        self._compact_lock = threading.Lock()  # one fold at a time
        self._ids = itertools.count()
        self._open: weakref.WeakValueDictionary[int, SqliteHandle[Any]] = (
            weakref.WeakValueDictionary()
        )
        self._leaked: collections.deque[tuple[int, _Slot]] = collections.deque()
        self._snap_fs: Any = None
        self._snap_codec: Any = None
        self.released = False
        self.folds = 0
        self.skipped_folds = 0

    # --- bookkeeping ---------------------------------------------------------------

    @property
    def backend(self) -> SqliteTableBackend | None:
        """vibe-only: the UTxO backend on the store (``None`` before genesis or a restore)."""
        return self._backend

    @property
    def open_handles(self) -> int:
        """vibe-only: the number of handles neither closed nor collected."""
        with ordered(LockLevel.L3_LEAF, self._lock):
            return len(self._open)

    def _register(self, h: SqliteHandle[Any]) -> int:
        with ordered(LockLevel.L3_LEAF, self._lock):
            hid = next(self._ids)
            self._open[hid] = h
        self._trace(TraceLedgerTablesHandleCreate(hid))
        return hid

    def _trace(self, ev: LedgerDBV2Trace) -> None:
        self._drain_leaks()
        self._tracer(ev)

    def _drain_leaks(self) -> None:
        leaked = self._leaked
        while leaked:
            try:
                hid, slot = leaked.popleft()
            except IndexError:
                return
            with ordered(LockLevel.L3_LEAF, self._lock):
                base, slot.base = slot.base, None
            if base is not None:
                self._unref(base)
            self._tracer(TraceLedgerTablesHandleLeaked(hid))

    def _unref(self, base: _SharedPin) -> None:
        with ordered(LockLevel.L3_LEAF, self._lock):
            base.refs -= 1
            last = base.refs == 0
        if last:
            base.pin.close()

    def _new_base(self, pin: PinnedBase) -> _SharedPin:
        base = _SharedPin(pin)
        base.refs = 1
        return base

    def _snapshot_io(self) -> tuple[Any, Any]:
        from vibe.cardano.storage.ledger_db.v2.in_memory import SnapshotsNotConfiguredError

        if self._snap_fs is None:
            raise SnapshotsNotConfiguredError("the sqlite resources have no snapshot file system")
        return self._snap_fs, self._store_codec()

    def _store_codec(self) -> Any:
        codec = self._args.store_codec
        if codec is None:
            from vibe.cardano.consensus.ledger.snapshot import cardano_store_snapshot_codec

            codec = cardano_store_snapshot_codec()
        return codec

    def _close_backend(self) -> None:
        be, self._backend = self._backend, None
        if be is not None:
            be.close()

    # --- reads over (version, layers) ----------------------------------------------

    def _lookup(
        self,
        base: _SharedPin,
        layers: tuple[dict[bytes, bytes | None], ...],
        keys: Iterable[tuple[Any, bytes]],
    ) -> dict[Any, bytes]:
        """``key -> stored bytes`` for the keys present; layers newest first, then the version."""
        out: dict[Any, bytes] = {}
        rest: dict[bytes, list[Any]] = {}
        for k, kb in keys:
            for layer in reversed(layers):
                if kb in layer:
                    v = layer[kb]
                    if v is not None:
                        out[k] = v
                    break
            else:
                rest.setdefault(kb, []).append(k)
        if rest:
            for kb, v in base.pin.get_many(_TABLE, list(rest)).items():
                for k in rest[kb]:
                    out[k] = v
        return out

    def _present(
        self,
        base: _SharedPin,
        layers: tuple[dict[bytes, bytes | None], ...],
        kbs: Iterable[bytes],
    ) -> set[bytes]:
        return set(self._lookup(base, layers, ((kb, kb) for kb in kbs)))

    def _range(
        self,
        base: _SharedPin,
        layers: tuple[dict[bytes, bytes | None], ...],
        start: bytes | None,
        count: int,
    ) -> list[tuple[bytes, bytes]]:
        """At most ``count`` rows after ``start`` of the layers merged over the version."""
        overlay = _fold(layers)
        okeys = sorted(k for k in overlay if start is None or k > start)
        out: list[tuple[bytes, bytes]] = []
        j, no = 0, len(okeys)
        cursor = start
        page: list[tuple[bytes, bytes]] = []
        i = 0
        exhausted = False
        while len(out) < count:
            if i >= len(page) and not exhausted:
                # one page of the version after the cursor (hidden rows can leave it short)
                page = base.pin.range_after(_TABLE, cursor, count)
                i = 0
                exhausted = len(page) < count
            bk = page[i][0] if i < len(page) else None
            ok = okeys[j] if j < no else None
            if bk is None and ok is None:
                break
            if ok is not None and (bk is None or ok <= bk):
                j += 1
                if bk == ok:
                    i += 1
                    cursor = bk
                v = overlay[ok]
                if v is not None:
                    out.append((ok, v))
            else:
                assert bk is not None
                out.append(page[i])
                cursor = bk
                i += 1
        return out

    # --- Backend methods -------------------------------------------------------------

    def release_resources(self) -> None:
        """Close the UTxO backend's readers and the store.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.releaseResources`` (V2/Backend.hs:57-58), the LSM instance (LSM.hs:722-724: ``closeSession``).
        """
        self._drain_leaks()
        self._close_backend()
        self.store.close()
        self.released = True

    def maintenance(self) -> Callable[[], None]:
        """The store's maintenance loop (``StateStore.run_maintenance``): the WAL folds and the
        reap of retired groups, off the commit (VNODE-780, M7.4.4d).

        The ChainDB runs it as a linked thread of its registry, next to
        ``ledgerDbTaskWatcher`` (ChainDB/Impl/Background.hs:107-115 at 88ae3dbc), and
        ``closeDB`` cancels it with the other background threads before
        :meth:`release_resources` closes the store, so the loop has ended when the store
        closes. Haskell: no counterpart (the LSM session has no such job).
        """
        return self.store.run_maintenance

    def create_and_populate_state_ref_from_genesis[L](
        self, state: L, values: Mapping[Any, Any]
    ) -> StateRef[L]:
        """An empty store holding ``values`` at the genesis label, and a handle on it.

        The store is emptied first by a fresh load with nothing in it (it
        may hold a previous run's version), as LSM's ``tableFromValuesMK``
        makes a new table.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.createAndPopulateStateRefFromGenesis`` (V2/Backend.hs:60-65), the LSM instance (LSM.hs:736-740) and ``tableFromValuesMK`` (:593-614).
        """
        from vibe.cardano.storage.ledger_db.v2.backend import GenLabel

        self._close_backend()
        self.store.loading(lambda: None, fresh=True)  # an empty file: no version, no rows
        be = self._args.make_backend(self.store)
        self._backend = be
        ek, ev = self._encode_key, self._encode_value
        entries = sorted((_TABLE, ek(k), ev(state, v)) for k, v in values.items())
        label = self._label(state, 0) or GenLabel(-1, b"", 0)
        committed = be.create_and_populate_from_genesis(state, entries, label)
        base = self._new_base(be.pin(committed))
        return StateRef(state, SqliteHandle(self, _Slot(base, (), committed.rows[_TABLE])))

    def open_state_ref_from_snapshot(
        self, tracer: Any, codec: Any, has_fs: Any, snapshot: DiskSnapshot
    ) -> tuple[StateRef[Any], RealPoint] | SnapshotFailure:
        """``loadSnapshot`` of ``snapshot`` into the store, then a handle on the restored version.

        The restore is a fresh load that replaces the store (so the UTxO
        backend is closed first and opened on the new file); its failures
        are the in-memory ``loadSnapshot``'s, in its order, returned
        unchanged, and on a failure or an exception the store is as it was.
        Every open is a full restore, O(UTxO) (the module docstring).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.openStateRefFromSnapshot`` (V2/Backend.hs:67-77), the LSM instance (LSM.hs:726-734) and the in-memory ``loadSnapshot`` (V2/InMemory.hs:227-275).
        """
        from vibe.cardano.storage.ledger_db.v2.sqlite_snapshot import (
            RestoredSnapshot,
            restore_snapshot_into_store,
        )

        self._snap_fs, self._snap_codec = has_fs, codec
        self._close_backend()
        got = restore_snapshot_into_store(
            has_fs,
            self._store_codec(),
            snapshot,
            self.store,
            gen_no=0,
            make_backend=self._args.make_backend,
        )
        if not isinstance(got, RestoredSnapshot):
            return got
        self._backend = got.backend
        base = self._new_base(got.backend.pin(got.base))
        h: SqliteHandle[Any] = SqliteHandle(self, _Slot(base, (), got.base.rows[_TABLE]))
        return StateRef(got.state, h), got.point

    def snapshot_manager(self, codec: Any, snap_tracer: sn.SnapshotTracer, has_fs: Any) -> Any:
        """The in-memory backend's ``SnapshotManager``, its tables written from the handle (``utxohd-mem``).

        LSM's own manager writes its tables into the session directory
        (LSM.hs:416-500); vibe keeps Haskell's in-memory snapshot format so
        either node restores the other's snapshots (gap entry, storage).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.snapshotManager`` (V2/Backend.hs:79-86); ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.snapshotManager`` (V2/InMemory.hs:173-227), the manager it is.
        """
        from vibe.cardano.storage.ledger_db.v2.in_memory import in_memory_snapshot_manager

        self._snap_fs, self._snap_codec = has_fs, codec
        return in_memory_snapshot_manager(codec, snap_tracer, has_fs)

    def _label(self, state: Any, gen: int) -> Any:
        from vibe.cardano.network.block import Origin
        from vibe.cardano.storage.ledger_db.v2.backend import GenLabel

        get_tip = self._args.get_tip
        if get_tip is None:
            from vibe.cardano.storage.ledger_db.ext_ledger import ext_get_tip

            get_tip = ext_get_tip
        try:
            pt = get_tip(state)
        except Exception:
            return None
        if pt is None or isinstance(pt, Origin):
            return GenLabel(-1, b"", gen)
        return GenLabel(int(pt.slot), bytes(pt.hash), gen)

    def compact_to(self, anchor: StateRef[Any]) -> None:
        """Fold the anchor's layers into the store and move it and its descendants onto the new version.

        Skipped (nothing written, no answer changed) when the anchor has
        fewer than ``fold_after`` layers, is closed, or the store is busy
        (``try_commit``). The overlay is committed on the version the
        anchor's layers sit on, which is the newest: every fold moves the
        anchor's descendants onto the version it made.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (V2/Backend.hs:36-86), no counterpart method.
        """
        from vibe.cardano.storage.ledger_db.v2.backend import GenLabel

        handle = anchor.tables
        if not isinstance(handle, SqliteHandle) or handle._res is not self:
            return
        self._drain_leaks()
        with self._compact_lock:
            with ordered(LockLevel.L3_LEAF, self._lock):
                slot = handle._slot
                base, layers = slot.base, slot.layers
                if handle._closed or base is None or len(layers) < max(self._args.fold_after, 1):
                    return
                base.refs += 1  # held across the commit
            try:
                be = self._backend
                assert be is not None
                overlay = _fold(layers)
                old = base.pin.gen_label
                label = self._label(anchor.state, old.gen_no + 1) or GenLabel(
                    old.slot, old.header_hash, old.gen_no + 1
                )
                rows = [(_TABLE, k, overlay[k]) for k in sorted(overlay)]
                new = be.try_commit(base.pin, anchor, rows, label)
                if new is None:
                    self.skipped_folds += 1
                    return
                self.folds += 1
                fresh = _SharedPin(be.pin(new))
                n = len(layers)
                moved: list[_SharedPin] = []
                with ordered(LockLevel.L3_LEAF, self._lock):
                    for h in list(self._open.values()):
                        s = h._slot
                        if (
                            h._closed
                            or s.base is not base
                            or len(s.layers) < n
                            or any(a is not b for a, b in zip(s.layers, layers, strict=False))
                        ):
                            continue
                        s.layers = s.layers[n:]
                        s.base = fresh
                        fresh.refs += 1
                        moved.append(base)
                    # leaked handles not drained yet keep their pin on the old version
                if fresh.refs == 0:  # no handle moved (the anchor closed meanwhile)
                    fresh.refs = 1
                    moved.append(fresh)
                for b in moved:
                    self._unref(b)
            finally:
                self._unref(base)
