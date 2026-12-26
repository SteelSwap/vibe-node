"""The block-fetch logic: its configuration, and ``blockFetchLogic``, which binds the decision
loop to the consensus interface and the client registries.

Haskell: ``Ouroboros.Network.BlockFetch`` (ouroboros-network f4bf3dd0,
``ouroboros-network/lib/Ouroboros/Network/BlockFetch.hs``, BF below), and the
node's defaults ``defaultBlockFetchConfiguration`` (cardano-diffusion
``cardano-diffusion/lib/Cardano/Network/Diffusion/Configuration.hs:89-99``).

=====================================  ==========================================
Haskell                                here
=====================================  ==========================================
``BlockFetchConfiguration``            :class:`BlockFetchConfiguration` (BF:136-161)
``GenesisBlockFetchConfiguration``     :class:`GenesisBlockFetchConfiguration` (BF:164-170)
``blockFetchLogic``                    :func:`block_fetch_logic` (BF:179-252)
``fetchDecisionPolicy`` (its ``where``)  :func:`fetch_decision_policy` (BF:220-232)
``mkFetchClientPolicy`` (its ``where``)  in :func:`block_fetch_logic` (BF:210-218)
``defaultBlockFetchConfiguration``     :func:`default_block_fetch_configuration`
=====================================  ==========================================

Times are ``DiffTime`` as ``int`` picoseconds. This is the library the node
kernel will fork (consensus ``NodeKernel.hs:372-381``); the node's wiring and
the removal of the legacy shared range queue are the m7.7.12 cutover.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network.blockfetch.consensus_interface import BlockFetchConsensusInterface
from vibe.cardano.network.blockfetch_client_registry import (
    FetchClientRegistry,
    read_fetch_clients_state_vars,
    read_fetch_clients_status,
    set_fetch_client_context,
)
from vibe.cardano.network.blockfetch_client_state import FetchClientPolicy, TraceLabelPeer
from vibe.cardano.network.blockfetch_decision import (
    BLOCK_FETCH_PIPELINING_MAX,
    FetchDecisionPolicy,
    hash_with_salt,
)
from vibe.cardano.network.blockfetch_state import (
    FetchNonTriggerVariables,
    FetchTriggerVariables,
    TraceDecisionEvent,
    fetch_logic_iterations,
)
from vibe.cardano.network.keepalive_registry import KeepAliveRegistry, read_peer_gsvs
from vibe.cardano.network.peer_gsv import PICO
from vibe.core.stm import Transaction

__all__ = [
    "BlockFetchConfiguration",
    "GenesisBlockFetchConfiguration",
    "block_fetch_logic",
    "default_block_fetch_configuration",
    "fetch_decision_policy",
]


@dataclass(frozen=True, slots=True)
class GenesisBlockFetchConfiguration:
    """``GenesisBlockFetchConfiguration`` (BF:164-170).

    Attributes:
        grace_period: ``gbfcGracePeriod``: picoseconds during which chain
            selection may be starved when starting with a peer in Genesis
            mode; also the loop's bulk-sync grace period.
    """

    grace_period: int


@dataclass(frozen=True, slots=True)
class BlockFetchConfiguration:
    """``BlockFetchConfiguration`` (BF:136-161).

    Attributes:
        max_concurrency_bulk_sync: ``bfcMaxConcurrencyBulkSync``.
        max_concurrency_deadline: ``bfcMaxConcurrencyDeadline``.
        max_requests_inflight: ``bfcMaxRequestsInflight``, per peer.
        decision_loop_interval_genesis: ``bfcDecisionLoopIntervalGenesis`` (picoseconds).
        decision_loop_interval_praos: ``bfcDecisionLoopIntervalPraos`` (picoseconds).
        salt: ``bfcSalt``, for comparing peers.
        genesis_bf_config: ``bfcGenesisBFConfig``.
    """

    max_concurrency_bulk_sync: int
    max_concurrency_deadline: int
    max_requests_inflight: int
    decision_loop_interval_genesis: int
    decision_loop_interval_praos: int
    salt: int
    genesis_bf_config: GenesisBlockFetchConfiguration


def default_block_fetch_configuration(salt: int) -> BlockFetchConfiguration:
    """The node's configuration: concurrency 1 in both Praos modes, 100 requests in flight
    (``blockFetchPipeliningMax``), intervals 40 ms (Genesis) and 10 ms (Praos), grace 10 s.

    Haskell: ``defaultBlockFetchConfiguration`` (Configuration.hs:89-99).
    """
    return BlockFetchConfiguration(
        max_concurrency_bulk_sync=1,
        max_concurrency_deadline=1,
        max_requests_inflight=BLOCK_FETCH_PIPELINING_MAX,
        decision_loop_interval_genesis=40 * 10**9,
        decision_loop_interval_praos=10 * 10**9,
        salt=salt,
        genesis_bf_config=GenesisBlockFetchConfiguration(grace_period=10 * PICO),
    )


def fetch_decision_policy[H](
    config: BlockFetchConfiguration,
    block_fetch_size: Callable[[H], int],
    peer_hash: Callable[[int, Any], int] = hash_with_salt,
) -> FetchDecisionPolicy[H]:
    """The decision's policy projected from the configuration.

    ``peer_hash`` is the peer type's ``Hashable`` instance (a class
    constraint in Haskell).

    Haskell: ``fetchDecisionPolicy`` in ``blockFetchLogic`` (BF:220-232).
    """
    return FetchDecisionPolicy(
        max_in_flight_reqs_per_peer=config.max_requests_inflight,
        max_concurrency_bulk_sync=config.max_concurrency_bulk_sync,
        max_concurrency_deadline=config.max_concurrency_deadline,
        decision_loop_interval_genesis=config.decision_loop_interval_genesis,
        decision_loop_interval_praos=config.decision_loop_interval_praos,
        peer_salt=config.salt,
        bulk_sync_grace_period=config.genesis_bf_config.grace_period,
        block_fetch_size=block_fetch_size,
        peer_hash=peer_hash,
    )


def block_fetch_logic(
    decision_tracer: Callable[[TraceDecisionEvent], None],
    client_state_tracer: Callable[[TraceLabelPeer[Any, Any]], None],
    iface: BlockFetchConsensusInterface[Any, Any, Any, Any],
    registry: FetchClientRegistry,
    keep_alive_registry: KeepAliveRegistry,
    config: BlockFetchConfiguration,
    *,
    peer_hash: Callable[[int, Any], int] = hash_with_salt,
    stop: Callable[[], bool] | None = None,
) -> None:
    """Run the block-fetch logic: monitor the chains, decide what to fetch from whom, post it.

    Hands the registry its client context first (so the fetch clients can
    start), then runs the decision loop forever: the triggers are the
    current chain, the candidate chains, the clients' statuses and the
    chain comparison; the rest is read without waiting. End it with an
    asynchronous ``AsyncCancelled`` (``async``/``cancel`` in Haskell); ``stop``
    is the loop's test hook.

    Haskell: ``blockFetchLogic`` (BF:179-252).
    """

    def mk_fetch_client_policy(tx: Transaction) -> FetchClientPolicy[Any, Any, Any]:
        add_fetched_block = iface.mk_add_fetched_block(tx)
        return FetchClientPolicy(
            block_fetch_size=iface.block_fetch_size,
            block_matches_header=iface.block_matches_header,
            add_fetched_block=add_fetched_block,
            header_forge_utc_time=iface.header_forge_utc_time,
        )

    set_fetch_client_context(registry, client_state_tracer, mk_fetch_client_policy)

    triggers = FetchTriggerVariables(
        read_state_current_chain=iface.read_current_chain,
        read_state_candidate_chains=iface.read_candidate_chains,
        read_state_peer_status=lambda tx: read_fetch_clients_status(tx, registry),
        read_state_chain_comparison=iface.read_chain_comparison,
    )
    non_triggers = FetchNonTriggerVariables(
        read_state_fetched_blocks=iface.read_fetched_blocks,
        read_state_peer_state_vars=lambda tx: read_fetch_clients_state_vars(tx, registry),
        read_state_peer_gsvs=lambda tx: read_peer_gsvs(tx, keep_alive_registry),
        read_state_fetch_mode=iface.read_fetch_mode,
        read_state_fetched_max_slot_no=iface.read_fetched_max_slot_no,
        read_state_chain_sel_starvation=iface.read_chain_sel_starvation,
    )
    fetch_logic_iterations(
        decision_tracer,
        client_state_tracer,
        fetch_decision_policy(config, iface.block_fetch_size, peer_hash),
        triggers,
        non_triggers,
        iface.demote_chain_sync_jumping_dynamo,
        stop=stop,
    )
