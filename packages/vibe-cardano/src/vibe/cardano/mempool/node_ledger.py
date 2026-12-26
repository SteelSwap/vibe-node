"""The node's mempool: the Cardano instances (m7.8.9d) and the interim fail-closed ones (m7.8.7c).

:class:`CardanoMempoolInstances` (m7.8.9d) holds the ``MempoolInstances`` of
``CardanoBlock``, the hard-fork block. It combines the HFC ``LedgerSupportsMempool``
and ``TxLimits`` (m7.8.9c, over m7.8.9b's era entries), the HFC tick, ``GetTip``,
``minimumPossibleSlotNo`` and the UTxO ledger tables.
:func:`open_node_mempool` opens the mempool over them when it is given a
``LedgerInterface`` and the HFC ``LedgerConfig``. A transaction the ledger cannot
judge yet (a Plutus script before m7.4.9b, a pre-Conway, Byron or Dijkstra ledger)
is refused per transaction with :class:`MempoolFailClosed`. It is never accepted
and never given a made-up error; over N2C it gets no reply
(:class:`MempoolFailClosedNoReply`).

The node's run still opens the interim mempool, until the C2 cutover (M7.6.9):

* **``HasTxId`` and ``TxLimits.txWireSize`` are Haskell's.** A transaction is a
  ``vibe.cardano.serialization.gentx.GenTx``, the hard-fork ``GenTx`` (m7.8.7d):
  the era's ledger transaction, decoded in full.
  - Its ``txId`` is ``gentx_id``: the ``NS`` of the TxId of the body's original
    bytes (``txIdTx``; HardFork/Combinator/Mempool.hs:567-575,
    Shelley/Ledger/Mempool.hs:255-256).
  - ``txWireSize`` is the HFC instance (HardFork/Combinator/Mempool.hs:314-326),
    which is the length of the ``GenTx`` Haskell writes.
  - Since m7.8.9d both are the HFC module's functions, so there is one definition.
* **``LedgerSupportsMempool`` and the rest of ``TxLimits`` fail closed.**
  :class:`FailClosedCardanoMempool` rejects every transaction in
  ``txMeasurePhase1`` (the first step of ``addTx``, Update.hs:209-217) with
  :class:`MempoolFailClosed`. This is Elder's decision on VNODE-551, recorded in
  ``docs/specs/gaps/mempool.md`` ("the M7 mempool fails closed in the node until
  the C2 swap, and per tx for unported rules").
* **The ledger interface is interim.** :class:`InterimNodeLedger` is a ``TVar``
  that stays at ``Origin`` in the node, so the mempool's slot is
  ``minimumPossibleSlotNo`` (0). At the cutover the node passes
  :func:`vibe.cardano.mempool.internal_state.chain_db_ledger_interface` (m7.8.7e)
  over the M7 ChainDB to :func:`open_node_mempool`, with the HFC ``LedgerConfig``.
  The cutover manifest (``tests/storage/chain_db/c2_cutover_manifest.toml``) lists
  the interim symbols that it deletes.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Mempool`` (the
``CardanoBlock`` instances), ouroboros-consensus 88ae3dbc (5.5.0.0,
cardano-node 11.2.4).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import UnsupportedEra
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
    MempoolCapacityBytesOverride,
    MempoolTimeoutConfig,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.init import MempoolImpl, open_mempool
from vibe.cardano.mempool.internal_state import (
    REAL_CLOCK,
    LedgerInterface,
    MempoolClock,
    MempoolLedgerDBView,
)
from vibe.cardano.network.block import ORIGIN, PointOrOrigin
from vibe.cardano.serialization.gentx import GenTx, GenTxId
from vibe.core.resource_registry import ResourceRegistry
from vibe.core.stm import Transaction, TVar

__haskell_module__ = "Ouroboros.Consensus.HardFork.Combinator.Mempool"

__all__ = [
    "CARDANO_MEMPOOL_INSTANCES",
    "FAIL_CLOSED",
    "CardanoMempoolInstances",
    "CardanoTxSubmissionInstances",
    "FailClosedCardanoMempool",
    "InterimNodeLedger",
    "MempoolFailClosed",
    "NodeMempoolConfig",
    "NodeMempoolLedgerState",
    "TickedNodeMempoolLedgerState",
    "MempoolFailClosedNoReply",
    "encode_node_apply_tx_err",
    "interim_capacity_unit",
    "node_codec_local_tx_submission",
    "open_node_mempool",
    "tx_wire_size",
]

_BYRON = 0
_WORD32 = 1 << 32


# ---------------------------------------------------------------------------
# HasTxId, txWireSize, txForgetValidated
# ---------------------------------------------------------------------------


def tx_wire_size(tx: GenTx) -> int:
    """``txWireSize`` of a ``GenTx (CardanoBlock c)``: the size TxSubmission announces.

    HFC (HardFork/Combinator/Mempool.hs:314-326): the era's ``txWireSize``
    plus 2 (``nsToIndex <= 23``, true of every Cardano era; 3 otherwise).
    Shelley-based eras (Shelley/Ledger/Mempool.hs:531-549, the Conway instance
    :896): ``wrapCBORinCBOROverhead (tx ^. wireSizeTxF)``, ``wireSizeTxF``
    being the length of the transaction's re-encoding, not of the bytes it was
    decoded from. Byron (Byron/Ledger/Mempool.hs:150-157): the
    ``MempoolPayload``'s recovered bytes plus 2, the length of the stored
    ``[tag, payload]`` encoding. Since m7.8.9d this is the HFC instance's own
    :func:`vibe.cardano.consensus.hardfork.combinator.mempool.tx_wire_size`
    (one definition, m7.8.7d's Byron arm folded into it).
    """
    from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

    return hfm.tx_wire_size(tx)


class CardanoTxSubmissionInstances:
    """``txForgetValidated``, ``txId`` and ``txWireSize`` of ``CardanoBlock``.

    Implements ``vibe.cardano.mempool.tx_submission.TxSubmissionInstances``
    for the node's TxSubmission reader and writer (NodeKernel.hs:576-634).
    The elements are ``gentx.GenTx`` and ``gentx.GenTxId`` (m7.8.7d); the
    reader's and writer's methods and shapes are unchanged. A validated tx is
    the ``GenTx`` itself: ``txForgetValidated`` is the identity (no tx is ever
    validated until M7.8.9).
    """

    def tx_forget_validated(self, vtx: GenTx) -> GenTx:
        """``txForgetValidated`` (SupportsMempool.hs:204)."""
        return vtx

    def tx_id(self, tx: GenTx) -> GenTxId:
        """``txId`` (SupportsMempool.hs:278-293; HFC Mempool.hs:567-573): the HFC instance's
        (:func:`vibe.cardano.consensus.hardfork.combinator.mempool.tx_id`, which is
        :func:`~vibe.cardano.serialization.gentx.gentx_id`).
        """
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        return hfm.tx_id(tx)

    def tx_wire_size(self, tx: GenTx) -> int:
        """``txWireSize`` (SupportsMempool.hs:399-400); see :func:`tx_wire_size`."""
        return tx_wire_size(tx)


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

    def show_tx_id(self, txid: GenTxId) -> str:
        """``show`` of a ``GenTxId``, in the soft-timeout text only (no tx gets that far)."""
        return f'"{bytes(txid.tx_id).hex()}"'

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
# The Cardano mempool instances (m7.8.9d)
# ---------------------------------------------------------------------------


def _per_era(st: Any) -> Any:
    """The telescope of a hard fork ledger state, ticked or not."""
    return st.per_era if hasattr(st, "per_era") else st


def _era_instance(st: Any) -> Any:
    """The current era's ``LedgerSupportsMempool`` entry of ``st`` (m7.8.9c's table)."""
    from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

    return hfm.era_ledger_supports_mempool(len(_per_era(st).past))


def _with_current_state(st: Any, era_state: Any) -> Any:
    """``st`` with its current era's state replaced (``TransitionInfo``, past eras and
    ``currentStart`` kept): vibe's tables are the era's, so the HFC ``HasLedgerTables``
    (``injectLedgerTables``/``ejectLedgerTables``) is the current era's
    (``docs/specs/gaps/storage.md``, "Values carry no era").
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import TickedHardForkLedgerState
    from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState

    tele = _per_era(st)
    new = HardForkState(tele.past, Current(tele.current.current_start, era_state))
    if isinstance(st, TickedHardForkLedgerState):
        return TickedHardForkLedgerState(st.transition, new)
    return new


def _cardano_apply_tx_err(err: Any) -> Any:
    """The ``ApplyTxErr`` the mempool keeps: the HFC error, with an era's
    :class:`MempoolFailClosed` taken out of its ``HardForkApplyTxErrFromEra``, so the
    per-transaction refusal stays visible to :func:`encode_node_apply_tx_err` and never
    gets an era's encoding.
    """
    from vibe.cardano.consensus.hardfork.combinator.mempool import HardForkApplyTxErrFromEra

    if isinstance(err, HardForkApplyTxErrFromEra) and isinstance(err.error, MempoolFailClosed):
        return err.error
    return err


class CardanoMempoolInstances(CardanoTxSubmissionInstances):
    """The ``vibe.cardano.mempool.internal_state.MempoolInstances`` of ``CardanoBlock`` (m7.8.9d).

    The class instances the generic mempool resolves from the hard fork block type in
    Haskell, as one object:

    * ``LedgerSupportsMempool`` and ``TxLimits``: the HFC instance of m7.8.9c
      (:mod:`vibe.cardano.consensus.hardfork.combinator.mempool`,
      HardFork/Combinator/Mempool.hs:120-465), which runs ``matchTx`` and dispatches to
      m7.8.9b's era entries (``ConwayLedgerSupportsMempool``; Shelley to Babbage fail
      closed, DEFER-LOW). Its ``HardForkApplyTxErr`` is raised as
      ``ApplyTxErrException`` for the generic mempool. A transaction the era cannot
      judge (a Plutus script before m7.4.9b, a pre-Conway, Byron or Dijkstra ledger)
      is refused per transaction with :class:`MempoolFailClosed`, never accepted and
      never given a made-up error;
    * ``HasTxId``/``txWireSize``/``txForgetValidated``: the HFC's ``txId`` (m7.8.7d's
      ``gentx_id``), ``txWireSize`` and ``txForgetValidated`` (a
      ``HardForkValidatedGenTx`` back to its ``GenTx``);
    * ``IsLedger``'s ``applyChainTick``: the HFC tick
      (:func:`vibe.cardano.consensus.hardfork.combinator.ledger.apply_chain_tick`,
      HardFork/Combinator/Ledger.hs:165-209) with ``OmitLedgerEvents``, as
      ``tickLedgerState`` calls it (Mempool/Impl/Common.hs:338-358). The era tick is
      the era ledger's (M7.4.25 registers Conway's ``ShelleyBlock`` instance);
    * ``GetTip``: the current era's tip (HardFork/Combinator/Ledger.hs:136-140, the
      ticked state's ``untickedShelleyLedgerTip``);
    * ``minimumPossibleSlotNo``: the first era's, ``SlotNo 0``
      (HardFork/Combinator/Block.hs:242-244);
    * ``HasLedgerTables``: the UTxO table of the current era's state (``TxIn`` keys,
      ``CompactTxOut`` values, ``Insert``/``Delete`` diffs), through the era entry.

    ``cfg`` is the HFC ``LedgerConfig``
    (:func:`vibe.cardano.consensus.hardfork.cardano.node.cardano_ledger_config`).
    """

    # -- LedgerSupportsMempool -----------------------------------------------

    def apply_tx(self, cfg: Any, wti: WhetherToIntervene, slot: int, tx: Any, st: Any) -> Any:
        """``applyTx`` of the hard fork block (HFC Mempool.hs:127, 477-557)."""
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        try:
            return hfm.apply_tx(cfg, wti, slot, tx, st)
        except hfm.HardForkApplyTxErr as e:
            raise ApplyTxErrException(_cardano_apply_tx_err(e)) from e
        except (NotImplementedError, UnsupportedEra) as e:
            raise ApplyTxErrException(_fail_closed_era(e)) from e

    def reapply_txs(
        self, cfg: Any, slot: int, txs: Sequence[tuple[Any, Any, Any]], st: Any
    ) -> ReapplyTxsResult[Any, Any, Any, Any, Any, Any]:
        """``reapplyTxs`` of the hard fork block (HFC Mempool.hs:132-222)."""
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        r = hfm.reapply_txs(cfg, slot, txs, st)
        return ReapplyTxsResult(
            tuple(
                Invalidated(x.get_invalidated, _cardano_apply_tx_err(x.get_reason))
                for x in r.invalidated_txs
            ),
            r.validated_txs,
            r.resulting_state,
        )

    def tx_forget_validated(self, vtx: Any) -> GenTx:
        """``txForgetValidated`` (HFC Mempool.hs:224-229)."""
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        return hfm.tx_forget_validated(vtx)

    def get_transaction_key_sets(self, tx: GenTx) -> Any:
        """``getTransactionKeySets`` (HFC Mempool.hs:231-240)."""
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        return hfm.get_transaction_key_sets(tx)

    def prepend_mempool_diffs(self, st1: Any, st2: Any) -> Any:
        """``prependMempoolDiffs`` (HFC Mempool.hs:249-269)."""
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        return hfm.prepend_mempool_diffs(st1, st2)

    def apply_mempool_diffs(self, values: Any, keys: Any, st: Any) -> Any:
        """``applyMempoolDiffs`` (HFC Mempool.hs:278-294)."""
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        return hfm.apply_mempool_diffs(values, keys, st)

    def mk_mempool_apply_tx_error(self, st: Any, reason: str) -> Any | None:
        """``mkMempoolApplyTxError`` (HFC Mempool.hs:296-305): Conway's ``ConwayMempoolFailure``."""
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        return hfm.mk_mempool_apply_tx_error(st, reason)

    # -- TxLimits ------------------------------------------------------------

    def _measure(self, phase: int, cfg: Any, st: Any, tx: Any) -> Any:
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        measure = hfm.tx_measure_phase1 if phase == 1 else hfm.tx_measure_phase2
        try:
            return measure(cfg, st, tx)
        except hfm.HardForkApplyTxErr as e:
            raise ApplyTxErrException(_cardano_apply_tx_err(e)) from e
        except (NotImplementedError, UnsupportedEra) as e:
            raise ApplyTxErrException(_fail_closed_era(e)) from e

    def tx_measure_phase1(self, cfg: Any, st: Any, tx: Any) -> Any:
        """``txMeasurePhase1`` (HFC Mempool.hs:357-395); ``st`` has no values (``EmptyMK``)."""
        return self._measure(1, cfg, st, tx)

    def tx_measure_phase2(self, cfg: Any, st: Any, tx: Any) -> Any:
        """``txMeasurePhase2`` (HFC Mempool.hs:397-435); ``st`` has the tx's values."""
        return self._measure(2, cfg, st, tx)

    def block_capacity_tx_measure(self, cfg: Any, st: Any) -> TxMeasure:
        """``blockCapacityTxMeasure`` of the ticked ledger (HFC Mempool.hs:328-355; Conway
        :896): ``maxBlockBodySize - 1024``, ``maxBlockExUnits`` and the 1 MiB reference-script
        budget of the ticked protocol parameters (MEMP-6).
        """
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        return hfm.block_capacity_tx_measure(cfg, st)

    def tx_measure_zero(self) -> TxMeasure:
        """``Measure.zero :: TxMeasure (CardanoBlock c)``: ``AlonzoMeasure`` and ``RefScriptSize``
        (``HardForkTxMeasure``, ouroboros-consensus-cardano Cardano/CanHardFork.hs:135-136).
        """
        return TxMeasure(AlonzoMeasure.zero(), RefScriptSize.zero())

    # -- HasTxId's Show, GetTip, IsLedger, BasicEnvelopeValidation -----------

    def show_tx_id(self, txid: GenTxId) -> str:
        """Derived ``show`` of ``HardForkGenTxId`` (HFC Mempool.hs:559-562) over the ``NS``
        (``LiftNS``, Lifting.hs:86-91) of ``WrapGenTxId`` and the Shelley ``condense``
        (Shelley/Ledger/Mempool.hs:302-312). Text only: it appears in the soft-timeout
        error (Update.hs:283).
        """
        inner = (
            f"WrapGenTxId {{unwrapGenTxId = txid: TxId {{unTxId = SafeHash "
            f'"{bytes(txid.tx_id).hex()}"}}}}'
        )
        ns = f"Z ({inner})"
        for _ in range(txid.era_index):
            ns = f"S ({ns})"
        return f"HardForkGenTxId {{getHardForkGenTxId = {ns}}}"

    def get_tip(self, st: Any) -> PointOrOrigin:
        """``getTip`` of a hard fork ledger state, ticked or not (HFC Ledger.hs:136-140)."""
        from vibe.cardano.network.block import Point
        from vibe.cardano.storage.ledger_db.ext_ledger import hard_fork_get_tip

        if hasattr(st, "per_era"):
            cur = st.per_era.current.current_state
            tip = getattr(cur, "unticked_shelley_ledger_tip", None)
            if tip is None:
                return ORIGIN
            return Point(tip.shelley_tip_slot_no, tip.shelley_tip_hash)
        return hard_fork_get_tip(st)

    def apply_chain_tick(self, cfg: Any, slot: int, st: Any) -> Any:
        """``applyChainTick OmitLedgerEvents cfg slot st`` (HFC Ledger.hs:165-209)."""
        from vibe.cardano.consensus.hardfork.combinator.ledger import apply_chain_tick
        from vibe.cardano.consensus.ledger.extended import ComputeLedgerEvents

        return apply_chain_tick(ComputeLedgerEvents.OmitLedgerEvents, cfg, slot, st).lr_result

    def minimum_possible_slot_no(self) -> int:
        """``minimumPossibleSlotNo``: ``SlotNo 0`` (the first era's, Byron's)."""
        return 0

    # -- HasLedgerTables: the current era's UTxO table -----------------------

    def project_ledger_tables(self, st: Any) -> Any:
        """``projectLedgerTables``: the current era's table (``{}`` for ``EmptyMK``)."""
        return _era_instance(st).project_ledger_tables(_per_era(st).current.current_state)

    def with_ledger_tables(self, st: Any, tables: Any) -> Any:
        """``withLedgerTables``: the current era's state with ``tables``."""
        cur = _per_era(st).current.current_state
        return _with_current_state(st, _era_instance(st).with_ledger_tables(cur, tables))

    def forget_ledger_tables(self, st: Any) -> Any:
        """``forgetLedgerTables``: the current era's state with ``EmptyMK``."""
        cur = _per_era(st).current.current_state
        return _with_current_state(st, _era_instance(st).forget_ledger_tables(cur))

    def empty_keys(self) -> frozenset[Any]:
        return frozenset()

    def union_keys(self, a: frozenset[Any], b: frozenset[Any]) -> frozenset[Any]:
        return a | b

    def empty_values(self) -> dict[Any, Any]:
        return {}

    def union_values(self, a: Mapping[Any, Any], b: Mapping[Any, Any]) -> dict[Any, Any]:
        """``ltliftA2 unionValues``: left-biased (Tables/Utils.hs:332-337)."""
        out = dict(b)
        out.update(a)
        return out

    def restrict_values(self, values: Mapping[Any, Any], keys: frozenset[Any]) -> dict[Any, Any]:
        return {k: v for k, v in values.items() if k in keys}

    def empty_diffs(self) -> dict[Any, Any]:
        return {}

    def raw_prepend_diffs(self, d1: Mapping[Any, Any], d2: Mapping[Any, Any]) -> dict[Any, Any]:
        """``rawPrependDiffs``: ``d1 <> d2`` (Tables/Utils.hs:129-136)."""
        from vibe.cardano.storage.ledger_db.diff import diff_append

        return diff_append(d1, d2)


def _fail_closed_era(e: Exception) -> MempoolFailClosed:
    """An era the mempool cannot judge yet (Byron, Dijkstra, or a ledger rule that is not
    ported): the transaction is refused per transaction, with no verdict.
    """
    owner = str(e) or type(e).__name__
    return MempoolFailClosed(
        f"the ledger cannot judge this transaction yet ({owner}): refused without a verdict"
    )


#: The instances (they hold no state).
CARDANO_MEMPOOL_INSTANCES = CardanoMempoolInstances()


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
    ledger: LedgerInterface | Mapping[str, Any] | None = None,
    cfg: Any = None,
    *,
    interim_ledger: InterimNodeLedger | None = None,
    capacity_override: NoMempoolCapacityBytesOverride
    | MempoolCapacityBytesOverride = NoMempoolCapacityBytesOverride(),
    timeout_config: MempoolTimeoutConfig = MEMPOOL_TIMEOUT_DEFAULTS,
    tracer: Callable[[Any], None] = lambda _ev: None,
    clock: MempoolClock = REAL_CLOCK,
) -> tuple[MempoolImpl, Any]:
    """``openMempool`` for the node: the Cardano mempool and its sync watcher in ``registry``.

    Haskell: ``initNodeKernel``'s ``openMempool registry (chainDBLedgerInterface
    chainDB) (configLedger cfg) mempoolCapacityOverride mempoolTimeoutConfig
    (TraceMempool tracer)`` (NodeKernel.hs:499-506; Init.hs:31-50): the watcher is a
    ``forkLinkedWatcher`` of the node's registry, so its failure takes the node down.

    * ``ledger`` a ``LedgerInterface`` (m7.8.9d): the mempool over
      :class:`CardanoMempoolInstances` with the HFC ``LedgerConfig`` ``cfg``; its
      capacity is ``blockCapacityTxMeasure`` of the ticked ledger (MEMP-6). The C2
      cutover (M7.6.9) passes ``chain_db_ledger_interface(<M7 ChainDB>)`` here
      (``c2_cutover_manifest.toml``). Returns ``(mempool, ledger)``.
    * Otherwise ``ledger`` is the node configuration's protocol parameters (the
      interim call the node's run makes until the cutover): the fail-closed mempool
      over an :class:`InterimNodeLedger` (``interim_ledger``, or a new one at
      ``Origin``) with :func:`interim_capacity_unit`. Returns ``(mempool, interim
      ledger)``. Deleted at the cutover with the other interim symbols.

    The capacity override and the timeouts default to Haskell's defaults
    (``NoMempoolCapacityBytesOverride``, :data:`MEMPOOL_TIMEOUT_DEFAULTS`): the node's
    configuration reader does not pass its values on yet.
    """
    if isinstance(ledger, LedgerInterface):
        if cfg is None:
            raise TypeError("open_node_mempool over a LedgerInterface needs the HFC LedgerConfig")
        mempool = open_mempool(
            CARDANO_MEMPOOL_INSTANCES,
            registry,
            ledger,
            cfg,
            capacity_override,
            timeout_config,
            tracer,
            clock,
        )
        return mempool, ledger
    node_ledger = InterimNodeLedger() if interim_ledger is None else interim_ledger
    mempool = open_mempool(
        FailClosedCardanoMempool(),
        registry,
        node_ledger.interface,
        NodeMempoolConfig(interim_capacity_unit(ledger)),
        capacity_override,
        timeout_config,
        tracer,
        clock,
    )
    return mempool, node_ledger


# ---------------------------------------------------------------------------
# LocalTxSubmission: the fail-closed refusal never goes on the wire
# ---------------------------------------------------------------------------


class MempoolFailClosedNoReply(Exception):
    """The LocalTxSubmission run ends with no reply: the mempool refused a tx with :class:`MempoolFailClosed` (vibe-only).

    Haskell answers a submitted ``GenTx`` with ``MsgAcceptTx`` or with
    ``MsgRejectTx`` of the era's ``ApplyTxError``
    (``MiniProtocol/LocalTxSubmission/Server.hs:30-36``). The node cannot state
    either for a tx its fail-closed mempool refused: it has not run the ledger
    rules. So the reject encoder of :func:`node_codec_local_tx_submission`
    raises this instead of encoding, the run ends with nothing written, and the
    mux closes the connection (``network-mux Mux.hs:614-621``), as it does on a
    ``GenTx`` that does not decode. No vibe-only reject bytes ever reach a
    client. Recorded in ``docs/specs/gaps/mempool.md`` ("the node's mempool
    rejects every transaction until M7.8.9"; VNODE-551, VNODE-573).

    M7.8.9 deletes this class together with :class:`FailClosedCardanoMempool`.
    """


def encode_node_apply_tx_err(version: Any) -> Callable[[Any], bytes]:
    """The node's ``MsgRejectTx`` payload encoder at the block's node-to-client ``version``.

    ``encodeNodeToClient`` of the ``HardForkApplyTxErr`` (``dispatchEncoderErr``,
    SerialiseNodeToClient.hs:380-388) for every error but the vibe-only
    :class:`MempoolFailClosed`, which raises :class:`MempoolFailClosedNoReply`.
    """
    from vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client import (
        encode_hard_fork_apply_tx_err,
    )

    def encode(err: Any) -> bytes:
        err = _cardano_apply_tx_err(err)
        if isinstance(err, MempoolFailClosed):
            raise MempoolFailClosedNoReply(err.reason)
        return encode_hard_fork_apply_tx_err(err, version)

    return encode


def node_codec_local_tx_submission(version: Any = None) -> Any:
    """The codec the node runs LocalTxSubmission with: ``cTxSubmissionCodec`` (NodeToClient.hs:209-213).

    ``default_codec_local_tx_submission`` at ``version`` (default
    ``CardanoNodeToClientVersion19``, the version of ``NodeToClientV_23``)
    with the production ``GenTx`` codec (:mod:`vibe.cardano.serialization.gentx`,
    plan module m7.1.13) and :func:`encode_node_apply_tx_err`: a 63-byte
    signature is a decode failure, never a mempool rejection.
    """
    from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
        CARDANO_NODE_TO_CLIENT_VERSION_19,
    )
    from vibe.cardano.consensus.miniprotocol.local_tx_submission.codec import (
        default_codec_local_tx_submission,
    )

    v = CARDANO_NODE_TO_CLIENT_VERSION_19 if version is None else version
    return default_codec_local_tx_submission(v, encode_apply_tx_err=encode_node_apply_tx_err(v))
