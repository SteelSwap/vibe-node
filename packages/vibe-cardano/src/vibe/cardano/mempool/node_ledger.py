"""The node's mempool until the Cardano ledger lands: Cardano tx ids and sizes, failing closed (m7.8.7c).

The node opens the M7 mempool (:mod:`vibe.cardano.mempool.init`) with the
instances here. They are the Cardano block's (``CardanoBlock``, the hard-fork
block) where m7.8.7c can give them, and fail closed where it cannot:

* **``HasTxId`` and ``TxLimits.txWireSize`` are Haskell's.** A transaction is a
  ``vibe.cardano.network.txsubmission.cardano_codec.WireGenTx``, the
  hard-fork ``GenTx`` as the wire carries it, and its ``txId`` is the
  ``WireGenTxId`` decoded with it: the Blake2b-256 of the body's original
  bytes (``txIdTx``), equal to the ``GenTxId`` golden of every era
  (``tests/mempool/test_mempool_node_wiring.py``). ``txWireSize`` is the HFC
  instance (``HardFork/Combinator/Mempool.hs:314-326``: two bytes of ``NS``
  envelope) over the era's (``Shelley/Ledger/Mempool.hs:531-549``:
  ``wrapCBORinCBOROverhead`` of the serialized size; ``Byron/Ledger/
  Mempool.hs:150-157``: the ``MempoolPayload``'s bytes plus two), which is the
  length of the ``GenTx`` on the wire.
* **``LedgerSupportsMempool`` and the rest of ``TxLimits`` fail closed.**
  The Cardano ledger rules (``applyTx``, ``reapplyTx``, ``txMeasure``) are
  plan module M7.8.9. Until it lands :class:`FailClosedCardanoMempool`
  rejects every transaction in ``txMeasurePhase1`` (the first step of
  ``addTx``, Update.hs:209-217) with :class:`MempoolFailClosed`, and a sync invalidates
  every transaction (there are none). Nothing enters the mempool, so the
  node never relays or forges a transaction it has not validated: Elder's
  decision on VNODE-551, recorded in ``docs/specs/gaps/mempool.md`` ("the
  node's mempool rejects every transaction until M7.8.9").
* **The ledger interface is interim.** Haskell's ``getCurrentLedgerState``
  reads the LedgerDB tip (``chainDBLedgerInterface``, Mempool/Impl/Common.hs:248-263,
  passed by ``initNodeKernel``, NodeKernel.hs:499-506) and the sync watcher follows its tip point
  (Init.hs:64-84). The ChainDB's ledger interface is M7.8.9's too; the
  node's LedgerDB is still the legacy one, whose tip is not the Haskell
  LedgerDB tip. :class:`InterimNodeLedger` is a ``TVar`` that stays at
  ``Origin`` in the node (nothing writes it), so the mempool's slot is
  ``minimumPossibleSlotNo`` (0), not the slot after the tip
  (``docs/specs/gaps/mempool.md``, "the node's mempool does not follow the
  LedgerDB tip yet"; MEMP-3, RUN-M2). Tests drive the ``TVar`` to check the
  watcher.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Mempool`` (the
``CardanoBlock`` instances), ouroboros-consensus 88ae3dbc (5.5.0.0,
cardano-node 11.2.4).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    ByteSize32,
    Invalidated,
    ReapplyTxsResult,
    TxMeasure,
    WhetherToIntervene,
)
from vibe.cardano.consensus.shelley.mempool import (
    FIXED_BLOCK_BODY_OVERHEAD,
    MAX_REF_SCRIPT_SIZE_PER_BLOCK,
    AlonzoMeasure,
    ExUnitsNatural,
    RefScriptSize,
)
from vibe.cardano.mempool.api import (
    MEMPOOL_TIMEOUT_DEFAULTS,
    MempoolTimeoutConfig,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.init import MempoolImpl, open_mempool
from vibe.cardano.mempool.internal_state import LedgerInterface, MempoolLedgerDBView
from vibe.cardano.network.block import ORIGIN, PointOrOrigin
from vibe.cardano.network.txsubmission.cardano_codec import (
    WireGenTx,
    WireGenTxId,
    decode_wire_gentx,
)
from vibe.core.resource_registry import ResourceRegistry
from vibe.core.stm import Transaction, TVar

__haskell_module__ = "Ouroboros.Consensus.HardFork.Combinator.Mempool"

__all__ = [
    "FAIL_CLOSED",
    "CardanoTxSubmissionInstances",
    "FailClosedCardanoMempool",
    "InterimNodeLedger",
    "MempoolFailClosed",
    "NodeMempoolConfig",
    "NodeMempoolLedgerState",
    "TickedNodeMempoolLedgerState",
    "LOCAL_SUBMIT_THREAD_LABEL",
    "TX_MONITOR_THREAD_LABEL",
    "TxMonitorSession",
    "interim_capacity_unit",
    "open_node_mempool",
    "submit_local_tx",
    "tx_wire_size",
    "wire_gentx",
]

_BYRON = 0
_WORD32 = 1 << 32


# ---------------------------------------------------------------------------
# HasTxId, txWireSize, txForgetValidated
# ---------------------------------------------------------------------------


def _wrap_cbor_in_cbor_overhead(size: int) -> int:
    """``wrapCBORinCBOROverhead``: tag 24 (2 bytes), the byte-string head, the bytes (Shelley/Ledger/Mempool.hs:531-544)."""
    if size <= 0x17:
        head = 1
    elif size <= 0xFF:
        head = 2
    elif size <= 0xFFFF:
        head = 3
    else:
        head = 5
    return 2 + head + size


def tx_wire_size(tx: WireGenTx) -> int:
    """``txWireSize`` of a ``GenTx (CardanoBlock c)``: the size TxSubmission announces.

    HFC (HardFork/Combinator/Mempool.hs:314-326): the era's ``txWireSize``
    plus 2 (``nsToIndex <= 23``, true of every Cardano era). Shelley-based
    eras: ``wrapCBORinCBOROverhead (tx ^. wireSizeTxF)``, ``wireSizeTxF``
    being the length of the transaction's serialization (here the bytes the
    tx was decoded from). Byron (Byron/Ledger/Mempool.hs:150-157): the
    ``MempoolPayload``'s recovered bytes plus 2.
    """
    overhead = 2 if tx.era_index <= 23 else 3
    if tx.era_index == _BYRON:
        return overhead + len(tx.tx_bytes) + 2
    return overhead + _wrap_cbor_in_cbor_overhead(len(tx.tx_bytes))


class CardanoTxSubmissionInstances:
    """``txForgetValidated``, ``txId`` and ``txWireSize`` of ``CardanoBlock``.

    Implements ``vibe.cardano.mempool.tx_submission.TxSubmissionInstances``
    for the node's TxSubmission reader and writer (NodeKernel.hs:576-634).
    A validated tx is the ``WireGenTx`` itself: ``txForgetValidated`` is the
    identity (no tx is ever validated until M7.8.9).
    """

    def tx_forget_validated(self, vtx: WireGenTx) -> WireGenTx:
        """``txForgetValidated`` (SupportsMempool.hs:204)."""
        return vtx

    def tx_id(self, tx: WireGenTx) -> WireGenTxId:
        """``txId`` (SupportsMempool.hs:278-293): the ``GenTxId`` decoded with the tx."""
        return tx.tx_id

    def tx_wire_size(self, tx: WireGenTx) -> int:
        """``txWireSize`` (SupportsMempool.hs:399-400); see :func:`tx_wire_size`."""
        return tx_wire_size(tx)


def wire_gentx(era_index: int, tx_bytes: bytes) -> WireGenTx:
    """The ``GenTx`` a node-to-client client submits: era ``era_index``, the transaction's bytes.

    ``tx_bytes`` is the era's ``GenTx`` payload: a Shelley-based era's
    transaction, Byron's ``MempoolPayload`` (``[tag, payload]``).

    LocalTxSubmission carries the hard-fork ``GenTx`` (era index, then the
    tx as CBOR-in-CBOR); the legacy N2C server hands over the two parts, and
    this builds the ``WireGenTx`` with its id exactly as the node-to-node
    decoder does (``decode_wire_gentx`` of the re-wrapped bytes). Raises the
    decoder's error for bytes it cannot read as a transaction.
    """
    from vibe.cardano.network.node_to_client._cbor_codec import new_encoder, run_decoder
    from vibe.cardano.serialization.ns import encode_ns

    e = new_encoder()
    if era_index == _BYRON:
        e.encode_pre_encoded(tx_bytes)
    else:
        e.encode_tag(24)
        e.encode_bytes(tx_bytes)
    value, rest = run_decoder(decode_wire_gentx, encode_ns(era_index, e.result()))
    if rest:
        raise ValueError("trailing bytes after the GenTx")
    return value


# ---------------------------------------------------------------------------
# The fail-closed LedgerSupportsMempool and TxLimits
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MempoolFailClosed:
    """The ``ApplyTxErr`` of every transaction until the Cardano ledger rules land (M7.8.9; vibe-only).

    Not a Haskell error: Haskell's ``txMeasure``/``applyTx`` return the
    era's ``ApplyTxError`` for an invalid tx and accept a valid one. This
    rejects both (module docstring).
    """

    reason: str = "the ledger rules are not ported yet (M7.8.9): every transaction is rejected"


#: The one rejection (module docstring).
FAIL_CLOSED = MempoolFailClosed()


@dataclass(frozen=True, slots=True)
class NodeMempoolLedgerState:
    """The interim ``LedgerState (CardanoBlock c) EmptyMK``: its tip only (module docstring)."""

    tip: PointOrOrigin = ORIGIN


@dataclass(frozen=True, slots=True)
class TickedNodeMempoolLedgerState:
    """``Ticked (LedgerState blk)`` of :class:`NodeMempoolLedgerState` at ``slot``."""

    state: NodeMempoolLedgerState
    slot: int


@dataclass(frozen=True, slots=True)
class NodeMempoolConfig:
    """The interim ``LedgerConfig (CardanoBlock c)``: the capacity unit only.

    ``capacity_unit`` stands in for ``blockCapacityTxMeasure cfg st``, which
    reads the protocol parameters of the ticked ledger state
    (Shelley/Ledger/Mempool.hs:896, the Conway instance); the interim state
    has none (:func:`interim_capacity_unit`).
    """

    capacity_unit: TxMeasure


def interim_capacity_unit(protocol_params: Mapping[str, Any] | None) -> TxMeasure:
    """The Conway ``blockCapacityTxMeasure`` from the node's configured protocol parameters, or zero.

    ``TxMeasure (AlonzoMeasure (txsMaxBytes, maxBlockExUnits))
    (RefScriptSize maxRefScriptSizePerBlock)`` (Shelley/Ledger/Mempool.hs:
    414-424, 622-633, 739-753, 896) from ``maxBlockBodySize`` and
    ``maxBlockExecutionUnits`` (``memory``, ``steps``) when the config has
    them, the zero measure otherwise. Haskell reads them from the ledger
    state at the tip (MEMP-6, module docstring); the capacity only decides
    the LocalTxMonitor sizes here, as nothing is ever admitted.
    """
    pp = protocol_params or {}
    body = pp.get("maxBlockBodySize")
    if not isinstance(body, int) or body < 0:
        return TxMeasure(AlonzoMeasure.zero(), RefScriptSize.zero())
    ex = pp.get("maxBlockExecutionUnits") or {}
    mem = ex.get("memory", 0) if isinstance(ex, Mapping) else 0
    steps = ex.get("steps", 0) if isinstance(ex, Mapping) else 0
    if not isinstance(mem, int) or not isinstance(steps, int) or mem < 0 or steps < 0:
        mem = steps = 0
    return TxMeasure(
        AlonzoMeasure(
            ByteSize32((body - FIXED_BLOCK_BODY_OVERHEAD) % _WORD32), ExUnitsNatural(mem, steps)
        ),
        RefScriptSize(ByteSize32(MAX_REF_SCRIPT_SIZE_PER_BLOCK)),
    )


class FailClosedCardanoMempool(CardanoTxSubmissionInstances):
    """The ``vibe.cardano.mempool.internal_state.MempoolInstances`` the node opens its mempool with.

    ``HasTxId``, ``txWireSize`` and ``txForgetValidated`` are Cardano's
    (:class:`CardanoTxSubmissionInstances`). ``txMeasure`` rejects every tx
    with :data:`FAIL_CLOSED`, so ``addTx`` answers ``MempoolTxRejected`` at
    once and leaves the state alone (Update.hs:209-217); ``applyTx`` and the
    phase-2 measure reject too, should anything reach them. ``reapplyTxs``
    invalidates every tx. The ledger tables are empty: no tx reads any.
    ``minimumPossibleSlotNo`` is the HFC's, the first era's (Byron's,
    ``SlotNo 0``; HardFork/Combinator/Block.hs:242-244).
    """

    # -- LedgerSupportsMempool -----------------------------------------------

    def apply_tx(
        self, cfg: Any, wti: WhetherToIntervene, slot: int, tx: Any, st: Any
    ) -> tuple[Any, Any]:
        """``applyTx``: rejects (module docstring)."""
        raise ApplyTxErrException(FAIL_CLOSED)

    def reapply_txs(
        self, cfg: Any, slot: int, txs: Sequence[tuple[Any, Any, Any]], st: Any
    ) -> ReapplyTxsResult[Any, Any, Any, Any, Any, Any]:
        """``reapplyTxs``: every tx is invalidated."""
        return ReapplyTxsResult(tuple(Invalidated(vtx, FAIL_CLOSED) for vtx, _, _ in txs), (), st)

    def get_transaction_key_sets(self, tx: Any) -> frozenset[Any]:
        """``getTransactionKeySets``: no keys."""
        return frozenset()

    def prepend_mempool_diffs(self, st1: Any, st2: Any) -> Any:
        """``prependMempoolDiffs``: no tables, so the later state."""
        return st2

    def apply_mempool_diffs(self, values: Any, keys: Any, st: Any) -> Any:
        """``applyMempoolDiffs``: no tables."""
        return st

    def mk_mempool_apply_tx_error(self, st: Any, reason: str) -> Any | None:
        """``mkMempoolApplyTxError``: the soft-timeout error is the fail-closed one."""
        return MempoolFailClosed(reason)

    # -- TxLimits ------------------------------------------------------------

    def tx_measure_phase1(self, cfg: Any, st: Any, tx: Any) -> Any:
        """``txMeasure``'s phase 1: rejects (module docstring)."""
        raise ApplyTxErrException(FAIL_CLOSED)

    def tx_measure_phase2(self, cfg: Any, st: Any, tx: Any) -> Any:
        """``txMeasure``'s phase 2: rejects."""
        raise ApplyTxErrException(FAIL_CLOSED)

    def block_capacity_tx_measure(self, cfg: NodeMempoolConfig, st: Any) -> TxMeasure:
        """``blockCapacityTxMeasure``: the interim unit (:class:`NodeMempoolConfig`)."""
        return cfg.capacity_unit

    def tx_measure_zero(self) -> TxMeasure:
        """``Measure.zero :: TxMeasure (ShelleyBlock p ConwayEra)``."""
        return TxMeasure(AlonzoMeasure.zero(), RefScriptSize.zero())

    # -- HasTxId's Show, GetTip, IsLedger, BasicEnvelopeValidation -----------

    def show_tx_id(self, txid: WireGenTxId) -> str:
        """``show`` of a ``GenTxId``, in the soft-timeout text only (no tx gets that far)."""
        return f'"{txid.raw_hash.hex()}"'

    def get_tip(self, st: NodeMempoolLedgerState | TickedNodeMempoolLedgerState) -> PointOrOrigin:
        """``getTip``."""
        if isinstance(st, TickedNodeMempoolLedgerState):
            st = st.state
        return st.tip

    def apply_chain_tick(
        self, cfg: Any, slot: int, st: NodeMempoolLedgerState
    ) -> TickedNodeMempoolLedgerState:
        """``applyChainTick``: the state ticked to ``slot``."""
        return TickedNodeMempoolLedgerState(st, slot)

    def minimum_possible_slot_no(self) -> int:
        """``minimumPossibleSlotNo``: ``SlotNo 0`` (the first era's, Byron's)."""
        return 0

    # -- HasLedgerTables: there are none ------------------------------------

    def empty_keys(self) -> frozenset[Any]:
        return frozenset()

    def union_keys(self, a: frozenset[Any], b: frozenset[Any]) -> frozenset[Any]:
        return a | b

    def empty_values(self) -> dict[Any, Any]:
        return {}

    def union_values(self, a: Mapping[Any, Any], b: Mapping[Any, Any]) -> dict[Any, Any]:
        out = dict(b)
        out.update(a)
        return out

    def restrict_values(self, values: Mapping[Any, Any], keys: frozenset[Any]) -> dict[Any, Any]:
        return {k: v for k, v in values.items() if k in keys}

    def empty_diffs(self) -> dict[Any, Any]:
        return {}

    def raw_prepend_diffs(self, d1: Mapping[Any, Any], d2: Mapping[Any, Any]) -> dict[Any, Any]:
        out = dict(d1)
        out.update(d2)
        return out

    def project_ledger_tables(self, st: Any) -> dict[Any, Any]:
        return {}

    def with_ledger_tables(self, st: Any, tables: Any) -> Any:
        return st

    def forget_ledger_tables(self, st: Any) -> Any:
        return st


# ---------------------------------------------------------------------------
# The interim ledger interface
# ---------------------------------------------------------------------------


class _NoTablesForker:
    """A ``ReadOnlyForker`` over a state without tables: reads nothing, closes nothing."""

    def roforker_close(self) -> None:
        return None

    def roforker_read_tables(self, keys: Any) -> dict[Any, Any]:
        return {}


class InterimNodeLedger:
    """The node mempool's ``LedgerInterface`` until M7.8.9 (module docstring).

    ``var`` is a ``vibe.core.stm.TVar`` of a :class:`NodeMempoolLedgerState`.
    :attr:`interface` reads it (``getCurrentLedgerState``) with a forker
    that has no tables to read.
    """

    __slots__ = ("var",)

    def __init__(self, state: NodeMempoolLedgerState | None = None) -> None:
        self.var = TVar(NodeMempoolLedgerState() if state is None else state)

    @property
    def interface(self) -> LedgerInterface:
        """``LedgerInterface { getCurrentLedgerState }`` (Common.hs:230-245)."""
        var = self.var

        def get_current_ledger_state(tx: Transaction) -> MempoolLedgerDBView:
            return MempoolLedgerDBView(tx.read(var), _NoTablesForker)

        return LedgerInterface(get_current_ledger_state)


def open_node_mempool(
    registry: ResourceRegistry,
    protocol_params: Mapping[str, Any] | None = None,
    *,
    ledger: InterimNodeLedger | None = None,
    timeout_config: MempoolTimeoutConfig = MEMPOOL_TIMEOUT_DEFAULTS,
    tracer: Callable[[Any], None] = lambda _ev: None,
) -> tuple[MempoolImpl, InterimNodeLedger]:
    """``openMempool`` for the node: the fail-closed Cardano mempool and its sync watcher in ``registry``.

    Haskell: ``initNodeKernel``'s ``openMempool registry (chainDBLedgerInterface
    chainDB) (configLedger cfg) mempoolCapacityOverride
    mempoolTimeoutConfig (TraceMempool tracer)``
    (NodeKernel.hs:499-506; Init.hs:31-50): the watcher is a
    ``forkLinkedWatcher`` of the node's registry, so its failure takes the
    node down. The capacity override and the timeouts are the defaults
    (``NoMempoolCapacityBytesOverride``, :data:`MEMPOOL_TIMEOUT_DEFAULTS`):
    the node's configuration reader does not pass its values on yet.
    """
    node_ledger = InterimNodeLedger() if ledger is None else ledger
    mempool = open_mempool(
        FailClosedCardanoMempool(),
        registry,
        node_ledger.interface,
        NodeMempoolConfig(interim_capacity_unit(protocol_params)),
        NoMempoolCapacityBytesOverride(),
        timeout_config,
        tracer,
    )
    return mempool, node_ledger


# ---------------------------------------------------------------------------
# The node-to-client servers' view of the mempool
# ---------------------------------------------------------------------------

#: The label of the thread a local submission runs its ``addTx`` in.
LOCAL_SUBMIT_THREAD_LABEL = "LocalTxSubmission.addLocalTxs"

#: The label of the thread a LocalTxMonitor acquire waits in, when it must.
TX_MONITOR_THREAD_LABEL = "LocalTxMonitor.acquire"


def _reject_reason(text: str) -> bytes:
    """The ``MsgRejectTx`` reason the pre-M7 LocalTxSubmission server sends: a CBOR text.

    Not Haskell's: ``MsgRejectTx`` carries ``encodeNodeToClient`` of the
    ``ApplyTxErr`` (ouroboros-consensus ``MiniProtocol/LocalTxSubmission/
    Server.hs:33-36`` and the N2C codec), which is the LocalTxSubmission
    port's (m7.8.10) once the ledger errors exist (M7.8.9).
    """
    from vibe.cardano.serialization import legacy_cbor

    return legacy_cbor.dumps(text)


async def submit_local_tx(
    mempool: Any, registry: ResourceRegistry, era_index: int, tx_bytes: bytes
) -> bytes | None:
    """``localTxSubmissionServer``'s ``recvMsgSubmitTx``: add on behalf of a local client.

    Haskell (``MiniProtocol/LocalTxSubmission/Server.hs:30-36``): ``addLocalTxs
    mempool [tx]``; ``MempoolTxAdded`` is ``SubmitSuccess``,
    ``MempoolTxRejected _ err`` is ``SubmitFail err``. Returns ``None`` to
    accept, the reason bytes to reject. The add blocks (the FIFO, a full
    mempool), so it runs in a thread of ``registry``
    (``vibe.cardano.mempool.tx_submission.call_in_registry_thread``). A tx
    that does not decode is rejected here; in Haskell the codec fails and the
    connection ends (the LocalTxSubmission codec is m7.8.10's).
    """
    from vibe.cardano.mempool.api import MempoolTxAdded, add_local_txs
    from vibe.cardano.mempool.tx_submission import call_in_registry_thread

    try:
        gtx = wire_gentx(era_index, tx_bytes)
    except Exception as exc:  # noqa: BLE001 - any decoder failure rejects
        return _reject_reason(f"the transaction does not decode: {exc}")
    (result,) = await call_in_registry_thread(
        registry, LOCAL_SUBMIT_THREAD_LABEL, lambda: add_local_txs(mempool, [gtx])
    )
    if isinstance(result, MempoolTxAdded):
        return None
    err = result.err
    return _reject_reason(err.reason if isinstance(err, MempoolFailClosed) else repr(err))


class TxMonitorSession:
    """One LocalTxMonitor connection's acquired snapshot: ``localTxMonitorServer`` (m7.8.7c).

    Haskell: ``Ouroboros.Consensus.MiniProtocol.LocalTxMonitor.Server``
    (``MiniProtocol/LocalTxMonitor/Server.hs:20-100``). :meth:`acquire` is
    ``recvMsgAcquire``: capacity and snapshot read in one ``atomically``
    (here :func:`vibe.cardano.mempool.tx_submission.atomically_off_loop`,
    waiting in a thread of ``registry`` while a writer holds the state); the
    slot sent is ``snapshotSlotNo``. :meth:`next_tx` walks the acquired
    snapshot's ``snapshotTxs``; :meth:`has_tx` is ``snapshotHasTx`` of the
    acquired snapshot; :meth:`sizes` is ``snapshotMempoolSize`` and the
    capacity's byte size. The callbacks of the pre-M7 server
    (``vibe.cardano.network.local_txmonitor_protocol``), whose codec and
    state machine are the LocalTxMonitor port's (m7.8.11). With no mempool
    (``None``: tests of the server alone) it is an empty mempool at slot 0.
    """

    __slots__ = ("_capacity", "_mempool", "_registry", "_snapshot", "_txs")

    def __init__(self, mempool: Any, registry: ResourceRegistry) -> None:
        self._mempool = mempool
        self._registry = registry
        self._capacity: Any = None
        self._snapshot: Any = None
        self._txs: list[Any] = []

    async def acquire(self) -> int:
        """``recvMsgAcquire``: ``atomically ((,) <$> getCapacity <*> getSnapshot)``; the slot is ``snapshotSlotNo``."""
        from vibe.cardano.mempool.tx_submission import atomically_off_loop

        mempool = self._mempool
        if mempool is None:
            return 0

        def read(tx: Any) -> tuple[Any, Any]:
            return mempool.get_capacity(tx), mempool.get_snapshot(tx)

        self._capacity, self._snapshot = await atomically_off_loop(
            self._registry, TX_MONITOR_THREAD_LABEL, read
        )
        self._txs = [vtx for vtx, _tno, _msr in self._snapshot.snapshot_txs]
        return self._snapshot.snapshot_slot_no

    async def next_tx(self) -> tuple[int, bytes] | None:
        """``recvMsgNextTx``: the next tx of the acquired snapshot, as ``(era index, tx bytes)``."""
        if not self._txs:
            return None
        tx = self._txs.pop(0)
        return tx.era_index, tx.tx_bytes

    async def has_tx(self, raw_tx_id: bytes) -> bool:
        """``recvMsgHasTx``: ``snapshotHasTx`` of the acquired snapshot.

        The pre-M7 codec hands over the txid hash only; a ``GenTxId``'s
        equality ignores its era (``WireGenTxId``), so any era will do.
        """
        if self._snapshot is None:
            return False
        return self._snapshot.snapshot_has_tx(WireGenTxId(0, raw_tx_id))

    async def sizes(self) -> tuple[int, int, int]:
        """``recvMsgGetSizes``: ``(numberOfTxs, sizeInBytes, capacityInBytes)`` of the acquired snapshot."""
        if self._snapshot is None:
            return (0, 0, 0)
        size = self._snapshot.snapshot_mempool_size
        return (
            size.ms_num_txs,
            size.ms_num_bytes.un_byte_size32,
            self._capacity.tx_measure_byte_size().un_byte_size32,
        )
