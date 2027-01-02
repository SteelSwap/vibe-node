"""The node run shell: ``cardano-node run`` down to the node's threads.

The shell follows ``Ouroboros.Consensus.Node`` (cited as ``Node.hs``,
vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs, 88ae3dbc) and
cardano-node's top level (vendor/cardano-node/cardano-node/src/Cardano/Node/Run.hs
and Handlers/TopLevel.hs, cited as ``Run.hs`` and ``TopLevel.hs``)::

    run_node(config)                                      Run.hs runNode
      run_shell(db_path, magic, open_node)                 Node.hs runWith
        install_sig_term_handler()                         TopLevel.hs installSigTermHandler
        std_with_checked_db(db_path, magic, body)          Node.hs:825-848 stdWithCheckedDB
          check_db_marker -> with_lock_db -> run_with_checked_db
          body(last_shutdown_was_clean, continue_with_clean_chain_db):
            with_registry() as registry                    Node.hs:483 withRegistry
              _open_node(config, registry, clean)          ``runWith`` Node.hs:481-545
                split_gen x 4 of a fresh Random            Node.hs:481, :661-664, :1101 newStdGen
                new_has_been_caught_up()                   Node.hs:481, :514
                sanity_check_snapshot_policy_args          Node.hs:481, :526-529
                open_chain_db(registry, ...,               Node.hs:531-545 openChainDB
                  customise = delay_snapshots_once_caught_up(hbc)
                              . maybe_validate_all(clean))  Node.hs:516-522, :896-907
              continue_with_clean_chain_db(chain_db,       Node.hs:547 continueWithCleanChainDB
                threads on the same registry until an exception)

The ChainDB registers its ``closeDB`` in the registry (``openDBInternal``,
storage/chain_db/impl.py) and forks its background threads there
(``launchBgTasks``); the node's long-running threads (receive, serve, forge)
are linked threads of the same registry, forked after it. The main thread
owns the registry and only waits. An exception in any linked thread is
re-raised in the main thread as ``ExceptionInLinkedThread``, so the process
exits with status 1, as ``forkLinkedThread`` threads end a Haskell node.
``SIGTERM`` throws ``SystemExit(0)`` and ``SIGINT`` ``KeyboardInterrupt`` to
the main thread, from the ``vibe-signals`` relay thread (M7.7.12f core-B), so a
signal waits for the main thread's masks as GHC's ``throwTo`` does. Either way the shell stops the node threads and closes the
registry (node threads first, then the ChainDB's threads, then ``closeDB``),
and then ``run_with_checked_db`` writes the ``clean`` marker unless the
exception means database corruption. From the moment the main thread leaves
its wait, signals and failures of stopping threads cannot replace that first
exception, as GHC's masking ensures in Haskell (``_ShutdownMask``).
"""

from __future__ import annotations

import asyncio
import functools
import importlib
import logging
import random
import signal
import threading
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any, NoReturn

from vibe.cardano.storage.fs.api import MountPoint
from vibe.core.resource_registry import (
    ResourceRegistry,
    install_signal_relay,
    throw_to_main_from_signal,
    with_registry,
)
from vibe.core.stm import TMVar, Transaction, TVar, atomically, check, put_tmvar, read_tmvar
from vibe.core.timer import timeout

from .config import NodeConfig
from .db_lock import with_lock_db
from .db_marker import check_db_marker
from .db_root_fs import DbRootFS
from .forge_loop import forge_loop
from .inbound_server import (
    run_n2c_server as _run_n2c_server,
)
from .inbound_server import (
    run_n2n_server as _run_n2n_server,
)
from .recovery import LastShutDownWasClean, run_with_checked_db

__all__ = [
    "NodeThreads",
    "install_sig_term_handler",
    "run_node",
    "run_shell",
    "run_with",
    "std_with_checked_db",
]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Thread 2: RECEIVE — the outbound connections to the static peers
# ---------------------------------------------------------------------------


def _cancel_remaining_tasks(loop: asyncio.AbstractEventLoop) -> None:
    """Cancel the loop's remaining tasks and wait for them, before it closes.

    As ``asyncio.run`` does on exit. A linked task still pending when its loop
    closed could no longer be cancelled when the registry closes (the loop
    refuses the callback). A task that fails while it stops is logged by
    ``NodeThreads.fork_linked_task`` once ``shutdown`` is set.
    """
    pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
    if not pending:
        return
    for task in pending:
        task.cancel()
    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))


@dataclass(frozen=True)
class NodePeerSelection:
    """The node-wide peer-selection state every peer-sharing server reads (M7.7.5f).

    ``governor`` keeps the known peers and publishes the share set
    (:class:`~vibe.cardano.network.peer_selection.governor.governor.PeerSelectionGovernor`);
    ``peer_sharing_api`` is the one ``PeerSharingAPI`` of the node, over the
    governor's public state, which every N2N connection's server answers with,
    inbound and outbound; ``inbound_peers`` is where the inbound server
    registers its duplex connections for the governor.
    ``outbound_connections_state`` is the node kernel's
    ``varOutboundConnectionsState`` (a :class:`vibe.core.stm.TVar` of
    :class:`~vibe.cardano.network.peer_selection.governor.outbound_state.OutboundConnectionsState`,
    ``UntrustedState`` at start, NodeKernel.hs:275), which the governor writes
    after every decision (M7.7.17b, :func:`new_node_peer_selection`) and the
    GSM reads as ``isHaaSatisfied`` (NodeKernel.hs:324-329, M7.3.19c).

    Haskell: cardano-node's ``handleSimpleNode`` creates the public state
    variable (``makePublicPeerSelectionStateVar``,
    vendor/cardano-node/cardano-node/src/Cardano/Node/Run.hs:322-596), the
    node kernel builds the ``PeerSharingAPI`` over it (``newPeerSharingAPI``
    in ``initNodeKernel``, ouroboros-consensus NodeKernel.hs:229-570) and
    diffusion runs the governor that writes it.
    """

    governor: Any
    peer_sharing_api: Any
    inbound_peers: Any
    outbound_connections_state: Any = None


def mk_update_outbound_connections_state(
    config: NodeConfig, var: Any
) -> Callable[[Any, Any], None]:
    """The governor's ``updateWithState`` as the Cardano governor defines it (M7.7.17b).

    Haskell: ``cardanoPeerSelectionGovernorArgs``' ``updateWithState``
    (ouroboros-network f4bf3dd0, cardano-diffusion
    ``Cardano/Network/PeerSelection/Governor/Types.hs:150-159``, cited CGT):
    ``readAssociationMode`` over the topology's ``useLedgerPeers``, the node's
    ``PeerSharing`` and the state's ``bootstrapPeersFlag`` (CGT:179-203), then
    ``updateOutboundConnectionsState (outboundConnectionsState associationMode
    psv st)`` (CGT:59-118), where the node's ``updateOutboundConnectionsState``
    writes the kernel's variable only when the state changed
    (ouroboros-consensus 88ae3dbc, ``Ouroboros/Consensus/Node.hs:621-625``).
    The view is ``peerSelectionStateToView`` of the same state
    (``Governor/Types.hs:1224-1320``): established, active and bootstrap sets
    from the governor's state. vibe has no big ledger peers yet (M7.7.18),
    so the big-ledger set is empty and the Genesis row never holds.

    The inputs that are not in the governor's state are fixed at start: the
    node's ``PeerSharing`` (``ncPeerSharing``, cardano-node Run.hs:1022), the
    consensus mode and ``MinBigLedgerPeersForTrustedState``
    (``Cardano.Diffusion.consensusMode`` and ``minNumOfBigLedgerPeers``,
    Run.hs:466, :477) and the topology's ``useLedgerPeers``. Haskell reads
    the last from a ``TVar`` a topology reload rewrites (``useLedgerVar``,
    Run.hs:386, :737); vibe does not reload its topology, so it reads the
    start-up value. A ``NodeConfig`` without a topology (tests) counts as
    ``DontUseLedgerPeers``.
    """
    from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
    from vibe.cardano.network.peer_selection.governor.outbound_state import (
        outbound_connections_state,
        outbound_state_view,
        read_association_mode,
        update_outbound_connections_state,
    )
    from vibe.cardano.node.topology import DontUseLedgerPeers

    use_ledger_peers = (
        config.topology.use_ledger_peers if config.topology is not None else DontUseLedgerPeers()
    )
    peer_sharing = PeerSharing.ENABLED if config.peer_sharing else PeerSharing.DISABLED
    consensus_mode = config.consensus_mode
    min_big_ledger_peers = config.min_big_ledger_peers_for_trusted_state
    no_big_ledger_peers: frozenset[Any] = frozenset()  # M7.7.18

    def update_with_state(tx: Any, st: Any) -> None:
        association_mode = read_association_mode(
            tx, lambda _tx: use_ledger_peers, peer_sharing, st.bootstrap_peers_flag
        )
        view = outbound_state_view(
            st.established_peers, st.active_peers, no_big_ledger_peers, st.bootstrap_peers
        )
        new = outbound_connections_state(
            association_mode,
            view,
            st.local_root_configs,
            consensus_mode,
            st.bootstrap_peers_flag,
            min_big_ledger_peers,
        )
        update_outbound_connections_state(tx, var, new)

    return update_with_state


def new_node_peer_selection(
    config: NodeConfig, *, var_outbound_connections_state: Any = None
) -> NodePeerSelection:
    """The node's :class:`NodePeerSelection`: an empty known-peer set and public state,
    and the kernel's outbound-connections state, which the governor keeps (M7.7.17b).

    The variable starts ``UntrustedState`` (``newTVarIO UntrustedState``,
    ouroboros-consensus ``NodeKernel.hs:275``); the governor's
    ``updateWithState`` (:func:`mk_update_outbound_connections_state`) writes it
    after every decision. In PraosMode the topology's bootstrap setting is
    the governor's first decision (``monitorBootstrapPeersFlag``, cardano-diffusion
    ``Cardano/Network/PeerSelection/Governor/Monitor.hs:392-458``, reading
    ``readUseBootstrapPeers``, the topology's ``extraConfig``, cardano-node
    Run.hs:387); in GenesisMode that decision is skipped (Monitor.hs:427) and
    the flag stays ``DontUseBootstrapPeers``.

    ``var_outbound_connections_state`` is the kernel's variable when the caller
    owns it (the node kernel, M7.3.19c); ``None`` creates it here.
    """
    from vibe.cardano.network.inbound_governor_state import InboundDuplexPeersVar
    from vibe.cardano.network.peer_selection.governor.governor import PeerSelectionGovernor
    from vibe.cardano.network.peer_selection.governor.outbound_state import (
        OutboundConnectionsState,
    )
    from vibe.cardano.network.peersharing_protocol import new_peer_sharing_api
    from vibe.cardano.node.configuration import ConsensusMode
    from vibe.core.stm import TVar

    inbound_peers = InboundDuplexPeersVar()
    if var_outbound_connections_state is None:
        var_outbound_connections_state = TVar(OutboundConnectionsState.UNTRUSTED_STATE)
    governor = PeerSelectionGovernor(
        peer_sharing=config.peer_sharing,
        target_number_of_known_peers=config.target_number_of_known_peers,
        inbound_peers=inbound_peers,
        update_with_state=mk_update_outbound_connections_state(
            config, var_outbound_connections_state
        ),
    )
    if config.consensus_mode is ConsensusMode.PRAOS_MODE and config.topology is not None:
        governor.use_bootstrap_peers(config.topology.extra_config)
    return NodePeerSelection(
        governor=governor,
        peer_sharing_api=new_peer_sharing_api(governor.public_state_var),
        inbound_peers=inbound_peers,
        outbound_connections_state=var_outbound_connections_state,
    )


def _run_receive_thread(
    config: NodeConfig,
    chain_db: Any,
    mempool: Any,
    apps: Any,
    shutdown_event: threading.Event,
    threads: NodeThreads,
    peer_selection_rng: random.Random | None = None,
    peer_selection: NodePeerSelection | None = None,
) -> None:
    """Thread 2: the outbound connections to the static peers.

    Creates its own asyncio event loop and runs a
    :class:`~vibe.cardano.node.static_peers.StaticPeerConnector` on it over
    :func:`~vibe.cardano.node.static_peers.static_peers` of ``config``: one
    dial loop per peer, each established connection's initiator apps
    (``apps``, :func:`~vibe.cardano.node.n2n_apps.mk_initiator_apps`) on a
    linked thread ``Connection <ConnectionId>`` of the node's registry, and
    the duplex connection's responders on this loop, serving ``chain_db``
    and feeding ``mempool``. The fetched blocks reach the ChainDB from the
    block-fetch clients' threads (``addFetchedBlock``), not from here.
    ``peer_selection_rng`` draws the redial fuzz (the governor's
    ``stdGen``).

    Haskell: the outbound half of the diffusion layer's ``runM``
    (ouroboros-network ``ouroboros-network/lib/Ouroboros/Network/Diffusion.hs:101-846``;
    the peer state actions and the governor it starts, :576-830), a
    stand-in for the governor and connection manager over static peers
    (gap entry "no peer-selection governor, connection manager or inbound
    governor: static peers only", ``docs/specs/gaps/networking.md``).

    ``peer_selection`` is the node's :class:`NodePeerSelection`: the
    connector reports the static roots and each connection's promotions and
    failures to its governor, and the duplex connections' peer-sharing
    servers answer with its ``PeerSharingAPI``.
    """
    from .static_peers import StaticPeerConnector, static_peers

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def _main() -> None:
        connector = StaticPeerConnector(
            static_peers(config),
            network_magic=config.network_magic,
            peer_sharing=config.peer_sharing,
            chain_db=chain_db,
            mempool=mempool,
            apps=apps,
            registry=threads.registry,
            rng=peer_selection_rng,
            governor=None if peer_selection is None else peer_selection.governor,
            peer_sharing_api=None if peer_selection is None else peer_selection.peer_sharing_api,
            topology=config.topology,
        )
        await connector.start()
        try:
            # The main thread's shutdown event, read here: no watcher task.
            while not shutdown_event.is_set():
                await asyncio.sleep(0.1)
        finally:
            await connector.stop()

    try:
        loop.run_until_complete(_main())
    except Exception as exc:
        # A linked thread: the registry re-raises this in the main thread
        # and the node exits (forkLinkedThread).
        logger.error("Receive thread error: %s", exc, exc_info=True)
        raise
    finally:
        _cancel_remaining_tasks(loop)
        loop.close()
        logger.info("Receive thread stopped")


# ---------------------------------------------------------------------------
# Thread 3: SERVE — block serving to peers
# ---------------------------------------------------------------------------


def _run_serve_thread(
    config: NodeConfig,
    chain_db: Any,
    mempool: Any,
    shutdown_event: threading.Event,
    fork_linked_task: Callable[
        [asyncio.AbstractEventLoop, str, Coroutine[Any, Any, None]], asyncio.Task[None]
    ]
    | None = None,
    peer_selection: NodePeerSelection | None = None,
) -> None:
    """Thread 3: block serving (inbound N2N + N2C servers).

    Creates its own asyncio event loop. Runs the TCP listener for inbound
    peer connections (``diffusion-remote``) and the Unix socket for local
    clients (``diffusion-local``), each a linked task of the node's registry
    (``fork_linked_task``, ``NodeThreads.fork_linked_task``): a server that
    fails ends the node, as Haskell's diffusion runs the remote and the local
    thread under ``Async.race`` in the node's main thread (``runM``,
    ouroboros-network ``Ouroboros/Network/Diffusion.hs:164, :268-275``, labels
    ``diffusion-local`` :337 and ``diffusion-remote`` :428). Without
    ``fork_linked_task`` they are plain tasks.

    Local state-query gets the node's ``TopLevelConfig`` and the ChainDB
    (``mkNodeToClientApps nodeKernelArgs nodeKernel``, Node.hs:712-717).
    The N2N listener's connections answer peer sharing with the node's
    ``PeerSharingAPI`` and register their duplex peers for its governor
    (``peer_selection``, :class:`NodePeerSelection`).

    On shutdown the servers are cancelled and awaited, each awaiting its
    connection handlers and their mini-protocol tasks; anything still
    pending is cancelled before the loop closes (:func:`_cancel_remaining_tasks`),
    so no task is destroyed pending (Haskell's ``ResourceRegistry`` closes
    every thread it forked before ``withRegistry`` returns).
    """
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def fork(label: str, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        if fork_linked_task is None:
            return loop.create_task(coro, name=label)
        return fork_linked_task(loop, label, coro)

    top_level_config = None if config.protocol_info is None else config.protocol_info.pinfo_config

    async def _main() -> None:
        async_shutdown = asyncio.Event()
        tasks = [
            fork(
                "diffusion-remote",
                _run_n2n_server(
                    config.host,
                    config.port,
                    config.network_magic,
                    None,
                    mempool,
                    async_shutdown,
                    chain_db=chain_db,
                    peer_sharing=config.peer_sharing,
                    peer_sharing_api=(
                        None if peer_selection is None else peer_selection.peer_sharing_api
                    ),
                    inbound_peers=None if peer_selection is None else peer_selection.inbound_peers,
                ),
            )
        ]
        if config.socket_path is not None:
            tasks.append(
                fork(
                    "diffusion-local",
                    _run_n2c_server(
                        config.socket_path,
                        config.network_magic,
                        chain_db,
                        mempool,
                        async_shutdown,
                        top_level_config=top_level_config,
                    ),
                )
            )
        try:
            # The main thread's shutdown event, read here: no watcher task.
            while not shutdown_event.is_set():
                await asyncio.sleep(0.1)
        finally:
            async_shutdown.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    try:
        loop.run_until_complete(_main())
    except Exception as exc:
        # A linked thread, as above.
        logger.error("Serve thread error: %s", exc, exc_info=True)
        raise
    finally:
        _cancel_remaining_tasks(loop)
        loop.close()
        logger.info("Serve thread stopped")


def _preimport_modules() -> None:
    """Force-import all modules used by worker threads.

    Python's import lock causes deadlocks when multiple threads
    try to import the same module simultaneously at startup.
    Pre-importing resolves all lazy imports on the main thread.
    """
    import vibe.cardano.consensus.protocol.leader  # noqa: F401
    import vibe.cardano.crypto.kes  # noqa: F401
    import vibe.cardano.crypto.vrf  # noqa: F401
    import vibe.cardano.forge.block  # noqa: F401
    import vibe.cardano.network.blockfetch.codec  # noqa: F401
    import vibe.cardano.network.blockfetch_client  # noqa: F401
    import vibe.cardano.network.blockfetch_logic  # noqa: F401
    import vibe.cardano.network.blockfetch_protocol  # noqa: F401
    import vibe.cardano.network.chainsync  # noqa: F401
    import vibe.cardano.network.chainsync_client  # noqa: F401
    import vibe.cardano.network.chainsync_protocol  # noqa: F401
    import vibe.cardano.network.handshake_protocol  # noqa: F401
    import vibe.cardano.network.keepalive_protocol  # noqa: F401
    import vibe.cardano.node.kernel_fetch  # noqa: F401
    import vibe.cardano.node.n2n_apps  # noqa: F401
    import vibe.cardano.node.n2n_connection  # noqa: F401
    import vibe.cardano.node.n2n_trace  # noqa: F401
    import vibe.cardano.node.static_peers  # noqa: F401
    import vibe.cardano.serialization.block  # noqa: F401
    import vibe.core.multiplexer  # noqa: F401

    try:
        import vibe.core.protocols.runner  # noqa: F401
    except ImportError:
        pass
    # With the mempool's applyTx path (M7.8.9: inject_txs, ledger.api.mempool,
    # the Conway rules, node_ledger): its first transaction would import them
    # lazily, in a registry thread (addLocalTxs, the N2N writer or the sync
    # watcher), and the imports count against the 1 s soft timeout.
    import vibe.cardano.consensus.hardfork.combinator.inject_txs  # noqa: F401
    import vibe.cardano.ledger.api.mempool  # noqa: F401
    import vibe.cardano.ledger.eras.conway.rules.ledger  # noqa: F401
    import vibe.cardano.ledger.eras.conway.rules.mempool  # noqa: F401
    import vibe.cardano.ledger.eras.conway.rules.utxow  # noqa: F401
    import vibe.cardano.mempool.node_ledger  # noqa: F401
    import vibe.cardano.serialization.legacy_cbor  # noqa: F401
    import vibe.core.stm  # noqa: F401

    for name in _WORKER_LAZY_MODULES:
        importlib.import_module(name)


_WORKER_LAZY_MODULES: tuple[str, ...] = (
    "vibe.cardano.binary.group",
    "vibe.cardano.consensus.byron.ledger",
    "vibe.cardano.consensus.byron.serialisation",
    "vibe.cardano.consensus.forecast",
    "vibe.cardano.consensus.hardfork.cardano.can_hard_fork",
    "vibe.cardano.consensus.hardfork.cardano.chain_sel",
    "vibe.cardano.consensus.hardfork.cardano.node_to_client_versions",
    "vibe.cardano.consensus.hardfork.cardano.query_hf",
    "vibe.cardano.consensus.hardfork.combinator.basics",
    "vibe.cardano.consensus.hardfork.combinator.ledger",
    "vibe.cardano.consensus.hardfork.combinator.mempool",
    "vibe.cardano.consensus.hardfork.combinator.protocol",
    "vibe.cardano.consensus.hardfork.combinator.query_answer",
    "vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client",
    "vibe.cardano.consensus.hardfork.combinator.serialise_query_result",
    "vibe.cardano.consensus.ledger.snapshot",
    "vibe.cardano.consensus.ledger.tables",
    "vibe.cardano.consensus.miniprotocol.local_state_query",
    "vibe.cardano.consensus.miniprotocol.local_state_query.codec",
    "vibe.cardano.consensus.miniprotocol.local_state_query.server",
    "vibe.cardano.consensus.miniprotocol.local_tx_monitor",
    "vibe.cardano.consensus.miniprotocol.local_tx_monitor.codec",
    "vibe.cardano.consensus.miniprotocol.local_tx_monitor.server",
    "vibe.cardano.consensus.miniprotocol.local_tx_submission",
    "vibe.cardano.consensus.miniprotocol.local_tx_submission.codec",
    "vibe.cardano.consensus.miniprotocol.local_tx_submission.server",
    "vibe.cardano.consensus.protocol.hotkey",
    "vibe.cardano.consensus.shelley.query_tables",
    "vibe.cardano.consensus.shelley.snapshot_codec",
    "vibe.cardano.crypto.kes_serialization",
    "vibe.cardano.crypto.text_envelope",
    "vibe.cardano.forge.forging",
    "vibe.cardano.ledger.api.query_codec",
    "vibe.cardano.ledger.api.state_query",
    "vibe.cardano.ledger.core._aeson",
    "vibe.cardano.ledger.core._ledger_json",
    "vibe.cardano.ledger.core.plutus.data",
    "vibe.cardano.ledger.core.plutus.evaluate",
    "vibe.cardano.ledger.core.plutus.to_plutus_data",
    "vibe.cardano.ledger.core.plutus.tx_info",
    "vibe.cardano.ledger.core.slot",
    "vibe.cardano.ledger.core.state.account",
    "vibe.cardano.ledger.core.state.governance",
    "vibe.cardano.ledger.core.translation",
    "vibe.cardano.ledger.eras.allegra.translation",
    "vibe.cardano.ledger.eras.alonzo.genesis",
    "vibe.cardano.ledger.eras.alonzo.plutus",
    "vibe.cardano.ledger.eras.alonzo.plutus.collect",
    "vibe.cardano.ledger.eras.alonzo.plutus.context",
    "vibe.cardano.ledger.eras.alonzo.plutus.evaluate",
    "vibe.cardano.ledger.eras.alonzo.plutus.tx_info",
    "vibe.cardano.ledger.eras.alonzo.pparams",
    "vibe.cardano.ledger.eras.alonzo.rules",
    "vibe.cardano.ledger.eras.alonzo.rules.bbody",
    "vibe.cardano.ledger.eras.alonzo.rules.utxo",
    "vibe.cardano.ledger.eras.alonzo.rules.utxos",
    "vibe.cardano.ledger.eras.alonzo.rules.utxow",
    "vibe.cardano.ledger.eras.alonzo.script_integrity",
    "vibe.cardano.ledger.eras.alonzo.translation",
    "vibe.cardano.ledger.eras.alonzo.utxo",
    "vibe.cardano.ledger.eras.babbage.collateral",
    "vibe.cardano.ledger.eras.babbage.pparams",
    "vibe.cardano.ledger.eras.babbage.rules.utxo",
    "vibe.cardano.ledger.eras.babbage.rules.utxos",
    "vibe.cardano.ledger.eras.babbage.translation",
    "vibe.cardano.ledger.eras.babbage.tx_out",
    "vibe.cardano.ledger.eras.babbage.utxo",
    "vibe.cardano.ledger.eras.byron.binary",
    "vibe.cardano.ledger.eras.byron.chain.common",
    "vibe.cardano.ledger.eras.byron.chain.genesis_utxo",
    "vibe.cardano.ledger.eras.conway._genesis_json",
    "vibe.cardano.ledger.eras.conway._transition",
    "vibe.cardano.ledger.eras.conway.governance._wire",
    "vibe.cardano.ledger.eras.conway.governance.drep_pulser",
    "vibe.cardano.ledger.eras.conway.governance.enact",
    "vibe.cardano.ledger.eras.conway.governance.proposals",
    "vibe.cardano.ledger.eras.conway.governance.state",
    "vibe.cardano.ledger.eras.conway.rules.bbody",
    "vibe.cardano.ledger.eras.conway.rules.cert",
    "vibe.cardano.ledger.eras.conway.rules.certs",
    "vibe.cardano.ledger.eras.conway.rules.deleg",
    "vibe.cardano.ledger.eras.conway.rules.enact",
    "vibe.cardano.ledger.eras.conway.rules.epoch",
    "vibe.cardano.ledger.eras.conway.rules.gov",
    "vibe.cardano.ledger.eras.conway.rules.govcert",
    "vibe.cardano.ledger.eras.conway.rules.hard_fork",
    "vibe.cardano.ledger.eras.conway.rules.new_epoch",
    "vibe.cardano.ledger.eras.conway.rules.ratify",
    "vibe.cardano.ledger.eras.conway.rules.tickf",
    "vibe.cardano.ledger.eras.conway.rules.utxo",
    "vibe.cardano.ledger.eras.conway.rules.utxos",
    "vibe.cardano.ledger.eras.conway.scripts",
    "vibe.cardano.ledger.eras.conway.translation",
    "vibe.cardano.ledger.eras.conway.tx_info",
    "vibe.cardano.ledger.eras.conway.tx_info_v1v2",
    "vibe.cardano.ledger.eras.conway.tx_info_v3",
    "vibe.cardano.ledger.eras.conway.tx_wits",
    "vibe.cardano.ledger.eras.conway.utxo",
    "vibe.cardano.ledger.eras.mary.translation",
    "vibe.cardano.ledger.eras.mary.value",
    "vibe.cardano.ledger.eras.shelley._genesis_json",
    "vibe.cardano.ledger.eras.shelley.api.byron_translation",
    "vibe.cardano.ledger.eras.shelley.api.forecast",
    "vibe.cardano.ledger.eras.shelley.api.validation",
    "vibe.cardano.ledger.eras.shelley.api.wallet",
    "vibe.cardano.ledger.eras.shelley.governance",
    "vibe.cardano.ledger.eras.shelley.incremental_stake",
    "vibe.cardano.ledger.eras.shelley.pparams",
    "vibe.cardano.ledger.eras.shelley.pulsing_reward",
    "vibe.cardano.ledger.eras.shelley.rules.bbody",
    "vibe.cardano.ledger.eras.shelley.rules.deleg",
    "vibe.cardano.ledger.eras.shelley.rules.ledgers",
    "vibe.cardano.ledger.eras.shelley.rules.pool",
    "vibe.cardano.ledger.eras.shelley.rules.pool_reap",
    "vibe.cardano.ledger.eras.shelley.rules.rupd",
    "vibe.cardano.ledger.eras.shelley.rules.snap",
    "vibe.cardano.ledger.eras.shelley.rules.tick",
    "vibe.cardano.ledger.eras.shelley.rules.utxo",
    "vibe.cardano.ledger.non_integral",
    "vibe.cardano.ledger.state_store.ledger",
    "vibe.cardano.ledger.state_store.load",
    "vibe.cardano.ledger.state_store.rows",
    "vibe.cardano.ledger.state_store.snapshots",
    "vibe.cardano.ledger.state_store.views",
    "vibe.cardano.mempool.tx_submission",
    "vibe.cardano.network.blockfetch.server_codec",
    "vibe.cardano.network.blockfetch_decision_genesis",
    "vibe.cardano.network.blockfetch_server",
    "vibe.cardano.network.handshake.node_to_node_version",
    "vibe.cardano.network.handshake.node_to_node_versions",
    "vibe.cardano.network.handshake.server",
    "vibe.cardano.network.node_to_client.local_chain_sync.server",
    "vibe.cardano.network.node_to_client.versions",
    "vibe.cardano.network.peer_selection.governor.types",
    "vibe.cardano.network.peer_selection.state",
    "vibe.cardano.network.peer_selection.state.known_peers",
    "vibe.cardano.network.peersharing_protocol",
    "vibe.cardano.network.txsubmission.cardano_codec",
    "vibe.cardano.node.cardano_config",
    "vibe.cardano.node.genesis_config",
    "vibe.cardano.node.kernel_api",
    "vibe.cardano.node.parsers",
    "vibe.cardano.node.pom",
    "vibe.cardano.node.protocol._credentials",
    "vibe.cardano.node.protocol._ghc_read",
    "vibe.cardano.node.protocol.byron",
    "vibe.cardano.node.protocol.cardano",
    "vibe.cardano.node.protocol.checkpoints",
    "vibe.cardano.node.protocol.shelley",
    "vibe.cardano.node.topology",
    "vibe.cardano.node.topology_json",
    "vibe.cardano.protocol.tpraos.overlay",
    "vibe.cardano.storage.chain_db.chain_sel",
    "vibe.cardano.storage.immutable_db.stream",
    "vibe.cardano.storage.ledger_db.diff",
    "vibe.cardano.storage.ledger_db.ext_ledger",
    "vibe.cardano.storage.ledger_db.forker",
    # Third-party, imported inside a function by the modules above.
    "yaml",
)
"""Modules the worker threads would import lazily, imported by :func:`_preimport_modules` (M7.7.12f row 22).

Every module that an ``import`` reaches, transitively, from the mempool, the
local state query, local tx-submission and local tx-monitor servers, the N2N
inbound server's mini-protocol bundle, the ledger rules and the Plutus
evaluation (the paths of the N2C/N2N workers, ``addBlockRunner`` and the
mempool's sync), following top-level and function-local imports alike (a
module loaded at top level can import lazily: the LSQ codec's
``consensus.ledger.query`` imports ``query_answer`` inside ``answer_query``),
less those the imports above already load. A lazy first import on a worker
thread takes the import system's per-module lock (``_ModuleLock``) and the
module's top-level code runs under it: a cancel that lands there (a worker's
cancel, the registry's close) can leave that lock held, and the next thread
to import the module deadlocks. Imported here, on the main thread before any
thread starts, such an ``import`` is a ``sys.modules`` look-up. Haskell has no
counterpart: GHC links and initialises every module before ``main`` runs.
``tests/node/test_throw_safe_runtime.py`` recomputes the closure from the
sources and fails if a module in it is not loaded after
:func:`_preimport_modules`; the sqlite LedgerDB flavor (not selectable,
D6), the test helpers and Mithril are left out.
"""


# ---------------------------------------------------------------------------
# Run shell
# ---------------------------------------------------------------------------

_ORDERLY_STOP_GRACE_S = 1.0
"""Seconds the shell waits for threads to stop on the shutdown event before
the registry cancels them (vibe-only: Haskell threads only get cancelled; the
registry's own cancel wait is ``THREAD_CANCEL_GRACE_S``)."""


class _ShutdownMask:
    """Python's stand-in for GHC's masking of the node's exit path.

        In GHC the exception that ends the node propagates through ``catch``
        handlers (``bracket`` releases, ``onExceptionIf`` in Recovery.hs:157-160,
        the top-level ``catches`` in TopLevel.hs:135-160), and every handler runs
        with asynchronous exceptions masked. The ``throwTo`` of a later ``SIGTERM``
        or ``SIGINT`` (TopLevel.hs:101-105, GHC's ``install_interrupt_handler``)
        therefore waits and is never delivered: the first exception decides the
        clean marker and the exit status, and the ChainDB close finishes.

        CPython cannot mask, and its signal handlers run in the main thread
        whichever thread the kernel picked, so ``pthread_sigmask`` on the main
        thread would not hold them back. Instead the handlers check this flag:
        once set, a signal is logged and dropped, and its handler is reset to the
        default action, so a second one kills the process (``CatchOnce`` for
        ``SIGTERM``; GHC's RTS also ends the process on a second ``^C``). The flag
        is set by the handlers themselves before they hand their exception to the
    ``vibe-signals`` relay (which throws it to the main thread), and by the shell as
        soon as the main thread leaves its wait, and it stays set until exit.
    """

    def __init__(self) -> None:
        self.masked = False


_SHUTDOWN_MASK = _ShutdownMask()


def install_sig_term_handler() -> None:
    """Make ``SIGTERM`` raise ``SystemExit(0)`` in the main thread, once.

    cardano-node's handler throws ``ExitSuccess`` to the main thread (during
    start-up an internal exception that its top level also turns into
    ``ExitSuccess``) and is installed ``CatchOnce``: a second ``SIGTERM``
    gets the default action and kills the process. ``ExitSuccess`` is not a
    corruption, so the clean marker is written. While the node is already
    ending the signal is dropped (:class:`_ShutdownMask`).

    The handler does not raise (M7.7.12f core-B): it hands ``SystemExit(0)``
    to the ``vibe-signals`` relay thread, which throws it to the main thread
    (``vibe.core.resource_registry.throw_to_main_from_signal``), as
    ``throwSigTerm`` is a ``throwTo`` from the handler's own thread. A raised
    exception bypassed every mask (the survey left the STM commit lock, a
    ``MaskedLock`` or the main thread's mask depth behind after 32 to 58 of
    300 start-up ``SIGTERM`` s); the throw waits while the main thread is
    masked and wakes it when it blocks.

    Haskell: ``installSigTermHandler``/``throwSigTerm``
    (TopLevel.hs:101-121), installed at Run.hs:188 and Run.hs:462.
    """
    install_signal_relay()

    def handler(signum: int, frame: object) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        if _SHUTDOWN_MASK.masked:
            logger.warning("Received SIGTERM while the node is already ending: ignored")
            return
        _SHUTDOWN_MASK.masked = True
        logger.info("Received SIGTERM: shutting down")
        throw_to_main_from_signal(SystemExit(0))

    signal.signal(signal.SIGTERM, handler)


def _install_sig_int_handler() -> None:
    """``SIGINT`` throws ``KeyboardInterrupt`` (GHC's ``UserInterrupt``) to main, unless masked.

    The same as Python's default handler except while the node is ending
    (:class:`_ShutdownMask`), and except that the exception goes through the
    ``vibe-signals`` relay as a throw to the main thread instead of being
    raised in the handler (M7.7.12f core-B; see :func:`install_sig_term_handler`).
    Haskell: GHC's ``install_interrupt_handler`` (``GHC.TopHandler``), which
    throws ``UserInterrupt`` to the main thread.
    """
    install_signal_relay()

    def handler(signum: int, frame: object) -> None:
        if _SHUTDOWN_MASK.masked:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            logger.warning("Received SIGINT while the node is already ending: ignored")
            return
        _SHUTDOWN_MASK.masked = True
        throw_to_main_from_signal(KeyboardInterrupt())

    signal.signal(signal.SIGINT, handler)


def std_with_checked_db[A](
    db_path: Path | str,
    network_magic: int,
    body: Callable[[LastShutDownWasClean, Callable[[Any, Callable[[], A]], A]], A],
) -> A:
    """Check the marker, take the lock, then run ``body`` under the clean marker.

    The marker is checked first, before ``lock`` is created, because a
    directory with no marker must be empty. ``db_path`` is the database root
    (Haskell passes ``immutableDbPath``, the root when all DBs share one path).
    The ``DbRootFS`` is also the marker's ``HasBlockIO``: vibe fsyncs a new
    marker, Haskell does not (``db_marker`` module docstring).

    Haskell: ``stdWithCheckedDB`` (Node.hs:822-848).
    """
    mount_point = MountPoint(str(db_path))
    has_fs = DbRootFS(mount_point)
    error = check_db_marker(has_fs, mount_point, network_magic, has_fs)
    if error is not None:
        raise error
    with with_lock_db(mount_point):
        return run_with_checked_db(has_fs, body)


@dataclass
class NodeThreads:
    """What ``start_threads`` gets: the registry and the shutdown event.

    ``fork_linked_thread`` forks on the registry (``forkLinkedThread``) and
    remembers when the thread ends, so that the shell can wait for threads
    that stop on ``shutdown`` before the registry cancels the rest.

    Once ``shutdown`` is set the node is already ending, and a thread that
    fails while it stops is logged instead of linked: in Haskell the threads
    are only cancelled at that point, and the link ignores their
    ``AsyncCancelled``, so the exception that ended the node decides the
    exit status and the clean marker.

    Each thread's end is a ``TVar`` written by the ending thread itself, after
    its outcome is recorded (the registry thread's done callback, which runs
    masked), and :meth:`stop` waits for them in one STM ``retry`` (M7.7.12f
    survey row 23). With a ``threading.Event`` per thread, a throw to the
    main thread (a linked failure, the relayed ``SIGTERM``) that landed right
    after the acquire in ``Event.wait`` left the event's lock held, and the
    thread's own ``set`` then blocked forever, past the registry's cancel.
    Haskell: an ``Async`` 's result ``TMVar``, filled by the thread under
    ``mask`` and read with STM (``waitCatch``), under io-classes ``timeout``.
    """

    registry: ResourceRegistry
    shutdown: threading.Event = field(default_factory=threading.Event)
    _stopped: list[TVar] = field(default_factory=list)

    def fork_linked_thread(self, label: str, body: Callable[[], object]) -> None:
        stopped = TVar(False)

        def run() -> object:
            try:
                return body()
            except Exception as exc:
                if not self.shutdown.is_set():
                    raise
                logger.warning(
                    "Thread %r failed while stopping (not linked: the node is already ending): %r",
                    label,
                    exc,
                )
                return None

        def ended() -> None:  # in the ending thread, masked, after its outcome
            atomically(lambda tx: tx.write(stopped, True))

        self.registry.fork_linked_thread(label, run).add_done_callback(ended)
        self._stopped.append(stopped)

    def fork_linked_task(
        self,
        loop: asyncio.AbstractEventLoop,
        label: str,
        coro: Coroutine[Any, Any, None],
    ) -> asyncio.Task[None]:
        """Fork ``coro`` on ``loop`` as a linked task of the registry.

        The asyncio twin of :meth:`fork_linked_thread`, with the same rule:
        once ``shutdown`` is set, an exception is logged and not linked.
        Cancellation is not a failure (the registry ignores a cancelled task).
        Call it from a thread the registry forked, or from its loop.

        Haskell: ``forkLinkedThread`` (resource-registry, ``RR:1431-1449``),
        here through the vibe-only ``ResourceRegistry.fork_linked_task``.
        """

        async def run() -> None:
            try:
                await coro
            except Exception as exc:
                if not self.shutdown.is_set():
                    raise
                logger.warning(
                    "Task %r failed while stopping (not linked: the node is already ending): %r",
                    label,
                    exc,
                )

        body = run()
        try:
            return self.registry.fork_linked_task(loop, label, body)
        except BaseException:
            body.close()
            coro.close()
            raise

    def stop(self, grace: float) -> None:
        """Set ``shutdown`` and wait up to ``grace`` seconds for the threads to end.

        Transactions blocked in ``retry`` (the forge loop's ``knownSlotWatcher``
        read) are woken, so that they see ``shutdown`` at once rather than at
        their next one-second re-check.
        """
        from vibe.core.stm import wake_retrying

        self.shutdown.set()
        wake_retrying()
        stopped = list(self._stopped)

        def all_stopped(tx: Transaction) -> bool:
            for ended in stopped:
                check(tx.read(ended))
            return True

        if stopped:
            timeout(max(0.0, grace), all_stopped)


_FOREVER = threading.Event()

_MAIN_WAIT_SLICE_S = 0.5
"""How long the main thread's wait for the node's end blocks at a time (vibe-only).

CPython runs a Python signal handler only in the main thread, at its next
bytecode. When the kernel delivers a process-directed ``SIGTERM`` to another
thread while the main thread is parked in an ``Event.wait()`` without a
timeout (a ``pthread_cond_wait`` in CPython 3.14 on macOS), nothing wakes the
main thread and the handler never runs: the stub node hung on ``SIGTERM``
once in 150 loaded runs, and a probe that blocks ``SIGTERM`` in the main
thread hangs every time. A bounded wait returns, and the handler runs, at most
this much later. GHC's RTS turns a signal into a ``throwTo`` to the main
thread whichever OS thread received it (TopLevel.hs:101-105), so Haskell has
no such wait. Linked failures and cancels wake the main thread directly
(``vibe.core.resource_registry``'s ``SIGUSR2``) and are not delayed by it.
"""


def _run_threads_until_exception(
    registry: ResourceRegistry,
    start_threads: Callable[[NodeThreads], None],
    first_box: list[BaseException],
) -> NoReturn:
    """Run the node's threads on ``registry`` until an exception ends the node; close the registry.

    ``registry`` is the one the ChainDB was opened in: it holds the ChainDB's
    background threads and its ``closeDB``, and the node's threads are forked
    on it after them. The main thread owns the registry and blocks; it leaves
    only by an exception (a signal, or a linked thread's failure, the
    ChainDB's included). From then on signals are masked
    (:class:`_ShutdownMask`). The node threads get the shutdown event, then
    the registry is closed: every thread is cancelled newest first (the node
    threads, then the ChainDB's), then the resources are freed newest first
    (``closeDB`` among them, after the threads). All this happens before the
    first exception reaches ``run_with_checked_db``, so vibe writes the clean
    marker only after the close; Haskell writes it first and closes the
    ChainDB when ``withRegistry`` ends in ``runWith`` (Node.hs:481-483, :547).
    The first exception goes into ``first_box`` for the shell's guard
    (:func:`run_with`).

    A thread that fails while it stops cannot replace the first exception.
    For the node threads :class:`NodeThreads` logs it. For the ChainDB's
    threads, forked on the registry directly, the shell keeps the first
    exception here and in :func:`run_with` and logs the other one. In Haskell
    the threads are cancelled at this point and the link ignores their
    ``AsyncCancelled`` (``linkToRegistry``, resource-registry ^>=0.4
    ``Control.ResourceRegistry``, not vendored, ``Control/ResourceRegistry.hs``
    ``forkLinkedThread``/``linkTo``); a copy or
    GC that raised something else after the ``SIGTERM`` would be thrown to the
    main thread once ``closeRegistry``'s mask ends. vibe keeps the first
    exception instead, the same rule as for the node threads and for signals.

    Haskell: ``withRegistry`` around the node in ``runWith`` (Node.hs:483) and
    ``llrnRunDataDiffusion``, which runs until an exception.
    """
    threads = NodeThreads(registry)
    try:
        start_threads(threads)
        while True:
            _FOREVER.wait(_MAIN_WAIT_SLICE_S)  # a signal is handled within one slice
    except BaseException as exc:
        _SHUTDOWN_MASK.masked = True
        first = exc
    first_box.append(first)
    for step, what in (
        (lambda: threads.stop(_ORDERLY_STOP_GRACE_S), "Stopping the node threads"),
        (registry.close_registry, "ChainDB close"),
    ):
        try:
            step()
        except BaseException as exc:
            if exc is not first:
                logger.error(
                    "%s failed while the node was ending: %r (the node ends with %r)",
                    what,
                    exc,
                    first,
                )
    raise first


#: ``open_node(registry, last_shutdown_was_clean)``: the ChainDB opened in
#: ``registry`` and the function that starts the node's threads.
type OpenNode[DB] = Callable[[ResourceRegistry, bool], tuple[DB, Callable[[NodeThreads], None]]]


def run_with[DB](db_path: Path | str, network_magic: int, open_node: OpenNode[DB]) -> NoReturn:
    """``runWith``'s storage half: checked DB, registry, ChainDB open, threads until an exception.

    ``open_node`` opens the ChainDB in the registry (validating everything
    when the last shutdown was unclean) and returns it with the function that
    starts the node's threads. Never returns: the node ends with an
    exception. The registry is created inside the checked DB and before the
    open, as Haskell's (Node.hs:481-483); once the node threads ran, the
    first exception that ended them is the one that leaves (a linked failure
    the registry raises again on exit is logged, see
    :func:`_run_threads_until_exception`).

    No signal handlers are installed (:func:`run_shell` does), so tests run
    it in-process.

    Haskell: ``runWith`` (Node.hs:481-547) inside ``stdWithCheckedDB``.
    """

    def body(
        last_shutdown_was_clean: LastShutDownWasClean,
        continue_with_clean_chain_db: Callable[[DB, Callable[[], NoReturn]], NoReturn],
    ) -> NoReturn:
        first_box: list[BaseException] = []
        try:
            with with_registry() as registry:
                chain_db, start_threads = open_node(registry, last_shutdown_was_clean.value)
                continue_with_clean_chain_db(
                    chain_db,
                    lambda: _run_threads_until_exception(registry, start_threads, first_box),
                )
        except BaseException as exc:
            if first_box and exc is not first_box[0]:
                logger.error(
                    "Ignoring %r raised while closing the node's registry; the node ends with %r",
                    exc,
                    first_box[0],
                )
                raise first_box[0] from exc
            raise
        raise AssertionError("the node ended without an exception")  # pragma: no cover

    std_with_checked_db(db_path, network_magic, body)
    raise AssertionError("the node ended without an exception")  # pragma: no cover


def run_shell[DB](db_path: Path | str, network_magic: int, open_node: OpenNode[DB]) -> NoReturn:
    """Run a node: the signal handlers, then :func:`run_with`.

    Haskell: ``runWith`` (Node.hs:467-547) inside ``stdWithCheckedDB``; the
    ``SIGTERM`` handler is installed again here, as cardano-node does before
    it starts the node (``SigTermDuringRuntime``, Run.hs:462).
    """
    install_sig_term_handler()
    _install_sig_int_handler()
    run_with(db_path, network_magic, open_node)


def _open_node(
    config: NodeConfig,
    registry: ResourceRegistry,
    last_shutdown_was_clean: bool,
    *,
    start_threads: Callable[[NodeConfig, Any, NodeThreads], None] | None = None,
    rng: random.Random | None = None,
) -> tuple[Any, Callable[[NodeThreads], None]]:
    """Open the node's ChainDB in ``registry``, as ``runWith`` does before ``continueWithCleanChainDB``.

    In Haskell's order (Node.hs:507-545):

    * the random generators: ``rng`` (default ``random.Random()`` from OS
      entropy, ``newStdGen`` in ``stdLowLevelRunNodeArgsIO``, Node.hs:1080,
      :1101) split four times, in ``runWith``'s ``where`` order (Node.hs:481,
      :661-664): the GSM's anti thundering herd, peer selection, keep-alive,
      the N2N apps, and the rest is ``snapshotDelayRng``. Four have users:
      the GSM's draws its 0-300 s bonus (``gsmAntiThunderingHerd``),
      peer selection's is the static-peer connector's redial fuzz, the N2N
      apps' goes to ``mkApps`` (:func:`~vibe.cardano.node.n2n_apps.mk_initiator_apps`),
      the rest to the ChainDB's snapshot runner. The keep-alive generator is
      drawn and unused;
    * ``hasBeenCaughtUp <- GSM.newHasBeenCaughtUp`` (GSM.hs:590-591; ``runWith``,
      Node.hs:481, :514);
    * ``sanityCheckSnapshotPolicyArgs`` (Snapshots.hs:875-876) of the configured
      policy, in ``runWith`` (Node.hs:481, :526-529): each issue is traced
      (logged); the node goes on, as Haskell's does;
    * ``openChainDB registry cfg initLedger`` (Node.hs:850-883, called at
      :531-545) with ``stdMkChainDbHasFS`` of the database path for both file
      systems (Node.hs:1035-1040), ``updateChainDbDefaults`` of the node's
      tracer, query batch size and snapshot policy (Node.hs:1154-1164, used at
      :1111), ``CardanoStorageConfig`` of the protocol parameters and
      ``customiseArgs =
      delaySnapshotsOnceCaughtUp hasBeenCaughtUp . maybeValidateAll``
      (Node.hs:516-522, :896-907; no LoE, no ``llrnCustomiseChainDbArgs``).

    The era ledgers are registered on this thread before the open
    (``era_ledger``'s module-global registration), so the replay here and the
    ChainDB's background threads see the same ones.

    The returned function starts the node's threads with ``start_threads``
    (default :func:`_start_node_threads` with the GSM's, the N2N apps' and
    peer selection's generators, ``hasBeenCaughtUp`` and the complete ChainDB
    arguments bound; tests pass a stub, called as
    ``start_threads(config, chain_db, threads)``). The kernel records its
    initial GSM state there (``initInternalState``, NodeKernel.hs:488-496,
    :func:`~vibe.cardano.node.kernel_gsm.init_gsm_state`); until then the
    ChainDB's snapshot runner waits, as Haskell's does (GSM.hs:603-605).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.combinator.ledger import era_ledger
    from vibe.cardano.storage.chain_db.args import default_args
    from vibe.cardano.storage.ledger_db.snapshot_policy import (
        DEFAULT_SNAPSHOT_POLICY_ARGS,
        display_sanity_check_issue,
        sanity_check_snapshot_policy_args,
    )

    from .chain_db_open import (
        cardano_storage_config,
        delay_snapshots_once_caught_up,
        maybe_validate_all,
        open_chain_db,
        split_gen,
        std_mk_chain_db_has_fs,
        update_chain_db_defaults,
    )
    from .chain_db_trace import node_chain_db_tracer
    from .gsm import new_has_been_caught_up

    pinfo, params = config.protocol_info, config.cardano_protocol_params
    if pinfo is None or params is None:
        raise ValueError(
            "the node opens its ChainDB from protocolInfoCardano: NodeConfig needs "
            "protocol_info and cardano_protocol_params"
        )
    logger.info(
        "Starting vibe-node (magic=%d, %s:%d, producer=%s, %d peers)",
        config.network_magic,
        config.host,
        config.port,
        config.is_block_producer,
        len(config.peers),
    )
    root = random.Random() if rng is None else rng
    gsm_anti_thundering_herd, rng1 = split_gen(root)
    peer_selection_rng, rng2 = split_gen(rng1)
    _keep_alive_rng, rng3 = split_gen(rng2)
    ntn_apps_rng, snapshot_delay_rng = split_gen(rng3)

    has_been_caught_up = new_has_been_caught_up()
    maybe_validate = maybe_validate_all(last_shutdown_was_clean)
    delay_snapshots = delay_snapshots_once_caught_up(has_been_caught_up)

    policy = (
        DEFAULT_SNAPSHOT_POLICY_ARGS
        if config.snapshot_policy_args is None
        else config.snapshot_policy_args
    )
    k = pinfo.pinfo_config.protocol.k
    for issue in sanity_check_snapshot_policy_args(k, policy):
        logger.warning("Sanity check: %s", display_sanity_check_issue(issue))
    defaults = update_chain_db_defaults(
        default_args(),
        tracer=node_chain_db_tracer(),
        snapshot_policy_args=policy,
        query_batch_size=config.query_batch_size,
    )
    mk_has_fs = std_mk_chain_db_has_fs(config.db_path)
    era_ledger(CardanoEra.CONWAY)  # registers the real era ledgers on this thread
    chain_db, final_args = open_chain_db(
        registry,
        pinfo.pinfo_config,
        pinfo.pinfo_init_ledger,
        mk_has_fs,
        mk_has_fs,
        cardano_storage_config(params),
        snapshot_delay_rng=snapshot_delay_rng,
        flavor_args=_ledger_db_backend_args(config.ledger_db_backend),
        def_args=defaults,
        customise=lambda args: delay_snapshots(maybe_validate(args)),
    )
    start = (
        functools.partial(
            _start_node_threads,
            ntn_apps_rng=ntn_apps_rng,
            peer_selection_rng=peer_selection_rng,
            gsm_anti_thundering_herd=gsm_anti_thundering_herd,
            has_been_caught_up=has_been_caught_up,
            chain_db_args=final_args,
        )
        if start_threads is None
        else start_threads
    )

    def start_node(threads: NodeThreads) -> None:
        start(config, chain_db, threads)

    return chain_db, start_node


def _ledger_db_backend_args(name: str) -> Any:
    """The LedgerDB backend arguments ``NodeConfig.ledger_db_backend`` names.

    ``"in-memory"`` gives ``None``, so ``open_chain_db`` uses its default,
    V2 in memory with the Cardano table upgrade (``selectorToArgs
    V2InMemory = InMemory.mkInMemoryArgs``, cardano-node
    Configuration/LedgerDB.hs:80-81); ``"sqlite"`` the sqlite ledger store
    backend under ``<db>/ledger/`` (vibe's on-disk backend in ``V2LSM``'s
    place, :class:`~vibe.cardano.storage.ledger_db.v2.sqlite_handle.SqliteArgs`).
    """
    if name == "in-memory":
        return None
    if name == "sqlite":
        from vibe.cardano.storage.ledger_db.v2.sqlite_handle import SqliteArgs

        return SqliteArgs()
    raise ValueError(f"unknown LedgerDB backend {name!r}: 'in-memory' or 'sqlite'")


def _trace_mempool(ev: object) -> None:
    """``TraceMempool``'s tracer: the mempool's events at debug level (``TraceEventMempool``)."""
    logger.debug("TraceMempool %r", ev)


#: ``hfbtBackoffDelay = pure $ BackoffDelay 60`` (Node.hs:552).
_BTIME_BACKOFF_DELAY_S = 60
#: ``hfbtMaxClockRewind = secondsToNominalDiffTime 20`` (Node.hs:562).
_BTIME_MAX_CLOCK_REWIND_S = 20


def _show_utc_time(t: datetime) -> str:
    """Haskell's ``show :: UTCTime -> String``: ``2026-12-29 01:02:03.5 UTC``.

    ``time``'s ``Show UTCTime`` prints the date, the time of day with the
    picoseconds' trailing zeros dropped (``showFixed True``), and ``UTC``;
    ``datetime`` holds microseconds.
    """
    t = t.astimezone(UTC)
    frac = f"{t.microsecond:06d}".rstrip("0")
    return t.strftime("%Y-%m-%d %H:%M:%S") + (f".{frac}" if frac else "") + " UTC"


def _show_nominal_diff_time(seconds: Fraction) -> str:
    """Haskell's ``show :: NominalDiffTime -> String``: ``1.5s`` (``Pico``, ``showFixed True``)."""
    pico = (abs(seconds) * 10**12).__floor__()
    whole, frac = divmod(pico, 10**12)
    digits = f"{frac:012d}".rstrip("0")
    sign = "-" if seconds < 0 else ""
    return f"{sign}{whole}" + (f".{digits}" if digits else "") + "s"


def _blockchain_time_for_human(ev: Any) -> str:
    """``forHuman`` of a ``TraceBlockchainTimeEvent UTCTime`` (Tracing/Consensus.hs:2020-2034)."""
    from vibe.cardano.consensus.blockchain_time import (
        TraceCurrentSlotUnknown,
        TraceStartTimeInTheFuture,
        TraceSystemClockMovedBack,
    )

    if isinstance(ev, TraceStartTimeInTheFuture):
        return (
            f"Waiting {_show_nominal_diff_time(ev.delay)} until genesis start time at "
            f"{_show_utc_time(ev.system_start.utc)}"
        )
    if isinstance(ev, TraceCurrentSlotUnknown):
        return (
            "Too far from the chain tip to determine the current slot number for the time "
            f"{_show_utc_time(ev.time)}"
        )
    if isinstance(ev, TraceSystemClockMovedBack):
        return (
            "The system wall clock time moved backwards, but within our tolerance "
            f"threshold. Previous 'current' time: {_show_utc_time(ev.previous_time)}. "
            f"New 'current' time: {_show_utc_time(ev.new_time)}"
        )
    return str(ev)


def _blockchain_time_tracer(ev: Any) -> None:
    """``blockchainTimeTracer``: each ``TraceBlockchainTimeEvent UTCTime``, logged as a warning.

    Namespaces ``StartTimeInTheFuture``, ``CurrentSlotUnknown`` and
    ``SystemClockMovedBack``, all of severity ``Warning`` (``MetaTrace
    (TraceBlockchainTimeEvent t)``, vendor/ouroboros-consensus/tracing/
    Ouroboros/Consensus/Tracing/Consensus.hs:2036-2044), with the
    ``forHuman`` text (:2020-2034). The times are UTC: the hard fork clock's
    events are mapped by :func:`_hard_fork_blockchain_time_tracer` first.
    """
    logger.warning(
        "BlockchainTime.%s: %s",
        type(ev).__name__.removeprefix("Trace"),
        _blockchain_time_for_human(ev),
    )


def _hard_fork_blockchain_time_tracer(system_start: Any) -> Callable[[Any], None]:
    """``hfbtTracer``: the ``RelativeTime`` events mapped to UTC, then ``blockchainTimeTracer``.

    Haskell: ``contramap (fmap (fromRelativeTime systemStart))
    (blockchainTimeTracer rnTraceConsensus)`` (Node.hs:558-561).
    """
    from vibe.cardano.consensus.blockchain_time import (
        from_relative_time,
        map_trace_blockchain_time_event,
    )

    def tracer(ev: Any) -> None:
        _blockchain_time_tracer(
            map_trace_blockchain_time_event(lambda t: from_relative_time(system_start, t), ev)
        )

    return tracer


def _system_start(config: NodeConfig, cfg: Any) -> Any:
    """``getSystemStart (configBlock cfg)`` (Node.hs:503-504).

    The hard fork block's is ``getSameConfigValue getSystemStart``
    (HardFork/Combinator/Node.hs:36), the same value in every era; Byron's
    is ``gdStartTime`` of the Byron genesis (byron/Ouroboros/Consensus/Byron/
    Node.hs:292-296). ``protocolInfoCardano``'s ``TopLevelConfig`` carries
    the block config since M7.8.12e (``cardano_block_config``); for a config
    built without one the Byron genesis start time of the node's
    ``CardanoProtocolParams`` stands in for it: the value Haskell's Byron
    block config gives.
    """
    from vibe.cardano.consensus.blockchain_time import SystemStart
    from vibe.cardano.consensus.config.supports_node import get_system_start

    if cfg.block is not None:
        return get_system_start(cfg.block)
    params = config.cardano_protocol_params
    if params is None:
        raise ValueError("the node's system start needs NodeConfig.cardano_protocol_params")
    return SystemStart(params.byron_protocol_params.byron_genesis.system_start)


def _system_time(config: NodeConfig, cfg: Any) -> Any:
    """``systemTime = defaultSystemTime systemStart (blockchainTimeTracer ...)`` (Node.hs:506-510).

    ``defaultSystemTime`` reads the OS clock and subtracts the system start;
    it keeps no state, so the value :func:`_start_blockchain_time` builds
    for the ``BlockchainTime`` and the one the chain-sync client's in-future
    check reads (``realHeaderInFutureCheck llrnMaxClockSkew systemTime``,
    Node.hs:591) are the same clock, as Haskell's one ``systemTime`` is.
    """
    from vibe.cardano.consensus.blockchain_time import default_system_time

    return default_system_time(_system_start(config, cfg), _blockchain_time_tracer)


def _current_slot_or_none(slot: Any) -> int | None:
    """A ``CurrentSlot`` as the block-fetch kernel takes it: ``CurrentSlotUnknown`` is ``None``.

    The kernel's ``getCurrentSlot btime`` (``initInternalState``,
    NodeKernel.hs:463-532) gives ``CurrentSlot`` or ``CurrentSlotUnknown``;
    :func:`~vibe.cardano.node.kernel_fetch.init_cardano_block_fetch_kernel`
    takes an ``int``, or ``None`` for ``CurrentSlotUnknown``.
    """
    return slot if isinstance(slot, int) else None


def _start_blockchain_time(config: NodeConfig, chain_db: Any, threads: NodeThreads) -> Any:
    """Create the node's ``BlockchainTime``: ``hardForkBlockchainTime`` over the ChainDB's tip.

    In ``runWith``'s order (Node.hs:503-510, :547-563): ``systemStart =
    getSystemStart (configBlock cfg)``, ``systemTime = defaultSystemTime
    systemStart``, then, once the ChainDB is open, ``hardForkBlockchainTime``
    with ``hfbtBackoffDelay = BackoffDelay 60``, ``hfbtGetLedgerState =
    ledgerState <$> ChainDB.getCurrentLedger chainDB``, ``hfbtLedgerConfig =
    configLedger cfg``, the node's registry, ``hfbtTracer`` the UTC-mapped
    ``blockchainTimeTracer`` and ``hfbtMaxClockRewind = 20``.

    :func:`~vibe.cardano.consensus.blockchain_time.hard_fork_blockchain_time`
    is asynchronous and forks its slot loop as a linked task of the registry
    on the running event loop, so it runs in a linked thread with an event
    loop of its own (``hardForkBlockchainTime``, the label of Haskell's linked
    thread, HardFork.hs:82-84), which hands the ``BlockchainTime`` back and
    then keeps its loop alive until shutdown. The caller blocks until then,
    as ``runWith`` blocks in ``hardForkBlockchainTime`` (its
    ``systemTimeWait``) until the system start, before the kernel and the
    network start (Node.hs:547-591). An exception before the hand-over is
    raised here, in the main thread, as in Haskell; one after it (a
    ``SystemClockMovedBack``) is linked and ends the node.
    """
    from vibe.cardano.consensus.blockchain_time import (
        BackoffDelay,
        HardForkBlockchainTimeArgs,
        hard_fork_blockchain_time,
    )
    from vibe.core.resource_registry import asyncio_run

    pinfo = config.protocol_info
    if pinfo is None:
        raise ValueError("the node's BlockchainTime needs NodeConfig.protocol_info")
    cfg = pinfo.pinfo_config
    system_start = _system_start(config, cfg)
    system_time = _system_time(config, cfg)
    # The hand-over: empty until the slot loop's thread fills it with (True,
    # BlockchainTime) or (False, exception); both sides go through STM (M7.7.12f
    # survey row 23). A Future's Condition could be left held by the main thread
    # when a throw landed right after its acquire in ``result``, and the thread's
    # ``set_result`` then blocked forever. Haskell runs hardForkBlockchainTime in
    # the main thread itself, so there is no hand-over to wait for.
    handoff = TMVar()

    async def backoff_delay() -> BackoffDelay:
        return BackoffDelay(Fraction(_BTIME_BACKOFF_DELAY_S))

    async def main() -> None:
        try:
            btime = await hard_fork_blockchain_time(
                HardForkBlockchainTimeArgs(
                    backoff_delay=backoff_delay,
                    get_ledger_state=lambda: chain_db.get_current_ledger().ledger_state,
                    ledger_config=cfg.ledger,
                    registry=threads.registry,
                    system_time=system_time,
                    tracer=_hard_fork_blockchain_time_tracer(system_start),
                    max_clock_rewind=Fraction(_BTIME_MAX_CLOCK_REWIND_S),
                )
            )
        except Exception as exc:
            failure = exc  # raised in the main thread, as in Haskell
            atomically(lambda tx: put_tmvar(tx, handoff, (False, failure)))
            return
        atomically(lambda tx: put_tmvar(tx, handoff, (True, btime)))
        # The slot loop is a task of this loop: keep it running until shutdown.
        while not threads.shutdown.is_set():
            await asyncio.sleep(0.1)

    threads.fork_linked_thread("hardForkBlockchainTime", lambda: asyncio_run(main()))
    while True:
        # Bounded, so that a signal is handled meanwhile (_MAIN_WAIT_SLICE_S); a
        # throw to the main thread ends the STM wait at once.
        got = timeout(_MAIN_WAIT_SLICE_S, lambda tx: read_tmvar(tx, handoff))
        if got is None:
            continue
        handed_over, value = got
        if handed_over:
            return value
        raise value


def _kernel_peer_selection(config: NodeConfig, kernel: Any) -> NodePeerSelection:
    """The node's peer selection over its kernel: the GSM's hand-off point to diffusion.

    Haskell's diffusion gets, in its ``LedgerPeersConsensusInterface``,
    ``getLedgerStateJudgement = GSM.gsmStateToLedgerJudgement <$> getGsmState
    nodeKernel`` (``Node.hs:620``), which peer selection reads, and
    ``updateOutboundConnectionsState``, which writes the kernel's
    ``getOutboundConnectionsState`` when the state changes
    (``Node.hs:621-625``). The GSM reads that variable as its HAA signal
    (``isHaaSatisfied``, ``NodeKernel.hs:324-330``).

    The kernel owns the variable (``newTVarIO UntrustedState``,
    ``NodeKernel.hs:275``) and hands it to peer selection, whose governor
    writes it after every decision (M7.7.17b,
    :func:`mk_update_outbound_connections_state`). The GSM reads the same
    ``TVar`` (M7.3.19c), so it leaves ``PreSyncing`` once the governor's
    trusted-state rule says ``TrustedStateWithExternalPeers``.
    """
    return new_node_peer_selection(
        config, var_outbound_connections_state=kernel.get_outbound_connections_state
    )


def _use_bootstrap_peers(config: NodeConfig) -> Callable[[Any], bool]:
    """``getUseBootstrapPeers``: whether the topology lists bootstrap peers, read in STM.

    cardano-node keeps the topology's ``UseBootstrapPeers`` in
    ``useBootstrapVar <- newTVarIO extraConfig`` (``Run.hs:387``) and hands
    ``readTVar useBootstrapVar`` to the kernel (:430); the fetch mode reads
    ``isBootstrapPeersEnabled`` of it (``requiresBootstrapPeers``,
    ``Cardano/Network/PeerSelection/Bootstrap.hs:31-46``). vibe reads the
    topology once (no ``SIGHUP`` reload), so the variable is never written.
    No topology (the node dials only its configured peers) is
    ``DontUseBootstrapPeers``.
    """
    from vibe.core.stm import TVar

    from .topology import UseBootstrapPeers

    extra = None if config.topology is None else config.topology.extra_config
    use_bootstrap_var = TVar(isinstance(extra, UseBootstrapPeers))

    def read(tx: Any) -> bool:
        enabled: bool = tx.read(use_bootstrap_var)
        return enabled

    return read


def _node_gsm_kernel_args(
    config: NodeConfig,
    chain_db: Any,
    top_level_config: Any,
    *,
    gsm_anti_thundering_herd: random.Random | None,
    has_been_caught_up: Any,
    chain_db_args: Any,
) -> Any:
    """The node's ``GsmNodeKernelArgs`` (Node.hs:565-574, :982-989).

    ``cdbsHasFSGsmDB`` of ``chain_db_args``; without them (a direct caller)
    the ``gsm`` mount ``open_chain_db`` gives the node,
    ``std_mk_chain_db_has_fs(db_path)`` of ``RelativeMountPoint "gsm"``
    (``mkVolFS``, ChainDB/Impl/Args.hs:244).
    """
    from vibe.cardano.storage.chain_db.args import RelativeMountPoint

    from .chain_db_open import std_mk_chain_db_has_fs
    from .gsm import new_has_been_caught_up
    from .kernel_gsm import node_gsm_kernel_args

    if chain_db_args is not None:
        gsm_has_fs = chain_db_args.specific.has_fs_gsm_db
    else:
        gsm_has_fs = std_mk_chain_db_has_fs(config.db_path)(RelativeMountPoint("gsm"))
    return node_gsm_kernel_args(
        chain_db,
        gsm_has_fs,
        top_level_config.ledger,
        _system_start(config, top_level_config),
        anti_thundering_herd=(
            random.Random() if gsm_anti_thundering_herd is None else gsm_anti_thundering_herd
        ),
        has_been_caught_up=(
            new_has_been_caught_up() if has_been_caught_up is None else has_been_caught_up
        ),
    )


def _start_node_threads(
    config: NodeConfig,
    chain_db: Any,
    threads: NodeThreads,
    *,
    ntn_apps_rng: random.Random | None = None,
    peer_selection_rng: random.Random | None = None,
    gsm_anti_thundering_herd: random.Random | None = None,
    has_been_caught_up: Any = None,
    chain_db_args: Any = None,
) -> None:
    """Fork the node's threads as linked threads of the registry.

    Haskell forks them with ``forkLinkedThread`` in ``initNodeKernel``
    (vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
    ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel.hs:229-570)
    and the diffusion layer. The ChainDB's own threads (``addBlockRunner``,
    copy, GC, the LedgerDB task watcher and the snapshot runner) are already
    running: ``open_chain_db`` forked them on the same registry.

    In ``initNodeKernel``'s order: the kernel's block-fetch state
    (``initInternalState``, NodeKernel.hs:463-532:
    :func:`~vibe.cardano.node.kernel_fetch.init_cardano_block_fetch_kernel`),
    the mempool, the GSM on the registry's linked thread ``NodeKernel.GSM``
    (NodeKernel.hs:277-334,
    :func:`~vibe.cardano.node.kernel_gsm.start_cardano_gsm`), the block-fetch
    decision loop on a linked thread of the registry (forked by
    ``initNodeKernel``, NodeKernel.hs:229-381), then the
    diffusion layer's threads with the N2N initiator apps (``mkApps``,
    ``Ouroboros/Consensus/Network/NodeToNode.hs:759-797``, given the N2N
    apps' generator of ``runWith``, Node.hs:481, :661-664): ``vibe-receive`` dials
    the static peers, each connection's apps on a thread of their own, and
    ``vibe-serve`` runs the N2N and N2C servers. Fetched blocks reach the
    ChainDB from the block-fetch clients (``addFetchedBlock``, punished by
    ``mkPunishThisThread``); the forge loop reads its block context, ledger
    view and chain-dependent state from the ChainDB.

    The mempool reads its ledger from the ChainDB (``chainDBLedgerInterface``,
    M7.8.9) with the HFC ``LedgerConfig`` of ``config.protocol_info``, so
    LocalTxSubmission and the N2N tx-submission inbound reach a mempool that
    judges every tx by the Conway rules. Each outbound connection's
    tx-submission client (``hTxSubmissionClient``, NodeToNode.hs:336-347;
    M7.7.11b) announces and sends the transactions of that mempool.

    Since M7.3.17b the node's time is the hard fork ``BlockchainTime``
    (:func:`_start_blockchain_time`), created first, as ``runWith`` creates
    ``btime`` in ``continueWithCleanChainDB`` before ``initNodeKernel``
    (Node.hs:547-563): the forge loop runs on its known slots, and the
    block-fetch kernel's fetch mode reads ``getCurrentSlot btime``
    (``CurrentSlotUnknown`` is ``None``), as ``initNodeKernel``'s
    ``initInternalState`` does (NodeKernel.hs:463-532).
    The GSM's arguments are built once ``btime`` exists, as ``runWith``
    builds ``nodeKernelArgs`` (Node.hs:565-574, :982-989,
    :func:`~vibe.cardano.node.kernel_gsm.node_gsm_kernel_args`): the age
    limit over the ChainDB's current ledger and ``systemTime``, the marker
    file on ``cdbsHasFSGsmDB`` of ``chain_db_args`` (the arguments the ChainDB
    was opened with), ``gsm_anti_thundering_herd`` and ``has_been_caught_up``
    (the one the snapshot runner waits on). The kernel then records the
    initial GSM state (NodeKernel.hs:488-496). A direct caller (a test) that
    passes none of these gets a fresh generator and ``HasBeenCaughtUp``, and
    the marker on ``<db>/gsm``, the mount ``open_chain_db`` gives the node.
    Forge gate 1 reads the chain-sync candidates
    (:class:`~vibe.cardano.node.kernel_fetch.CandidatePeerTip`, gap FORGE-6),
    and its ``block_received_event`` is set by nothing: the forge loop ticks
    on the slot, as ``forkBlockForging`` does (NodeKernel.hs:539-564).
    """
    from . import n2n_trace
    from .kernel_fetch import (
        CandidatePeerTip,
        init_cardano_block_fetch_kernel,
        start_block_fetch_logic,
    )
    from .kernel_gsm import start_cardano_gsm
    from .n2n_apps import mk_initiator_apps, node_tx_submission_reader

    btime = _start_blockchain_time(config, chain_db, threads)
    current = btime.get_current_slot()
    logger.info(
        "Current slot: %s",
        current if isinstance(current, int) else "unknown (the tip is past the safe zone)",
    )
    block_received = threading.Event()  # D11: no writer; the forge loop ticks on slots
    shutdown = threads.shutdown

    if config.protocol_info is None:
        raise ValueError("the node's kernel needs NodeConfig.protocol_info (protocolInfoCardano)")
    top_level_config = config.protocol_info.pinfo_config
    gsm_args = _node_gsm_kernel_args(
        config,
        chain_db,
        top_level_config,
        gsm_anti_thundering_herd=gsm_anti_thundering_herd,
        has_been_caught_up=has_been_caught_up,
        chain_db_args=chain_db_args,
    )
    kernel = init_cardano_block_fetch_kernel(
        chain_db,
        top_level_config,
        # getSystemStart (configBlock cfg), as the node's BlockchainTime reads it.
        system_start=_system_start(config, top_level_config),
        # The chain-sync client's in-future check reads the node's systemTime
        # (realHeaderInFutureCheck defaultClockSkew systemTime, Node.hs:591, M7.7.13).
        system_time=_system_time(config, top_level_config),
        # getCurrentSlot btime; CurrentSlotUnknown is None.
        get_current_slot=lambda _tx: _current_slot_or_none(btime.get_current_slot()),
        # initInternalState's varGsmState (NodeKernel.hs:488-496).
        gsm_args=gsm_args,
        # getUseBootstrapPeers = readTVar useBootstrapVar (cardano-node Run.hs:387, :430).
        get_use_bootstrap_peers=_use_bootstrap_peers(config),
    )

    # Mempool: initNodeKernel's ``openMempool registry (chainDBLedgerInterface
    # chainDB) (configLedger cfg) mempoolCapacityOverride mempoolTimeoutConfig
    # (TraceMempool tracer)`` (ouroboros-consensus-diffusion
    # Ouroboros/Consensus/NodeKernel.hs:499-506), which forks
    # forkSyncStateOnTipPointChange as a linked watcher of the node's registry
    # (Ouroboros/Consensus/Mempool/Init.hs:54-82): every tx is judged on the
    # LedgerDB tip and revalidated on every tip change (M7.8.9).
    from vibe.cardano.mempool.api import MEMPOOL_TIMEOUT_DEFAULTS, NoMempoolCapacityBytesOverride
    from vibe.cardano.mempool.internal_state import chain_db_ledger_interface
    from vibe.cardano.mempool.node_ledger import CARDANO_MEMPOOL_INSTANCES, open_node_mempool

    mempool = open_node_mempool(
        threads.registry,
        chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES, chain_db),
        config.protocol_info.pinfo_config.ledger,
        capacity_override=(
            NoMempoolCapacityBytesOverride()
            if config.mempool_capacity_override is None
            else config.mempool_capacity_override
        ),
        timeout_config=(
            MEMPOOL_TIMEOUT_DEFAULTS
            if config.mempool_timeout_config is None
            else config.mempool_timeout_config
        ),
        tracer=_trace_mempool,
    )

    # forkLinkedThread registry "NodeKernel.GSM" (NodeKernel.hs:277-334), after
    # initInternalState (the kernel, the mempool) and before the block-fetch
    # logic and the diffusion layer, as initNodeKernel forks it.
    start_cardano_gsm(threads.registry, kernel, gsm_args, top_level_config.block)
    start_block_fetch_logic(
        threads.registry,
        kernel,
        decision_tracer=n2n_trace.decision_tracer,
        client_state_tracer=n2n_trace.client_state_tracer,
    )
    # hTxSubmissionClient's reader: mapTxSubmissionMempoolReader
    # txForgetValidated $ getMempoolReader getMempool (NodeToNode.hs:336-347),
    # over the mempool opened above with the block's instances (M7.7.11b).
    apps = mk_initiator_apps(
        kernel,
        ntn_apps_rng,
        chain_sync_tracer=n2n_trace.chain_sync_tracer,
        fetch_metrics_tracer=n2n_trace.fetch_metrics_tracer,
        tx_submission_reader=node_tx_submission_reader(mempool, CARDANO_MEMPOOL_INSTANCES),
        tx_outbound_tracer=n2n_trace.tx_outbound_tracer,
    )
    # The node-wide known peers and the one PeerSharingAPI over them, given
    # to the receive thread's outbound connections and the serve thread's
    # inbound ones alike; the governor publishes the share set on its own
    # thread (Haskell's "Peer selection governor").
    peer_selection = _kernel_peer_selection(config, kernel)
    threads.fork_linked_thread(
        "Peer selection governor", lambda: peer_selection.governor.run(shutdown)
    )
    threads.fork_linked_thread(
        "vibe-receive",
        lambda: _run_receive_thread(
            config,
            chain_db,
            mempool,
            apps,
            shutdown,
            threads,
            peer_selection_rng,
            peer_selection,
        ),
    )
    threads.fork_linked_thread(
        "vibe-serve",
        lambda: _run_serve_thread(
            config, chain_db, mempool, shutdown, threads.fork_linked_task, peer_selection
        ),
    )
    if config.is_block_producer:
        threads.fork_linked_thread(
            "vibe-forge",
            lambda: forge_loop(
                config=config,
                btime=btime,
                shutdown_event=shutdown,
                block_received_event=block_received,
                chain_db=chain_db,
                mempool=mempool,
                peer_tip_tvar=CandidatePeerTip(kernel.get_chain_sync_handles),
            ),
        )
    # The chainsel thread is the ChainDB's ``addBlockRunner`` (launchBgTasks,
    # Background.hs). The killcycle and power-loss scripts wait for this exact line.
    logger.info(
        "Node started: receive, serve%s and chainsel threads",
        ", forge" if config.is_block_producer else "",
    )


def run_node(config: NodeConfig) -> NoReturn:
    """Top-level node entry point (``python -m vibe.cardano.node``).

    Ends only by an exception: ``SystemExit(0)`` after ``SIGTERM``,
    ``KeyboardInterrupt`` after ``SIGINT``, ``ExceptionInLinkedThread``
    (exit status 1) when a node thread crashes, or the start-up error
    (``DbMarkerError``, ``DbLocked``, ...).

    Haskell: ``Cardano.Node.Run.runNode`` (Run.hs:184-) down to
    ``Ouroboros.Consensus.Node.run``. Like ``runNode`` (Run.hs:188), the
    ``SIGTERM`` handler is installed first; ``__main__`` installs it before
    it reads the configuration, which ``runNode`` does after this point.
    The metrics endpoint and the resource tracer start before the shell, as
    ``initTraceDispatcher`` starts them before ``handleSimpleNode``
    (Run.hs:248-269), from ``config.trace_config``.
    """
    install_sig_term_handler()
    # Every thread the node starts (receive, serve, chain selection, the storage
    # and ledger writers, asyncio's executors) gets a stack deep enough for
    # legacy_cbor.dumps, whose Indefinite* encoders recurse on the C stack: the 8 MB
    # Linux default holds about 3,800 indefinite levels, fewer than nested Plutus
    # Data in one transaction can reach. Set before any thread starts.
    from vibe.cardano.serialization import legacy_cbor

    legacy_cbor.configure_thread_stack_size()
    # Pre-import all modules to avoid import deadlocks in the threads.
    _preimport_modules()
    # CodecConfig ByronBlock from the Byron genesis (mkByronCodecConfig:
    # configEpochSlots, Byron/Ledger/Config.hs:72-81), once, before anything
    # decodes a block: the HFC codecs and the storage adapter's Byron decoders.
    if config.cardano_protocol_params is not None:
        from vibe.cardano.consensus.byron.serialisation import (
            ByronCodecConfig,
            register_byron_codecs,
        )
        from vibe.cardano.storage.cardano_disk import register_byron_codec_config

        genesis = config.cardano_protocol_params.byron_protocol_params.byron_genesis
        byron_cfg = ByronCodecConfig(genesis.epoch_slots)
        register_byron_codecs(byron_cfg)
        register_byron_codec_config(byron_cfg)
    # The Shelley-based eras' strict header and block decoders (with their
    # transaction part decoders), the rest of ``CardanoCodecConfig``'s
    # ``decodeNodeToNode`` and ``decodeDisk`` entries
    # (ouroboros-consensus-cardano ``Shelley/Ledger/Block.hs:320-357``), once
    # on this thread before any thread decodes a block: the registration
    # checks then writes, so racing first uses on the app threads and the
    # ChainDB's threads would collide.
    from vibe.cardano.ledger.eras.block import register_block_decoders, register_header_decoders

    register_header_decoders()
    register_block_decoders()
    # initTraceDispatcher (Run.hs:248-257), after the protocol and before the
    # node opens anything: the PrometheusSimple endpoint when the root
    # namespace names one (kickoffPrometheusSimple, Tracing/API.hs:105,174-182),
    # then the resource tracer (API.hs:107-109). Both are linked threads of a
    # registry the main thread owns around the whole run, as Haskell links
    # them to its main thread (Tracers/Resources.hs:25-26): a failure in
    # either ends the node, during the ChainDB open too.
    from vibe.cardano.node.metrics import start_prometheus_simple
    from vibe.cardano.node.resources import (
        DEFAULT_RESOURCE_FREQUENCY_MS,
        metrics_tracer,
        start_resource_tracer,
    )
    from vibe.cardano.node.trace_config import NO_TRACE_CONFIG

    trace_config = config.trace_config or NO_TRACE_CONFIG
    with with_registry() as trace_registry:
        if trace_config.prometheus_simple is not None:
            start_prometheus_simple(
                trace_registry,
                trace_config.prometheus_simple,
                trace_config.metrics_prefix or "",
            )
        frequency = trace_config.resource_frequency
        start_resource_tracer(
            trace_registry,
            metrics_tracer,
            DEFAULT_RESOURCE_FREQUENCY_MS if frequency is None else frequency,
        )
        run_shell(
            config.db_path,
            config.network_magic,
            lambda registry, clean: _open_node(config, registry, clean),
        )
