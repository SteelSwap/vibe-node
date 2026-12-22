"""The V2 backend seam: what a table backend provides, and its trace events.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs,
pin ``release-ouroboros-consensus-5.5.0.0``; line numbers below refer to that file).

Haskell's ``Backend m backend blk`` class has an ``Args`` type, a
``Resources`` type and five methods (``Backend.hs:37-86``). Here
:class:`BackendArgs` is the ``Args`` (its one method, ``mk_resources``, makes
the resources) and :class:`Resources` carries the other methods, so a
backend is two small classes instead of a type-class instance.

Two backends are planned behind this seam:

* :mod:`~vibe.cardano.storage.ledger_db.v2.in_memory`: Haskell's V2InMemory
  semantics, with a base dict at the LedgerSeq anchor and one diff overlay
  per state. It is complete in this module (6.3) and is the reference model
  property tests check other backends against.
* the sqlite UTxO group of the node's single ledger store under
  ``<db>/ledger/`` (Elder's decision 1, 2026-12-22). It builds on the account
  store of PR #200 (``vibe.cardano.ledger.state_store``), which has not
  merged, and lands as a follow-up. :class:`TableBase` and
  :class:`TableBackend` are the interface it implements; no code in this
  module depends on sqlite.

One method, :meth:`Resources.compact_to`, has no Haskell counterpart: a
backend that keeps changes as overlays above a base must fold them into the
base once the LedgerSeq anchor has passed them. It never changes an answer
(the Python form of LSM's internal merges), so a backend may defer it.

**One commit, one label.** The node's backend keeps every large table (the
UTxO, PR #200's account maps, M7.4.4c's stake-snapshot and DRep-pulser
groups) in one sqlite store with one version label. Its
:meth:`TableBackend.commit` is #200's ``StateStore.flush`` extended with the
UTxO overlay: ONE ``BEGIN IMMEDIATE`` transaction writes the overlay, the
anchor state's account maps, the anchor's stake-snapshot groups (the flush
also retires the groups nothing names, so the LedgerDB queues no drops) and
the label. That is why :meth:`Resources.compact_to` and
:meth:`TableBackend.commit` take the anchor's whole :class:`StateRef`, not
only its table handle: the account-map versions and the groups live in the
anchor's state, and the label's point is the anchor's tip. Two transactions
that each wrote the label could leave, after a crash between them, a label
claiming a version only half the store has.

**Pinning by pre-images.** A base that a held state still reads after a
newer commit is pinned (:meth:`TableBackend.pin`) by keeping, in RAM, the old
values of the rows each later commit changed; it is never a held sqlite read
transaction (see :meth:`TableBackend.pin`). The reusable conformance kit
:mod:`vibe.cardano.testing.table_backend_kit` checks both rules for any
backend.
"""

from __future__ import annotations

import struct
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    SnapshotFailure,
    StateRef,
)

__all__ = [
    "BackendArgs",
    "BaseSupersededError",
    "GenLabel",
    "HandleAlreadyClosed",
    "HandleClosedError",
    "LedgerDBV2Trace",
    "PinnedBase",
    "Resources",
    "TableBackend",
    "TableBase",
    "TraceLedgerTablesHandleClose",
    "TraceLedgerTablesHandleCreate",
    "TraceLedgerTablesHandleLeaked",
]


# --- Trace events ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TraceLedgerTablesHandleCreate:
    """A table handle was created (by a duplicate, a push or from genesis).

    ``handle_id`` identifies the handle in the trace (vibe-only). Haskell's
    event carries timing (``EnclosingTimed``), which is not ported.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.TraceLedgerTablesHandleCreate`` (Backend.hs:114-117).
    """

    handle_id: int


@dataclass(frozen=True, slots=True)
class TraceLedgerTablesHandleClose:
    """A table handle was closed.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.TraceLedgerTablesHandleClose`` (Backend.hs:118-119).
    """

    handle_id: int


@dataclass(frozen=True, slots=True)
class HandleAlreadyClosed:
    """vibe-only: ``close`` was called on a handle that is already closed (a no-op).

    Haskell's InMemory ``close`` has no guard, so a second close would be
    traced as a second ``TraceLedgerTablesHandleClose``; here it is traced
    under its own name so the handle count stays exact.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.TraceLedgerTablesHandleClose`` (Backend.hs:118-119), counterpart event.
    """

    handle_id: int


@dataclass(frozen=True, slots=True)
class TraceLedgerTablesHandleLeaked:
    """vibe-only: a table handle was garbage-collected without being closed.

    Haskell's InMemory handle is reclaimed by the GC with no trace; here the
    handle's ``weakref.finalize`` queues this event so a leak is visible
    (handle-style note §2.4). A leaked handle pins nothing.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.TraceLedgerTablesHandleClose`` (Backend.hs:118-119), counterpart event.
    """

    handle_id: int


type LedgerDBV2Trace = (
    TraceLedgerTablesHandleCreate
    | TraceLedgerTablesHandleClose
    | HandleAlreadyClosed
    | TraceLedgerTablesHandleLeaked
)
"""V2 backend trace events. Haskell: ``LedgerDBV2Trace`` (Backend.hs:114-124); the
``Read``/``Duplicate``/``CreateFirst``/``Push`` timing events are not ported."""


class HandleClosedError(Exception):
    """A read started on a closed table handle: a programming error, never sent on the wire.

    Tightening of Haskell, where InMemory answers on a closed handle and LSM
    throws. A read already running finishes on the data it holds.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.close`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:89-90).
    """


# --- The backend class -------------------------------------------------------------


class Resources[L](Protocol):
    """A backend's live resources, stored in the LedgerDB environment.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Resources`` (Backend.hs:41-43).
    """

    def release_resources(self) -> None:
        """Release everything the backend holds (closing the LedgerDB).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.releaseResources`` (Backend.hs:57-58).
        """
        ...

    def create_and_populate_state_ref_from_genesis(
        self, state: L, values: Mapping[Any, Any]
    ) -> StateRef[L]:
        """The first ``StateRef``: the genesis state (no tables) with a handle on ``values``.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.createAndPopulateStateRefFromGenesis`` (Backend.hs:60-65).
        """
        ...

    def open_state_ref_from_snapshot(
        self, snapshot: DiskSnapshot
    ) -> tuple[StateRef[L], RealPoint] | SnapshotFailure:
        """A ``StateRef`` restored from ``snapshot``, with the snapshot's tip (module 6.4).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.openStateRefFromSnapshot`` (Backend.hs:67-77).
        """
        ...

    def compact_to(self, anchor: StateRef[L]) -> None:
        """vibe-only: fold the overlays at and below ``anchor`` into the base; never changes an answer.

        Called with the LedgerSeq anchor's whole ``StateRef`` (its state and
        its table handle), outside every LedgerDB lock, after each garbage
        collection (``garbage_collect``, the test-internal prune) and after
        each block of the initial replay (``init_reapply_block``). The state
        is passed because the node's backend commits the anchor's account
        maps, its stake-snapshot groups and the label (the anchor's point)
        in the same transaction as the UTxO fold (:meth:`TableBackend.commit`).

        A backend **may defer** folding (fold only every N blocks, or once
        the overlay passes a size): a fold never changes an answer, so
        skipping one is always correct, and the next call folds to the then
        anchor. The in-memory reference backend folds eagerly. A backend
        whose handles are complete values (Haskell's InMemory ``Data.Map``)
        would do nothing here.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (Backend.hs:36-86), no counterpart method.
        """
        ...


class BackendArgs[L](Protocol):
    """The arguments a backend is configured with (``LedgerDbBackendArgsV2``).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Args`` (Backend.hs:38-39).
    """

    def mk_resources(self, tracer: Any, ledger_dir: Path | None) -> Resources[L]:
        """Make the backend's resources.

        ``ledger_dir`` is ``<db>/ledger/`` (``None`` for an in-memory backend
        with no snapshots).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.mkResources`` (Backend.hs:48-55).
        """
        ...


# --- The store seam the sqlite UTxO group implements (follow-up) ------------------

_LABEL = struct.Struct(">qQ")  # slot (signed: -1 is Origin), gen_no; then the header hash


@dataclass(frozen=True, slots=True, order=True)
class GenLabel:
    """vibe-only: the label of one committed version of the ledger store.

    The point of the LedgerSeq anchor the version was folded up to (``slot``
    ``-1`` with an empty hash for Origin), plus a generation number that every
    commit increments. The store writes it in ``meta`` in the same
    transaction as the rows (handle-style note §3.2); the sqlite backend
    stores :meth:`encode`, the ``bytes`` label of PR #200's
    ``StateStore.flush(label=)``.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Resources`` (Backend.hs:41-43), backend-internal state.
    """

    slot: int
    header_hash: bytes
    gen_no: int

    def encode(self) -> bytes:
        """The label as stored: big-endian slot (i64) and generation (u64), then the header hash.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Resources`` (Backend.hs:41-43), no counterpart encoding.
        """
        return _LABEL.pack(self.slot, self.gen_no) + self.header_hash

    @classmethod
    def decode(cls, b: bytes) -> GenLabel:
        """The inverse of :meth:`encode`.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Resources`` (Backend.hs:41-43), no counterpart encoding.
        """
        slot, gen_no = _LABEL.unpack_from(b)
        return cls(slot, bytes(b[_LABEL.size :]), gen_no)


class BaseSupersededError(Exception):
    """vibe-only: a read on a base that a newer commit superseded and nothing pins.

    A programming error, never sent on the wire: whoever may read a base
    after the next commit must hold a :meth:`TableBackend.pin` on it (the
    compactor pins the base it folds onto before it commits, §3.5 of the
    handle-style note).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.LedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:88-137), no counterpart (a Haskell handle never goes stale).
    """


class TableBase(Protocol):
    """vibe-only: one committed version of the ledger store, read through a pin or as the newest version.

    The layered table handle reads its overlays first and then the base, in
    one call per batch. Keys are 34-byte TxIns (TxId then big-endian TxIx),
    whose byte order is ``Ord TxIn``; values are MemPack TxOut bytes.

    Every read runs in short read transactions on the store's *current*
    version, each of them ending before the call returns (``iter_all``: before
    each batch is yielded); no read transaction is held between calls. A read
    of a superseded base that is not pinned raises :class:`BaseSupersededError`.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.LedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:88-137), the backing half.
    """

    @property
    def gen_label(self) -> GenLabel:
        """The label written by the commit that made this version.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.LedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:88-89), no counterpart field.
        """
        ...

    @property
    def rows(self) -> Mapping[str, int]:
        """Row count per table, written by the same commit (``tablesSize`` without a ``COUNT``).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.tablesSize`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:135-136).
        """
        ...

    def get_many(self, table: str, keys: Sequence[bytes]) -> dict[bytes, bytes]:
        """The values of ``keys`` in this version; absent keys are omitted.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.read`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:107-109).
        """
        ...

    def range_after(self, table: str, start: bytes | None, n: int) -> list[tuple[bytes, bytes]]:
        """At most ``n`` rows of this version strictly after ``start``, in key order.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.readRange`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:110-125).
        """
        ...

    def iter_all(self, table: str) -> Iterator[list[tuple[bytes, bytes]]]:
        """Every row of this version, in key order, in batches (one short read per batch).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.readAll`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:126-129).
        """
        ...


class PinnedBase(TableBase, Protocol):
    """vibe-only: a pin on a base; reads answer for the base's version until :meth:`close`.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106), the guarantee it provides.
    """

    def close(self) -> None:
        """Release the pin; idempotent. The last pin of a version drops its pre-images.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.close`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:89-90).
        """
        ...


class TableBackend(Protocol):
    """vibe-only: the store operations the layered handles and the compactor use.

    **The sqlite implementation's contract.** It is PR #200's ``StateStore``
    extended with a ``utxo (k BLOB PRIMARY KEY, v BLOB) WITHOUT ROWID`` table,
    in WAL mode with ``synchronous=FULL``. :meth:`commit` is its ``flush``
    extended with the UTxO overlay: ONE ``BEGIN IMMEDIATE`` … ``COMMIT`` per
    commit, durable when it returns, that writes the overlay, the anchor
    state's account maps, the anchor's stake-snapshot groups and the label
    (:meth:`GenLabel.encode`), so the store is always exactly one labelled
    version after a crash at any point. Its connections are used under the
    store's lock (``check_same_thread=False``), so the compactor may run on
    any thread.

    **The account maps read through the same pins.** The node does not read
    its account maps through :class:`TableBase`: it reads them through #200's
    ``SqliteStateMap`` and ``SqliteStateSet`` views, whose point reads run on
    the writer connection (``StateStore.read_value``, ``existing_keys``;
    origin/m7.4.4b-sqlite-statemap ``state_store/store.py:305-346``) and
    whose ``scan`` holds one ``BEGIN`` read transaction for the whole
    generator (``store.py:394-427``, released by its ``ReaderLease``). The
    sqlite follow-up reworks both into this seam's read rule before anything
    on the live path reads a store version: a view whose lineage was
    anchored at generation *g* reads the current rows in a short pooled read
    transaction that reads the label *L*, applies the pre-images of the
    generations in (*g*, *L*] (the same per-generation log the UTxO uses,
    covering the account rows and the delegator-set rows every commit
    rewrites), and then its lineage diff on top; ``scan`` becomes one short
    read transaction per batch, continuing at ``key > last``, and the nested
    DRep delegator sets are read at *g* the same way instead of being
    checked by ``_pin``. #200's ``StaleVersionError`` then cannot be raised
    to a caller. Until that rework lands it still can, and the conformance
    kit's ``accounts`` checks, which read through :class:`TableBase`, are a
    model of the rule, not a test of the views.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (Backend.hs:36-86), the store behind it.
    """

    def committed(self) -> TableBase | None:
        """The newest committed version as found on open, ``None`` for an empty store.

        Its label is what the open path checks against the snapshot being
        restored (handle-style note §11; ``tryNewestFirst`` repairs a
        mismatch, never refuses).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.tryNewestFirst`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:586-653), the check it serves.
        """
        ...

    def create_and_populate_from_genesis(
        self,
        genesis_state: Any,
        entries: Iterable[tuple[str, bytes, bytes]],
        label: GenLabel,
    ) -> TableBase:
        """The first committed version: ``entries`` (table, key, value), the genesis state's maps and ``label``, in one transaction.

        ``genesis_state`` is the genesis ledger state without tables; its
        account maps and groups are written as :meth:`commit` writes an
        anchor's.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.createAndPopulateStateRefFromGenesis`` (Backend.hs:60-65).
        """
        ...

    def commit(
        self,
        base: TableBase,
        anchor: StateRef[Any],
        overlay_sorted: Iterable[tuple[str, bytes, bytes | None]],
        label: GenLabel,
    ) -> TableBase:
        """Write the version of ``anchor`` on top of ``base`` in ONE transaction and return it.

        One transaction writes every part, so a crash between any two leaves
        the previous version and its label (one commit, one label):

        * ``overlay_sorted``: the UTxO rows changed between ``base`` and
          ``anchor.tables`` (``None`` deletes), in key order, computed by the
          compactor;
        * ``anchor.state``: the account-map versions it holds (#200's
          ``flush`` of its map and set views) and the stake-snapshot and
          DRep-pulser groups it names (M7.4.4c's ``groups=``); inside the
          same transaction the store retires every group that neither the
          anchor nor a live handle names, and deletes a bounded number of the
          retired groups' rows, so the LedgerDB never queues table drops;
        * ``label``: the anchor's point and the next generation number.

        ``base`` must be the newest committed version, and the check is made
        **inside** the write transaction (the sqlite backend reads ``meta``'s
        label after ``BEGIN IMMEDIATE``), so of two commits on one base only
        the first succeeds; the other raises :class:`BaseSupersededError`
        and writes nothing. The LedgerDB has one compactor, but the store does
        not rely on it.

        The commit records the pre-images of every row it overwrites or
        deletes **unconditionally**, whether or not a pin is open when it
        begins: :meth:`pin` accepts ``base`` while it is the newest, so a pin
        may be taken while the transaction runs (:meth:`pin`).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (Backend.hs:36-86), no counterpart method.
        """
        ...

    def pin(self, base: TableBase) -> PinnedBase:
        """Keep ``base`` readable, exactly as committed, until the returned pin closes.

        **Pin by pre-images, never by a held read transaction.** A sqlite read
        transaction held for as long as an LSQ client keeps its acquire would
        stop every checkpoint at its snapshot, so the WAL (and its page-cache
        pages, which count against the cgroup ``memory.current`` budget) would
        grow for hours, and ``wal_checkpoint(TRUNCATE)`` would wait in the
        busy handler for that reader, up to the busy timeout, holding the
        writer. Instead:

        * every commit records in RAM, keyed by its new generation, the old
          value (or absence) of every key it overwrote or deleted, whether
          or not a pin is open (:meth:`commit`); they are in place before
          ``COMMIT`` makes its label visible;
        * the pre-images of generation *j* are dropped once no open pin is on
          a generation older than *j* (in particular when the last pin of the
          generation they were recorded for closes), **except while *j* is in
          flight**: from before its ``BEGIN IMMEDIATE`` until the store has
          recorded *j* as its newest label under the lock :meth:`pin` takes,
          a close never drops *j*'s pre-images, and the drop decision for
          them is made under that lock once *j* is the newest. Without this,
          the last pin closing between ``COMMIT`` and that update would drop
          them while :meth:`pin` (which still sees the old newest label)
          accepts a new pin on the base, which would then read *j*'s values;
        * :meth:`pin` accepts a base that is the newest label as recorded
          under that lock, or that already has an open pin; anything else
          raises :class:`BaseSupersededError`;
        * a pinned read runs in short pooled read transactions on the current
          version, reads the label in the same transaction, and for each key
          applies the pre-image of the oldest generation newer than the pin
          and not newer than that label. The store keeps, per key, the
          ascending generations that hold a pre-image of it, so a point read
          is one bisect per key, never a pass over every pre-image held;
        * ``range_after`` and ``iter_all`` merge those pre-images into the
          current rows the way #200's ``_merge`` merges a diff into the
          anchor rows, from a sorted per-table index of the pre-image keys: a
          batch fetches ``LIMIT n`` current rows, merges only the pre-image
          keys up to the last row fetched (bisected in the index), and
          fetches again from that key if hidden rows left fewer than *n*. A
          batch costs its rows plus the pre-image keys inside its key range,
          so a scan of a pinned generation reads each row once;
        * frozen stake-snapshot and DRep-pulser groups never change, so they
          need no pin; the store's weak registry of live group handles keeps
          a named group from being retired.

        The cost is RAM for the rows changed since the pin, which is what a
        held Haskell InMemory handle costs: its closure keeps its own
        ``Data.Map`` (``tables``) alive, ``close`` frees nothing, and every
        newer state's map, built by ``applyDiff``, shares the old map's
        untouched nodes but not the changed ones.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.newInMemoryLedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:90-103; ``close`` :94, ``implDuplicateWithDiffs`` :131-152), the cost model; ``LedgerSeq.duplicate`` (LedgerSeq.hs:103-106), the guarantee.
        """
        ...
