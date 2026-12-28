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
* ``stdBfcSaltIO`` (``Node.hs:1042-1043``): :func:`new_bfc_salt`.

m7.7.12b builds this as a library: the per-peer initiator apps
(:mod:`vibe.cardano.node.n2n_apps`) read it, and the tests run it end to end
over the real ChainSel. The node starts it at the m7.7.12c cutover; m7.8.18
then folds :class:`BlockFetchKernel` into the node-kernel record
(:mod:`vibe.cardano.node.kernel_api`), so the names are Haskell's.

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
    default_chain_db_view,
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
from vibe.cardano.network.chainsync_client import HeaderChecks, UnvalidatedHeaderChecks
from vibe.cardano.network.chainsync_client_state import (
    ChainSyncClientHandleCollection,
    new_chain_sync_client_handle_collection,
)
from vibe.cardano.network.connection_id import peer_hash_with_salt
from vibe.cardano.network.keepalive_registry import KeepAliveRegistry, new_keep_alive_registry
from vibe.core.stm import Transaction, atomically

__all__ = [
    "BLOCK_FETCH_LOGIC_THREAD",
    "BlockFetchKernel",
    "CandidatePeerTip",
    "init_block_fetch_kernel",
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
        header_checks: the chain-sync client's ``someHeaderInFutureCheck`` and
            header validation (m7.7.13; the stand-in validates nothing).
        get_diffusion_pipelining_support: ``getDiffusionPipeliningSupport``.
    """

    get_chain_db: Any
    get_fetch_client_registry: FetchClientRegistry
    get_keep_alive_registry: KeepAliveRegistry
    get_chain_sync_handles: ChainSyncClientHandleCollection[Any]
    block_fetch_interface: BlockFetchConsensusInterfaceImpl
    security_param: int
    header_checks: HeaderChecks = field(default_factory=UnvalidatedHeaderChecks)
    get_diffusion_pipelining_support: DiffusionPipeliningSupport = (
        DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON
    )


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
    genesis_mode: bool = False,
    get_use_bootstrap_peers: Callable[[Transaction], bool] = lambda _tx: False,
    get_ledger_state_judgement: Callable[[Transaction], LedgerStateJudgement] = (
        lambda _tx: LedgerStateJudgement.TOO_OLD
    ),
    block_fetch_chain_db_view: BlockFetchChainDbView | None = None,
    header_checks: HeaderChecks | None = None,
    header_matches_block: Callable[[Any, Any], bool] | None = None,
    get_header: Callable[[Any], Any] | None = None,
) -> BlockFetchKernel:
    """The block-fetch part of ``initInternalState``.

    In Haskell's order: ``newChainSyncClientHandleCollection``,
    ``newFetchClientRegistry``, ``newKeepAliveRegistry``, ``readFetchMode =
    readFetchModeDefault consensusMode btime (getCurrentChain chainDB)
    getUseBootstrapPeers (gsmStateToLedgerJudgement <$> readTVar
    varGsmState)``, then ``blockFetchInterface = mkBlockFetchConsensusInterface
    ... (defaultChainDbView chainDB) varChainSyncHandles blockFetchSize
    readFetchMode getDiffusionPipeliningSupport``.

    ``get_current_slot`` is ``getCurrentSlot btime`` (``None`` is
    ``CurrentSlotUnknown``). The GSM is not ported (plan §7.2): its judgement
    defaults to ``TooOld``, the GSM's start state without a caught-up marker
    (``initializationGsmState``); with bootstrap peers off (the default) the
    Praos fetch mode never reads it. ``block_fetch_chain_db_view`` replaces
    ``defaultChainDbView chainDB`` (tests). The other keywords are the class
    dictionaries :func:`mk_block_fetch_consensus_interface` takes.

    Haskell: ``initInternalState`` (NK:463-532).
    """
    var_chain_sync_handles = new_chain_sync_client_handle_collection()
    fetch_client_registry = new_fetch_client_registry()
    keep_alive_registry = new_keep_alive_registry()
    view = (
        block_fetch_chain_db_view
        if block_fetch_chain_db_view is not None
        else default_chain_db_view(chain_db)
    )

    def read_fetch_mode(tx: Transaction) -> FetchMode:
        return read_fetch_mode_default(
            genesis_mode,
            get_current_slot(tx),
            view.get_current_chain(tx).head_slot(),
            get_use_bootstrap_peers(tx),
            get_ledger_state_judgement(tx),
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
        header_checks=header_checks if header_checks is not None else UnvalidatedHeaderChecks(),
        get_diffusion_pipelining_support=pipelining,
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
    (``Node.hs:981``). ``peer_hash`` is the peer type's ``Hashable``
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
    genesis. It reads ``csCandidate`` of each ``ChainSyncClientHandle``
    (``getChainSyncHandles``, NodeKernel.hs:309-364), which
    ``viewChainSyncState`` reads for the fetch decision.

    No Haskell counterpart: Haskell's forge loop reads no peer state
    (``NodeKernel/Forge.hs:72-149``). This is the feed of the forge loop's
    gate 1 once the legacy chain-sync callbacks, which write
    ``peer_tip_block_no_tvar``, are deleted at the m7.7.12c cutover
    (coordinator's decision Q5(b)). Unlike that variable it is not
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


@dataclass(frozen=True, slots=True)
class CandidatePeerTip:
    """The ``peer_tip_tvar`` forge gate 1 reads, fed by :func:`max_candidate_head_block_no`.

    ``value`` is the gate's encoding: a block number, ``0`` when there is
    none (``ORIGIN``), as the legacy ``peer_tip_block_no_tvar`` starts. The
    m7.7.12c cutover passes it where the legacy variable is passed today.
    """

    handles: ChainSyncClientHandleCollection[Any]

    @property
    def value(self) -> int:
        bn = atomically(lambda tx: max_candidate_head_block_no(self.handles, tx))
        return 0 if isinstance(bn, Origin) else bn
