"""Static outbound peers: dial each configured peer, run its connection, redial when it ends.

vibe-node has no peer-selection governor and no connection manager (gap
entry "no peer-selection governor, connection manager or inbound governor:
static peers only", ``docs/specs/gaps/networking.md``). The
:class:`StaticPeerConnector` stands in for the parts of them an outbound
connection to a fixed peer goes through, each ported from Haskell
(ouroboros-network f4bf3dd0 unless noted):

* the outbound connection handler (``makeConnectionHandler``,
  ``ouroboros-network/framework/lib/Ouroboros/Network/ConnectionHandler.hs:243-394``):
  TCP connect, the handshake on the bearer (``runHandshakeClient``), then the
  mux built from the negotiated protocol set with Haskell's ingress budgets
  (``mkMiniProtocolInfos``, :380-385), and its ``classifyExceptions``
  (:294-313): an exception of the connection runs the node's rethrow policy,
  ``consensusRethrowPolicy`` (ouroboros-consensus
  ``Ouroboros/Consensus/Node/RethrowPolicy.hs:50-144``,
  :func:`shuts_down_node`), and ``ShutdownNode`` ends the node;
* the inbound governor's responders on the duplex connection
  (:func:`~vibe.cardano.node.miniprotocol_bundle.launch_responder_bundle`),
  whose peer-sharing server answers with the node's one ``PeerSharingAPI``;
* the governor's known-peer events for a static peer (M7.7.5f): the roots
  given to the node's
  :class:`~vibe.cardano.network.peer_selection.governor.governor.PeerSelectionGovernor`
  with their advertise flags and the local roots' ``LocalRootConfig``
  (:func:`_topology_root_flags`), a handshake that succeeds as its
  cold-to-warm and warm-to-hot completions, a connection going warm and hot
  again as the asynchronous demotion to warm and the warm-to-hot completion
  (M7.7.17b), a failed connect as the cold-to-warm failure and an
  established connection that ends as the asynchronous demotion to cold
  (:meth:`StaticPeerConnector._report_roots` and the methods after it);
* the peer state actions' initiator side (``PeerStateActions``):
  :class:`~vibe.cardano.node.n2n_connection.InitiatorConnection`, run on a
  linked thread ``Connection <ConnectionId>`` of the node's registry, which
  re-promotes a warm connection after ``returnPolicy``'s delay (the governor's
  ``connections`` monitor, ``PeerSelection/Governor/Monitor.hs:114-190``);
* the governor's retry timing for a peer: a failed connect or handshake (a
  failed cold to warm promotion) waits ``5 * 2^min(n-1, 5)`` seconds plus a
  uniform fuzz in ``(-2, 2)`` (``jobPromoteColdPeer``,
  ``PeerSelection/Governor/EstablishedPeers.hs:470-560``); an established
  connection that ends (an asynchronous demotion to cold) waits its
  ``RepromoteDelay`` plus a fuzz in ``(0.1, 4)`` (``connections``,
  Monitor.hs:114-190, :func:`~vibe.cardano.node.n2n_connection.node_to_node_return_policy`);
  each counts as a failure, and the count is cleared once the peer has been hot
  for ``policyClearFailCountDelay`` (120 s; ``Diffusion/Policies.hs:146-171``,
  ``setCurrentTime``, ``PeerSelection/State/KnownPeers.hs:307-345``).

Each peer is dialled by its own asyncio task on the caller's event loop (the
node's receive thread); the connection's initiator apps run on threads of
their own (:mod:`vibe.cardano.node.n2n_connection`). The loop never blocks
on a connection's runner: the runner closes the mux on this loop when it
ends.

What is not ported (gap entries in ``docs/specs/gaps/networking.md``): the
governor's targets, churn and peer discovery; forgetting a peer after
``policyMaxConnectionRetries`` failures (a static peer is never forgotten,
as Haskell never forgets a local root); the outbound socket bound to the
listening address and the reuse of one duplex connection both ways
(``ConnectionManager/Core.hs``); the fail count's clear armed at every
promotion to hot (here the connector's own retry count clears only after
the connection's first; the governor's known peers re-arm it at every
re-promotion since M7.7.17b); the governor's one
``stdGen`` for every fuzz (here the warm fuzz of a connection comes from a
generator split off at its start, see :meth:`StaticPeerConnector._warm_return_policy`).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import enum
import functools
import logging
import random
import socket
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.blockchain_time import SystemClockMovedBackException
from vibe.cardano.network.connection_id import ConnectionId, connection_id_from_sockets
from vibe.cardano.network.node_to_node import (
    DEFAULT_MINI_PROTOCOL_PARAMETERS,
    node_to_node_protocols,
    register_node_to_node_protocols,
)
from vibe.cardano.network.peersharing import PeerAddress as SockAddr
from vibe.cardano.node.config import NodeConfig, PeerAddress
from vibe.cardano.node.db_lock import DbLocked
from vibe.cardano.node.db_marker import DbMarkerError
from vibe.cardano.node.n2n_connection import (
    REPROMOTE_ERROR_DELAY,
    InitiatorConnection,
    MiniProtocolOutcome,
    PeerStatus,
    ReturnPolicy,
    node_to_node_return_policy,
)
from vibe.cardano.storage.chain_db.api import ChainDbFailure
from vibe.cardano.storage.chain_db.api import ClosedDBError as ChainDbClosedDBError
from vibe.cardano.storage.fs.api import FsError
from vibe.cardano.storage.immutable_db import api as immutable_db
from vibe.cardano.storage.volatile_db import api as volatile_db
from vibe.core.multiplexer import Bearer, MiniProtocolChannel, Multiplexer
from vibe.core.resource_registry import ExceptionInLinkedThread

__all__ = [
    "BASE_COLD_PEER_RETRY_DIFF_TIME",
    "CLEAR_FAIL_COUNT_DELAY",
    "MAX_COLD_PEER_RETRY_BACKOFF",
    "StaticPeer",
    "StaticPeerConnector",
    "cold_peer_retry_delay",
    "shuts_down_node",
    "static_peers",
]

logger = logging.getLogger(__name__)

#: ``baseColdPeerRetryDiffTime = 5`` (EstablishedPeers.hs:463-464).
BASE_COLD_PEER_RETRY_DIFF_TIME = 5
#: ``maxColdPeerRetryBackoff = 5`` (EstablishedPeers.hs:466-467).
MAX_COLD_PEER_RETRY_BACKOFF = 5
#: ``policyClearFailCountDelay = 120`` (``simplePeerSelectionPolicy``,
#: Diffusion/Policies.hs:146-171).
CLEAR_FAIL_COUNT_DELAY = 120.0
#: How long :meth:`StaticPeerConnector.stop` lets the runners end on
#: ``Terminate`` before it closes their connections (vibe-only: Haskell's
#: registry cancels the connection threads at shutdown).
STOP_GRACE = 1.0


@dataclass(frozen=True, slots=True)
class StaticPeer:
    """A peer to keep a connection to: its address and its ``PeerTrustable`` flag.

    ``trustable`` is ``isPeerTrustable`` (cardano-diffusion
    ``Cardano/Network/PeerSelection/State/LocalRootPeers.hs:46-54``): a local
    root of an ``IsTrustable`` group. It selects the chain-sync client's time
    limits (``chainSyncTimeouts``).
    """

    address: PeerAddress
    trustable: bool = False


def _dial_address(ap: Any) -> PeerAddress | None:
    """The address vibe dials for a topology access point, as ``topology_peers`` spells it."""
    from vibe.cardano.node.topology import RelayAccessDomain, RelayAccessSRVDomain, show_ip

    if isinstance(ap, RelayAccessSRVDomain):
        return None
    if isinstance(ap, RelayAccessDomain):
        return PeerAddress(host=ap.domain.removesuffix("."), port=ap.port)
    return PeerAddress(host=show_ip(ap.ip), port=ap.port)


def _trustable(topology: Any) -> set[str]:
    """The local roots ``isPeerTrustable`` holds for, as ``host:port``.

    ``LocalRootPeers.fromGroups`` (ouroboros-network
    ``Ouroboros/Network/PeerSelection/State/LocalRootPeers.hs:159-180``)
    keeps a peer in the first group that lists it, and drops a group whose
    warm or hot valency comes to 0; ``isPeerTrustable`` then reads the
    peer's group flag.
    """
    if topology is None:
        return set()
    from vibe.cardano.node.topology import PeerTrustable

    seen: set[str] = set()
    trusted: set[str] = set()
    for g in topology.local_root_peers_groups.groups:
        addrs = [
            str(a)
            for a in map(_dial_address, g.local_roots.root_config.root_access_points)
            if a is not None
        ]
        fresh = list(dict.fromkeys(a for a in addrs if a not in seen))
        warm = min(g.warm_valency, len(fresh))
        hot = min(g.hot_valency, warm)
        if warm > 0 and hot > 0 and g.extra_flags is PeerTrustable.IS_TRUSTABLE:
            trusted.update(fresh)
        seen.update(addrs)
    return trusted


def static_peers(config: NodeConfig) -> list[StaticPeer]:
    """The peers the node dials: every address of ``config.peers``, each once.

    ``config.peers`` holds the topology's local roots, public roots and
    bootstrap peers (``vibe.cardano.node.__main__.topology_peers``). A peer
    is trustable when it is a local root of an ``IsTrustable`` group of
    ``config.topology`` (``isPeerTrustable``,
    ``Cardano/Network/PeerSelection/State/LocalRootPeers.hs:46-54``); a
    public root or a bootstrap peer never is.
    """
    trusted = _trustable(config.topology)
    out: dict[str, StaticPeer] = {}
    for address in config.peers:
        key = str(address)
        if key not in out:
            out[key] = StaticPeer(address=address, trustable=key in trusted)
    return list(out.values())


@dataclass(frozen=True)
class _RootFlags:
    """A configured peer's root kinds, as the governor's root sets hold them."""

    local: Any = None  # the local root's PeerAdvertise, or None
    local_config: Any = None  # the local root's LocalRootConfig, or None
    public: Any = None  # the public root's PeerAdvertise, or None
    bootstrap: bool = False


def _topology_root_flags(topology: Any) -> dict[str, _RootFlags]:
    """Each dialled peer (``host:port``, as :func:`_dial_address` spells it) with its root kinds.

    The local roots carry their group's ``advertise`` (``LocalRootConfig``'s
    ``peerAdvertise``) and the whole ``LocalRootConfig`` (its trustable flag
    is what ``trustableKeysSet`` reads, M7.7.17b), the public roots their
    ``advertise``, and bootstrap peers none
    (``toAdvertisePeersMap`` gives them ``DoNotAdvertisePeer``). Haskell
    inserts these into the known peers from the governor's local-roots
    monitor and public-roots job; ``producer_addresses`` is
    ``producerAddresses`` (cardano-node Topology.hs:94-125).

    The local roots are the groups as ``LocalRootPeers.fromGroups`` keeps
    them (ouroboros-network
    ``Ouroboros/Network/PeerSelection/State/LocalRootPeers.hs:159-180``):
    walking the groups in order, a peer an earlier group lists is dropped
    from a later one (the first group's flag wins), and a group whose warm
    valency ``min w (size g')`` or hot valency ``min h w'`` comes out 0 is
    dropped whole, its peers still counting as seen. A dropped peer is no
    local root. Haskell runs this on the resolved addresses; this runs it on
    the configured ``host:port`` spellings, so two spellings that resolve to
    one address are not merged.
    """
    if topology is None:
        return {}
    from vibe.cardano.node.topology import UseBootstrapPeers, producer_addresses

    def key(ap: Any) -> str | None:
        addr = _dial_address(ap)
        return None if addr is None else str(addr)  # an SRV domain is not dialled

    out: dict[str, _RootFlags] = {}
    local, public = producer_addresses(topology)
    seen: set[str] = set()
    for hot, warm, group in local:
        keyed = [(k, cfg) for ap, cfg in group.items() if (k := key(ap)) is not None]
        kept = {k: cfg for k, cfg in keyed if k not in seen}
        seen.update(k for k, _cfg in keyed)
        warm_valency = min(warm, len(kept))
        if warm_valency <= 0 or min(hot, warm_valency) <= 0:
            continue
        for k, cfg in kept.items():
            out[k] = dataclasses.replace(
                out.get(k, _RootFlags()), local=cfg.peer_advertise, local_config=cfg
            )
    for ap, adv in public.items():
        if (k := key(ap)) is not None:
            out[k] = dataclasses.replace(out.get(k, _RootFlags()), public=adv)
    if isinstance(topology.extra_config, UseBootstrapPeers):
        for ap in topology.extra_config.peers:
            if (k := key(ap)) is not None:
                out[k] = dataclasses.replace(out.get(k, _RootFlags()), bootstrap=True)
    return out


def cold_peer_retry_delay(fail_count: int, fuzz: float) -> float:
    """The wait after a failed connect: ``fuzz + 5 * 2^min(n-1, 5)`` seconds.

    Haskell: ``delay failCount`` of ``jobPromoteColdPeer``'s handler
    (EstablishedPeers.hs:470-560), with ``fuzz`` drawn by ``randomR (-2, 2)``;
    5, 10, 20, 40, 80, then 160 s.
    """
    return fuzz + BASE_COLD_PEER_RETRY_DIFF_TIME * 2 ** min(
        fail_count - 1, MAX_COLD_PEER_RETRY_BACKOFF
    )


def shuts_down_node(error: BaseException) -> bool:
    """Whether the node's rethrow policy ends the node for ``error`` (``ShutdownNode``).

    Haskell: ``consensusRethrowPolicy`` (ouroboros-consensus
    ``Ouroboros/Consensus/Node/RethrowPolicy.hs:50-144``): ``DbMarkerError``,
    ``DbLocked``, ``ChainDbFailure``, the VolatileDB's and ImmutableDB's
    ``UnexpectedFailure``, ``FsError``, ``SystemClockMovedBackException`` and
    the ChainDB's ``ClosedDBError``, also inside ``ExceptionInLinkedThread``.
    Every other exception is ``ShutdownPeer`` (``mkRethrowPolicy``'s default,
    ``ouroboros-network/framework/lib/Ouroboros/Network/RethrowPolicy.hs:95-103``):
    the peer's ``PeerSentAnInvalidBlockException``, a protocol limit, a
    decoder failure, a closed mux, a chain-sync client exception. A plain
    ``OSError`` is ``ShutdownPeer`` too: the policy catches no
    ``IOException`` (:62-66), since a network error is one, and storage code
    raises ``FsError``.
    """
    if isinstance(error, ExceptionInLinkedThread):
        return shuts_down_node(error.exception)
    return isinstance(
        error,
        DbMarkerError
        | DbLocked
        | ChainDbFailure
        | volatile_db.UnexpectedFailure
        | immutable_db.UnexpectedFailure
        | FsError
        | SystemClockMovedBackException
        | ChainDbClosedDBError,
    )


@dataclass(slots=True)
class _Connection:
    """An outbound connection after the handshake: its mux running, its channels registered."""

    address: PeerAddress
    bearer: Bearer
    mux: Multiplexer
    mux_task: asyncio.Task[None]
    connection_id: ConnectionId
    version: Any
    channels: dict[int, MiniProtocolChannel]
    resp_channels: dict[int, MiniProtocolChannel]
    duplex: bool
    peer_sharing: bool
    #: the agreed ``PeerSharing`` (the governor's cold-to-warm completion reads it)
    agreed_peer_sharing: Any = None
    #: the socket's remote address (a peer configured by domain is known by it)
    peername: Any = None


class _ConnectionEnd(enum.Enum):
    """What ended a connection first."""

    RUNNER = "runner"
    MUX = "mux"
    FAILED = "failed"


async def _wait_connection_end(
    runner_done: asyncio.Event, mux_task: asyncio.Task[None], failed: asyncio.Event
) -> _ConnectionEnd:
    """Wait for the first of: the runner's end, the mux's end, a responder's failure.

    The mux's exception, if any, stays on its task (the teardown collects it).
    """
    if runner_done.is_set():
        return _ConnectionEnd.RUNNER
    waiters = {
        asyncio.ensure_future(runner_done.wait()): _ConnectionEnd.RUNNER,
        asyncio.ensure_future(failed.wait()): _ConnectionEnd.FAILED,
    }
    try:
        await asyncio.wait([*waiters, mux_task], return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waiters:
            w.cancel()
    if runner_done.is_set():
        return _ConnectionEnd.RUNNER
    if mux_task.done():
        return _ConnectionEnd.MUX
    return _ConnectionEnd.FAILED


async def _close_setup(
    bearer: Bearer, mux: Multiplexer | None, mux_task: asyncio.Task[None] | None
) -> None:
    """Close a connection whose setup failed: its mux (if the handshake got that far) and bearer."""
    if mux is not None:
        with contextlib.suppress(Exception):
            await mux.close()
    if mux_task is not None:
        await asyncio.gather(mux_task, return_exceptions=True)
    with contextlib.suppress(Exception):
        await bearer.close()


async def _wait_bounded(event: asyncio.Event, timeout: float) -> bool:
    """Wait for ``event`` at most ``timeout`` seconds, without cancelling this task's waits."""
    if event.is_set():
        return True
    waiter = asyncio.ensure_future(event.wait())
    try:
        await asyncio.wait([waiter], timeout=timeout)
    finally:
        waiter.cancel()
    return event.is_set()


@dataclass(slots=True)
class _PeerState:
    """One static peer: its dial task, its live connection, its failure count."""

    peer: StaticPeer
    task: asyncio.Task[None] | None = None
    connection: _Connection | None = None
    runner: InitiatorConnection | None = None
    runner_done: asyncio.Event | None = None
    #: ``knownPeerFailCount`` (KnownPeers.hs:104-107).
    fail_count: int = 0
    #: the address the node's known peers know this peer by (``SockAddr``):
    #: the configured IP, or the address a domain resolved to at the last
    #: connect; ``None`` until known.
    share_addr: SockAddr | None = None
    #: the governor has been told the live connection is hot (its
    #: ``activePeers`` hold the peer): set by the handshake's report, cleared
    #: and set again by the connection's hot-to-warm and warm-to-hot changes.
    reported_hot: bool = False


class StaticPeerConnector:
    """Keep one outbound connection to each static peer, redialling with Haskell's delays.

    Call :meth:`start` and :meth:`stop` on the event loop the connections are
    to run on (the node's receive thread), from a thread ``registry`` knows:
    each connection's :class:`~vibe.cardano.node.n2n_connection.InitiatorConnection`
    is forked on ``registry`` as the linked thread ``Connection <ConnectionId>``.

    Args:
        peers: the peers (:func:`static_peers`).
        network_magic: the node's network magic, offered in the handshake.
        peer_sharing: the node's ``PeerSharing`` setting, offered in the handshake.
        chain_db: the ChainDB the duplex connection's responders serve.
        mempool: the mempool the duplex connection's tx-submission responder
            feeds (``None``: no tx-submission responder).
        governor: the node's peer-selection governor
            (:class:`~vibe.cardano.network.peer_selection.governor.governor.PeerSelectionGovernor`,
            :func:`vibe.cardano.node.run.new_node_peer_selection`): the
            connector reports the roots and each peer's promotions and
            failures to it. ``None`` (tools, tests): no known-peer events.
        peer_sharing_api: the node's ``PeerSharingAPI``, which the duplex
            connections' peer-sharing servers answer with (the same one the
            inbound server's connections use). ``None`` answers from an
            empty public state.
        topology: the node's topology, for the roots' kinds and advertise
            flags (:func:`_topology_root_flags`); ``None`` reports no roots.
        apps: the initiator apps (:func:`~vibe.cardano.node.n2n_apps.mk_initiator_apps`).
        registry: the registry the connection threads are forked on.
        rng: the generator of the retry fuzz (the node's peer-selection
            generator; ``stdGen`` of the governor's state). It is drawn
            only on the event loop: each connection's warm fuzz comes from a
            generator split off it when the connection starts.
        return_policy: the re-promotion delay of a connection's outcomes
            (:func:`~vibe.cardano.node.n2n_connection.node_to_node_return_policy`);
            ``None`` leaves a warm connection warm.
        sleep: the wait before a redial (``asyncio.sleep``; tests).
    """

    def __init__(
        self,
        peers: Iterable[StaticPeer],
        *,
        network_magic: int,
        peer_sharing: bool,
        chain_db: Any = None,
        mempool: Any = None,
        governor: Any = None,
        peer_sharing_api: Any = None,
        topology: Any = None,
        apps: Any = None,
        registry: Any = None,
        rng: random.Random | None = None,
        return_policy: ReturnPolicy | None = node_to_node_return_policy,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._network_magic = network_magic
        self._peer_sharing = peer_sharing
        self._chain_db = chain_db
        self._mempool = mempool
        self._governor = governor
        self._peer_sharing_api = peer_sharing_api
        self._root_flags = _topology_root_flags(topology)
        # Each configured peer (host:port) and the address it is known by.
        self._resolved: dict[str, SockAddr] = {}
        self._apps = apps
        self._registry = registry
        self._rng = rng if rng is not None else random.Random()
        self._return_policy = return_policy
        self._sleep = sleep if sleep is not None else asyncio.sleep
        self._peers: dict[str, _PeerState] = {}
        self._stopped = False
        for peer in peers:
            self.add_peer(peer.address, trustable=peer.trustable)

    # -- the peer list ----------------------------------------------------------

    def add_peer(self, address: PeerAddress, *, trustable: bool = False) -> None:
        """Add a peer (before :meth:`start`); an address already added is ignored."""
        key = str(address)
        if key not in self._peers:
            self._peers[key] = _PeerState(StaticPeer(address=address, trustable=trustable))

    @property
    def peer_ids(self) -> list[str]:
        """The peers, as ``host:port``."""
        return list(self._peers)

    @property
    def connected_count(self) -> int:
        """How many peers have a connection past the handshake now."""
        return sum(1 for s in self._peers.values() if s.connection is not None)

    # -- start and stop ---------------------------------------------------------

    async def start(self) -> None:
        """Report the roots to the governor, then start one dial loop per peer on the running loop."""
        self._report_initial_roots()
        for key, state in self._peers.items():
            if state.task is None:
                state.task = asyncio.create_task(self._peer_loop(state), name=f"peer-{key}")

    async def stop(self) -> None:
        """End every connection and dial loop; nothing is left pending on the loop.

        ``Terminate`` to every connection's control variables (as
        ``closePeerConnection`` writes them, PeerStateActions.hs:1048-1110), a
        bounded wait (:data:`STOP_GRACE`) for the runners to end, then each
        dial loop is cancelled: its teardown closes the mux, which ends a
        runner still running, and waits for it (bounded again).
        """
        self._stopped = True
        pending = [
            s.runner_done
            for s in self._peers.values()
            if s.runner is not None and s.runner_done is not None and not s.runner_done.is_set()
        ]
        for s in self._peers.values():
            if s.runner is not None:
                s.runner.control.terminate()
        if pending:
            waiters = [asyncio.ensure_future(e.wait()) for e in pending]
            try:
                await asyncio.wait(waiters, timeout=STOP_GRACE)
            finally:
                for w in waiters:
                    w.cancel()
        tasks = [s.task for s in self._peers.values() if s.task is not None]
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # -- the governor's known peers (M7.7.5f) -----------------------------------

    def _report_initial_roots(self) -> None:
        """Give the governor the roots configured by IP address.

        A peer configured by IP address is known from the start; one
        configured by domain becomes known at its first connect, keyed by the
        address it resolved to (gap entry "local roots given by domain are
        known peers only after their first connect").
        """
        for key, state in self._peers.items():
            address = state.peer.address
            try:
                state.share_addr = SockAddr.from_socket(address.host, address.port)
            except ValueError:
                continue  # a domain: resolved at connect
            self._resolved[key] = state.share_addr
        self._report_roots()

    def _report_roots(self) -> None:
        """Give the governor the roots whose addresses are known.

        The public config roots and bootstrap peers first
        (``jobReqPublicRootPeers``), then the local roots (Cardano's
        ``localRoots`` monitor). An address that is both is given to both;
        the governor keeps the local and public sets apart as Haskell does,
        so a local root keeps its advertise flag on every later report too.
        """
        if self._governor is None:
            return
        local: dict[SockAddr, Any] = {}
        local_configs: dict[SockAddr, Any] = {}
        public: dict[SockAddr, Any] = {}
        bootstrap: set[SockAddr] = set()
        for host_port, addr in self._resolved.items():
            flags = self._root_flags.get(host_port)
            if flags is None:
                continue
            if flags.local is not None:
                local[addr] = flags.local
                if flags.local_config is not None:
                    local_configs[addr] = flags.local_config
            if flags.public is not None:
                public[addr] = flags.public
            if flags.bootstrap:
                bootstrap.add(addr)
        self._governor.public_roots(public, bootstrap)
        self._governor.local_roots(local, local_configs)

    def _report_connection_success(self, state: _PeerState, conn: _Connection) -> None:
        """An outbound handshake succeeded: the governor's promotions of the peer.

        Its cold-to-warm completion (``jobPromoteColdPeer``, with the agreed
        ``PeerSharing``) and, because the connection's hot apps start at
        once, its warm-to-hot one (``jobPromoteWarmPeer``: the fail count
        clears after 120 s of this connection). A peer configured by domain
        is keyed by the address it resolved to (the socket's remote address).
        """
        if self._governor is None:
            return
        address = state.peer.address
        try:
            addr = SockAddr.from_socket(address.host, address.port)
        except ValueError:
            try:
                addr = SockAddr.from_socket(conn.peername[0], address.port)
            except TypeError, IndexError, ValueError:
                return
        key = str(address)
        if self._resolved.get(key) != addr:
            self._resolved[key] = addr
            self._report_roots()
        state.share_addr = addr
        self._governor.promote_cold_done(addr, conn.agreed_peer_sharing)
        self._governor.promote_warm_done(addr)
        state.reported_hot = True

    def _report_peer_status(self, state: _PeerState, old: Any, new: Any) -> None:
        """The live connection's ``PeerStatus`` changed (on its ``Connection`` thread).

        A hot connection whose hot protocols all returned is warm: the
        asynchronous demotion to warm (the warm branch of
        ``Monitor.connections``, Governor/Monitor.hs:114-257). A warm one the
        runner re-promoted after its return policy's delay is hot again: the
        warm-to-hot completion (``jobPromoteWarmPeer``,
        Governor/ActivePeers.hs:560-595), which also re-arms the fail count's
        120 s clear in the governor's known peers. The first promotion to hot
        was reported with the handshake (:meth:`_report_connection_success`)
        and the end of the connection is reported as the demotion to cold
        (:meth:`_report_connection_failure`), so a change from or to
        ``PeerCold`` is not reported here, nor a change while the node stops
        (:meth:`stop`'s ``Terminate`` is the governor's own demotion in
        Haskell, not an asynchronous one). ``governor.submit`` is thread-safe.
        """
        if self._governor is None or state.share_addr is None or self._stopped:
            return
        if new is PeerStatus.WARM and old is PeerStatus.HOT and state.reported_hot:
            state.reported_hot = False
            self._governor.demoted_to_warm(state.share_addr)
        elif new is PeerStatus.HOT and old is PeerStatus.WARM and not state.reported_hot:
            state.reported_hot = True
            self._governor.promote_warm_done(state.share_addr)

    def _report_connection_failure(
        self, state: _PeerState, *, was_connected: bool, repromote_delay: float | None = None
    ) -> None:
        """A connection ended, or a dial failed, without the node asking.

        Before the handshake completed it is the cold-to-warm failure
        (``jobPromoteColdPeer``'s handler); after, the asynchronous demotion
        to cold (``Monitor.connections``) with the exit's re-promote delay
        (the governor adds the fuzz). Either way the peer's fail count goes
        up, so it is not shared until it has been connected for 120 s again.
        A stop of the node is no failure (the callers skip it).
        """
        if self._governor is None or state.share_addr is None:
            return
        if was_connected:
            self._governor.demoted_to_cold(state.share_addr, repromote_delay)
        else:
            self._governor.promote_cold_failed(state.share_addr)

    # -- one peer ---------------------------------------------------------------

    async def _peer_loop(self, state: _PeerState) -> None:
        """Dial, run the connection, wait, dial again, until :meth:`stop`."""
        address = state.peer.address
        while not self._stopped:
            delay: float | None
            try:
                conn = await self._connect(address)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A failed cold to warm promotion: jobPromoteColdPeer's handler.
                state.fail_count += 1
                delay = cold_peer_retry_delay(state.fail_count, self._rng.uniform(-2.0, 2.0))
                logger.warning("Peer %s: connection failed: %s", address, exc)
                if not self._stopped:
                    self._report_connection_failure(state, was_connected=False)
            else:
                try:
                    delay = await self._run_connection(state, conn)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # Not a mini-protocol's exception (those are the runner's
                    # outcomes): the setup of the connection's threads failed.
                    logger.error("Peer %s: connection error: %s", address, exc, exc_info=True)
                    state.fail_count += 1
                    delay = REPROMOTE_ERROR_DELAY + self._rng.uniform(0.1, 4.0)
                    if not self._stopped:
                        self._report_connection_failure(
                            state, was_connected=True, repromote_delay=REPROMOTE_ERROR_DELAY
                        )
                if delay is None:
                    return  # ShutdownNode: the connection's thread has ended the node
            if self._stopped:
                return
            logger.info(
                "Reconnecting to peer %s in %.1fs (attempt %d)",
                address,
                delay,
                state.fail_count,
                extra={"event": "peer.redial", "peer": str(address), "delay": delay},
            )
            await self._sleep(delay)

    async def _connect(self, address: PeerAddress) -> _Connection:
        """Open a TCP connection, run the N2N handshake on it, then start the mux.

        Haskell: ``outboundConnectionHandler`` (ConnectionHandler.hs:316-394):
        the handshake runs first, on the bearer, before any mux exists
        (``runHandshakeClient`` with the node-to-node arguments,
        :func:`~vibe.cardano.network.handshake.client.run_n2n_handshake_client_on_bearer`,
        over the node's V14/V15 table with ``InitiatorAndResponderDiffusionMode``,
        the connection manager's ``updateVersionData`` for a duplex outbound
        connection); on an agreed version the mux is built from the
        negotiated protocol set only (``mkMiniProtocolInfos Outbound``,
        :380-385), with each direction's ingress budget, so mini-protocol 0
        is not in it. Any other outcome (a refusal, ``NotRecognisedVersion``,
        ``InvalidServerSelection``, a query reply, a limit) ends the
        connection with ``ConnectionError``.

        The ``ConnectionId`` is the socket's local and remote address
        (:func:`~vibe.cardano.network.connection_id.connection_id_from_sockets`).
        """
        from vibe.cardano.network.handshake import api as hs_api
        from vibe.cardano.network.handshake.client import run_n2n_handshake_client_on_bearer
        from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
        from vibe.cardano.network.handshake.node_to_node_versions import node_to_node_versions
        from vibe.cardano.network.handshake_protocol import peer_sharing_enabled

        logger.info(
            "Peer %s connecting",
            address,
            extra={"event": "peer.connect", "peer": str(address)},
        )
        reader, writer = await asyncio.open_connection(address.host, address.port)
        # Nagle off: Haskell writes each SDU with Socket.sendAll, and small
        # chain-sync headers would otherwise wait up to 200 ms.
        sock = writer.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        bearer = Bearer(reader, writer)
        versions = node_to_node_versions(
            self._network_magic,
            lambda _v, agreed: agreed,
            peer_sharing=PeerSharing.ENABLED if self._peer_sharing else PeerSharing.DISABLED,
        )
        mux: Multiplexer | None = None
        mux_task: asyncio.Task[None] | None = None
        try:
            conn_id = connection_id_from_sockets(
                writer.get_extra_info("sockname"), writer.get_extra_info("peername")
            )
            run = await run_n2n_handshake_client_on_bearer(bearer, versions)
            result = run.outcome
            if not isinstance(result, hs_api.HandshakeNegotiationResult):
                raise ConnectionError(f"handshake outcome {result}")
            agreed = result.version_data
            mux = Multiplexer(bearer, is_initiator=True)
            ps_enabled = peer_sharing_enabled(agreed)
            duplex = not agreed.initiator_only_diffusion_mode
            channels, resp_channels = register_node_to_node_protocols(
                mux,
                node_to_node_protocols(DEFAULT_MINI_PROTOCOL_PARAMETERS, peer_sharing=ps_enabled),
                outbound=True,
                duplex=duplex,
            )
            mux_task = asyncio.create_task(mux.run(), name=f"mux-{address}")
        except asyncio.CancelledError:
            await _close_setup(bearer, mux, mux_task)
            raise
        except Exception as exc:
            await _close_setup(bearer, mux, mux_task)
            raise ConnectionError(f"Handshake with {address} failed: {exc}") from exc
        logger.info(
            "Peer %s connected (v%d, magic %d)",
            address,
            int(result.version_number),
            agreed.network_magic,
            extra={
                "event": "peer.connected",
                "peer": str(address),
                "version": int(result.version_number),
                "magic": agreed.network_magic,
                "connection_id": str(conn_id),
            },
        )
        return _Connection(
            address=address,
            bearer=bearer,
            mux=mux,
            mux_task=mux_task,
            connection_id=conn_id,
            version=result.version_number,
            channels=channels,
            resp_channels=resp_channels,
            duplex=duplex,
            peer_sharing=ps_enabled,
            agreed_peer_sharing=agreed.peer_sharing,
            peername=writer.get_extra_info("peername"),
        )

    async def _close_connection(self, conn: _Connection) -> None:
        """Close the connection's mux and bearer and collect the mux task."""
        with contextlib.suppress(Exception):
            await conn.mux.close()
        if not conn.mux_task.done():
            conn.mux_task.cancel()
        await asyncio.gather(conn.mux_task, return_exceptions=True)
        with contextlib.suppress(Exception):
            await conn.bearer.close()

    def _warm_return_policy(
        self, outcomes: dict[str, MiniProtocolOutcome], rng: random.Random
    ) -> float | None:
        """The re-promotion delay of a connection gone warm: the policy's, plus ``(0.1, 10)`` fuzz.

        Haskell: the governor's ``connections`` monitor adds ``aFuzz``,
        ``randomR (0.1, 10)``, to a demotion to warm, and never goes below 0
        (Monitor.hs:114-190).

        It runs on the connection's ``Connection <ConnectionId>`` thread
        (the runner's monitor arms the re-promotion), so ``rng`` is the
        connection's own generator, split off the connector's on the event
        loop when the connection started (:meth:`_run_connection`). Haskell
        draws ``aFuzz`` and ``rFuzz`` from the governor's one ``stdGen``
        inside the ``connections`` STM decision (Monitor.hs:114-190, the
        draws at :147-148, the generator written back at :255); here
        the connector's generator is drawn only on the loop and each
        connection's only on its runner thread, so a seed gives the same
        draws whatever the threads' timing.
        """
        assert self._return_policy is not None
        delay = self._return_policy(outcomes)
        if delay is None:
            return None
        return max(delay + rng.uniform(0.1, 10.0), 0.0)

    def _cold_delay(self, outcomes: dict[str, MiniProtocolOutcome]) -> float:
        """The wait after an established connection ended: its ``RepromoteDelay`` plus ``(0.1, 4)`` fuzz.

        Haskell: the governor's ``connections`` monitor adds ``rFuzz``,
        ``randomR (0.1, 4)``, to a demotion to cold, and passes it to
        ``reportFailures`` as the peer's next connect time
        (Monitor.hs:114-190); ``Nothing`` (no app ended) is 0.
        """
        policy = self._return_policy or node_to_node_return_policy
        delay = policy(outcomes)
        if delay is None:
            return 0.0
        return max(delay + self._rng.uniform(0.1, 4.0), 0.0)

    def _runner_body(
        self,
        runner: InitiatorConnection,
        loop: asyncio.AbstractEventLoop,
        done: asyncio.Event,
    ) -> Callable[[], None]:
        """The body of the ``Connection <ConnectionId>`` thread.

        It runs the connection's initiator side, tells the dial loop it has
        ended, then applies the rethrow policy: an outcome the policy calls
        ``ShutdownNode`` is raised, so the linked thread ends the node
        (``classifyExceptions``' ``throwTo mainThreadId``,
        ConnectionHandler.hs:294-313).
        """

        def body() -> None:
            try:
                runner.run()
            finally:
                with contextlib.suppress(RuntimeError):  # the loop has closed
                    loop.call_soon_threadsafe(done.set)
            fatal = _shutdown_error(runner.results())
            if fatal is not None:
                raise fatal

        return body

    async def _run_connection(self, state: _PeerState, conn: _Connection) -> float | None:
        """Run one established connection to its end; the wait before the redial.

        The duplex connection's responders start first (on this loop), then
        the initiator side on its linked thread. The connection ends with the
        first of: the runner's end (an app failed, the connection was closed,
        a deactivation timed out); the mux's end (the peer closed the bearer:
        the apps then fail and the runner ends); a responder's failure (the
        mux is closed, then the runner ends). The teardown closes everything.
        The governor hears of the promotions when the connection starts and
        of the demotion to cold when it ends, unless the node is stopping.

        Returns:
            the wait before the redial, or ``None`` when the rethrow policy
            ended the node (the dial loop then stops).
        """
        from vibe.cardano.node.miniprotocol_bundle import launch_responder_bundle

        loop = asyncio.get_running_loop()
        address = conn.address
        stop_event = asyncio.Event()
        failed = asyncio.Event()
        done = asyncio.Event()
        resp_tasks: list[asyncio.Task[None]] = []
        return_policy: ReturnPolicy | None = None
        if self._return_policy is not None:
            # split on this loop: the runner thread draws only from its own
            conn_rng = random.Random(self._rng.getrandbits(64))
            return_policy = functools.partial(self._warm_return_policy, rng=conn_rng)
        runner = InitiatorConnection(
            self._apps,
            conn.version,
            conn.connection_id,
            conn.mux,
            channels=conn.channels,
            mux_loop=loop,
            peer_trustable=state.peer.trustable,
            return_policy=return_policy,
            on_peer_status=functools.partial(self._report_peer_status, state),
        )
        state.connection, state.runner, state.runner_done = conn, runner, done
        self._report_connection_success(state, conn)
        forked = False
        hot_since = time.monotonic()
        try:
            if conn.duplex:
                resp_tasks = await launch_responder_bundle(
                    conn.resp_channels,
                    self._chain_db,
                    self._mempool,
                    stop_event,
                    peer_info=str(address),
                    peer_sharing_api=self._peer_sharing_api,
                    peer_sharing=conn.peer_sharing,
                    failed=failed,
                )
            self._registry.fork_linked_thread(
                f"Connection {conn.connection_id}", self._runner_body(runner, loop, done)
            )
            forked = True
            end = await _wait_connection_end(done, conn.mux_task, failed)
            if end is _ConnectionEnd.FAILED:
                logger.info("Peer %s: a responder failed, closing the connection", address)
                with contextlib.suppress(Exception):
                    await conn.mux.close()
            if end is not _ConnectionEnd.RUNNER:
                await done.wait()
        finally:
            stop_event.set()
            for t in resp_tasks:
                t.cancel()
            await asyncio.gather(*resp_tasks, return_exceptions=True)
            await self._close_connection(conn)
            if forked:
                # the closed mux ends a runner still running; it closes the
                # mux on this loop, so wait here without blocking it
                await _wait_bounded(done, STOP_GRACE)
            state.connection, state.runner, state.runner_done = None, None, None
            state.reported_hot = False
            logger.info(
                "Peer %s disconnected",
                address,
                extra={"event": "peer.disconnect", "peer": str(address)},
            )
        results = runner.results()
        fatal = _shutdown_error(results)
        if fatal is not None:
            logger.error(
                "Peer %s: %s: %s ends the node",
                address,
                type(fatal).__name__,
                fatal,
                extra={"event": "peer.shutdown_node", "peer": str(address)},
            )
            return None
        failure = runner.failure
        if failure is not None:
            logger.warning(
                "Peer %s: connection ended: %s: %s",
                address,
                type(failure).__name__,
                failure,
                extra={"event": "peer.connection_error", "peer": str(address)},
            )
        else:
            logger.info("Peer %s: connection closed", address)
        # setCurrentTime: the clear the hot promotion armed has fired
        if time.monotonic() - hot_since >= CLEAR_FAIL_COUNT_DELAY:
            state.fail_count = 0
        state.fail_count += 1  # reportFailures of the asynchronous demotion to cold
        if not self._stopped:
            policy = self._return_policy or node_to_node_return_policy
            self._report_connection_failure(
                state, was_connected=True, repromote_delay=policy(results)
            )
        return self._cold_delay(results)


def _shutdown_error(outcomes: dict[str, MiniProtocolOutcome]) -> BaseException | None:
    """The first outcome error the rethrow policy calls ``ShutdownNode``, if any."""
    for out in outcomes.values():
        if out.error is not None and shuts_down_node(out.error):
            return out.error
    return None
