"""Ouroboros.Consensus.Mempool.Impl.Common -- the mempool's state, environment and revalidation.

The generic mempool (m7.8.7a): :mod:`vibe.cardano.mempool.update` (adds,
removals, sync), :mod:`vibe.cardano.mempool.query` (``getSnapshotFor``) and
:mod:`vibe.cardano.mempool.init` (``openMempool``) sit on this module, as
``Update.hs``, ``Query.hs`` and ``Init.hs`` sit on ``Impl/Common.hs``.

Haskell sources (ouroboros-consensus 5.5.0.0, cardano-node 11.2.4), under
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``:
``Mempool/Impl/Common.hs`` (``Common.hs`` below), ``Mempool/TxSeq.hs``,
``Mempool/Capacity.hs``, ``Ledger/SupportsMempool.hs``,
``Ledger/Tables/Utils.hs``, ``Util/Enclose.hs``.

**Type classes.** Haskell resolves ``LedgerSupportsMempool blk``,
``TxLimits blk``, ``HasTxId (GenTx blk)``, ``GetTip``, ``IsLedger``,
``HasLedgerTables`` and ``BasicEnvelopeValidation`` from the block type.
Python passes them as one object, :class:`MempoolInstances`, held in the
environment. The Cardano block's instance is m7.8.9; the mock UTxO ledger's
(``vibe.cardano.testing.mock_ledger.SimpleBlockMempool``) is the fixture the
conformance replay runs against Haskell.

**The monad.** The Haskell code runs in any ``IOLike m``; the consensus tests
run it in ``IOSim`` with simulated time. Its clock reads and delays are a
:class:`MempoolClock` here: the wall clock in the node, a simulated clock in
the replay (``vibe.cardano.testing.mock_ledger.SimClock``), so the replay sees
the same exact durations as Haskell's ``IOSim`` run.

**Forkers.** The mempool reads ledger tables through a read-only forker of
the LedgerDB. Haskell's ``ReadOnlyForker`` runs in ``m``; vibe's LedgerDB
contract (``vibe.cardano.storage.ledger_db.api.ReadOnlyForker``) is
synchronous and thread-safe (decision C2), like the mempool, which is called
from plain threads. The mempool types its forker as :class:`MempoolForker`,
the two fields it uses (``roforkerClose``, ``roforkerReadTables``); a
LedgerDB ``ReadOnlyForker`` is one, so :func:`chain_db_ledger_interface`
(m7.8.7e) hands it over as it is, with no bridge
(``docs/specs/gaps/mempool.md``, "the mempool's forker is synchronous").

**The ledger interface.** :func:`chain_db_ledger_interface` is
``chainDBLedgerInterface`` (Common.hs:247-263): the mempool over the M7
ChainDB, as ``initNodeKernel`` opens it (NodeKernel.hs:499-506). The node
runs it since the mempool cutover (M7.8.9, ``vibe.cardano.node.run``).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Protocol

from vibe.cardano.consensus.ledger.supports_mempool import (
    Invalidated,
    TxMeasure,
    WhetherToIntervene,
)
from vibe.cardano.mempool.api import (
    DiffTimeMeasure,
    ForgeInKnownSlot,
    ForgeInUnknownSlot,
    ForgeLedgerState,
    MempoolCapacityBytesOverride,
    MempoolMeasure,
    MempoolSize,
    MempoolTimeoutConfig,
    NoMempoolCapacityBytesOverride,
    TicketNo,
    zero_ticket_no,
)
from vibe.cardano.mempool.capacity import compute_mempool_capacity
from vibe.cardano.mempool.txseq import (
    TxSeq,
    TxTicket,
    from_list,
    lookup_by_ticket_no,
    split_after_ticket_no,
    split_after_tx_size_on,
    to_list,
    to_size,
    to_tuples,
)
from vibe.cardano.network.block import Origin, PointOrOrigin, point_hash
from vibe.cardano.storage.ledger_db.api import (
    PointNotOnChain,
    PointTooOld,
    SpecificPoint,
    ledger_state_read_only_forker,
)
from vibe.core.stm import TMVar, Transaction

if TYPE_CHECKING:
    from vibe.cardano.storage.chain_db.api import ChainDB

__haskell_module__ = "Ouroboros.Consensus.Mempool.Impl.Common"

__all__ = [
    "REAL_CLOCK",
    "FallingEdgeWith",
    "InternalState",
    "LedgerInterface",
    "MempoolClock",
    "MempoolEnv",
    "MempoolForker",
    "MempoolInstances",
    "MempoolLedgerDBView",
    "MempoolRejectedByLedger",
    "MempoolRejectedByTimeoutSoft",
    "RevalidateTxsResult",
    "RisingEdge",
    "TraceEventMempool",
    "TraceMempoolAddedTx",
    "TraceMempoolAttemptingAdd",
    "TraceMempoolCapacityChanged",
    "TraceMempoolManuallyRemovedTxs",
    "TraceMempoolRejectedTx",
    "TraceMempoolRemoveTxs",
    "TraceMempoolSyncNotNeeded",
    "TraceMempoolSynced",
    "TraceMempoolTipMovedBetweenSTMBlocks",
    "ValidatedTxWithDiffs",
    "chain_db_ledger_interface",
    "compute_snapshot",
    "init_internal_state",
    "init_mempool_env",
    "is_forker_error",
    "is_mempool_size",
    "ledger_tip_slot",
    "mempool_measure_zero",
    "revalidate_txs_for",
    "revalidate_txs_for_delta",
    "show_diff_time",
    "snapshot_from_is",
    "snapshot_from_valid_txs",
    "tick_ledger_state",
    "validate_new_transaction",
]


# ---------------------------------------------------------------------------
# The block's instances, the clock, the forker and the ledger interface
# ---------------------------------------------------------------------------


class MempoolInstances(Protocol):
    """The class instances of one block type that the mempool uses, as one object.

    * ``LedgerSupportsMempool`` (SupportsMempool.hs:110-253): ``apply_tx``,
      ``reapply_txs``, ``tx_forget_validated``, ``get_transaction_key_sets``,
      ``prepend_mempool_diffs``, ``apply_mempool_diffs``,
      ``mk_mempool_apply_tx_error`` (the protocol of
      ``vibe.cardano.consensus.ledger.supports_mempool``);
    * ``TxLimits`` (SupportsMempool.hs:371-495): ``tx_measure_phase1``,
      ``tx_measure_phase2``, ``block_capacity_tx_measure``, plus
      ``tx_measure_zero`` (``Measure.zero :: TxMeasure blk``);
    * ``HasTxId`` (SupportsMempool.hs:278-293): ``tx_id``, plus
      ``show_tx_id`` (``show :: GenTxId blk -> String``, in the soft-timeout
      error text, Update.hs:283);
    * ``GetTip`` (``get_tip``: the ``Point`` of a ledger state, ticked or
      not), ``IsLedger``'s ``apply_chain_tick`` (``OmitLedgerEvents``) and
      ``BasicEnvelopeValidation``'s ``minimum_possible_slot_no``;
    * ``HasLedgerTables`` and ``Ledger.Tables.Utils`` over the block's
      tables: ``empty_keys``, ``union_keys``, ``empty_values``,
      ``union_values`` (left-biased), ``restrict_values``, ``empty_diffs``,
      ``raw_prepend_diffs``, ``project_ledger_tables``,
      ``with_ledger_tables``, ``forget_ledger_tables``.
    """

    def apply_tx(
        self, cfg: Any, wti: WhetherToIntervene, slot: int, tx: Any, st: Any
    ) -> tuple[Any, Any]: ...
    def reapply_txs(
        self, cfg: Any, slot: int, txs: Sequence[tuple[Any, Any, Any]], st: Any
    ) -> Any: ...
    def tx_forget_validated(self, vtx: Any) -> Any: ...
    def get_transaction_key_sets(self, tx: Any) -> Any: ...
    def prepend_mempool_diffs(self, st1: Any, st2: Any) -> Any: ...
    def apply_mempool_diffs(self, values: Any, keys: Any, st: Any) -> Any: ...
    def mk_mempool_apply_tx_error(self, st: Any, reason: str) -> Any | None: ...
    def tx_measure_phase1(self, cfg: Any, st: Any, tx: Any) -> Any: ...
    def tx_measure_phase2(self, cfg: Any, st: Any, tx: Any) -> Any: ...
    def block_capacity_tx_measure(self, cfg: Any, st: Any) -> TxMeasure: ...
    def tx_measure_zero(self) -> TxMeasure: ...
    def tx_id(self, tx: Any) -> Any: ...
    def show_tx_id(self, txid: Any) -> str: ...
    def get_tip(self, st: Any) -> PointOrOrigin: ...
    def apply_chain_tick(self, cfg: Any, slot: int, st: Any) -> Any: ...
    def minimum_possible_slot_no(self) -> int: ...
    def empty_keys(self) -> Any: ...
    def union_keys(self, a: Any, b: Any) -> Any: ...
    def empty_values(self) -> Any: ...
    def union_values(self, a: Any, b: Any) -> Any: ...
    def restrict_values(self, values: Any, keys: Any) -> Any: ...
    def empty_diffs(self) -> Any: ...
    def raw_prepend_diffs(self, d1: Any, d2: Any) -> Any: ...
    def project_ledger_tables(self, st: Any) -> Any: ...
    def with_ledger_tables(self, st: Any, tables: Any) -> Any: ...
    def forget_ledger_tables(self, st: Any) -> Any: ...


@dataclass(frozen=True, slots=True)
class MempoolClock:
    """The time operations of ``IOLike m`` the mempool uses.

    ``get_monotonic_time`` is ``MonadMonotonicTime``'s ``getMonotonicTime``
    (seconds); ``thread_delay`` is ``MonadDelay``'s ``threadDelay``. A
    duration is a number of seconds: a ``float`` on the wall clock, a
    ``Fraction`` on a simulated clock (exact, like Haskell's ``DiffTime``).
    """

    get_monotonic_time: Callable[[], Any]
    thread_delay: Callable[[Any], None]


#: The wall clock: ``time.monotonic`` and ``time.sleep``.
REAL_CLOCK = MempoolClock(time.monotonic, time.sleep)


class MempoolForker(Protocol):
    """The two fields of ``ReadOnlyForker m LedgerState blk`` the mempool uses.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ReadOnlyForker``
    (``roforkerClose``, ``roforkerReadTables``; Forker.hs:238-250). Synchronous
    here (module docstring).
    """

    def roforker_close(self) -> None:
        """``roforkerClose``."""
        ...

    def roforker_read_tables(self, keys: Any) -> Any:
        """``roforkerReadTables``: the values (``ValuesMK``) of ``keys`` (``KeysMK``) at the forker's state."""
        ...


def is_forker_error(x: Any) -> bool:
    """Whether a ``mld_view_get_forker`` result is a ``Left GetForkerError``."""
    return isinstance(x, (PointNotOnChain, PointTooOld))


@dataclass(frozen=True, slots=True)
class MempoolLedgerDBView:
    """``MempoolLedgerDBView { mldViewState, mldViewGetForker }`` (Common.hs:235-245).

    ``mld_view_state`` is the ``LedgerState blk EmptyMK`` at the LedgerDB
    tip; ``mld_view_get_forker()`` opens a forker at that state, or returns
    a ``GetForkerError`` (``PointNotOnChain``/``PointTooOld``) when the
    state has meanwhile left the LedgerDB.
    """

    mld_view_state: Any
    mld_view_get_forker: Callable[[], Any]


@dataclass(frozen=True, slots=True)
class LedgerInterface:
    """``newtype LedgerInterface m blk = LedgerInterface { getCurrentLedgerState }`` (Common.hs:230-233).

    ``get_current_ledger_state`` is an ``STM m`` action: it takes the
    caller's :class:`vibe.core.stm.Transaction`.
    """

    get_current_ledger_state: Callable[[Transaction], MempoolLedgerDBView]


def chain_db_ledger_interface(
    inst: MempoolInstances, chain_db: ChainDB[Any, Any]
) -> LedgerInterface:
    """``chainDBLedgerInterface``: the mempool's ledger interface over the ChainDB (Common.hs:247-263).

    Haskell (ouroboros-consensus 88ae3dbc)::

        getCurrentLedgerState = do
          st <- ChainDB.getCurrentLedger chainDB
          pure $ MempoolLedgerDBView (ledgerState st)
               $ fmap (second ledgerStateReadOnlyForker)
               $ ChainDB.openReadOnlyForkerAtPoint chainDB
                   (SpecificPoint (castPoint $ getTip st))

    The view's state is ``ledgerState`` of the ``ExtLedgerState`` at the
    LedgerDB tip (``getCurrentLedger``, Query.hs:312-314). Its forker action
    opens a read-only forker at exactly that state's point, never at whatever
    the tip is when the action runs (``openReadOnlyForkerAtPoint``,
    Query.hs:347-352), and views it as a ``LedgerState`` forker
    (``ledgerStateReadOnlyForker``, Forker.hs:204-221). If the state has left
    the LedgerDB meanwhile, the action returns the ``GetForkerError``
    (``PointNotOnChain``/``PointTooOld``) unchanged, and ``initMempoolEnv``
    and ``implSyncWithLedger`` start again (Common.hs:304-312,
    Update.hs:573-579, ``TraceMempoolTipMovedBetweenSTMBlocks``). The forker is
    not registered anywhere: the mempool closes it itself (Update.hs:641, 665,
    682), as the Haskell comment on ``mldViewGetForker`` says
    (Common.hs:239-244).

    ``getTip`` of the ``ExtLedgerState`` is ``castPoint . getTip .
    ledgerState`` (Ledger/Extended.hs:164-165): ``inst.get_tip`` of the
    ledger state (the ``IsLedger LedgerState blk`` constraint's ``GetTip``).
    ``chain_db`` is the ChainDB record
    (:class:`vibe.cardano.storage.chain_db.api.ChainDB`); only
    ``get_current_ledger`` and ``open_read_only_forker_at_point`` are used.

    **The STM read.** Haskell's ``getCurrentLedger`` reads the LedgerDB's
    ``TVar``, so the sync watcher's ``retry`` (Init.hs:64-82) wakes the moment
    chain selection switches the tip. vibe's LedgerDB publishes its tip in a
    lock-guarded cell, not a ``vibe.core.stm`` ``TVar``, so the read here is
    consistent but is not in the transaction's read set. The watcher still
    wakes at once on a switch: ChainSel's ``switchTo`` sets the cell and, in the
    same publish, commits ``cdbChain`` (a ``vibe.core.stm`` ``TVar``,
    ``storage/chain_db/chain_sel.py``), and every commit wakes the waiters. One
    lost-wakeup race is left: if the watcher reads the old tip and that commit
    lands before it starts waiting, its read set does not show the change and
    it waits for ``atomically``'s 1 s re-check (``docs/specs/gaps/mempool.md``,
    "the node's mempool sees a new LedgerDB tip at the watcher's next re-run").
    """

    def get_current_ledger_state(_tx: Transaction) -> MempoolLedgerDBView:
        st = chain_db.get_current_ledger()
        ls = st.ledger_state
        target = SpecificPoint(inst.get_tip(ls))

        def get_forker() -> Any:
            frk = chain_db.open_read_only_forker_at_point(target)
            if is_forker_error(frk):
                return frk
            return ledger_state_read_only_forker(frk)

        return MempoolLedgerDBView(ls, get_forker)

    return LedgerInterface(get_current_ledger_state)


# ---------------------------------------------------------------------------
# Durations
# ---------------------------------------------------------------------------


def show_diff_time(seconds: Any) -> str:
    """``show :: DiffTime -> String``: picoseconds, trailing zeros dropped, then ``s``.

    ``instance Show DiffTime`` is ``showFixed True`` of the picosecond
    ``Pico`` plus ``"s"`` (base ``Data.Time.Clock.Internal.DiffTime``):
    ``1.5`` shows ``1.5s``, ``2`` shows ``2s``. A ``float`` is rounded to the
    nearest picosecond first.
    """
    picos = round(Fraction(seconds) * 10**12)
    sign = "-" if picos < 0 else ""
    whole, frac = divmod(abs(picos), 10**12)
    if frac == 0:
        return f"{sign}{whole}s"
    return f"{sign}{whole}.{f'{frac:012d}'.rstrip('0')}s"


def mempool_measure_zero(inst: MempoolInstances) -> MempoolMeasure:
    """``Measure.zero :: MempoolMeasure blk``, componentwise (API.hs:506).

    The duration's zero is the integer ``0``, so that adding it to an exact
    (``Fraction``) duration keeps it exact.
    """
    return MempoolMeasure(inst.tx_measure_zero(), DiffTimeMeasure(0))


# ---------------------------------------------------------------------------
# Internal state
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ValidatedTxWithDiffs:
    """``ValidatedTxWithDiffs { validatedTx, validatedTxDiffs }``: a tx and the diffs it produced (Common.hs:91-94)."""

    validated_tx: Any
    validated_tx_diffs: Any


@dataclass(frozen=True, slots=True)
class InternalState:
    """``data InternalState blk = IS { ... }``: the mempool's whole state (Common.hs:105-182).

    Field for field: ``is_txs`` (a :class:`TxSeq` of
    :class:`ValidatedTxWithDiffs` measured by :class:`MempoolMeasure`),
    ``is_tx_ids``, ``is_tx_keys`` (``KeysMK``), ``is_tx_values``
    (``ValuesMK`` read for those keys at ``is_tip``), ``is_ledger_state``
    (the ticked state after the mempool's txs, ``DiffMK``), ``is_tip``
    (the point the txs were validated against), ``is_slot_no`` (the slot
    they were validated in), ``is_last_ticket_no``, ``is_capacity``
    (``TxMeasure``) and ``is_removal_counter`` (``Word64``, bumped by
    removals that drop a tx).
    """

    is_txs: TxSeq[MempoolMeasure, ValidatedTxWithDiffs]
    is_tx_ids: frozenset[Any]
    is_tx_keys: Any
    is_tx_values: Any
    is_ledger_state: Any
    is_tip: PointOrOrigin
    is_slot_no: int
    is_last_ticket_no: TicketNo
    is_capacity: TxMeasure
    is_removal_counter: int = 0


def is_mempool_size(is_: InternalState) -> MempoolSize:
    """``isMempoolSize``: the number of txs and their summed byte size (Common.hs:195-202)."""
    return MempoolSize(len(is_.is_txs), to_size(is_.is_txs).mm_tx_measure.tx_measure_byte_size())


def init_internal_state(
    inst: MempoolInstances,
    capacity_override: NoMempoolCapacityBytesOverride | MempoolCapacityBytesOverride,
    last_ticket_no: TicketNo,
    cfg: Any,
    slot: int,
    st: Any,
) -> InternalState:
    """``initInternalState``: an empty mempool over the ticked state ``st`` (Common.hs:204-225)."""
    return InternalState(
        is_txs=TxSeq.empty(mempool_measure_zero(inst)),
        is_tx_ids=frozenset(),
        is_tx_keys=inst.empty_keys(),
        is_tx_values=inst.empty_values(),
        is_ledger_state=st,
        is_tip=inst.get_tip(st),
        is_slot_no=slot,
        is_last_ticket_no=last_ticket_no,
        is_removal_counter=0,
        is_capacity=compute_mempool_capacity(inst, cfg, st, capacity_override),  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------------------
# Trace events
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MempoolRejectedByLedger:
    """``MempoolRejectedByLedger``: the ledger's ``MEMPOOL`` rule rejected the tx (Common.hs:770-777)."""


@dataclass(frozen=True, slots=True)
class MempoolRejectedByTimeoutSoft:
    """``MempoolRejectedByTimeoutSoft !DiffTime``: validation took longer than the soft timeout (Common.hs:770-777)."""

    duration: Any


@dataclass(frozen=True, slots=True)
class RisingEdge:
    """``Enclosing'`` constructor ``RisingEdge`` (Util/Enclose.hs:54-59).

    The same constructor as ``vibe.cardano.storage.ledger_db.snapshots.RisingEdge``,
    defined here so the mempool does not import the snapshot codecs.
    """


@dataclass(frozen=True, slots=True)
class FallingEdgeWith:
    """``Enclosing'`` constructor ``FallingEdgeWith``: the elapsed seconds (Util/Enclose.hs:54-59)."""

    elapsed: Any


@dataclass(frozen=True, slots=True)
class TraceMempoolAddedTx:
    """``TraceMempoolAddedTx`` validated tx, size before, size after (Common.hs:690-696)."""

    tx: Any
    size_before: MempoolSize
    size_after: MempoolSize


@dataclass(frozen=True, slots=True)
class TraceMempoolRejectedTx:
    """``TraceMempoolRejectedTx`` tx, error, details, current size (Common.hs:697-705)."""

    tx: Any
    err: Any
    details: MempoolRejectedByLedger | MempoolRejectedByTimeoutSoft
    size: MempoolSize


@dataclass(frozen=True, slots=True)
class TraceMempoolRemoveTxs:
    """``TraceMempoolRemoveTxs [(GenTx, ApplyTxErr)] size``: txs a sync found invalid (Common.hs:706-712)."""

    txs: tuple[tuple[Any, Any], ...]
    size: MempoolSize


@dataclass(frozen=True, slots=True)
class TraceMempoolManuallyRemovedTxs:
    """``TraceMempoolManuallyRemovedTxs`` ids, dependants also removed, size (Common.hs:713-722)."""

    tx_ids: tuple[Any, ...]
    txs: tuple[Any, ...]
    size: MempoolSize


@dataclass(frozen=True, slots=True)
class TraceMempoolSynced:
    """``TraceMempoolSynced EnclosingTimed``: before (``RisingEdge``) and after a sync (Common.hs:723-726)."""

    edge: RisingEdge | FallingEdgeWith


@dataclass(frozen=True, slots=True)
class TraceMempoolCapacityChanged:
    """``TraceMempoolCapacityChanged`` before, after: a sync changed the capacity (Common.hs:727-733)."""

    before: TxMeasure
    after: TxMeasure


@dataclass(frozen=True, slots=True)
class TraceMempoolSyncNotNeeded:
    """``TraceMempoolSyncNotNeeded (Point blk)``: the tip and slot did not change (Common.hs:734-736)."""

    point: PointOrOrigin


@dataclass(frozen=True, slots=True)
class TraceMempoolAttemptingAdd:
    """``TraceMempoolAttemptingAdd (GenTx blk)``: an add (or its retry) starts (Common.hs:737-738)."""

    tx: Any


@dataclass(frozen=True, slots=True)
class TraceMempoolTipMovedBetweenSTMBlocks:
    """``TraceMempoolTipMovedBetweenSTMBlocks``: the forker could not be opened at the tip read (Common.hs:739-743)."""


type TraceEventMempool = (
    TraceMempoolAddedTx
    | TraceMempoolRejectedTx
    | TraceMempoolRemoveTxs
    | TraceMempoolManuallyRemovedTxs
    | TraceMempoolSynced
    | TraceMempoolCapacityChanged
    | TraceMempoolSyncNotNeeded
    | TraceMempoolAttemptingAdd
    | TraceMempoolTipMovedBetweenSTMBlocks
)


# ---------------------------------------------------------------------------
# The environment
# ---------------------------------------------------------------------------


@dataclass(eq=False, slots=True)
class MempoolEnv:
    """``data MempoolEnv m blk``: everything the mempool operations share (Common.hs:268-291).

    ``mp_env_forker`` is the ``StrictMVar`` of the forker at the state the
    mempool was last synced to (:class:`ForkerVar`); ``mp_env_state_var`` the
    single ``StrictTMVar`` of the :class:`InternalState`, which is also the
    writer lock; ``mp_env_add_txs_remote_fifo`` and ``mp_env_add_txs_all_fifo``
    the two FIFO ``MVar ()`` of ``implAddTx``
    (``vibe.cardano.mempool.update.FifoMVar``). ``mp_env_instances`` and
    ``mp_env_clock`` are this port's (module docstring).
    """

    mp_env_ledger: LedgerInterface
    mp_env_forker: Any
    mp_env_ledger_cfg: Any
    mp_env_state_var: TMVar
    mp_env_add_txs_remote_fifo: Any
    mp_env_add_txs_all_fifo: Any
    mp_env_tracer: Callable[[Any], None]
    mp_env_capacity_override: NoMempoolCapacityBytesOverride | MempoolCapacityBytesOverride
    mp_env_timeout_config: MempoolTimeoutConfig | None
    mp_env_instances: MempoolInstances
    mp_env_clock: MempoolClock = field(default=REAL_CLOCK)


def init_mempool_env(
    inst: MempoolInstances,
    ledger_interface: LedgerInterface,
    cfg: Any,
    capacity_override: NoMempoolCapacityBytesOverride | MempoolCapacityBytesOverride,
    timeout_config: MempoolTimeoutConfig | None,
    tracer: Callable[[Any], None],
    clock: MempoolClock = REAL_CLOCK,
) -> MempoolEnv:
    """``initMempoolEnv``: read the LedgerDB tip, open its forker, start empty there (Common.hs:293-331).

    If the forker cannot be opened (the tip moved between the read and the
    open), it tries again, as Haskell's loop does.
    """
    from vibe.cardano.mempool.update import FifoMVar, ForkerVar  # update imports this module
    from vibe.core.stm import atomically

    while True:
        view = atomically(ledger_interface.get_current_ledger_state)
        frk = view.mld_view_get_forker()
        if is_forker_error(frk):
            continue
        slot, st = tick_ledger_state(inst, cfg, ForgeInUnknownSlot(view.mld_view_state))
        return MempoolEnv(
            mp_env_ledger=ledger_interface,
            mp_env_forker=ForkerVar(frk),
            mp_env_ledger_cfg=cfg,
            mp_env_state_var=TMVar(
                init_internal_state(inst, capacity_override, zero_ticket_no, cfg, slot, st)
            ),
            mp_env_add_txs_remote_fifo=FifoMVar(),
            mp_env_add_txs_all_fifo=FifoMVar(),
            mp_env_tracer=tracer,
            mp_env_capacity_override=capacity_override,
            mp_env_timeout_config=timeout_config,
            mp_env_instances=inst,
            mp_env_clock=clock,
        )


# ---------------------------------------------------------------------------
# Ticking
# ---------------------------------------------------------------------------


def ledger_tip_slot(inst: MempoolInstances, st: Any) -> int | Origin:
    """``ledgerTipSlot = pointSlot . getTip``: the tip's slot, or ``Origin``."""
    tip = inst.get_tip(st)
    return tip if isinstance(tip, Origin) else tip.slot


def tick_ledger_state(inst: MempoolInstances, cfg: Any, fls: ForgeLedgerState) -> tuple[int, Any]:
    """``tickLedgerState``: the slot to validate in and the ticked state (Common.hs:338-357).

    A known slot is taken as given. Otherwise the state is ticked to the slot
    after its tip (``minimumPossibleSlotNo`` at ``Origin``).
    """
    if isinstance(fls, ForgeInKnownSlot):
        return fls.slot, fls.ticked
    tip_slot = ledger_tip_slot(inst, fls.ledger_state)
    slot = inst.minimum_possible_slot_no() if isinstance(tip_slot, Origin) else tip_slot + 1
    return slot, inst.apply_chain_tick(cfg, slot, fls.ledger_state)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_new_transaction(
    inst: MempoolInstances,
    cfg: Any,
    wti: WhetherToIntervene,
    tx: Any,
    txsz: TxMeasure,
    orig_values: Any,
    st: Any,
    is_: InternalState,
) -> tuple[tuple[Any, Any] | Any, Callable[[DiffTimeMeasure], InternalState], bool]:
    """``validateNewTransaction``: apply ``tx`` after the mempool's txs (Common.hs:365-414).

    ``st`` is the mempool's ledger state with ``tx``'s inputs read
    (``ValuesMK``); ``orig_values`` are those values, cached on success.
    Returns ``(result, extend, ok)``: on success ``result`` is
    ``(validated tx, its diffs)`` and ``extend(duration)`` the state with the
    tx appended under the next ticket; on failure ``result`` is the
    ``ApplyTxErr`` and ``extend`` returns ``is_`` unchanged.
    """
    from vibe.cardano.consensus.ledger.supports_mempool import ApplyTxErrException

    try:
        st2, vtx = inst.apply_tx(cfg, wti, is_.is_slot_no, tx, st)
    except ApplyTxErrException as e:
        return e.err, (lambda _dur: is_), False
    diffs = inst.project_ledger_tables(st2)
    next_ticket_no = is_.is_last_ticket_no + 1

    def extend(dur: DiffTimeMeasure) -> InternalState:
        return replace(
            is_,
            is_txs=is_.is_txs.snoc(
                TxTicket(
                    ValidatedTxWithDiffs(vtx, diffs), next_ticket_no, MempoolMeasure(txsz, dur)
                )
            ),
            is_tx_keys=inst.union_keys(is_.is_tx_keys, inst.get_transaction_key_sets(tx)),
            is_tx_values=inst.union_values(is_.is_tx_values, orig_values),
            is_tx_ids=is_.is_tx_ids | {inst.tx_id(tx)},
            is_ledger_state=inst.prepend_mempool_diffs(is_.is_ledger_state, st2),
            is_last_ticket_no=next_ticket_no,
        )

    return (vtx, diffs), extend, True


@dataclass(frozen=True, slots=True)
class RevalidateTxsResult:
    """``RevalidateTxsResult { newInternalState, removedTxs }`` (Common.hs:530-536)."""

    new_internal_state: InternalState
    removed_txs: tuple[Invalidated, ...]


def revalidate_txs_for(
    inst: MempoolInstances,
    frk: MempoolForker,
    capacity_override: NoMempoolCapacityBytesOverride | MempoolCapacityBytesOverride,
    cfg: Any,
    slot: int,
    st: Any,
    last_ticket_no: TicketNo,
    removal_gen: int,
    tx_tickets: Sequence[TxTicket],
) -> RevalidateTxsResult:
    """``revalidateTxsFor``: reapply ``tx_tickets`` from scratch on the ticked state ``st`` (Common.hs:423-458).

    It is :func:`revalidate_txs_for_delta` onto an empty candidate at ``st``
    stamped with ``removal_gen``; every tx keeps its own ticket.
    """
    empty = RevalidateTxsResult(
        replace(
            init_internal_state(inst, capacity_override, last_ticket_no, cfg, slot, st),
            is_removal_counter=removal_gen,
        ),
        (),
    )
    return revalidate_txs_for_delta(
        inst, frk, capacity_override, cfg, slot, empty, last_ticket_no, tx_tickets
    )


def revalidate_txs_for_delta(
    inst: MempoolInstances,
    frk: MempoolForker,
    capacity_override: NoMempoolCapacityBytesOverride | MempoolCapacityBytesOverride,
    cfg: Any,
    slot: int,
    acc: RevalidateTxsResult,
    last_ticket_no: TicketNo,
    delta_tx_tickets: Sequence[TxTicket],
) -> RevalidateTxsResult:
    """``revalidateTxsFor'``: reapply a delta of validated txs on top of a candidate (Common.hs:460-528).

    The delta's inputs are read from ``frk``; the reapplication starts from
    the candidate's ledger state with those values applied through its
    diffs. Survivors are appended with their tickets, ids, keys, values
    (restricted to their keys) and diffs; the capacity is recomputed from
    the resulting state; newly invalid txs are appended to those carried in.
    """
    cand = acc.new_internal_state
    delta = [
        (
            t.tx_ticket_tx.validated_tx,
            t.tx_ticket_tx.validated_tx_diffs,
            (t.tx_ticket_no, t.tx_ticket_size),
        )
        for t in delta_tx_tickets
    ]
    delta_keys = _fold_keys(inst, (d[0] for d in delta))
    delta_values = frk.roforker_read_tables(delta_keys)
    res = inst.reapply_txs(
        cfg, slot, delta, inst.apply_mempool_diffs(delta_values, delta_keys, cand.is_ledger_state)
    )
    valid = res.validated_txs
    survivor_keys = _fold_keys(inst, (v[0] for v in valid))
    survivor_diffs = inst.empty_diffs()
    for v in valid:
        survivor_diffs = inst.raw_prepend_diffs(survivor_diffs, v[1])
    # ``foldl' (:>) (isTxs cand)``, built in one pass (``snoc`` copies).
    txs = from_list(
        cand.is_txs.zero,
        [
            *to_list(cand.is_txs),
            *(TxTicket(ValidatedTxWithDiffs(vtx, df), tk, tz) for vtx, df, (tk, tz) in valid),
        ],
    )
    st2 = res.resulting_state
    new_is = replace(
        cand,
        is_txs=txs,
        is_tx_ids=cand.is_tx_ids | {inst.tx_id(inst.tx_forget_validated(v[0])) for v in valid},
        is_tx_keys=inst.union_keys(cand.is_tx_keys, survivor_keys),
        is_tx_values=inst.union_values(
            cand.is_tx_values, inst.restrict_values(delta_values, survivor_keys)
        ),
        is_ledger_state=inst.with_ledger_tables(
            st2,
            inst.raw_prepend_diffs(
                inst.project_ledger_tables(cand.is_ledger_state), survivor_diffs
            ),
        ),
        is_capacity=compute_mempool_capacity(inst, cfg, st2, capacity_override),  # type: ignore[arg-type]
        is_last_ticket_no=last_ticket_no,
    )
    return RevalidateTxsResult(new_is, acc.removed_txs + tuple(res.invalidated_txs))


def _fold_keys(inst: MempoolInstances, vtxs: Iterable[Any]) -> Any:
    """``foldMap' (getTransactionKeySets . txForgetValidated)``."""
    keys = inst.empty_keys()
    for vtx in vtxs:
        keys = inst.union_keys(keys, inst.get_transaction_key_sets(inst.tx_forget_validated(vtx)))
    return keys


def compute_snapshot(
    inst: MempoolInstances,
    cfg: Any,
    slot: int,
    st: Any,
    values: Any,
    tx_tickets: Sequence[TxTicket],
) -> _Snapshot:
    """``computeSnapshot``: reapply ``tx_tickets`` on ``st`` and snapshot the survivors (Common.hs:538-566).

    The diffs are discarded; the snapshot's point is ``st``'s tip.
    """
    inputs = [(t.tx_ticket_tx, None, (t.tx_ticket_no, t.tx_ticket_size)) for t in tx_tickets]
    keys = _fold_keys(inst, (i[0] for i in inputs))
    res = inst.reapply_txs(cfg, slot, inputs, inst.apply_mempool_diffs(values, keys, st))
    valid = [TxTicket(vtx, tk, tz) for vtx, _, (tk, tz) in res.validated_txs]
    return snapshot_from_valid_txs(inst, valid, inst.get_tip(st), slot)


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------


class _Snapshot:
    """``MempoolSnapshot blk`` built by ``snapshotFromTxSeq`` (Common.hs:614-680).

    Implements :class:`vibe.cardano.mempool.api.MempoolSnapshot`. ``prj``
    projects the validated tx out of a sequence element.
    """

    __slots__ = ("_prj", "_slot", "_tip", "_tx_ids", "_txs")

    def __init__(
        self,
        prj: Callable[[Any], Any],
        txs: TxSeq[MempoolMeasure, Any],
        tx_ids: frozenset[Any],
        tip: PointOrOrigin,
        slot: int,
    ) -> None:
        self._prj = prj
        self._txs = txs
        self._tx_ids = tx_ids
        self._tip = tip
        self._slot = slot

    @property
    def snapshot_txs(self) -> list[tuple[Any, TicketNo, TxMeasure]]:
        """``implSnapshotGetTxs = implSnapshotGetTxsAfter zeroTicketNo`` (Common.hs:640-642)."""
        return self.snapshot_txs_after(zero_ticket_no)

    def snapshot_txs_after(self, ticket: TicketNo) -> list[tuple[Any, TicketNo, TxMeasure]]:
        """``implSnapshotGetTxsAfter``: the tickets after ``ticket``, with their ``mmTxMeasure`` (Common.hs:644-651)."""
        prj = self._prj
        _, after = split_after_ticket_no(self._txs, ticket)
        return [(prj(a), b, c.mm_tx_measure) for a, b, c in to_tuples(after)]

    def snapshot_partition(self, block_capacity: TxMeasure) -> tuple[list[Any], MempoolMeasure]:
        """``implSnapshotPartition``'s block part: the longest prefix within ``block_capacity`` (Common.hs:653-664)."""
        in_block, _ = split_after_tx_size_on(lambda m: m.mm_tx_measure, self._txs, block_capacity)
        prj = self._prj
        return [prj(t.tx_ticket_tx) for t in to_list(in_block)], to_size(in_block)

    def snapshot_lookup_tx(self, ticket: TicketNo) -> Any | None:
        """``implSnapshotGetTx = fmap prj . lookupByTicketNo txs`` (Common.hs:666-669)."""
        x = lookup_by_ticket_no(self._txs, ticket)
        return None if x is None else self._prj(x)

    def snapshot_has_tx(self, txid: Any) -> bool:
        """``implSnapshotHasTx = (`Set.member` txIds)`` (Common.hs:671-674)."""
        return txid in self._tx_ids

    @property
    def snapshot_mempool_size(self) -> MempoolSize:
        """``implSnapshotGetMempoolSize`` (Common.hs:676-680)."""
        return MempoolSize(len(self._txs), to_size(self._txs).mm_tx_measure.tx_measure_byte_size())

    @property
    def snapshot_slot_no(self) -> int:
        """``snapshotSlotNo = slot``."""
        return self._slot

    @property
    def snapshot_state_hash(self) -> Any:
        """``snapshotStateHash = pointHash tipPoint``."""
        return point_hash(self._tip)

    @property
    def snapshot_point(self) -> PointOrOrigin:
        """``snapshotPoint = castPoint tipPoint``."""
        return self._tip


def snapshot_from_is(is_: InternalState) -> _Snapshot:
    """``snapshotFromIS``: the snapshot of the state's own sequence and ids, O(1) (Common.hs:575-586)."""
    return _Snapshot(_validated_tx, is_.is_txs, is_.is_tx_ids, is_.is_tip, is_.is_slot_no)


def _validated_tx(x: ValidatedTxWithDiffs) -> Any:
    return x.validated_tx


def snapshot_from_valid_txs(
    inst: MempoolInstances, valid_txs: Sequence[TxTicket], tip: PointOrOrigin, slot: int
) -> _Snapshot:
    """``snapshotFromValidTxs``: build the sequence and the id set, O(n) (Common.hs:588-608)."""
    txs: TxSeq[MempoolMeasure, Any] = from_list(mempool_measure_zero(inst), valid_txs)
    ids = frozenset(inst.tx_id(inst.tx_forget_validated(t.tx_ticket_tx)) for t in valid_txs)
    return _Snapshot(lambda x: x, txs, ids, tip, slot)
