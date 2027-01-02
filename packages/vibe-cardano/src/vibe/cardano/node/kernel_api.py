"""Ouroboros.Consensus.NodeKernel -- the node kernel record and its constructors.

Contract module (M7 rework plan §2.2, S8b row). :class:`NodeKernel` copies
the Haskell ``NodeKernel`` record field by field and :class:`NodeKernelArgs`
copies ``NodeKernelArgs``. m7.8.18 builds this record with
:func:`init_node_kernel` (the legacy ``vibe.cardano.node.kernel``, its stake
copy and journal, was deleted at the M7.6.9d ChainDB cutover); m7.8.7b implements
:func:`get_mempool_reader`/:func:`get_mempool_writer` (in
``vibe.cardano.mempool.tx_submission``, imported lazily: a contract imports
no implementation at import time), which N2N TxSubmission (m7.7.6, m7.7.11)
consumes.

Haskell: ``Ouroboros.Consensus.NodeKernel``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel.hs, written
``NodeKernel.hs`` below), ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4).

**Field types.** Fields whose types belong to other contracts are ``Any``
until those merge: ``ChainDB`` (m7.6.1), ``TopLevelConfig`` and
``BlockchainTime`` (m7.3.0b), the BlockFetch, KeepAlive, PeerSharing and
TxSubmission registries and policies (m7.7.0 and its modules), the tracers
(m7.8.15). A field marked *NEW* belongs to a capability vibe does not claim
in the repair (Genesis/GSM, plan §7.2); the record keeps the field so its
shape matches Haskell, and an implementation may answer with the Praos-mode
value Haskell uses when the feature is off.

**STM fields.** ``getFetchMode`` and ``getGsmState`` are ``STM m`` actions;
their methods take the caller's ``vibe.core.stm.Transaction`` (typed ``Any``,
see ``vibe.cardano.mempool.api``).

``TraceForgeEvent`` (re-exported by the Haskell module from
``Ouroboros.Consensus.Node.Tracers``) lives in ``vibe.cardano.forge.api``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from vibe.cardano.forge.api import MkBlockForging
from vibe.cardano.mempool.api import (
    Mempool,
    MempoolCapacityBytesOverride,
    MempoolTimeoutConfig,
    NoMempoolCapacityBytesOverride,
)

__haskell_api__ = "Ouroboros.Consensus.NodeKernel"

__all__ = [
    "MempoolCapacityBytesOverride",
    "NoMempoolCapacityBytesOverride",
    "NodeKernel",
    "NodeKernelArgs",
    "get_imm_tip_slot",
    "get_mempool_reader",
    "get_mempool_writer",
    "get_peers_from_current_ledger",
    "get_peers_from_current_ledger_after_slot",
    "init_node_kernel",
    "to_consensus_mode",
]


class NodeKernel(Protocol):
    """Interface to a running node: its ChainDB, mempool, config and diffusion state.

    Haskell: ``data NodeKernel m addrNTN addrNTC blk`` (NodeKernel.hs:153-195).
    Value fields are properties, function fields methods, in the record's order.
    """

    @property
    def get_chain_db(self) -> Any:
        """``getChainDB``: the node's ``ChainDB`` (m7.6.1) (NodeKernel.hs:155-156)."""
        ...

    @property
    def get_mempool(self) -> Mempool:
        """``getMempool``: the node's mempool (NodeKernel.hs:157-158)."""
        ...

    @property
    def get_top_level_config(self) -> Any:
        """``getTopLevelConfig``: the static ``TopLevelConfig`` (NodeKernel.hs:159-160)."""
        ...

    @property
    def get_fetch_client_registry(self) -> Any:
        """``getFetchClientRegistry``: registry of the BlockFetch clients (NodeKernel.hs:161-162)."""
        ...

    @property
    def get_keep_alive_registry(self) -> Any:
        """``getKeepAliveRegistry``: registry of the KeepAlive clients (NodeKernel.hs:163-164)."""
        ...

    def get_fetch_mode(self, stm: Any) -> Any:
        """``getFetchMode`` (``STM m FetchMode``): used by diffusion (NodeKernel.hs:165-166)."""
        ...

    def get_gsm_state(self, stm: Any) -> Any:
        """``getGsmState`` (``STM m GsmState``) (NodeKernel.hs:167-169).

        The Genesis State Machine's state (``readTVar varGsmState``,
        NodeKernel.hs:401), which the kernel's ``NodeKernel.GSM`` thread
        writes (M7.3.19c, :mod:`vibe.cardano.node.kernel_gsm`).
        """
        ...

    @property
    def get_chain_sync_handles(self) -> Any:
        """``getChainSyncHandles``: kill handle and state per ChainSync client (NodeKernel.hs:170-171)."""
        ...

    @property
    def get_peer_sharing_registry(self) -> Any:
        """``getPeerSharingRegistry``: state for the PeerSharing protocol (NodeKernel.hs:172-174)."""
        ...

    @property
    def get_tracers(self) -> Any:
        """``getTracers``: the node's tracers (NodeKernel.hs:175-176)."""
        ...

    def set_block_forging(self, block_forging: Sequence[MkBlockForging]) -> None:
        """``setBlockForging``: replace the forging credentials; ``[]`` disables forging.

        Each entry runs in a linked forging thread (``forkBlockForging``,
        NodeKernel.hs:539-570).

        Haskell: NodeKernel.hs:177-180.
        """
        ...

    @property
    def get_peer_sharing_api(self) -> Any:
        """``getPeerSharingAPI`` (NodeKernel.hs:181)."""
        ...

    @property
    def get_outbound_connections_state(self) -> Any:
        """``getOutboundConnectionsState``: ``StrictTVar m OutboundConnectionsState`` (NodeKernel.hs:182-183)."""
        ...

    @property
    def get_diffusion_pipelining_support(self) -> Any:
        """``getDiffusionPipeliningSupport`` (NodeKernel.hs:184-185)."""
        ...

    @property
    def get_blockchain_time(self) -> Any:
        """``getBlockchainTime``: ``BlockchainTime m`` (m7.3.0b) (NodeKernel.hs:186)."""
        ...

    @property
    def get_peer_tx_registry(self) -> Any:
        """``getPeerTxRegistry``: per-peer TxSubmission state (NodeKernel.hs:187-188)."""
        ...

    @property
    def get_shared_tx_state_var(self) -> Any:
        """``getSharedTxStateVar``: shared state of all TxSubmission clients (NodeKernel.hs:189-190)."""
        ...

    @property
    def get_tx_counters_var(self) -> Any:
        """``getTxCountersVar``: TxSubmission counters of disconnected peers (NodeKernel.hs:191-192)."""
        ...

    @property
    def get_tx_decision_policy(self) -> Any:
        """``getTxDecisionPolicy``: the TxSubmission decision policy (NodeKernel.hs:193-194)."""
        ...


@dataclass(frozen=True, slots=True)
class NodeKernelArgs:
    """Arguments of :func:`init_node_kernel`.

    ``mempool_capacity_override`` and ``mempool_timeout_config`` come from
    ``config.json`` (m7.2.9); cardano-node always passes a
    ``MempoolTimeoutConfig`` (``Run.hs:411-414``). ``feature_flags``,
    ``gsm_args`` and ``genesis_args`` are *NEW* (Genesis); ``registry`` is the
    ``vibe.core.resource_registry.ResourceRegistry`` the kernel's threads are
    linked to.

    Haskell: ``data NodeKernelArgs m addrNTN addrNTC blk`` (NodeKernel.hs:197-227).
    """

    tracers: Any
    registry: Any
    cfg: Any
    feature_flags: Any
    btime: Any
    system_time: Any
    chain_db: Any
    init_chain_db: Callable[[Any, Any], None]
    chain_sync_future_check: Any
    chain_sync_historicity_check: Callable[[Callable[[], Any]], Any]
    block_fetch_size: Callable[[Any], int]
    mempool_capacity_override: MempoolCapacityBytesOverride | NoMempoolCapacityBytesOverride
    mempool_timeout_config: MempoolTimeoutConfig | None
    mini_protocol_parameters: Any
    block_fetch_configuration: Any
    keep_alive_rng: Any
    gsm_args: Any
    get_use_bootstrap_peers: Callable[[Any], Any]
    peer_sharing_rng: Any
    tx_submission_logic_version: Any
    tx_submission_init_delay: Any
    public_peer_selection_state_var: Any
    genesis_args: Any
    get_diffusion_pipelining_support: Any


def init_node_kernel(args: NodeKernelArgs) -> NodeKernel:
    """``initNodeKernel``: build the kernel and start its linked threads.

    Opens the mempool (with its ledger-sync watcher), the BlockFetch,
    KeepAlive, PeerSharing and TxSubmission state, and starts one forging
    thread per ``MkBlockForging`` set through ``set_block_forging``.

    Haskell: NodeKernel.hs:229-428. Implemented by m7.8.18.
    """
    raise NotImplementedError("init_node_kernel lands in m7.8.18-node-kernel-record")


def to_consensus_mode(loe_and_gdd_config: Any) -> Any:
    """``toConsensusMode``: ``PraosMode`` unless LoE/GDD (Genesis) is enabled.

    ``LoEAndGDDDisabled`` is ``PraosMode`` and ``LoEAndGDDEnabled _`` is
    ``GenesisMode``
    (:class:`~vibe.cardano.node.genesis_config.LoEAndGDDDisabled`,
    :class:`~vibe.cardano.node.genesis_config.LoEAndGDDEnabled`,
    :class:`~vibe.cardano.node.configuration.ConsensusMode`). The fetch mode's
    consensus mode (NK:513, M7.3.19c). Haskell: NodeKernel.hs:534-537.
    """
    from .configuration import ConsensusMode
    from .genesis_config import LoEAndGDDDisabled, LoEAndGDDEnabled

    if isinstance(loe_and_gdd_config, LoEAndGDDDisabled):
        return ConsensusMode.PRAOS_MODE
    if isinstance(loe_and_gdd_config, LoEAndGDDEnabled):
        return ConsensusMode.GENESIS_MODE
    raise TypeError(f"not a LoEAndGDDConfig: {loe_and_gdd_config!r}")


def get_mempool_reader(mempool: Mempool, inst: Any, registry: Any) -> Any:
    """``getMempoolReader``: the mempool as TxSubmission's ``TxSubmissionMempoolReader``.

    ``mempoolZeroIdx = zeroTicketNo``; ``mempoolGetSnapshot`` maps
    ``snapshotTxsAfter`` to ``(txId, ticket, txWireSize)`` and forwards
    ``snapshotLookupTx`` and ``snapshotHasTx``. The reader type is m7.7.0's
    (``vibe.cardano.network.txsubmission.mempool``). ``inst`` carries the
    block's ``txForgetValidated``, ``txId`` and ``txWireSize``, the class
    constraints of the Haskell signature
    (``vibe.cardano.mempool.tx_submission.TxSubmissionInstances``).
    ``registry`` (vibe-only, m7.8.7c) is the
    ``vibe.core.resource_registry.ResourceRegistry`` a snapshot read that
    has to wait (an add or a sync holds the state) waits in, off the event
    loop, as for :func:`get_mempool_writer`.

    Haskell: NodeKernel.hs:576-609. Implemented by m7.8.7b and m7.8.7c in
    ``vibe.cardano.mempool.tx_submission.MempoolReader``.
    """
    from vibe.cardano.mempool.tx_submission import MempoolReader

    return MempoolReader(mempool, inst, registry)


def get_mempool_writer(mempool: Mempool, inst: Any, registry: Any) -> Any:
    """``getMempoolWriter``: the mempool as TxSubmission's ``TxSubmissionMempoolWriter``.

    ``txId`` is the ledger's ``txId``; ``mempoolAddTxs`` adds on behalf of a
    remote peer (``addTxs``) and partitions the results into accepted ids
    and ``(rejected id, ())`` pairs. The writer type is m7.7.0's. ``inst``
    is as for :func:`get_mempool_reader`. ``registry`` (vibe-only) is the
    ``vibe.core.resource_registry.ResourceRegistry`` whose threads run the
    blocking adds for the asyncio inbound; cancelling the inbound cancels
    its add through it.

    Haskell: NodeKernel.hs:611-634. Implemented by m7.8.7b in
    ``vibe.cardano.mempool.tx_submission.MempoolWriter``.
    """
    from vibe.cardano.mempool.tx_submission import MempoolWriter

    return MempoolWriter(mempool, inst, registry)


def get_peers_from_current_ledger(
    kernel: NodeKernel, predicate: Callable[[Any], bool], stm: Any
) -> Any:
    """``getPeersFromCurrentLedger`` (``STM m``): stake-pool relays by descending stake.

    Read from the immutable tip's ledger state (``ChainDB.getImmutableLedger``)
    inside the caller's transaction ``stm``. Returns ``None`` (``Nothing``)
    unless ``predicate`` holds for that ledger state. Consumed by
    ledger-peer selection (m7.7).

    Haskell: NodeKernel.hs:639-667. Implemented by m7.8.18.
    """
    raise NotImplementedError("get_peers_from_current_ledger lands in m7.8.18-node-kernel-record")


def get_peers_from_current_ledger_after_slot(kernel: NodeKernel, slot: int, stm: Any) -> Any:
    """``getPeersFromCurrentLedgerAfterSlot`` (``STM m``): as above, only when the immutable tip is after ``slot``.

    ``stm`` is the caller's ``vibe.core.stm.Transaction``.

    Haskell: NodeKernel.hs:668-686. Implemented by m7.8.18.
    """
    raise NotImplementedError(
        "get_peers_from_current_ledger_after_slot lands in m7.8.18-node-kernel-record"
    )


def get_imm_tip_slot(kernel: NodeKernel, stm: Any) -> int | None:
    """``getImmTipSlot`` (``STM m (WithOrigin SlotNo)``): slot of the immutable tip; ``None`` is Origin.

    Haskell: NodeKernel.hs:688-697. Implemented by m7.8.18.
    """
    raise NotImplementedError("get_imm_tip_slot lands in m7.8.18-node-kernel-record")
