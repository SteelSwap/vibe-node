"""Ouroboros.Consensus.Mempool.API -- the mempool's public interface.

Contract module (M7 rework plan §2.2, S8b row). :class:`Mempool` copies the
Haskell ``Mempool`` record field by field. The implementation is m7.8.7
(``Mempool.Impl.Common``/``Update``/``Init``/``Query``), over the TxSeq and
capacity of m7.8.3; the Cardano ledger instance is m7.8.9. Consumers:
N2N TxSubmission (m7.7.6, m7.7.11, through the kernel's
``get_mempool_reader``/``get_mempool_writer``), LocalTxSubmission and
LocalTxMonitor (m7.8.10, m7.8.11), the forge (m7.8.15) and the node
runtime (m7.2.9 parses :class:`MempoolTimeoutConfig` and
:class:`MempoolCapacityBytesOverride` from ``config.json``).

Haskell sources (ouroboros-consensus 5.5.0.0, cardano-node 11.2.4), under
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``:

* ``Mempool/API.hs`` (``API.hs`` below): the record, results, snapshot,
  measures, timeouts;
* ``Mempool/Capacity.hs``: ``MempoolCapacityBytesOverride``, ``MempoolSize``;
* ``Mempool/TxSeq.hs``: ``TicketNo``, ``zeroTicketNo`` (re-exported by API).

The defaults of :class:`MempoolTimeoutConfig` come from cardano-node:
``vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/POM.hs:939-947``.

**Type parameters.** As in ``consensus.ledger.supports_mempool``, the block
type's families (``GenTx blk``, ``GenTxId blk``, ``Validated (GenTx blk)``,
``ApplyTxErr blk``, ``TxMeasure blk``, ``TickedLedgerState blk``,
``LedgerTables blk``) are PEP 695 type parameters.
``Point blk`` and ``ChainHash blk`` are m7.7.0's (``vibe.cardano.network.block``)
and are typed ``Any`` until that contract merges.

**STM fields.** ``getSnapshot`` and ``getCapacity`` are ``STM m`` actions in
Haskell, and LocalTxMonitor reads both in one transaction
(``MiniProtocol/LocalTxMonitor/Server.hs:39-42``). Their Python methods
therefore take the caller's ``vibe.core.stm.Transaction`` (typed ``Any``
here, because a contract may not import ``vibe.core.stm``) and read inside
the caller's ``atomically``.

**Durations.** Haskell ``DiffTime`` is a ``float`` number of seconds here.

**Leios.** The endorser-block parts of the 11.2.4 records (``mmTxEbMeasure``
of ``MempoolMeasure``, API.hs:474, and the ``TxEbMeasure`` argument and
second part of ``snapshotPartition``, API.hs:440-452) are NEW (plan §7.2)
and absent. The Haskell forge always passes a zero endorser-block capacity
and requires an empty endorser-block part
(ouroboros-consensus-diffusion/.../NodeKernel/Forge.hs:477-489), so
the block part alone is what Conway forging uses.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from vibe.cardano.consensus.ledger.supports_mempool import ByteSize32, Measure

__haskell_api__ = "Ouroboros.Consensus.Mempool.API"

__all__ = [
    "MEMPOOL_TIMEOUT_DEFAULTS",
    "AddTxOnBehalfOf",
    "DiffTimeMeasure",
    "ExnMempoolTimeout",
    "ForgeInKnownSlot",
    "ForgeInUnknownSlot",
    "ForgeLedgerState",
    "Mempool",
    "MempoolAddTxResult",
    "MempoolCapacityBytesOverride",
    "MempoolMeasure",
    "MempoolSize",
    "MempoolSnapshot",
    "MempoolTimeoutConfig",
    "MempoolTxAdded",
    "MempoolTxRejected",
    "NoMempoolCapacityBytesOverride",
    "TicketNo",
    "add_local_txs",
    "add_txs",
    "is_mempool_tx_added",
    "is_mempool_tx_rejected",
    "mempool_tx_added_to_maybe",
    "mk_capacity_bytes_override",
    "zero_ticket_no",
]

_WORD32 = 1 << 32

#: ``newtype TicketNo = TicketNo Word64``: the mempool-local, monotonic
#: sequence number of a tx (TxSeq.hs:50-52). The TxSeq itself is m7.8.3's
#: ``vibe.cardano.mempool.txseq``.
type TicketNo = int

#: ``zeroTicketNo = TicketNo 0``: the counter's start; TxSubmission's
#: ``mempoolZeroIdx`` (TxSeq.hs:54-56).
zero_ticket_no: TicketNo = 0


# ---------------------------------------------------------------------------
# Adding transactions
# ---------------------------------------------------------------------------


class AddTxOnBehalfOf(Enum):
    """Who a tx is added for: a remote peer (N2N) or a local client (N2C).

    It selects the error treatment (local clients get
    ``WhetherToIntervene.INTERVENE``) and the FIFO (local clients are
    prioritised, see :class:`Mempool`).

    Haskell: ``data AddTxOnBehalfOf = AddTxForRemotePeer | AddTxForLocalClient``
    (API.hs:377-385).
    """

    ADD_TX_FOR_REMOTE_PEER = "AddTxForRemotePeer"
    ADD_TX_FOR_LOCAL_CLIENT = "AddTxForLocalClient"


@dataclass(frozen=True, slots=True)
class MempoolTxAdded[ValidatedGenTx, LedgerTables]:
    """The tx was valid and is now in the mempool.

    ``diffs`` is the tx's ``LedgerTables blk DiffMK``.

    Haskell: constructor ``MempoolTxAdded !(Validated (GenTx blk)) !(LedgerTables blk DiffMK)``
    (API.hs:311-313).
    """

    validated: ValidatedGenTx
    diffs: LedgerTables


@dataclass(frozen=True, slots=True)
class MempoolTxRejected[GenTx, ApplyTxErr]:
    """The tx was invalid (or rejected by the mempool) and is not in the mempool.

    Haskell: constructor ``MempoolTxRejected !(GenTx blk) !(ApplyTxErr blk)``
    (API.hs:314-316).
    """

    tx: GenTx
    err: ApplyTxErr


#: ``data MempoolAddTxResult blk`` (API.hs:310-316).
type MempoolAddTxResult = MempoolTxAdded[Any, Any] | MempoolTxRejected[Any, Any]


def mempool_tx_added_to_maybe[V](result: MempoolTxAdded[V, Any] | MempoolTxRejected) -> V | None:
    """``mempoolTxAddedToMaybe``: the validated tx if it was added (API.hs:335-337)."""
    return result.validated if isinstance(result, MempoolTxAdded) else None


def is_mempool_tx_added(result: MempoolAddTxResult) -> bool:
    """``isMempoolTxAdded`` (API.hs:339-341)."""
    return isinstance(result, MempoolTxAdded)


def is_mempool_tx_rejected(result: MempoolAddTxResult) -> bool:
    """``isMempoolTxRejected`` (API.hs:343-345)."""
    return isinstance(result, MempoolTxRejected)


def add_txs[GenTx](mempool: Mempool, txs: Iterable[GenTx]) -> list[MempoolAddTxResult]:
    """``addTxs``: add txs one by one on behalf of a remote peer.

    Each ``add_tx`` may interleave with other threads' calls.

    Haskell: ``addTxs mempool = mapM (addTx mempool AddTxForRemotePeer)`` (API.hs:347-360).
    """
    return [mempool.add_tx(AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER, tx) for tx in txs]


def add_local_txs[GenTx](mempool: Mempool, txs: Iterable[GenTx]) -> list[MempoolAddTxResult]:
    """``addLocalTxs``: add txs one by one on behalf of a local client.

    Haskell: ``addLocalTxs mempool = mapM (addTx mempool AddTxForLocalClient)`` (API.hs:362-375).
    """
    return [mempool.add_tx(AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT, tx) for tx in txs]


# ---------------------------------------------------------------------------
# Timeouts
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MempoolTimeoutConfig:
    """Wall-clock limits on tx validation (seconds).

    * ``mempool_timeout_soft``: a tx that takes longer to validate is
      discarded instead of added.
    * ``mempool_timeout_hard``: a tx that takes longer makes ``add_tx`` raise
      :class:`ExnMempoolTimeout`, which disconnects the peer. If it is below
      the soft limit, the soft limit is irrelevant.
    * ``mempool_timeout_capacity``: the mempool is full once the cumulative
      validation time of its txs exceeds this; unlike the ``TxMeasure``
      components, one tx may overshoot it.

    cardano-node 11.2.4 always enables them (:data:`MEMPOOL_TIMEOUT_DEFAULTS`
    when the config sets none; setting only some is a config error,
    POM.hs:939-947; ``Run.hs:411-414`` always passes ``Just``).

    Haskell: ``data MempoolTimeoutConfig`` (API.hs:251-304).
    """

    mempool_timeout_soft: float
    mempool_timeout_hard: float
    mempool_timeout_capacity: float


#: ``(Nothing, Nothing, Nothing) -> pure (1, 1.5, 5)``: cardano-node's values
#: when ``config.json`` sets no ``MempoolTimeout*`` key (POM.hs:943-947).
#: m7.2.9 resolves the keys all-or-none and uses this when none is set.
MEMPOOL_TIMEOUT_DEFAULTS = MempoolTimeoutConfig(
    mempool_timeout_soft=1.0, mempool_timeout_hard=1.5, mempool_timeout_capacity=5.0
)


class ExnMempoolTimeout(Exception):
    """Raised by ``add_tx``/``test_try_add_tx`` when the hard timeout is exceeded.

    ``duration`` is the observed validation time in seconds; ``tx`` is the
    full ``GenTx`` that caused it. The caller (TxSubmission inbound)
    disconnects the peer.

    Haskell: ``data ExnMempoolTimeout = MkExnMempoolTimeout !DiffTime !(GenTx blk)``
    (API.hs:566-577).
    """

    def __init__(self, duration: float, tx: Any) -> None:
        super().__init__(duration, tx)
        self.duration = duration
        self.tx = tx


# ---------------------------------------------------------------------------
# Ledger state to forge on top of
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ForgeInKnownSlot[TickedLedgerState]:
    """The slot of the block is known (we are leader and forging).

    The caller has ticked the ledger to ``slot`` (``applyChainTick``);
    ``ticked`` carries the tick's diffs (``DiffMK``).

    Haskell: constructor ``ForgeInKnownSlot SlotNo (TickedLedgerState blk DiffMK)``
    (API.hs:401-406).
    """

    slot: int
    ticked: TickedLedgerState


@dataclass(frozen=True, slots=True)
class ForgeInUnknownSlot[LedgerState]:
    """The slot is not yet known: validate as if in the slot after the ledger tip.

    ``ledger_state`` is the unticked ``LedgerState blk EmptyMK``.

    Haskell: constructor ``ForgeInUnknownSlot (LedgerState blk EmptyMK)`` (API.hs:407-413).
    """

    ledger_state: LedgerState


#: ``data ForgeLedgerState blk``: the ledger state a block would be produced
#: against (API.hs:391-413).
type ForgeLedgerState = ForgeInKnownSlot[Any] | ForgeInUnknownSlot[Any]


# ---------------------------------------------------------------------------
# Measures
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DiffTimeMeasure:
    """How long a valid tx took to validate: finite seconds, or infinite.

    ``seconds is None`` is ``InfiniteDiffTimeMeasure``. Infinite is the
    greatest value; ``plus`` with it is infinite; ``min`` ignores it unless
    both are infinite.

    Haskell: ``data DiffTimeMeasure = FiniteDiffTimeMeasure !DiffTime | InfiniteDiffTimeMeasure``
    and its ``Ord`` and ``Measure`` instances (API.hs:531-562).
    """

    seconds: float | None

    @classmethod
    def finite(cls, seconds: float) -> DiffTimeMeasure:
        """``FiniteDiffTimeMeasure``."""
        return cls(seconds)

    @classmethod
    def infinite(cls) -> DiffTimeMeasure:
        """``InfiniteDiffTimeMeasure``."""
        return cls(None)

    @classmethod
    def zero(cls) -> DiffTimeMeasure:
        """``zero = FiniteDiffTimeMeasure 0`` (API.hs:547)."""
        return cls(0.0)

    def plus(self, other: DiffTimeMeasure) -> DiffTimeMeasure:
        """``plus``: infinite if either is (API.hs:548-552)."""
        if self.seconds is None or other.seconds is None:
            return DiffTimeMeasure(None)
        return DiffTimeMeasure(self.seconds + other.seconds)

    def min(self, other: DiffTimeMeasure) -> DiffTimeMeasure:
        """``min``: the finite one if only one is (API.hs:553-557)."""
        if self.seconds is None:
            return other
        if other.seconds is None:
            return self
        return DiffTimeMeasure(min(self.seconds, other.seconds))

    def max(self, other: DiffTimeMeasure) -> DiffTimeMeasure:
        """``max``: infinite if either is (API.hs:558-562)."""
        if self.seconds is None or other.seconds is None:
            return DiffTimeMeasure(None)
        return DiffTimeMeasure(max(self.seconds, other.seconds))

    def __lt__(self, other: DiffTimeMeasure) -> bool:
        """``compare``: infinite is greater than every finite value (API.hs:539-544)."""
        if self.seconds is None:
            return False
        if other.seconds is None:
            return True
        return self.seconds < other.seconds

    def __le__(self, other: DiffTimeMeasure) -> bool:
        return self == other or self < other


@dataclass(frozen=True, slots=True)
class MempoolMeasure[TxMeasureT: Measure]:
    """Everything measured per tx: block measure and validation time.

    The ``Measure`` operations are componentwise. ``zero`` needs the
    component type's zero, which a generic Python class cannot name, so it
    is ``MempoolMeasure(T.zero(), DiffTimeMeasure.zero())`` at the use site
    (API.hs:506). The byte-size and metrics accessors read
    ``mm_tx_measure`` (API.hs:520-529). The Leios field ``mmTxEbMeasure``
    (API.hs:474) is NEW (plan §7.2) and absent.

    Haskell: ``data MempoolMeasure blk = MempoolMeasure { mmTxMeasure, mmTxEbMeasure, mmDiffTime }``
    (API.hs:469-518).
    """

    mm_tx_measure: TxMeasureT
    mm_diff_time: DiffTimeMeasure

    def plus(self, other: MempoolMeasure) -> MempoolMeasure:
        """``plus = binopComponentwise plus`` (API.hs:507, 511-518)."""
        return MempoolMeasure(
            self.mm_tx_measure.plus(other.mm_tx_measure),
            self.mm_diff_time.plus(other.mm_diff_time),
        )

    def min(self, other: MempoolMeasure) -> MempoolMeasure:
        """``min = binopComponentwise min`` (API.hs:508)."""
        return MempoolMeasure(
            self.mm_tx_measure.min(other.mm_tx_measure),
            self.mm_diff_time.min(other.mm_diff_time),
        )

    def max(self, other: MempoolMeasure) -> MempoolMeasure:
        """``max = binopComponentwise max`` (API.hs:509)."""
        return MempoolMeasure(
            self.mm_tx_measure.max(other.mm_tx_measure),
            self.mm_diff_time.max(other.mm_diff_time),
        )

    def tx_measure_byte_size(self) -> ByteSize32:
        """``txMeasureByteSize = txMeasureByteSize . mmTxMeasure`` (API.hs:520-521)."""
        return self.mm_tx_measure.tx_measure_byte_size()

    def tx_measure_metric_tx_size_bytes(self) -> ByteSize32:
        """``txMeasureMetricTxSizeBytes . mmTxMeasure`` (API.hs:523-524)."""
        return self.mm_tx_measure.tx_measure_metric_tx_size_bytes()

    def tx_measure_metric_ex_units_memory(self) -> int:
        """``txMeasureMetricExUnitsMemory . mmTxMeasure`` (API.hs:525)."""
        return self.mm_tx_measure.tx_measure_metric_ex_units_memory()

    def tx_measure_metric_ex_units_steps(self) -> int:
        """``txMeasureMetricExUnitsSteps . mmTxMeasure`` (API.hs:526)."""
        return self.mm_tx_measure.tx_measure_metric_ex_units_steps()

    def tx_measure_metric_ref_scripts_size_bytes(self) -> ByteSize32:
        """``txMeasureMetricRefScriptsSizeBytes . mmTxMeasure`` (API.hs:528-529)."""
        return self.mm_tx_measure.tx_measure_metric_ref_scripts_size_bytes()


@dataclass(frozen=True, slots=True)
class MempoolSize:
    """The size of a mempool: number of txs and their summed byte size.

    ``ms_num_txs`` is a ``Word32``.

    Haskell: ``data MempoolSize = MempoolSize { msNumTxs :: !Word32, msNumBytes :: !ByteSize32 }``
    (Mempool/Capacity.hs:99-115).
    """

    ms_num_txs: int
    ms_num_bytes: ByteSize32

    def __post_init__(self) -> None:
        if not 0 <= self.ms_num_txs < _WORD32:
            raise ValueError(f"msNumTxs out of Word32 range: {self.ms_num_txs}")

    @classmethod
    def mempty(cls) -> MempoolSize:
        """``mempty = MempoolSize 0 (ByteSize32 0)`` (Mempool/Capacity.hs:112-114)."""
        return cls(0, ByteSize32(0))

    def plus(self, other: MempoolSize) -> MempoolSize:
        """``<>``: field-wise ``Word32`` sums, wrapping on overflow (Mempool/Capacity.hs:109-110)."""
        return MempoolSize(
            (self.ms_num_txs + other.ms_num_txs) % _WORD32,
            self.ms_num_bytes.plus(other.ms_num_bytes),
        )


@dataclass(frozen=True, slots=True)
class NoMempoolCapacityBytesOverride:
    """Capacity is 2x what one forging opportunity takes (changes with the pparams).

    Haskell: constructor ``NoMempoolCapacityBytesOverride`` (Mempool/Capacity.hs:41-45).
    """


@dataclass(frozen=True, slots=True)
class MempoolCapacityBytesOverride:
    """Capacity is the least multiple of the per-block capacity that is >= ``bytes``.

    Set by ``MempoolCapacityBytesOverride`` in ``config.json`` (m7.2.9).

    Haskell: constructor ``MempoolCapacityBytesOverride !ByteSize32``
    (Mempool/Capacity.hs:46-49).
    """

    bytes: ByteSize32


def mk_capacity_bytes_override(size: ByteSize32) -> MempoolCapacityBytesOverride:
    """``mkCapacityBytesOverride = MempoolCapacityBytesOverride`` (Mempool/Capacity.hs:51-55)."""
    return MempoolCapacityBytesOverride(size)


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------


class MempoolSnapshot[ValidatedGenTx, GenTxId, TxMeasureT](Protocol):
    """A pure snapshot of the mempool contents (oldest to newest).

    Ticket numbers are local to this mempool; ``snapshot_lookup_tx`` often
    returns ``None`` for a ticket from an earlier snapshot, because that tx
    has since been removed.

    Haskell: ``data MempoolSnapshot blk`` (API.hs:415-467). Value fields are
    properties, function fields are methods, in the record's order.
    """

    @property
    def snapshot_txs(self) -> list[tuple[ValidatedGenTx, TicketNo, TxMeasureT]]:
        """``snapshotTxs``: all txs with their ticket and measure (API.hs:433-435)."""
        ...

    def snapshot_txs_after(
        self, ticket: TicketNo
    ) -> list[tuple[ValidatedGenTx, TicketNo, TxMeasureT]]:
        """``snapshotTxsAfter``: the txs with a ticket greater than ``ticket`` (API.hs:436-439)."""
        ...

    def snapshot_partition(
        self, block_capacity: TxMeasureT
    ) -> tuple[list[ValidatedGenTx], MempoolMeasure]:
        """``snapshotPartition``: the txs for one forging opportunity, with their total.

        The longest prefix (oldest to newest) whose ``TxMeasure`` fits
        ``block_capacity``. Haskell's endorser-block capacity argument and
        endorser-block part are Leios, NEW (plan §7.2) and absent; this is
        Haskell's result for a zero endorser-block capacity, the only one
        its forge passes (NodeKernel/Forge.hs:477-489).

        Haskell: API.hs:440-452.
        """
        ...

    def snapshot_lookup_tx(self, ticket: TicketNo) -> ValidatedGenTx | None:
        """``snapshotLookupTx``: the tx with this ticket, if still present (API.hs:453-455)."""
        ...

    def snapshot_has_tx(self, txid: GenTxId) -> bool:
        """``snapshotHasTx``: whether a tx with this id is in the snapshot (API.hs:456-458)."""
        ...

    @property
    def snapshot_mempool_size(self) -> MempoolSize:
        """``snapshotMempoolSize`` (API.hs:459-460)."""
        ...

    @property
    def snapshot_slot_no(self) -> int:
        """``snapshotSlotNo``: the slot of the "virtual block" under construction (API.hs:461-462)."""
        ...

    @property
    def snapshot_state_hash(self) -> Any:
        """``snapshotStateHash``: ``ChainHash blk`` of the state the txs were applied to (API.hs:463-465)."""
        ...

    @property
    def snapshot_point(self) -> Any:
        """``snapshotPoint``: ``Point blk`` of that state (API.hs:466)."""
        ...


# ---------------------------------------------------------------------------
# The Mempool record
# ---------------------------------------------------------------------------


class Mempool[GenTx, GenTxId, ApplyTxErr, TickedLedgerState, LedgerTables, TxMeasureT](Protocol):
    """The mempool: a list of txs validated strictly in order from the ledger tip.

    Fairness: concurrent ``add_tx`` callers get a share proportional to their
    weight. The Haskell implementation uses two FIFOs; with N remote peers
    and M local clients each local client weighs 1/(M+1) and all remote peers
    together 1/(M+1).

    All methods are safe to call from any thread (vibe runs the forge, the
    N2N receive loop and the N2C serve loop on different threads).

    Haskell: ``data Mempool m blk`` (API.hs:65-249). Methods follow the
    record's field order.
    """

    def add_tx(self, on_behalf_of: AddTxOnBehalfOf, tx: GenTx) -> MempoolAddTxResult:
        """``addTx``: validate ``tx`` after all mempool txs and add it if valid.

        Blocks until the tx fits, even if it then turns out invalid. An
        already-included tx is rejected by the ledger (its inputs are spent),
        so duplicates need no separate error.

        Raises:
            ExnMempoolTimeout: validation exceeded the hard timeout.

        Haskell: API.hs:114-176.
        """
        ...

    def remove_txs_even_if_valid(self, txids: Sequence[GenTxId]) -> None:
        """``removeTxsEvenIfValid``: remove these txs (``NonEmpty``: ``txids`` must not be empty).

        Haskell: API.hs:177-178.
        """
        ...

    def get_snapshot(self, stm: Any) -> MempoolSnapshot:
        """``getSnapshot`` (``STM m``): the current contents; does not look at the ledger.

        ``stm`` is the caller's ``vibe.core.stm.Transaction`` (module docstring).

        Haskell: API.hs:179-183.
        """
        ...

    def get_snapshot_for(
        self,
        slot: int,
        ticked: TickedLedgerState,
        read_tables: Callable[[LedgerTables], LedgerTables],
    ) -> MempoolSnapshot:
        """``getSnapshotFor``: the contents revalidated against ``ticked``; mempool unchanged.

        ``ticked`` is the ledger ticked to ``slot`` with the tick's diffs
        (``DiffMK``); ``read_tables`` reads values (``ValuesMK``) for keys
        (``KeysMK``) at the unticked state. The forge calls this.

        Haskell: API.hs:184-200.
        """
        ...

    def get_capacity(self, stm: Any) -> TxMeasureT:
        """``getCapacity`` (``STM m``): the capacity; excludes the timeout capacity.

        Without an override it follows the ledger (2x a block's tx capacity);
        when it shrinks, no tx is removed, the mempool is just full.

        Haskell: API.hs:201-215.
        """
        ...

    def test_try_add_tx(
        self, duration: float, on_behalf_of: AddTxOnBehalfOf, tx: GenTx
    ) -> MempoolAddTxResult | None:
        """``testTryAddTx`` (tests only): ``add_tx`` that pretends validation took ``duration``.

        Returns ``None`` at once when the tx does not fit, instead of waiting.

        Haskell: API.hs:216-230.
        """
        ...

    def test_sync_with_ledger(self) -> MempoolSnapshot:
        """``testSyncWithLedger`` (tests only): revalidate against the ChainDB's ledger now.

        In the node, the sync watcher thread does this on every tip change
        (``Mempool/Init.hs``, m7.8.7).

        Haskell: API.hs:231-248.
        """
        ...
