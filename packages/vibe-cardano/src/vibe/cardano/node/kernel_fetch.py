"""The node kernel's block-fetch wiring: the registries, the chain-sync handles, the
block-fetch interface, and the ``NodeKernel.blockFetchLogic`` thread.

Haskell: ``Ouroboros.Consensus.NodeKernel`` (ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel.hs``,
NK below):

* the block-fetch part of ``initInternalState`` (NK:463-532):
  :func:`init_block_fetch_kernel`;
* ``forkLinkedThread registry "NodeKernel.blockFetchLogic"`` (NK:372-381):
  :func:`start_block_fetch_logic`;
* ``getFetchClientRegistry``, ``getKeepAliveRegistry``, ``getChainSyncHandles``,
  ``getChainDB`` (NK:154-196): the fields of :class:`BlockFetchKernel`;
* ``stdBfcSaltIO`` (``Node.hs:1042-1043``): :func:`new_bfc_salt`;
* the Cardano instantiation of ``initInternalState``'s block-fetch part
  (``CardanoBlock``'s ``blockFetchSize``, chain order and punishment):
  :func:`init_cardano_block_fetch_kernel` and :func:`cardano_chain_comparison`.

m7.7.12b built this as a library: the per-peer initiator apps
(:mod:`vibe.cardano.node.n2n_apps`) read it, and the tests run it end to end
over the real ChainSel. Since the m7.7.12c cutover the node builds it with
:func:`init_cardano_block_fetch_kernel` and starts the decision loop with
:func:`start_block_fetch_logic`; m7.8.18 then folds :class:`BlockFetchKernel`
into the node-kernel record (:mod:`vibe.cardano.node.kernel_api`), so the
names are Haskell's.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    BlockFetchChainDbView,
    BlockFetchConsensusInterfaceImpl,
    DiffusionPipeliningSupport,
    PipeliningPunishment,
    PraosChainComparison,
    default_chain_db_view,
    estimate_block_size,
    mk_block_fetch_consensus_interface,
    read_fetch_mode_default,
)
from vibe.cardano.network.block import ORIGIN, BlockNo, Origin, WithOrigin
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainComparison,
    FetchMode,
    LedgerStateJudgement,
)
from vibe.cardano.network.blockfetch_client_registry import (
    FetchClientRegistry,
    new_fetch_client_registry,
)
from vibe.cardano.network.blockfetch_logic import (
    BlockFetchConfiguration,
    block_fetch_logic,
    default_block_fetch_configuration,
)
from vibe.cardano.network.chainsync_client import HeaderChecks
from vibe.cardano.network.chainsync_client_state import (
    ChainSyncClientHandleCollection,
    new_chain_sync_client_handle_collection,
)
from vibe.cardano.network.connection_id import peer_hash_with_salt
from vibe.cardano.network.keepalive_registry import KeepAliveRegistry, new_keep_alive_registry
from vibe.cardano.network.peer_selection.governor.outbound_state import OutboundConnectionsState
from vibe.core.stm import Transaction, TVar, atomically

from .configuration import ConsensusMode
from .gsm import GsmNodeKernelArgs, GsmState, gsm_state_to_ledger_judgement

__all__ = [
    "BLOCK_FETCH_LOGIC_THREAD",
    "BlockFetchKernel",
    "CandidatePeerTip",
    "any_peer_idling",
    "cardano_chain_comparison",
    "cardano_prefer_candidate",
    "init_block_fetch_kernel",
    "init_cardano_block_fetch_kernel",
    "max_candidate_head_block_no",
    "new_bfc_salt",
    "start_block_fetch_logic",
]

#: The label of the decision-loop thread (NK:373).
BLOCK_FETCH_LOGIC_THREAD = "NodeKernel.blockFetchLogic"


def _no_trace(_event: object) -> None:
    pass


@dataclass(frozen=True, slots=True)
class BlockFetchKernel:
    """The node-kernel fields the N2N initiator apps and the block-fetch logic use.

    Haskell: the ``NodeKernel`` record (NK:154-196) and ``InternalState``
    (NK:447-461), the fields named after their getters.

    Attributes:
        get_chain_db: ``getChainDB``: what the chain-sync client's
            ``defaultChainDbView`` reads (``get_current_chain``,
            ``get_header_state_history``, ``get_past_ledger``,
            ``get_is_invalid_block``).
        get_fetch_client_registry: ``getFetchClientRegistry``.
        get_keep_alive_registry: ``getKeepAliveRegistry``.
        get_chain_sync_handles: ``getChainSyncHandles``.
        block_fetch_interface: ``blockFetchInterface`` of ``InternalState``.
        security_param: ``protocolSecurityParam (configConsensus
            getTopLevelConfig)``, the chain-sync client's ``k``.
        header_checks: the chain-sync client's header checks over ``cfg``,
            ``someHeaderInFutureCheck`` and the ``ChainDbView`` (M7.7.13:
            :class:`~vibe.cardano.network.chainsync_header_checks.ChainSyncHeaderChecks`
            in the node); no default.
        get_diffusion_pipelining_support: ``getDiffusionPipeliningSupport``.
        get_outbound_connections_state: ``getOutboundConnectionsState``
            (NK:407-408): the kernel's ``varOutboundConnectionsState``, a
            :class:`~vibe.core.stm.TVar` of
            :class:`~vibe.cardano.network.peer_selection.governor.outbound_state.OutboundConnectionsState`,
            ``UntrustedState`` at first (NK:275); the HAA the GSM waits for
            (NK:324-330).
        var_gsm_state: ``varGsmState`` of ``InternalState`` (NK:458): the
            GSM's state, a :class:`~vibe.core.stm.TVar` of
            :class:`~vibe.cardano.node.gsm.GsmState`, set up by
            :func:`~vibe.cardano.node.kernel_gsm.init_gsm_state`
            (NK:488-496).
    """

    get_chain_db: Any
    get_fetch_client_registry: FetchClientRegistry
    get_keep_alive_registry: KeepAliveRegistry
    get_chain_sync_handles: ChainSyncClientHandleCollection[Any]
    block_fetch_interface: BlockFetchConsensusInterfaceImpl
    security_param: int
    header_checks: HeaderChecks
    get_diffusion_pipelining_support: DiffusionPipeliningSupport = (
        DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON
    )
    var_gsm_state: TVar = field(default_factory=lambda: TVar(GsmState.PRE_SYNCING))
    get_outbound_connections_state: TVar = field(
        default_factory=lambda: TVar(OutboundConnectionsState.UNTRUSTED_STATE)
    )

    def get_fetch_mode(self, tx: Transaction) -> FetchMode:
        """``getFetchMode = readFetchMode blockFetchInterface`` (NK:400)."""
        return self.block_fetch_interface.read_fetch_mode(tx)

    def get_ledger_state_judgement(self, tx: Transaction) -> LedgerStateJudgement:
        """``GSM.gsmStateToLedgerJudgement <$> getGsmState nodeKernel``.

        What ``runWith`` gives diffusion as ``getLedgerStateJudgement``
        (``Node.hs:620``) and what the fetch mode reads (NK:517). vibe-only
        as a kernel method: Haskell composes it at each use.
        """
        return gsm_state_to_ledger_judgement(self.get_gsm_state(tx))

    def get_gsm_state(self, tx: Transaction) -> GsmState:
        """``getGsmState = readTVar varGsmState`` (NK:401)."""
        state: GsmState = tx.read(self.var_gsm_state)
        return state


def init_block_fetch_kernel(
    chain_db: Any,
    bcfg: Any,
    *,
    security_param: int,
    block_fetch_size: Callable[[Any], int],
    mk_pipelining_punishment: Callable[[Transaction], PipeliningPunishment],
    chain_comparison: ChainComparison[Any],
    system_start: Any,
    get_current_slot: Callable[[Transaction], int | None],
    pipelining: DiffusionPipeliningSupport = DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON,
    consensus_mode: ConsensusMode = ConsensusMode.PRAOS_MODE,
    get_use_bootstrap_peers: Callable[[Transaction], bool] = lambda _tx: False,
    header_checks: HeaderChecks,
    block_fetch_chain_db_view: BlockFetchChainDbView | None = None,
    header_matches_block: Callable[[Any, Any], bool] | None = None,
    get_header: Callable[[Any], Any] | None = None,
    gsm_args: GsmNodeKernelArgs | None = None,
    get_current_ledger_state: Callable[[], Any] | None = None,
    get_tip_slot: Callable[[Any], Any] | None = None,
) -> BlockFetchKernel:
    """The block-fetch part of ``initInternalState``, with the GSM's state before it.

    In Haskell's order: ``varGsmState`` (NK:488-496,
    :func:`~vibe.cardano.node.kernel_gsm.init_gsm_state` of ``gsm_args``
    over ``get_current_ledger_state``, ``ledgerState <$>
    ChainDB.getCurrentLedger chainDB``, and the ledger's ``get_tip_slot``),
    ``newChainSyncClientHandleCollection``,
    ``newFetchClientRegistry``, ``newKeepAliveRegistry``, ``readFetchMode =
    readFetchModeDefault consensusMode btime (getCurrentChain chainDB)
    getUseBootstrapPeers (gsmStateToLedgerJudgement <$> readTVar
    varGsmState)``, then ``blockFetchInterface = mkBlockFetchConsensusInterface
    ... (defaultChainDbView chainDB) varChainSyncHandles blockFetchSize
    readFetchMode getDiffusionPipeliningSupport``.

    ``get_current_slot`` is ``getCurrentSlot btime`` (``None`` is
    ``CurrentSlotUnknown``). ``consensus_mode`` is ``toConsensusMode
    (gnkaLoEAndGDDArgs genesisArgs)`` (NK:513). ``get_use_bootstrap_peers``
    is ``getUseBootstrapPeers`` (``readTVar useBootstrapVar`` in
    cardano-node, ``Run.hs:387``, :430), as ``isBootstrapPeersEnabled`` of
    it: whether the topology lists bootstrap peers. The fetch mode's
    judgement is ``gsmStateToLedgerJudgement`` of the kernel's
    ``varGsmState`` (NK:517): ``TooOld`` unless the GSM is ``CaughtUp``.
    With bootstrap peers on, ``TooOld`` is ``FetchModeBulkSync`` whatever
    the slot (``readFetchModeDefault``, CI:102-129); with them off the
    Praos fetch mode does not depend on the judgement.
    ``block_fetch_chain_db_view`` replaces ``defaultChainDbView chainDB``
    (tests). The other keywords are the class dictionaries
    :func:`mk_block_fetch_consensus_interface` takes.

    Without ``gsm_args`` (kernels built by tests, with no GSM) the state is
    ``PreSyncing`` and nothing is recorded.

    Haskell: ``initInternalState`` (NK:463-532).
    """
    if gsm_args is None:
        var_gsm_state = TVar(GsmState.PRE_SYNCING)
    else:
        from .kernel_gsm import init_gsm_state

        if get_current_ledger_state is None or get_tip_slot is None:
            raise ValueError("the GSM's initial state needs the current ledger and its tip slot")
        var_gsm_state = init_gsm_state(gsm_args, get_current_ledger_state, get_tip_slot)
    var_chain_sync_handles = new_chain_sync_client_handle_collection()
    fetch_client_registry = new_fetch_client_registry()
    keep_alive_registry = new_keep_alive_registry()
    view = (
        block_fetch_chain_db_view
        if block_fetch_chain_db_view is not None
        else default_chain_db_view(chain_db)
    )

    genesis_mode = consensus_mode is ConsensusMode.GENESIS_MODE

    def read_fetch_mode(tx: Transaction) -> FetchMode:
        return read_fetch_mode_default(
            genesis_mode,
            get_current_slot(tx),
            view.get_current_chain(tx).head_slot(),
            get_use_bootstrap_peers(tx),
            # GSM.gsmStateToLedgerJudgement <$> readTVar varGsmState (NK:517)
            gsm_state_to_ledger_judgement(tx.read(var_gsm_state)),
        )

    block_fetch_interface = mk_block_fetch_consensus_interface(
        bcfg,
        view,
        var_chain_sync_handles,
        block_fetch_size,
        read_fetch_mode,
        pipelining,
        mk_pipelining_punishment=mk_pipelining_punishment,
        chain_comparison=chain_comparison,
        system_start=system_start,
        header_matches_block=header_matches_block,
        get_header=get_header,
    )
    return BlockFetchKernel(
        get_chain_db=chain_db,
        get_fetch_client_registry=fetch_client_registry,
        get_keep_alive_registry=keep_alive_registry,
        get_chain_sync_handles=var_chain_sync_handles,
        block_fetch_interface=block_fetch_interface,
        security_param=security_param,
        header_checks=header_checks,
        get_diffusion_pipelining_support=pipelining,
        var_gsm_state=var_gsm_state,
        # varOutboundConnectionsState <- newTVarIO UntrustedState (NK:275)
        get_outbound_connections_state=TVar(OutboundConnectionsState.UNTRUSTED_STATE),
    )


def cardano_chain_comparison(bcfg: Any) -> PraosChainComparison[Any, Any, Any, Any]:
    """The weight-free ``ChainComparison`` of ``CardanoBlock`` over ``HeaderWithTime``.

    ``select_view`` is ``selectView bcfg . hwtHeader`` with the hard fork
    ``selectView`` (block number, then ``HardForkTiebreakerView``), and the
    order is ``ChainOrder (HardForkTiebreakerView (CardanoEras c))``: the
    era's own tiebreaker within an era, ``hardForkChainSel`` across eras,
    under ``projectChainOrderConfig bcfg`` (each era's
    ``shelleyVRFTiebreakerFlavor``). These are the instances ChainSel runs at
    (:func:`vibe.cardano.consensus.hardfork.cardano.chain_sel.cardano_chain_sel_config`),
    so the fetch decision and chain selection order candidates alike. Byron
    headers are DEFER-LOW: their select view raises ``ByronBlockNotSupported``
    (gap entry "Byron headers have no tiebreaker view or tentative header
    view", ``docs/specs/gaps/consensus.md``).

    Haskell: ``mkChainComparison`` / ``plausibleCandidateChain`` /
    ``compareCandidateChains`` in ``mkBlockFetchConsensusInterface``
    (ouroboros-consensus
    ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/ClientInterface.hs:235-293``)
    at ``blk ~ CardanoBlock c``; ``tiebreakerView`` and
    ``projectChainOrderConfig`` of ``BlockSupportsProtocol (HardForkBlock xs)``
    (``Ouroboros/Consensus/HardFork/Combinator/Protocol.hs:170-183``).
    """
    from vibe.cardano.consensus.hardfork.cardano import chain_sel

    return PraosChainComparison(
        select_view=lambda hwt: chain_sel.select_view(bcfg, hwt.hwt_header),
        tiebreaker_order=chain_sel.CARDANO_CHAIN_ORDER,
        chain_order_config=chain_sel.project_chain_order_config(bcfg),
        compare_tiebreaker=chain_sel.CARDANO_CHAIN_ORDER.compare,
    )


def cardano_prefer_candidate(bcfg: Any) -> Callable[[Any, Any], bool]:
    """``shouldSwitch . preferAnchoredCandidate bcfg emptyPerasWeightSnapshot ourFrag theirFrag``.

    The test of ``checkPreferTheirsOverOurs`` (ouroboros-consensus
    ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs:1840-1862``),
    and the GSM's ``getCandidateOverSelection`` once the fragments are known
    to intersect (``NodeKernel.hs:289-302``,
    :func:`~vibe.cardano.node.kernel_gsm.node_gsm_view`).
    ``ourFrag`` holds our headers and ``theirFrag`` theirs with their slot
    times; ``preferAnchoredCandidate`` reads both through ``getHeader1``, so
    the select view here takes either. Our and their fragments intersect by
    construction, the precondition of ``plausibleCandidateChain``, which this
    then equals.
    """
    from vibe.cardano.consensus.hardfork.cardano import chain_sel
    from vibe.cardano.consensus.header_validation import HeaderWithTime

    def get_header1(h: Any) -> Any:
        return h.hwt_header if isinstance(h, HeaderWithTime) else h

    cmp = PraosChainComparison(
        select_view=lambda h: chain_sel.select_view(bcfg, get_header1(h)),
        tiebreaker_order=chain_sel.CARDANO_CHAIN_ORDER,
        chain_order_config=chain_sel.project_chain_order_config(bcfg),
        compare_tiebreaker=chain_sel.CARDANO_CHAIN_ORDER.compare,
    )
    return cmp.plausible_candidate_chain


def init_cardano_block_fetch_kernel(
    chain_db: Any,
    top_level_config: Any,
    *,
    system_start: Any,
    system_time: Any,
    get_current_slot: Callable[[Transaction], int | None],
    gsm_args: GsmNodeKernelArgs | None = None,
    get_use_bootstrap_peers: Callable[[Transaction], bool] = lambda _tx: False,
) -> BlockFetchKernel:
    """The node's :class:`BlockFetchKernel` for ``CardanoBlock`` over its ChainDB.

    :func:`init_block_fetch_kernel` with the Cardano instances the node's
    ``mkNodeKernelArgs`` and ``initInternalState`` pick by the block type:

    * ``security_param``: ``protocolSecurityParam (configConsensus cfg)``,
      the hard fork consensus config's ``k``;
    * ``block_fetch_size``: ``blockFetchSize = estimateBlockSize``
      (:func:`~vibe.cardano.consensus.miniprotocol.blockfetch.client_interface.estimate_block_size`,
      on the bare header: the interface applies ``hwtHeader`` itself);
    * ``mk_pipelining_punishment``: ``mkForDiffusionPipelining`` of
      ``BlockSupportsDiffusionPipelining (CardanoBlock c)``, allocated per
      fetch client;
    * ``chain_comparison``: :func:`cardano_chain_comparison`;
    * ``header_checks``: the chain-sync client's header checks (M7.7.13,
      :func:`~vibe.cardano.network.chainsync_header_checks.cardano_chain_sync_header_checks`):
      ``chainSyncFutureCheck = realHeaderInFutureCheck defaultClockSkew
      systemTime`` (``Node.hs:591``, ``Node.hs:1143-1144``), the hard fork
      ``ledgerViewForecastAt`` and ``validateHeader cfg``, over the ChainDB's
      ``getPastLedger``, ``getIsInvalidBlock``, ``getCurrentChain`` and its
      ``cdbChain`` lock (``chain_lock``, ``readLedgerState``'s one-selection re-read), with
      ``checkPreferTheirsOverOurs``'s ``preferAnchoredCandidate``;
    * ``get_header``: ``getHeader`` of ``GetHeader (HardForkBlock xs)``
      (:func:`vibe.cardano.consensus.hardfork.cardano.chain_sel.get_header`,
      Byron blocks included);
    * ``disconnect``: the default ``mkPunishThisThread``;
    * the GSM's initial state (NK:488-496): ``gsm_args``
      (:func:`~vibe.cardano.node.kernel_gsm.node_gsm_kernel_args`) over the
      ChainDB's current ledger state and the hard fork ``getTipSlot``
      (:func:`~vibe.cardano.node.kernel_gsm.cardano_ledger_tip_slot`);
    * ``consensus_mode``: ``toConsensusMode LoEAndGDDDisabled``, ``PraosMode``:
      the node refuses Genesis mode at start-up (M7.3.19d wires
      ``gnkaLoEAndGDDArgs``);
    * ``get_use_bootstrap_peers``: ``getUseBootstrapPeers`` (cardano-node's
      ``readTVar useBootstrapVar``, ``Run.hs:387``, :430).

    ``system_start`` is ``getSystemStart (configBlock cfg)``; ``system_time``
    the node's ``SystemTime`` (``defaultSystemTime systemStart``, the one its
    ``BlockchainTime`` reads, ``Node.hs:503-510``); ``get_current_slot``
    is ``getCurrentSlot btime`` (``None`` is ``CurrentSlotUnknown``), which
    decides between bulk sync and deadline mode. The node passes the slot of
    its hard-fork ``BlockchainTime`` (``_start_node_threads``, since M7.3.17b).

    Haskell: ``mkNodeKernelArgs`` (ouroboros-consensus
    ``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:910-977``)
    and ``initInternalState`` (NK:463-532).
    """
    from vibe.cardano.consensus.hardfork.cardano import chain_sel
    from vibe.cardano.network.chainsync_header_checks import cardano_chain_sync_header_checks
    from vibe.cardano.storage.chain_db.invalid_block_punishment import (
        mk_for_diffusion_pipelining,
    )

    from .genesis_config import LoEAndGDDDisabled
    from .kernel_api import to_consensus_mode
    from .kernel_gsm import cardano_ledger_tip_slot

    bcfg = top_level_config.block
    return init_block_fetch_kernel(
        chain_db,
        bcfg,
        security_param=top_level_config.protocol.k,
        block_fetch_size=estimate_block_size,
        mk_pipelining_punishment=lambda _tx: mk_for_diffusion_pipelining(
            chain_sel.CARDANO_DIFFUSION_PIPELINING
        ),
        chain_comparison=cardano_chain_comparison(bcfg),
        system_start=system_start,
        get_current_slot=get_current_slot,
        consensus_mode=to_consensus_mode(LoEAndGDDDisabled()),
        get_use_bootstrap_peers=get_use_bootstrap_peers,
        header_checks=cardano_chain_sync_header_checks(
            top_level_config,
            system_time,
            get_past_ledger=chain_db.get_past_ledger,
            get_is_invalid_block=chain_db.get_is_invalid_block,
            get_current_chain=chain_db.get_current_chain,
            get_tip_point=chain_db.get_tip_point,
            chain_lock=chain_db.chain_lock,
            prefer_theirs=cardano_prefer_candidate(bcfg),
            pipelining=DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON,
        ),
        get_header=chain_sel.get_header,
        gsm_args=gsm_args,
        get_current_ledger_state=lambda: chain_db.get_current_ledger().ledger_state,
        get_tip_slot=cardano_ledger_tip_slot,
    )


def new_bfc_salt(rnd: random.Random | None = None) -> int:
    """A fresh ``bfcSalt``: a random ``Int`` (64-bit, signed).

    Haskell: ``stdBfcSaltIO = Diffusion.mkSaltIO`` (``Node.hs:1042-1043``),
    ``mkSaltIO = Salt <$> randomIO`` (ouroboros-network
    ``ouroboros-network/framework/lib/Ouroboros/Network/Hashable.hs:25-26``).
    """
    r = rnd if rnd is not None else random.SystemRandom()
    return r.randrange(-(1 << 63), 1 << 63)


def start_block_fetch_logic(
    registry: Any,
    kernel: BlockFetchKernel,
    config: BlockFetchConfiguration | None = None,
    *,
    decision_tracer: Callable[[Any], None] = _no_trace,
    client_state_tracer: Callable[[Any], None] = _no_trace,
    peer_hash: Callable[[int, Any], int] = peer_hash_with_salt,
    stop: Callable[[], bool] | None = None,
) -> Any:
    """Fork the decision loop as the registry's linked thread ``NodeKernel.blockFetchLogic``.

    ``config`` defaults to ``defaultBlockFetchConfiguration`` with a salt
    drawn now (:func:`new_bfc_salt`), the node's ``blockFetchConfiguration``
    as ``mkNodeKernelArgs`` sets it (``Ouroboros/Consensus/Node.hs:938-981``).
    ``peer_hash`` is the peer type's ``Hashable``
    instance: the default is Haskell's for the node's peer type,
    ``ConnectionId SockAddr``, and hashable's ``Int`` instance for the
    tests' ``int`` peers (:func:`~vibe.cardano.network.connection_id.peer_hash_with_salt`);
    ``stop`` is the loop's test hook.
    Returns the registry's thread.

    Haskell: ``forkLinkedThread registry "NodeKernel.blockFetchLogic" $
    blockFetchLogic ... blockFetchInterface fetchClientRegistry
    keepAliveRegistry blockFetchConfiguration`` (NK:372-381).
    """
    cfg = config if config is not None else default_block_fetch_configuration(new_bfc_salt())

    def body() -> None:
        block_fetch_logic(
            decision_tracer,
            client_state_tracer,
            kernel.block_fetch_interface,
            kernel.get_fetch_client_registry,
            kernel.get_keep_alive_registry,
            cfg,
            peer_hash=peer_hash,
            stop=stop,
        )

    return registry.fork_linked_thread(BLOCK_FETCH_LOGIC_THREAD, body)


# ---------------------------------------------------------------------------
# Forge gate 1's peer block number (vibe-only; Elder's interim, Q5(b))
# ---------------------------------------------------------------------------


def max_candidate_head_block_no(
    handles: ChainSyncClientHandleCollection[Any], tx: Transaction
) -> WithOrigin[BlockNo]:
    """The largest head block number over the current chain-sync candidates, read in ``tx``.

    ``ORIGIN`` when no peer has a handle or every candidate is empty at
    genesis. It reads ``csCandidate`` of each peer's ``ChainSyncState``
    through ``getChainSyncHandles`` (NodeKernel.hs:170), as
    ``viewChainSyncState`` does for the fetch decision.

    No Haskell counterpart: Haskell's forge loop reads no peer state
    (``forkBlockForging`` runs ``forge`` on every slot of
    ``knownSlotWatcher``, NodeKernel.hs:539-564). It is half of the feed of
    the forge loop's gate 1 (:class:`CandidatePeerTip`), which replaced the
    legacy chain-sync callbacks' ``peer_tip_block_no_tvar`` at the m7.7.12c
    cutover (coordinator's decision Q5(b)). Unlike that variable it is not
    monotonic (a disconnect drops the peer's handle), it reads the headers a
    peer has sent and not the ``Tip`` it announced, and it stays
    unauthenticated until M7.7.13 validates headers or NET-15a (VNODE-644)
    removes gate 1 (``docs/development/milestones.md``, the M7.7.12 rows).
    """
    best: WithOrigin[BlockNo] = ORIGIN
    for handle in handles.cschc_map(tx).values():
        bn = tx.read(handle.csch_state).cs_candidate.head_block_no()
        if isinstance(bn, Origin):
            continue
        if isinstance(best, Origin) or bn > best:
            best = bn
    return best


def any_peer_idling(handles: ChainSyncClientHandleCollection[Any], tx: Transaction) -> bool:
    """Whether some peer's chain-sync client is idle, read in ``tx``.

    ``csIdling`` of a peer's ``ChainSyncState`` (``Client/State.hs:60``) is
    set when the client receives ``MsgAwaitReply`` (``idlingStart``) and
    cleared when the peer sends again: the peer has sent every header it
    has, so its candidate is its whole selected chain. vibe-only, for
    :class:`CandidatePeerTip`.
    """
    return any(tx.read(h.csch_state).cs_idling for h in handles.cschc_map(tx).values())


@dataclass(frozen=True, slots=True)
class CandidatePeerTip:
    """The ``peer_tip_tvar`` forge gate 1 reads: the candidates' best block, once a peer idles.

    ``value`` is the gate's encoding: ``0`` until at least one peer's
    chain-sync client is idle (:func:`any_peer_idling`), then the largest
    candidate head block number (:func:`max_candidate_head_block_no`), ``0``
    for ``ORIGIN``. The gate opens when ``value > 0`` and our chain has
    reached it. Without the idling condition, a restarted node's candidates
    are rolled back to the intersection, about our own tip, right after
    ``MsgIntersectFound``, so the gate could open before the peer's remaining
    headers arrive and the node would forge on a stale tip. An idle peer has
    sent all of its headers, so its candidate is its selected chain, as the
    legacy ``peer_tip_block_no_tvar`` (the ``Tip`` the peer announced) was.
    The reads are one transaction.

    No Haskell counterpart (see :func:`max_candidate_head_block_no`); gap
    entry FORGE-6, ``docs/specs/gaps/block_production.md``.
    """

    handles: ChainSyncClientHandleCollection[Any]

    @property
    def value(self) -> int:
        def stm(tx: Transaction) -> WithOrigin[BlockNo]:
            if not any_peer_idling(self.handles, tx):
                return ORIGIN
            return max_candidate_head_block_no(self.handles, tx)

        bn = atomically(stm)
        return 0 if isinstance(bn, Origin) else bn
