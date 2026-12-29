"""A fixed-tip ledger and stand-in Cardano mempool instances, for mempool consumer tests (M7.8.9).

Owner: m7.8.9 (the node mempool over the ChainDB). The node's mempool is
:func:`vibe.cardano.mempool.node_ledger.open_node_mempool` over
``chain_db_ledger_interface`` and ``CardanoMempoolInstances``; its verdicts are
checked against Haskell elsewhere (the tx differentials,
``tests/conformance/differential/tx/test_cardano_mempool.py``, and the
LocalTxSubmission session on the ported ChainDB). The consumers of a mempool
(TxSubmission's reader and writer, LocalTxMonitor's sizes and snapshots,
LocalTxSubmission's framing, the N2C listener) need a real ``MempoolImpl``
whose ledger they can steer without a ledger state:

* :class:`FixedTipLedger` is a ``LedgerInterface`` (Mempool/Impl/Common.hs:230-245)
  over a ``TVar`` of a :class:`FixedTipLedgerState`, a tip and nothing else; its
  forker reads no tables;
* :class:`StandInCardanoMempoolInstances` are ``CardanoBlock``'s ``HasTxId``,
  ``txWireSize`` and ``txForgetValidated`` (``CardanoTxSubmissionInstances``) with
  a ledger that either refuses every tx with
  :class:`~vibe.cardano.mempool.node_ledger.MempoolFailClosed` (so N2C sends no
  reply) or accepts every tx, measured by its wire size; the capacity unit is
  :class:`StandInMempoolConfig`'s.

**A test that uses these never counts as verified against Haskell.** Unlike the
contract fakes, this module imports the mempool implementation's types (the
generic ``LedgerInterface`` and the Cardano ``HasTxId``), as ``era_ledger.py``
imports the Shelley ledger types.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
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
from vibe.cardano.mempool.internal_state import LedgerInterface, MempoolLedgerDBView
from vibe.cardano.mempool.node_ledger import (
    CardanoTxSubmissionInstances,
    MempoolFailClosed,
    tx_wire_size,
)
from vibe.cardano.network.block import ORIGIN, PointOrOrigin
from vibe.cardano.serialization.gentx import GenTxId
from vibe.core.stm import Transaction, TVar

__all__ = [
    "STAND_IN_REFUSAL",
    "FixedTipLedger",
    "FixedTipLedgerState",
    "StandInCardanoMempoolInstances",
    "StandInMempoolConfig",
    "TickedFixedTipLedgerState",
    "capacity_unit_of_protocol_params",
    "open_stand_in_mempool",
]

_WORD32 = 1 << 32

#: The stand-in ledger's refusal: a per-transaction ``MempoolFailClosed``, so the
#: N2C encoder sends no reply for it.
STAND_IN_REFUSAL = MempoolFailClosed("stand-in test ledger: every transaction is refused")


@dataclass(frozen=True, slots=True)
class FixedTipLedgerState:
    """A ledger state that is its tip only."""

    tip: PointOrOrigin = ORIGIN


@dataclass(frozen=True, slots=True)
class TickedFixedTipLedgerState:
    """``Ticked`` :class:`FixedTipLedgerState` at ``slot``."""

    state: FixedTipLedgerState
    slot: int


@dataclass(frozen=True, slots=True)
class StandInMempoolConfig:
    """The stand-in ``LedgerConfig``: ``blockCapacityTxMeasure``'s value, fixed."""

    capacity_unit: TxMeasure


def capacity_unit_of_protocol_params(protocol_params: Mapping[str, Any] | None) -> TxMeasure:
    """The Conway ``blockCapacityTxMeasure`` of genesis-style protocol parameters, or zero.

    ``TxMeasure (AlonzoMeasure (txsMaxBytes, maxBlockExUnits)) (RefScriptSize
    maxRefScriptSizePerBlock)`` (Shelley/Ledger/Mempool.hs:414-424, 622-633,
    739-753, 896) from ``maxBlockBodySize`` and ``maxBlockExecutionUnits``
    (``memory``, ``steps``); the zero measure when there are none.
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


class _NoTablesForker:
    """A ``ReadOnlyForker`` over a state without tables: reads nothing, closes nothing."""

    def roforker_close(self) -> None:
        return None

    def roforker_read_tables(self, keys: Any) -> dict[Any, Any]:
        return {}


class FixedTipLedger:
    """A ``LedgerInterface`` whose LedgerDB tip a test sets (module docstring).

    ``var`` is a ``vibe.core.stm.TVar`` of a :class:`FixedTipLedgerState`; writing
    it moves the tip, and the mempool's sync watcher follows.
    """

    __slots__ = ("var",)

    def __init__(self, state: FixedTipLedgerState | None = None) -> None:
        self.var = TVar(FixedTipLedgerState() if state is None else state)

    @property
    def interface(self) -> LedgerInterface:
        """``LedgerInterface { getCurrentLedgerState }`` (Common.hs:230-245)."""
        var = self.var

        def get_current_ledger_state(tx: Transaction) -> MempoolLedgerDBView:
            return MempoolLedgerDBView(tx.read(var), _NoTablesForker)

        return LedgerInterface(get_current_ledger_state)


class StandInCardanoMempoolInstances(CardanoTxSubmissionInstances):
    """``MempoolInstances`` for :class:`FixedTipLedger` (module docstring).

    ``accept=False`` refuses every tx in ``txMeasurePhase1`` (the first step of
    ``addTx``, Update.hs:209-217) with :data:`STAND_IN_REFUSAL`; ``accept=True``
    admits every tx, measured by its ``txWireSize``. ``minimumPossibleSlotNo`` is
    the HFC's, ``SlotNo 0`` (HardFork/Combinator/Block.hs:242-244).
    """

    def __init__(self, *, accept: bool = False) -> None:
        self.accept = accept

    # -- LedgerSupportsMempool -----------------------------------------------

    def apply_tx(
        self, cfg: Any, wti: WhetherToIntervene, slot: int, tx: Any, st: Any
    ) -> tuple[Any, Any]:
        if not self.accept:
            raise ApplyTxErrException(STAND_IN_REFUSAL)
        return st, tx

    def reapply_txs(
        self, cfg: Any, slot: int, txs: Sequence[tuple[Any, Any, Any]], st: Any
    ) -> ReapplyTxsResult[Any, Any, Any, Any, Any, Any]:
        if self.accept:
            return ReapplyTxsResult((), tuple(txs), st)
        return ReapplyTxsResult(
            tuple(Invalidated(vtx, STAND_IN_REFUSAL) for vtx, _, _ in txs), (), st
        )

    def get_transaction_key_sets(self, tx: Any) -> frozenset[Any]:
        return frozenset()

    def prepend_mempool_diffs(self, st1: Any, st2: Any) -> Any:
        return st2

    def apply_mempool_diffs(self, values: Any, keys: Any, st: Any) -> Any:
        return st

    def mk_mempool_apply_tx_error(self, st: Any, reason: str) -> Any | None:
        return MempoolFailClosed(reason)

    # -- TxLimits ------------------------------------------------------------

    def tx_measure_phase1(self, cfg: Any, st: Any, tx: Any) -> Any:
        if not self.accept:
            raise ApplyTxErrException(STAND_IN_REFUSAL)
        return AlonzoMeasure(ByteSize32(tx_wire_size(tx)), ExUnitsNatural(0, 0))

    def tx_measure_phase2(self, cfg: Any, st: Any, tx: Any) -> Any:
        if not self.accept:
            raise ApplyTxErrException(STAND_IN_REFUSAL)
        return RefScriptSize.zero()

    def block_capacity_tx_measure(self, cfg: StandInMempoolConfig, st: Any) -> TxMeasure:
        return cfg.capacity_unit

    def tx_measure_zero(self) -> TxMeasure:
        return TxMeasure(AlonzoMeasure.zero(), RefScriptSize.zero())

    # -- HasTxId's Show, GetTip, IsLedger ------------------------------------

    def show_tx_id(self, txid: GenTxId) -> str:
        return f'"{bytes(txid.tx_id).hex()}"'

    def get_tip(self, st: FixedTipLedgerState | TickedFixedTipLedgerState) -> PointOrOrigin:
        if isinstance(st, TickedFixedTipLedgerState):
            st = st.state
        return st.tip

    def apply_chain_tick(
        self, cfg: Any, slot: int, st: FixedTipLedgerState
    ) -> TickedFixedTipLedgerState:
        return TickedFixedTipLedgerState(st, slot)

    def minimum_possible_slot_no(self) -> int:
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


def open_stand_in_mempool(
    registry: Any,
    *,
    accept: bool = False,
    ledger: FixedTipLedger | None = None,
    capacity_unit: TxMeasure | None = None,
    tracer: Any = lambda _ev: None,
) -> tuple[Any, FixedTipLedger]:
    """``openMempool`` (with its linked sync watcher) over the stand-ins; returns it and its ledger."""
    from vibe.cardano.mempool.api import MEMPOOL_TIMEOUT_DEFAULTS, NoMempoolCapacityBytesOverride
    from vibe.cardano.mempool.init import open_mempool

    led = FixedTipLedger() if ledger is None else ledger
    unit = capacity_unit_of_protocol_params(None) if capacity_unit is None else capacity_unit
    mp = open_mempool(
        StandInCardanoMempoolInstances(accept=accept),
        registry,
        led.interface,
        StandInMempoolConfig(unit),
        NoMempoolCapacityBytesOverride(),
        MEMPOOL_TIMEOUT_DEFAULTS,
        tracer,
    )
    return mp, led
