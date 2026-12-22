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
(the Python form of LSM's internal merges).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    LedgerTablesHandle,
    SnapshotFailure,
    StateRef,
)

__all__ = [
    "BackendArgs",
    "GenLabel",
    "HandleAlreadyClosed",
    "HandleClosedError",
    "LedgerDBV2Trace",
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

    def compact_to(self, anchor: LedgerTablesHandle[L]) -> None:
        """vibe-only: fold the overlays at and below ``anchor`` into the base; never changes an answer.

        Called after garbage collection with the new LedgerSeq anchor, outside
        every LedgerDB lock. A backend whose handles are complete values
        (Haskell's InMemory ``Data.Map``) does nothing here.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (Backend.hs:36-37), no counterpart method.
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


@dataclass(frozen=True, slots=True, order=True)
class GenLabel:
    """vibe-only: the label of one committed version of the ledger store.

    The point of the LedgerSeq anchor the version was folded up to, plus a
    generation number. The store writes it in ``meta`` in the same
    transaction as the rows (handle-style note §3.2).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Resources`` (Backend.hs:41-43), backend-internal state.
    """

    slot: int
    header_hash: bytes
    gen_no: int


class TableBase(Protocol):
    """vibe-only: one committed version of the ledger store, read through a pin or a pooled read.

    The layered table handle reads its overlays first and then the base, in
    one call per batch. Keys are 34-byte TxIns (TxId then big-endian TxIx),
    whose byte order is ``Ord TxIn``; values are MemPack TxOut bytes.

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
        """The committed values of ``keys``; absent keys are omitted.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.read`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:107-109).
        """
        ...

    def range_after(self, table: str, start: bytes | None, n: int) -> list[tuple[bytes, bytes]]:
        """At most ``n`` committed rows strictly after ``start``, in key order.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.readRange`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:110-125).
        """
        ...

    def iter_all(self, table: str) -> Iterator[list[tuple[bytes, bytes]]]:
        """Every committed row, in key order, in batches.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.readAll`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:126-129).
        """
        ...


class TableBackend(Protocol):
    """vibe-only: the store operations the layered handles and the compactor use.

    The sqlite implementation is PR #200's ``StateStore`` extended with a
    ``utxo (k BLOB PRIMARY KEY, v BLOB) WITHOUT ROWID`` table: ``commit`` is
    its ``flush`` (one ``BEGIN IMMEDIATE`` … ``COMMIT`` that also writes the
    label) without the caller-visible ``StaleVersionError``, and ``pin`` keeps
    a superseded version readable for whoever still holds a state of it.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (Backend.hs:36-86), the store behind it.
    """

    def create_and_populate_from_genesis(
        self, entries: Iterable[tuple[str, bytes, bytes]]
    ) -> TableBase:
        """The first committed version, holding ``entries`` (table, key, value).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.createAndPopulateStateRefFromGenesis`` (Backend.hs:60-65).
        """
        ...

    def commit(
        self,
        base: TableBase,
        overlay_sorted: Iterable[tuple[str, bytes, bytes | None]],
        label: GenLabel,
        epoch_ops: Sequence[Any] = (),
    ) -> TableBase:
        """Write ``overlay_sorted`` (``None`` deletes) on top of ``base`` in one transaction.

        ``epoch_ops`` are the queued drops of stake-snapshot and DRep-pulser
        tables that no live state names (handle-style note §3.2, §3.5); they
        run in the same transaction that writes ``label``. Their element type
        (``EpochTableOp``) is defined by the epoch-table module (M7.4.4c); the
        UTxO group passes none.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (Backend.hs:36-37), no counterpart method.
        """
        ...

    def pin(self, base: TableBase) -> None:
        """Keep ``base`` readable after the next commit supersedes it.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106), the guarantee it provides.
        """
        ...
