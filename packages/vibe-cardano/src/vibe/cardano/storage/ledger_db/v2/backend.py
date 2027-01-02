"""The V2 backend seam: what a table backend provides, and its trace events.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs,
pin ``release-ouroboros-consensus-5.5.0.0``; line numbers below refer to that file).

Haskell's ``Backend m backend blk`` class has an ``Args`` type, a
``Resources`` type and five methods (``Backend.hs:37-86``). Here
:class:`BackendArgs` is the ``Args`` (its one method, ``mk_resources``, makes
the resources) and :class:`Resources` carries the other methods, so a
backend is two small classes instead of a type-class instance.

Two backends sit behind this seam:

* :mod:`~vibe.cardano.storage.ledger_db.v2.in_memory`: Haskell's V2InMemory
  semantics, with a base dict at the LedgerSeq anchor and one diff overlay
  per state. It is complete in this module (6.3) and is the reference model
  property tests check other backends against.
* :mod:`~vibe.cardano.storage.ledger_db.v2.sqlite_backend`: the UTxO group
  of the node's single ledger store under ``<db>/ledger/`` (Elder's decision
  1, 2026-12-22), on PR #200's ``StateStore``
  (``vibe.cardano.ledger.state_store``); its commit is #200's ``flush`` with
  the UTxO overlay written inside the same transaction. It implements
  :class:`TableBase` and :class:`TableBackend`; no code in this module
  depends on sqlite. The layered table handle that reads through it
  (handle-style note §3.3) and the backend's ``Resources`` are
  :mod:`~vibe.cardano.storage.ledger_db.v2.sqlite_handle` (M7.6.9d),
  selected by ``NodeConfig.ledger_db_backend``; the node's default is the
  in-memory backend.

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
transaction (see :meth:`TableBackend.pin`). The pre-image bookkeeping is one
:class:`PinRegistry`, the shape of VNODE-597's shared pin module: the
store calls it inside each commit, and its readers call it after each short
read transaction. The sqlite UTxO backend takes its registry from
``make_registry`` (the reference registry until VNODE-597's shared module
exists) and implements none of its own; #200's account maps and delegator
sets join the same registry through VNODE-597. The in-memory reference registry
(:class:`~vibe.cardano.storage.ledger_db.v2.reference_store.ReferencePinRegistry`)
is the model the shared one is checked against. The reusable conformance kit
:mod:`vibe.cardano.testing.table_backend_kit` checks these rules for any
backend and any registry, over any table group.
"""

from __future__ import annotations

import enum
import struct
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    SnapshotFailure,
    StateRef,
)

__all__ = [
    "ABSENT",
    "Absent",
    "BackendArgs",
    "BaseSupersededError",
    "GenLabel",
    "HandleAlreadyClosed",
    "HandleClosedError",
    "LedgerDBV2Trace",
    "PinHandle",
    "PinRegistry",
    "PinnedBase",
    "PreImage",
    "Prefix",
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

    def maintenance(self) -> Callable[[], None] | None:
        """The backend's own background job, or ``None`` (vibe-only).

        The body of a thread the ChainDB forks in its registry next to
        ``ledgerDbTaskWatcher`` and cancels with the other background threads before
        the LedgerDB's resources are released (``launchBgTasks``, ``closeDB``). The
        sqlite store's is its ``run_maintenance`` (the WAL folds and the reap of retired
        groups, VNODE-780); in memory there is none.

        Haskell: no counterpart method (``Backend``, V2/Backend.hs:36-86); the thread's
        lifecycle is ``ledgerDbTaskWatcher``'s (ChainDB/Impl/Background.hs:107-115).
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
        self, tracer: Any, codec: Any, has_fs: Any, snapshot: DiskSnapshot
    ) -> tuple[StateRef[L], RealPoint] | SnapshotFailure:
        """A ``StateRef`` restored from ``snapshot``, with the snapshot's tip.

        Haskell's arguments in Haskell's order, without the resources (the
        method is on them): the V2 tracer, the snapshot codec (the stand-in for
        ``CodecConfig blk``, a
        :class:`~vibe.cardano.storage.ledger_db.snapshots.SnapshotCodec`) and
        the LedgerDB's file system.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.openStateRefFromSnapshot`` (Backend.hs:67-77).
        """
        ...

    def snapshot_manager(self, codec: Any, snap_tracer: Any, has_fs: Any) -> Any:
        """The backend's :class:`~vibe.cardano.storage.ledger_db.snapshots.SnapshotManager` over ``StateRef`` s.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.snapshotManager`` (Backend.hs:79-86).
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
        the overlay passes a size), and it **may skip** a fold when the store
        is busy: :meth:`TableBackend.try_commit` takes the store lock
        without waiting, so a fold that would queue behind another holder
        (4.4c's epoch-boundary SNAP holds that lock for seconds) returns at
        once, and the next call folds to the then anchor, folding the
        skipped overlays with it. A fold never changes an answer, so either
        is invisible above the seam: the LedgerSeq still prunes to *k* in
        memory exactly as V2 does (``LedgerSeq.prune``,
        vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:275-299),
        and the handles above the anchor keep their overlays until a fold
        lands. A crash after skipped folds recovers to the last committed
        label, as after any crash. The in-memory reference backend folds
        eagerly. A backend whose handles are complete values (Haskell's
        InMemory ``Data.Map``) would do nothing here.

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


# --- The store seam the sqlite UTxO group implements (sqlite_backend.py) ----------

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
    whose byte order is ``Ord TxIn``; values are the raw MemPack
    ``CompactTxOut`` bytes as ``ledger.core.mempack`` writes them (no CBOR
    bytestring wrapper), in the era form of the state that wrote them.

    **No read transaction outlives one call.** Each of :meth:`get_many`,
    :meth:`range_after` and :meth:`iter_all` runs in short read transactions
    on the store's *current* version, each ending before the call returns
    (``iter_all`` pages by key, ``key > last``, one short transaction per
    batch, and none is open across a ``yield``). A transaction reads the
    label *C* first; the rows it read are then corrected to this version
    with the registry's pre-images for ``seen_gen = C``
    (:meth:`PinRegistry.pre_images`, :meth:`PinRegistry.merge_range`). A
    read of a superseded base that is not pinned raises
    :class:`BaseSupersededError`.

    The rule is the seam's, for these three reads. PR #200's
    ``StateStore.scan()`` (``vibe.cardano.ledger.state_store.store``,
    ``store.py:394-427`` as merged in 7c3a710d) holds one read transaction
    across its generator, and every full iteration of a #200 map or set view
    goes through it (``ordered_items``, ``ordered``, ``__iter__``, ``keys``,
    ``values``: ``views.py:27-35``, ``:97-112``, ``:215-221``), including
    the ledger CBOR encoder's ``StateMap`` path (``binary/encoder.py``, ``encode_map``),
    so a snapshot's state encoding (minutes) and a whole-state LSQ answer
    each hold one read transaction for their whole pass today. VNODE-597
    (the owner of VNODE-597, who owns ``scan``, the views and the encoder) therefore pages
    ``scan`` by key as :meth:`iter_all` does (one short read transaction per
    batch, ``key > last``, the registry's pre-images merged in). The stated exception that remains is the
    epoch-boundary active-stake pass (#200's ``_active_stake``,
    ``state_store/ledger.py:106-152``, one ``BEGIN`` held across its
    generator): bounded (one pass over the account tables), internal (no
    N2C client can hold it open between calls) and run once per epoch
    boundary, so it keeps the WAL from being checkpointed for that one pass
    only.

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


# --- The pin registry (VNODE-597's shared pin module) --------------------------


class Absent(enum.Enum):
    """vibe-only: the type of :data:`ABSENT`.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implDuplicateWithDiffs`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:131-152), a key the older ``Data.Map`` does not hold.
    """

    ABSENT = "ABSENT"


ABSENT = Absent.ABSENT
"""A pre-image meaning "this key did not exist at the pinned generation": the
row was inserted since, so a pinned read hides it."""

type PreImage[V] = V | Literal[Absent.ABSENT]
"""A key's value at the pinned generation: the row value ``V``, or :data:`ABSENT`.

The registry never inspects, compares or copies a value, so ``V`` is whatever
the table's owner stores: ``bytes`` for the UTxO (MemPack TxOut bytes) and
for set rows (``b""`` present, or :data:`ABSENT`); the row tuple of typed SQL
columns for PR #200's map tables (``rows.py``: accounts, Shelley accounts,
DReps, instant and pointer stake), which VNODE-597 captures as read, with no
serialisation."""


@dataclass(frozen=True, slots=True)
class Prefix:
    """vibe-only: the key range "every key that starts with ``prefix``" (one set owner's rows).

    A set row's key is ``owner || member``, and every owner in one table has
    the same length, so one owner's ``Prefix`` can never take in another
    owner's rows: PR #200's pool owners are 28-byte pool ids
    (``pool_delegators``) and its credential owners are 29 bytes, the
    MemPack tag then the 28-byte hash (``drep_delegators``, ``rows.py``).
    A table whose owners vary in length must length-prefix them (the kit's
    prefix-collision check).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implReadRange`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:121-129), the range form it bounds.
    """

    prefix: bytes


class PinHandle(Protocol):
    """vibe-only: one pin on one generation, returned by :meth:`PinRegistry.pin`.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106), the guarantee it provides.
    """

    @property
    def gen(self) -> int:
        """The pinned generation number (``GenLabel.gen_no``).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106), no counterpart field.
        """
        ...


class PinRegistry[V](Protocol):
    """vibe-only: the pre-images that keep pinned generations readable (VNODE-597's shared pin module).

    Generic over the row value ``V`` (keys are always ``bytes``): the UTxO
    and the set tables use ``PinRegistry[bytes]``; #200's map tables keep
    their typed row tuples (``V`` a tuple of SQL column values, some
    nullable), captured and returned as they are. The registry never looks
    inside a value.

    One registry serves the whole store, under its one label: the UTxO,
    PR #200's account maps and delegator sets, all through the same five
    methods, each data method naming its ``table``. A pin covers every table
    (there is one label), so :meth:`pin` and :meth:`release` take none. The
    sqlite UTxO backend uses this shared registry and implements none of its
    own.

    **What is pinned.** Only committed store versions that a held state may
    still read after a newer commit. Never M7.4.4c's frozen stake-snapshot
    and DRep-pulser groups (their rows never change, and the store's weak
    registry of live group handles keeps a named group from being retired),
    and never a version newer than the LedgerSeq anchor (those live in the
    in-memory diff layers above the store, which serve them).

    **Keys.** A map row's key is its table key. A set row's key is the
    composite ``owner || member`` and its value is ``b""``. **Requirement on
    callers:** the owner part must be fixed-length per table (#200's
    owners are 28-byte pool ids in ``pool_delegators`` and 29-byte
    credentials, tag then hash, in ``drep_delegators``) or
    length-prefixed, so that no owner's prefix is a prefix of another
    owner's keys. Raw concatenation of variable-length parts would make two
    different (owner, member) rows one key, and a :class:`Prefix` range of
    one owner would take in another's rows; the conformance kit checks an
    encoding for this (a prefix-collision case).

    **Pre-images.** ``pre_images`` and ``merge_range`` answer, for a pin on
    generation *p* and a reader that saw label *C* (``seen_gen``), the
    commits *p*+1 .. *C* combined, the **oldest** pre-image of a key
    winning (it is the value at *p*). A key missing from the answer is
    unchanged in (*p*, *C*]; :data:`ABSENT` means it was inserted since *p*
    (hide it); a value is the value at *p*. The answer depends on
    (*p*, *C*, keys) only, never on commits after *C*: a reader reads *C*
    inside its short read transaction, together with the rows, and passes
    ``seen_gen=C``, so a commit landing between its row read and its
    pre-image lookup changes nothing.

    **Capture is unconditional, and pins never wait (the reconciliation).**
    VNODE-597's spec lets :meth:`capture` keep nothing unless a generation older
    than ``new_gen`` is pinned. That loses pre-images when the store admits
    a pin while the commit is in flight (the race the storage lane's review of the pin-registry fold
    reproduced): with no older pin when the commit captured, or with the
    last one closing between its capture and its bookkeeping, a pin on the
    base the store still records as newest reads the new rows with nothing
    to undo them. So (decided 2026-12-22):

    * :meth:`capture` keeps every commit's old rows, pinned or not;
    * :meth:`pin`, :meth:`release` and the read methods take only the
      registry's own leaf lock. None waits for a commit's fsync, nor for the
      store lock (#200's ``StateStore._lock``), which 4.4c's epoch-boundary
      SNAP holds for 2.4-12 s; so a forker's or an LSQ acquire's pin never
      stalls behind SNAP, and the compactor's pin-then-``try_commit``
      really skips at once;
    * **the in-flight drop rule:** the registry never drops the newest
      captured generation until a newer one is captured. Commits are
      serialised, so that is the only generation that can be in flight;
      once a newer one is captured, the older one's commit has recorded
      its label (the next commit starts only after that bookkeeping), and
      the store admits a pin on an older base only if that base already
      holds a pin, which keeps the pre-images it needs. This needs no
      commit-begin or commit-end signal beyond the five methods. With no
      pin open the registry holds at most that one commit's rows.

    A registry that wants conditional capture instead must make :meth:`pin`
    serialise with the commit through a **dedicated commit lock**, held only
    from before ``BEGIN IMMEDIATE`` through the post-``COMMIT``
    bookkeeping, never the store-wide lock: lock order store lock, then
    commit lock; ``try_commit`` try-locks the store lock first; :meth:`pin`
    takes only the commit lock; and the commit lock is not re-entrant (a pin
    taken on the committing thread would pass a re-entrant one). The
    conformance kit's in-flight checks are written for unconditional
    capture, so such a registry needs its own kit extension and goes back to
    Elder first.

    **Cost.** RAM for the rows changed since the oldest open pin, which is
    what a held Haskell InMemory handle costs: its closure keeps its own
    ``Data.Map`` alive, and each newer map, built by ``applyDiff``, shares
    the old one's untouched nodes but not the changed ones.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.newInMemoryLedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:90-103; ``close`` :94, ``implDuplicateWithDiffs`` :131-152), the cost model; ``LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106), the guarantee.
    """

    def capture(self, new_gen: int, table: str, rows: Mapping[bytes, PreImage[V]]) -> None:
        """Record the old rows of the keys commit ``new_gen`` touches in ``table``, inside its transaction.

        Called by the commit after ``BEGIN IMMEDIATE`` and before
        ``COMMIT``, with the old value of every key it overwrites, deletes
        or inserts (:data:`ABSENT` for an insert), read before the commit
        writes it (``SELECT``, ``DELETE … RETURNING``; a UTxO insert is a
        fresh key, so its old row is :data:`ABSENT` without a read). A key
        captured twice for one ``new_gen`` keeps the first value. Kept
        whether or not anything is pinned (see the class docstring). Rows
        captured by a commit that then rolls back stay until a newer
        capture or the pins release them; they equal the values of the
        newest committed version, so they change no answer.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implDuplicateWithDiffs`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:131-152), the old ``Data.Map`` it leaves intact.
        """
        ...

    def pin(self, gen: int) -> PinHandle:
        """Pin generation ``gen``: a counter; never waits for a commit or for the store lock.

        The store counts the pin here first and then checks that ``gen`` is
        the newest recorded label or already pinned, so a commit whose
        bookkeeping lands in between makes the pin lose the race (refused),
        never read wrongly.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106).
        """
        ...

    def pre_images(
        self, pin_gen: int, seen_gen: int, table: str, keys: Iterable[bytes]
    ) -> dict[bytes, PreImage[V]]:
        """The values at ``pin_gen`` of those ``keys`` that commits ``pin_gen``+1 .. ``seen_gen`` changed.

        Missing key: unchanged; :data:`ABSENT`: inserted since the pin;
        a value: the value at the pin, as captured (the oldest pre-image wins).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implRead`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:110-119), the answer it reproduces.
        """
        ...

    def merge_range(
        self,
        pin_gen: int,
        seen_gen: int,
        table: str,
        start_excl: bytes | None,
        end_or_prefix: bytes | Prefix | None,
        rows: Sequence[tuple[bytes, V]],
    ) -> list[tuple[bytes, V]]:
        """``rows`` (the current rows of one key range, in key order) as they were at ``pin_gen``.

        The range is the keys after ``start_excl`` (``None``: from the
        first key) and up to ``end_or_prefix``: a key, inclusive (the last
        key a ``LIMIT`` batch fetched), a :class:`Prefix` (every key of one
        set owner), or ``None`` (the end of the table). Rows deleted since
        the pin are re-inserted, rows inserted since are hidden, rows
        overwritten get their old value; the result is in key order. The
        cost is the rows plus the pre-image keys inside the range.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.implReadRange`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:121-129), the answer it reproduces.
        """
        ...

    def release(self, pin: PinHandle) -> None:
        """Release ``pin`` (idempotent); drop every pre-image no older open pin needs.

        Never waits for a commit. A generation *j*'s pre-images serve only
        pins on generations older than *j*, so they go once none is open,
        except the newest captured generation's (the in-flight drop rule).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.close`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:89-90).
        """
        ...


class TableBackend(Protocol):
    """vibe-only: the store operations the layered handles and the compactor use.

    **The sqlite implementation's contract.** It is PR #200's ``StateStore``
    extended with a ``utxo (txin BLOB PRIMARY KEY, txout BLOB) WITHOUT ROWID``
    table (:mod:`~vibe.cardano.storage.ledger_db.v2.sqlite_backend`),
    in WAL mode with ``synchronous=FULL``. :meth:`commit` is its ``flush``
    extended with the UTxO overlay: ONE ``BEGIN IMMEDIATE`` … ``COMMIT`` per
    commit, durable when it returns, that writes the overlay, the anchor
    state's account maps, the anchor's stake-snapshot groups and the label
    (:meth:`GenLabel.encode`), so the store is always exactly one labelled
    version after a crash at any point. Its connections are used under the
    store's lock (``check_same_thread=False``), so the compactor may run on
    any thread.

    **One registry for every table.** Its pre-images are one
    :class:`PinRegistry` (VNODE-597's shared module): the commit calls
    :meth:`PinRegistry.capture` for the UTxO rows,
    the account rows and the delegator-set rows it rewrites, and every read
    corrects its rows through the same registry. The sqlite UTxO backend
    implements no pre-image machinery of its own.

    **The account maps read through the same pins.** The node does not read
    its account maps through :class:`TableBase`: it reads them through #200's
    ``SqliteStateMap`` and ``SqliteStateSet`` views, whose point reads run on
    the writer connection (``StateStore.read_value``, ``existing_keys``;
    ``state_store/store.py:305-346`` as merged in 7c3a710d) and whose ``scan``
    holds one ``BEGIN`` read transaction for the whole generator
    (``store.py:394-427``, released by its ``ReaderLease``). VNODE-597
    (the owner of VNODE-597) moves the point reads onto this seam's read rule before
    anything on the live path reads a store version: a view whose lineage
    was anchored at generation *g* reads the current rows in a short pooled
    read transaction that reads the label *C*, corrects them with the
    registry's pre-images for (*g*, *C*], and then applies its lineage diff
    on top; the nested DRep delegator sets are read at *g* the same way
    instead of being checked by ``_pin``; ``scan`` becomes one short read
    transaction per batch, with the same correction, so only the
    epoch-boundary active-stake pass keeps one read transaction (the
    stated exception, see :class:`TableBase`). #200's ``StaleVersionError`` then cannot be raised
    to a caller. Until that rework lands it still can, and the conformance
    kit's account-map and delegator-set checks, which read through
    :class:`TableBase`, are a model of the rule, not a test of the views.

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

        The commit holds the store lock from before ``BEGIN IMMEDIATE``
        until it has recorded the new label as the newest (its
        post-``COMMIT`` bookkeeping), and inside the transaction it hands
        the old rows of every key it writes, per table, to
        :meth:`PinRegistry.capture`, which keeps them whether or not a pin
        is open. :meth:`pin` does not take the store lock: a pin admitted on
        the base while the commit is in flight is served by those
        pre-images (the registry's in-flight drop rule).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (Backend.hs:36-86), no counterpart method.
        """
        ...

    def try_commit(
        self,
        base: TableBase,
        anchor: StateRef[Any],
        overlay_sorted: Iterable[tuple[str, bytes, bytes | None]],
        label: GenLabel,
    ) -> TableBase | None:
        """:meth:`commit`, or ``None`` at once, writing nothing, if the store lock is busy.

        The fold :meth:`Resources.compact_to` may skip: it takes the store
        lock without waiting (#200's ``StateStore._lock``, held by a commit
        and by 4.4c's epoch-boundary SNAP for seconds), and a busy store
        means the fold is skipped and caught up on the next call, with the
        skipped overlays folded in. A skipped fold changes no answer and no
        durable state: a crash after it recovers to the last committed label.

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

        * the pre-images live in the store's :class:`PinRegistry`: every
          commit captures, inside its transaction and before ``COMMIT``
          makes its label visible, the old value (or :data:`ABSENT`) of
          every key it writes, pinned or not, and the registry keeps them
          while a generation older than the commit's is pinned, and the
          newest commit's until a newer one is captured;
        * :meth:`pin` is a counter in the registry and never waits for a
          commit or for the store lock (which 4.4c's SNAP holds for
          seconds). It then accepts a base that is the newest recorded
          label, or that already has an open pin; anything else raises
          :class:`BaseSupersededError`. A pin accepted while a commit on
          the base is in flight is served by that commit's pre-images,
          which the registry keeps because they are the newest captured;
        * a pinned read runs in short pooled read transactions on the current
          version, reads the label *C* in the same transaction as its rows,
          and then corrects them with :meth:`PinRegistry.pre_images` (point
          reads) or :meth:`PinRegistry.merge_range` (``range_after`` and
          ``iter_all``) for ``seen_gen = C``: the oldest pre-image in (pin,
          *C*] wins. The reference registry keeps, per key, the ascending
          generations that hold a pre-image of it, and per table a sorted
          index of those keys, so a point read is one bisect per key and a
          range batch costs its rows plus the pre-image keys inside its key
          range (a batch fetches ``LIMIT n`` current rows, merges the
          pre-image keys up to the last row fetched, and fetches again from
          that key if hidden rows left fewer than *n*), never a pass over
          every pre-image held;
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
