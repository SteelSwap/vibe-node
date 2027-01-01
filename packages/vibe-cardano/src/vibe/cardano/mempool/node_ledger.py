"""The node's mempool: ``CardanoBlock``'s mempool instances and ``openMempool`` over the ChainDB.

:class:`CardanoMempoolInstances` (m7.8.9d) holds the ``MempoolInstances`` of
``CardanoBlock``, the hard-fork block. It combines the HFC ``LedgerSupportsMempool``
and ``TxLimits`` (m7.8.9c, over m7.8.9b's era entries), the HFC tick, ``GetTip``,
``minimumPossibleSlotNo`` and the UTxO ledger tables.

:func:`open_node_mempool` is ``initNodeKernel``'s ``openMempool registry
(chainDBLedgerInterface chainDB) (configLedger cfg) mempoolCapacityOverride
mempoolTimeoutConfig (TraceMempool tracer)`` (ouroboros-consensus-diffusion
Ouroboros/Consensus/NodeKernel.hs:499-506). Since the C2 cutover (M7.8.9) the node's
run passes :func:`vibe.cardano.mempool.internal_state.chain_db_ledger_interface` over
the ported ChainDB (M7.6.9d), so every transaction is judged by the Conway rules on
the LedgerDB tip, ticked to the next slot, and revalidated on every tip change by the
mempool's sync watcher (Mempool/Init.hs:54-82).

* **``HasTxId`` and ``txWireSize`` are Haskell's.** A transaction is a
  ``vibe.cardano.serialization.gentx.GenTx``, the hard-fork ``GenTx`` (m7.8.7d):
  the era's ledger transaction, decoded in full. Its ``txId`` is the HFC
  ``txId`` (HardFork/Combinator/Mempool.hs:567-575, Shelley/Ledger/Mempool.hs:255-256)
  and ``txWireSize`` the HFC instance (HardFork/Combinator/Mempool.hs:314-326).
* **A transaction the ledger cannot judge yet is refused per transaction.** A Byron,
  pre-Conway or Dijkstra transaction or ledger state, or a rule that is not ported,
  gets :class:`MempoolFailClosed`: never accepted, never given a made-up error, and
  over N2C no reply (:class:`MempoolFailClosedNoReply`). This is the per-transaction
  part of Elder's VNODE-551 decision (``docs/specs/gaps/mempool.md``).
* **A tip in an era the ledger cannot tick keeps the mempool open.** Haskell's
  mempool opens and syncs in every era. vibe's Byron and Shelley-to-Babbage ticks
  are not ported (DEFER-LOW), so at such a tip (a fresh database's genesis state on
  preview, preprod or mainnet) :meth:`CardanoMempoolInstances.apply_chain_tick`
  returns :class:`UnjudgedEraTickedState` instead of raising (a tick that lands in
  Conway still raises), and the linked sync watcher does not take the node down
  (``docs/specs/gaps/mempool.md``, "a tip in an era vibe cannot tick").

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Mempool`` (the
``CardanoBlock`` instances), ouroboros-consensus 88ae3dbc (5.5.0.0,
cardano-node 11.2.4).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, UnsupportedEra
from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    ByteSize32,
    Invalidated,
    ReapplyTxsResult,
    TxMeasure,
    WhetherToIntervene,
)
from vibe.cardano.consensus.shelley.mempool import (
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
)
from vibe.cardano.network.block import ORIGIN, PointOrOrigin
from vibe.cardano.serialization.gentx import GenTx, GenTxId
from vibe.core.resource_registry import ResourceRegistry

__haskell_module__ = "Ouroboros.Consensus.HardFork.Combinator.Mempool"

__all__ = [
    "CARDANO_MEMPOOL_INSTANCES",
    "CardanoMempoolInstances",
    "CardanoTxSubmissionInstances",
    "MempoolFailClosed",
    "MempoolFailClosedNoReply",
    "UnjudgedEraTickedState",
    "encode_node_apply_tx_err",
    "node_codec_local_tx_submission",
    "open_node_mempool",
    "tx_wire_size",
]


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
    The elements are ``gentx.GenTx`` and ``gentx.GenTxId`` (m7.8.7d). This is
    the part of :class:`CardanoMempoolInstances` that needs no ledger: the
    node's TxSubmission reader and writer take the mempool's own instances
    (``mp_env_instances``), whose ``txForgetValidated`` turns a
    ``HardForkValidatedGenTx`` back into its ``GenTx``. Here a validated tx
    is taken to be the ``GenTx`` itself, for codecs and tests that hold
    unvalidated ``GenTx`` values only.
    """

    def tx_forget_validated(self, vtx: GenTx) -> GenTx:
        """``txForgetValidated`` (SupportsMempool.hs:204) of a ``GenTx``: the tx itself."""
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
# The per-transaction refusal
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MempoolFailClosed:
    """The ``ApplyTxErr`` of a transaction the ledger cannot judge yet (vibe-only).

    Not a Haskell error: Haskell's ``txMeasure``/``applyTx`` return the
    era's ``ApplyTxError`` for an invalid tx and accept a valid one. vibe
    refuses a Byron, pre-Conway or Dijkstra transaction, a transaction at a
    tip in such an era, or one that reaches a rule that is not ported, with
    this, and sends no reply for it over N2C (module docstring).
    """

    reason: str


@dataclass(frozen=True, slots=True)
class UnjudgedEraTickedState:
    """The mempool's ticked ledger state at a tip vibe cannot tick (vibe-only; module docstring).

    Haskell ticks every era (``applyChainTick``, HardFork/Combinator/Ledger.hs:165-209).
    vibe's Byron and Shelley-to-Babbage era ledgers are not ported (DEFER-LOW), so
    :meth:`CardanoMempoolInstances.apply_chain_tick` returns this for an unticked
    ``state`` whose tick lands in an era before Conway and raises. Every transaction is
    then refused with ``reason``, every mempool transaction is invalidated on a sync,
    and the capacity is the smallest one ``computeMempoolCapacity`` takes. ``get_tip`` is the unticked
    state's tip, so the sync watcher still sees the tip move.
    """

    state: Any
    slot: int
    reason: MempoolFailClosed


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

        if isinstance(st, UnjudgedEraTickedState):
            raise ApplyTxErrException(st.reason)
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

        if isinstance(st, UnjudgedEraTickedState):
            return ReapplyTxsResult(
                tuple(Invalidated(vtx, st.reason) for vtx, _, _ in txs), (), st
            )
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

        if isinstance(st2, UnjudgedEraTickedState):
            return st2
        return hfm.prepend_mempool_diffs(st1, st2)

    def apply_mempool_diffs(self, values: Any, keys: Any, st: Any) -> Any:
        """``applyMempoolDiffs`` (HFC Mempool.hs:278-294)."""
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        if isinstance(st, UnjudgedEraTickedState):
            return st
        return hfm.apply_mempool_diffs(values, keys, st)

    def mk_mempool_apply_tx_error(self, st: Any, reason: str) -> Any | None:
        """``mkMempoolApplyTxError`` (HFC Mempool.hs:296-305): Conway's ``ConwayMempoolFailure``."""
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        if isinstance(st, UnjudgedEraTickedState):
            return st.reason
        return hfm.mk_mempool_apply_tx_error(st, reason)

    # -- TxLimits ------------------------------------------------------------

    def _measure(self, phase: int, cfg: Any, st: Any, tx: Any) -> Any:
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        if isinstance(st, UnjudgedEraTickedState):
            raise ApplyTxErrException(st.reason)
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

        At an :class:`UnjudgedEraTickedState` (vibe-only) it is one byte, no execution
        units and no reference-script bytes: the smallest unit
        ``computeMempoolCapacity`` divides an override by (Capacity.hs:79-87). Nothing
        is admitted there, so only LocalTxMonitor's capacity shows it.
        """
        from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

        if isinstance(st, UnjudgedEraTickedState):
            return TxMeasure(
                AlonzoMeasure(ByteSize32(1), ExUnitsNatural.zero()), RefScriptSize.zero()
            )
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

        if isinstance(st, UnjudgedEraTickedState):
            return self.get_tip(st.state)
        if hasattr(st, "per_era"):
            cur = st.per_era.current.current_state
            tip = getattr(cur, "unticked_shelley_ledger_tip", None)
            if tip is None:
                return ORIGIN
            return Point(tip.shelley_tip_slot_no, tip.shelley_tip_hash)
        return hard_fork_get_tip(st)

    def apply_chain_tick(self, cfg: Any, slot: int, st: Any) -> Any:
        """``applyChainTick OmitLedgerEvents cfg slot st`` (HFC Ledger.hs:165-209).

        A tick that lands in an era before Conway and raises (a Byron or
        Shelley-to-Babbage ledger, DEFER-LOW) gives an :class:`UnjudgedEraTickedState`
        instead (vibe-only, module docstring). The guard is decided by the era the tick
        lands in, not the tip's: a tick into Conway (a Conway tip, or a Babbage tip
        whose next slot is past the Babbage/Conway boundary) that raises still raises,
        the Babbage-to-Conway translation included, as Haskell's would fail the sync
        watcher. Only a pre-Conway era's own transition, translation or tick is
        covered.
        """
        from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
        from vibe.cardano.consensus.ledger.extended import ComputeLedgerEvents

        def tick() -> Any:
            return hfl.apply_chain_tick(
                ComputeLedgerEvents.OmitLedgerEvents, cfg, slot, st
            ).lr_result

        if len(_per_era(st).past) >= CardanoEra.CONWAY:
            return tick()
        try:
            into = _ticked_era_index(cfg, slot, st)
        except _IntoConwayFailed as e:
            raise e.cause from None
        except (NotImplementedError, UnsupportedEra) as e:
            return UnjudgedEraTickedState(st, slot, _fail_closed_era(e))
        if into >= CardanoEra.CONWAY:
            return tick()
        try:
            return tick()
        except (NotImplementedError, UnsupportedEra) as e:
            return UnjudgedEraTickedState(st, slot, _fail_closed_era(e))

    def minimum_possible_slot_no(self) -> int:
        """``minimumPossibleSlotNo``: ``SlotNo 0`` (the first era's, Byron's)."""
        return 0

    # -- HasLedgerTables: the current era's UTxO table -----------------------

    def project_ledger_tables(self, st: Any) -> Any:
        """``projectLedgerTables``: the current era's table (``{}`` for ``EmptyMK``)."""
        if isinstance(st, UnjudgedEraTickedState):
            return {}
        return _era_instance(st).project_ledger_tables(_per_era(st).current.current_state)

    def with_ledger_tables(self, st: Any, tables: Any) -> Any:
        """``withLedgerTables``: the current era's state with ``tables``."""
        if isinstance(st, UnjudgedEraTickedState):
            return st
        cur = _per_era(st).current.current_state
        return _with_current_state(st, _era_instance(st).with_ledger_tables(cur, tables))

    def forget_ledger_tables(self, st: Any) -> Any:
        """``forgetLedgerTables``: the current era's state with ``EmptyMK``."""
        if isinstance(st, UnjudgedEraTickedState):
            return st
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


class _IntoConwayFailed(Exception):
    """The Babbage-to-Conway translation raised while the tick crossed into Conway."""

    def __init__(self, cause: BaseException) -> None:
        super().__init__(str(cause))
        self.cause = cause


def _ticked_era_index(cfg: Any, slot: int, st: Any) -> int:
    """The era index ``applyChainTick cfg slot st`` ticks in: that of ``extendToSlot cfg slot st``
    (State.hs:187-337), the first step of the HFC tick (HFC Ledger.hs:168-209).

    Used by :meth:`CardanoMempoolInstances.apply_chain_tick` for a pre-Conway tip only.
    The Babbage-to-Conway translation is wrapped so that its failure is told apart
    (:class:`_IntoConwayFailed`) from a pre-Conway era's own transition or translation.
    """
    from vibe.cardano.consensus.hardfork.combinator.state import (
        Translate,
        extend_to_slot,
        ledger_translations,
    )

    table = list(ledger_translations(cfg))
    babbage = CardanoEra.BABBAGE
    if len(table) > babbage:
        into_conway = table[babbage].translate_with

        def translate(epoch: int, state: Any) -> Any:
            try:
                return into_conway(epoch, state)
            except (NotImplementedError, UnsupportedEra) as e:
                raise _IntoConwayFailed(e) from e

        table[babbage] = Translate(translate)
    return len(extend_to_slot(cfg, slot, st, table).past)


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
# openMempool for the node
# ---------------------------------------------------------------------------


def open_node_mempool(
    registry: ResourceRegistry,
    ledger: LedgerInterface,
    cfg: Any,
    *,
    capacity_override: NoMempoolCapacityBytesOverride
    | MempoolCapacityBytesOverride = NoMempoolCapacityBytesOverride(),
    timeout_config: MempoolTimeoutConfig = MEMPOOL_TIMEOUT_DEFAULTS,
    tracer: Callable[[Any], None] = lambda _ev: None,
    clock: MempoolClock = REAL_CLOCK,
) -> MempoolImpl:
    """``openMempool`` for the node: the Cardano mempool and its sync watcher in ``registry``.

    Haskell: ``initNodeKernel``'s ``openMempool registry (chainDBLedgerInterface
    chainDB) (configLedger cfg) mempoolCapacityOverride mempoolTimeoutConfig
    (TraceMempool tracer)`` (ouroboros-consensus-diffusion
    Ouroboros/Consensus/NodeKernel.hs:499-506; Mempool/Init.hs:33-50): the watcher is a
    ``forkLinkedWatcher`` of the node's registry, so its failure takes the node down.

    ``ledger`` is the ``LedgerInterface`` (the node passes
    ``chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES, chain_db)``) and ``cfg``
    the HFC ``LedgerConfig`` (``configLedger``, ``TopLevelConfig.ledger``). The mempool
    runs over :data:`CARDANO_MEMPOOL_INSTANCES`; its capacity is
    ``blockCapacityTxMeasure`` of the ticked ledger (MEMP-6) under
    ``capacity_override`` (``srnMaybeMempoolCapacityOverride``, Node.hs:1182-1185;
    cardano-node Run.hs:525), and ``timeout_config`` is ``rnMempoolTimeoutConfig``
    (Run.hs:411-414). Both default to Haskell's defaults.
    """
    if not isinstance(ledger, LedgerInterface):
        raise TypeError(f"open_node_mempool needs a LedgerInterface, not {type(ledger).__name__}")
    if cfg is None:
        raise TypeError("open_node_mempool needs the HFC LedgerConfig")
    return open_mempool(
        CARDANO_MEMPOOL_INSTANCES,
        registry,
        ledger,
        cfg,
        capacity_override,
        timeout_config,
        tracer,
        clock,
    )


# ---------------------------------------------------------------------------
# LocalTxSubmission: the per-transaction refusal never goes on the wire
# ---------------------------------------------------------------------------


class MempoolFailClosedNoReply(Exception):
    """The LocalTxSubmission run ends with no reply: the mempool refused a tx with :class:`MempoolFailClosed` (vibe-only).

    Haskell answers a submitted ``GenTx`` with ``MsgAcceptTx`` or with
    ``MsgRejectTx`` of the era's ``ApplyTxError``
    (``MiniProtocol/LocalTxSubmission/Server.hs:30-36``). The node cannot state
    either for a tx the ledger cannot judge yet (:class:`MempoolFailClosed`): it
    has not run the era's rules. So the reject encoder of
    :func:`node_codec_local_tx_submission` raises this instead of encoding, the
    run ends with nothing written, and the mux closes the connection
    (``network-mux Mux.hs:614-621``), as it does on a ``GenTx`` that does not
    decode. No vibe-only reject bytes ever reach a client. Every other refusal
    is sent as Haskell's ``MsgRejectTx``. Recorded in
    ``docs/specs/gaps/mempool.md`` and ``docs/specs/gaps/miniprotocols_n2c.md``
    (VNODE-551, VNODE-573).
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
