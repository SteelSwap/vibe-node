"""The peer-selection governor loop, reduced to the known-peer set (M7.7.5f).

Haskell, ouroboros-network f4bf3dd0 (the 11.2.4 pin):

* ``GOV`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor.hs
* ``GT`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/Types.hs
* ``GKP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/KnownPeers.hs
* ``GEP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/EstablishedPeers.hs
* ``GAP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/ActivePeers.hs
* ``GMO`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/Monitor.hs
* ``GRP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/RootPeers.hs
* ``CMO`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/Monitor.hs
* ``XRP`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/ExtraRootPeers.hs
* ``DIF`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/Diffusion.hs
* ``CGT`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/Types.hs
* ``CPS`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/PeerSelectionState.hs

vibe-node has no peer-selection governor yet (it dials its topology peers,
gap "no peer-selection governor", NET-15). This module is the part of one
that decides what the peer-sharing server shares: the governor's
``KnownPeers`` and the loop that publishes ``toPublicState`` of it. It keeps
Haskell's shape:

* the loop (``peerSelectionGovernorLoop``, GOV:512-641): each iteration
  writes ``toPublicState st`` to the public ``TVar`` first, then reads the
  clock (``blockedAt``), applies ``KnownPeers.setCurrentTime blockedAt``,
  takes one decision, and loops with its state. So a change is published at
  the start of the next iteration, and a fail-count clear that falls due is
  applied by ``setCurrentTime`` and published one iteration later;
* the decisions are completions of what vibe's interim peer manager does in
  place of the governor's jobs and monitors, each applied to the state as
  the Haskell completion is (:meth:`PeerSelectionGovernor.local_roots` and
  the other event methods), and the inbound-peer branch of
  ``KnownPeers.belowTarget`` (GKP:56-226), a non-blocking decision;
* a wakeup when nothing else is ready (``wakeupDecision``, GOV:731-738);
* after every decision, the ``updateWithState`` hook in one transaction
  with the new state (GOV:618-631), which the node uses to write the
  kernel's ``varOutboundConnectionsState`` (M7.7.17b, CGT:150-159).

Since M7.7.17b the state also has the active (hot) peers, the local roots'
``LocalRootConfig`` (their trustable flags) and the Cardano
``bootstrapPeersFlag``, which the trusted-state rule reads
(:mod:`.outbound_state`).

The governor runs on its own thread (Haskell forks ``peerSelectionGovernor'``
as "Peer selection governor", DIF:690-824). Completions arrive from the receive and serve threads through a
thread-safe queue, as Haskell's job pool hands completions to the loop; the
inbound duplex peers are read once per iteration, as
``evalGuardedDecisions`` reads them (GOV:643-648).

Deviations (gap entries in docs/specs/gaps/networking.md): the loop also wakes
when a clear-fail-count time falls due, again right after ``setCurrentTime``
changed the share set, at the inbound-peers retry time and when a fresh
inbound peer matures, because vibe has none of the other decisions (churn,
connection monitoring, jobs) that wake Haskell's governor on a running
node; and the targets are fixed at the configured known-peer target.
"""

from __future__ import annotations

import logging
import queue
import random
import threading
import time
from collections.abc import Callable, Mapping, Set
from dataclasses import dataclass, field, replace
from typing import Any

from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
from vibe.cardano.network.inbound_governor_state import InboundDuplexPeersVar
from vibe.cardano.network.peer_selection.governor.types import (
    BASE_COLD_PEER_RETRY_DIFF_TIME,
    INBOUND_PEERS_RETRY_DELAY,
    MAX_COLD_PEER_RETRY_BACKOFF,
    MAX_INBOUND_PEERS,
    POLICY_CLEAR_FAIL_COUNT_DELAY,
    POLICY_MAX_CONNECTION_RETRIES,
    PublicPeerSelectionState,
    make_public_peer_selection_state_var,
    to_advertise_peers_map,
    to_public_state,
)
from vibe.cardano.network.peer_selection.state import known_peers as kp
from vibe.cardano.node.topology import (
    DontUseBootstrapPeers,
    LocalRootConfig,
    PeerAdvertise,
    UseBootstrapPeers,
)
from vibe.core.stm import Transaction, atomically

__all__ = [
    "Completion",
    "PeerSelectionGovernor",
    "PeerSelectionState",
    "UpdateWithState",
]

logger = logging.getLogger(__name__)

Time = float


@dataclass(frozen=True, slots=True)
class PeerSelectionState:
    """The fields of ``PeerSelectionState`` (GT:627-722) the known-peer set needs.

    ``local_root_peers`` is the local roots with their advertise flag
    (``LocalRootPeers``, reduced to its map); ``public_config_peers`` and
    ``bootstrap_peers`` are Cardano's extra peers (``ExtraPeers``), disjoint
    from each other and from the local roots;
    ``established_peers`` the addresses with a live outbound connection;
    ``active_peers`` (``activePeers``, GT:653-655) the hot ones, a subset of
    ``established_peers``.
    ``local_root_configs`` is each local root's ``LocalRootConfig`` (the
    rest of ``LocalRootPeers.toMap``: the trustable flag the trusted-state
    rule reads, ``trustableKeysSet``); ``bootstrap_peers_flag`` is the
    Cardano ``ExtraState``'s ``bootstrapPeersFlag``, ``DontUseBootstrapPeers``
    until the ``monitorBootstrapPeersFlag`` decision sets it (``empty``,
    CPS:64-73). ``std_gen`` is the governor's random seed (``stdGen``).
    """

    known_peers: kp.KnownPeers = field(default_factory=kp.empty)
    local_root_peers: Mapping[Any, PeerAdvertise] = field(default_factory=dict)
    public_config_peers: Mapping[Any, PeerAdvertise] = field(default_factory=dict)
    bootstrap_peers: frozenset[Any] = frozenset()
    established_peers: frozenset[Any] = frozenset()
    active_peers: frozenset[Any] = frozenset()
    local_root_configs: Mapping[Any, LocalRootConfig] = field(default_factory=dict)
    bootstrap_peers_flag: DontUseBootstrapPeers | UseBootstrapPeers = DontUseBootstrapPeers()
    inbound_peers_retry_time: Time = 0.0
    target_number_of_known_peers: int = 0
    std_gen: int = 0

    def unforgettable(self, p: Any) -> bool:
        """The unforgettable predicate of ``jobPromoteColdPeer`` (GEP:470-632) and
        ``connections`` (GMO:114-257): a local root or an extra peer.
        """
        return (
            p in self.local_root_peers
            or p in self.public_config_peers
            or p in self.bootstrap_peers
        )


#: A decision's state function: the state after ``setCurrentTime`` and the
#: time the decision is taken, to the new state (Haskell's ``Completion`` /
#: ``TimedDecision``, without traces and jobs).
Completion = Callable[[PeerSelectionState, Time], PeerSelectionState]

#: ``updateWithState`` of ``PeerSelectionGovernorArgs`` (GT:575-580, run at GOV:618-631): an STM
#: action run after every decision, in one transaction, with the new state.
#: Haskell also passes ``peerSelectionStateToView`` of that state; the hook
#: here computes the view it needs from the state.
UpdateWithState = Callable[[Transaction, PeerSelectionState], None]


def _random_r(lo: float, hi: float, gen: int) -> tuple[float, int]:
    """``randomR (lo, hi) gen``: a draw and the next generator."""
    r = random.Random(gen)
    return r.uniform(lo, hi), r.getrandbits(64)


def _wakeup_decision(st: PeerSelectionState, _now: Time) -> PeerSelectionState:
    """``wakeupDecision`` (GOV:731-738): the state as it is, the generator split."""
    return replace(st, std_gen=random.Random(st.std_gen).getrandbits(64))


class _Stop(Exception):
    """The node is shutting down: the loop ends."""


class PeerSelectionGovernor:
    """The node-wide known-peer set and the loop that publishes its share set.

    ``public_state_var`` is the ``publicStateVar`` every peer-sharing server
    reads (through :class:`~vibe.cardano.network.peersharing_protocol.PeerSharingAPI`).
    The event methods are thread-safe: each queues a completion for the loop.

    Args:
        peer_sharing: the node's ``PeerSharing`` setting (``ncPeerSharing``).
        target_number_of_known_peers: ``targetNumberOfKnownPeers``.
        inbound_peers: the inbound duplex peers the inbound server writes;
            ``None`` reads none.
        clock: monotonic seconds (``getMonotonicTime``), injectable for tests.
        seed: the governor's random seed; ``None`` draws one.
        update_with_state: ``updateWithState`` (:data:`UpdateWithState`), run
            after every decision; ``None`` runs nothing.
    """

    def __init__(
        self,
        *,
        peer_sharing: bool,
        target_number_of_known_peers: int,
        inbound_peers: InboundDuplexPeersVar | None = None,
        clock: Callable[[], float] = time.monotonic,
        seed: int | None = None,
        update_with_state: UpdateWithState | None = None,
    ) -> None:
        self._update_with_state = update_with_state
        self.public_state_var = make_public_peer_selection_state_var()
        self._published = PublicPeerSelectionState()
        self._peer_sharing = PeerSharing.ENABLED if peer_sharing else PeerSharing.DISABLED
        self._inbound_peers = inbound_peers
        self._clock = clock
        self._st = PeerSelectionState(
            target_number_of_known_peers=target_number_of_known_peers,
            std_gen=random.getrandbits(64) if seed is None else seed,
        )
        self._completions: queue.SimpleQueue[Completion] = queue.SimpleQueue()

    # -- reading ------------------------------------------------------------

    @property
    def state(self) -> PeerSelectionState:
        """The governor's private state (as of its last decision)."""
        return self._st

    def public_state(self) -> PublicPeerSelectionState:
        """The published ``PublicPeerSelectionState``."""
        return self.public_state_var.value

    # -- events from the peer manager and the inbound server ----------------

    def submit(self, completion: Completion) -> None:
        """Queue a completion for the loop (thread-safe)."""
        self._completions.put(completion)

    def local_roots(
        self,
        roots: Mapping[Any, PeerAdvertise],
        configs: Mapping[Any, LocalRootConfig] | None = None,
    ) -> None:
        """The local roots changed: Cardano's ``localRoots`` monitor (CMO:197-390).

        Every current root is (re)inserted with ``(Nothing, Just advertise)``,
        so the topology flag overrides an earlier one; a removed root stays
        known with its last flag. A set equal to the current one is no change
        (the monitor's ``check``). The new local roots leave the public roots
        and bootstrap peers, "to maintain the invariant that the local and
        public sets are non-overlapping" (the monitor's ``publicRootPeers'``,
        ``PublicRootPeers.difference`` by ``localRootPeersSet``).

        ``configs`` is each root's ``LocalRootConfig``, the rest of what
        Haskell's ``LocalRootPeers`` maps a root to (M7.7.17b: its trustable
        flag). A root without one, or every root when ``configs`` is
        ``None``, is not trustable.
        """
        new_roots = dict(roots)
        new_configs = {p: c for p, c in (configs or {}).items() if p in new_roots}

        def completion(st: PeerSelectionState, _now: Time) -> PeerSelectionState:
            if new_roots == dict(st.local_root_peers) and new_configs == dict(
                st.local_root_configs
            ):
                return st
            known = kp.insert({p: (None, a) for p, a in new_roots.items()}, st.known_peers)
            return replace(
                st,
                local_root_peers=new_roots,
                local_root_configs=new_configs,
                known_peers=known,
                public_config_peers={
                    p: a for p, a in st.public_config_peers.items() if p not in new_roots
                },
                bootstrap_peers=st.bootstrap_peers.difference(new_roots),
            )

        self.submit(completion)

    def public_roots(
        self, public_config_peers: Mapping[Any, PeerAdvertise], bootstrap_peers: Set[Any]
    ) -> None:
        """Public config roots and bootstrap peers: the extra-peers insert of
        ``jobReqPublicRootPeers`` (GRP:96-215).

        The current local roots are left out first: the job's ``newPeers``
        is the result less ``LocalRootPeers.keysSet (localRootPeers st)``, so
        a local root never becomes an extra peer and keeps its local root's
        advertise flag. A public root that is also a bootstrap peer is only a
        bootstrap peer (``fromMapAndSet``, XRP:136-142). Every remaining extra
        peer is (re)inserted with ``(Nothing, Just pa)``, ``pa`` from
        ``toAdvertisePeersMap``: the configured flag for a public root,
        ``DoNotAdvertisePeer`` for a bootstrap peer.
        """
        public = dict(public_config_peers)
        bootstrap = frozenset(bootstrap_peers)

        def completion(st: PeerSelectionState, _now: Time) -> PeerSelectionState:
            local = st.local_root_peers
            bs = frozenset(p for p in bootstrap if p not in local)
            pub = {p: a for p, a in public.items() if p not in local and p not in bs}
            adv = to_advertise_peers_map(pub, bs)
            known = kp.insert({p: (None, a) for p, a in adv.items()}, st.known_peers)
            return replace(st, public_config_peers=pub, bootstrap_peers=bs, known_peers=known)

        self.submit(completion)

    def promote_cold_done(self, peer: Any, peer_sharing: PeerSharing) -> None:
        """An outbound connection's handshake succeeded: ``jobPromoteColdPeer``'s
        completion (GEP:470-632).

        ``clearTepidFlag``, ``setSuccessfulConnectionFlag``, then ``alter``
        with the agreed ``PeerSharing``: an unknown peer is inserted with
        advertise ``DoAdvertisePeer`` exactly when it agreed
        ``PeerSharingEnabled``; a known one keeps its advertise flag. The fail
        count is not reset.
        """

        def completion(st: PeerSelectionState, _now: Time) -> PeerSelectionState:
            advertise = (
                PeerAdvertise.DO_ADVERTISE_PEER
                if peer_sharing is PeerSharing.ENABLED
                else PeerAdvertise.DO_NOT_ADVERTISE_PEER
            )

            def f(x: kp.KnownPeerInfo | None) -> kp.KnownPeerInfo:
                if x is None:
                    return kp.alter_known_peer_info((peer_sharing, advertise), x)
                return kp.alter_known_peer_info((peer_sharing, None), x)

            known = kp.alter(
                f,
                {peer},
                kp.set_successful_connection_flag(
                    {peer}, kp.clear_tepid_flag(peer, st.known_peers)
                ),
            )
            return replace(st, known_peers=known, established_peers=st.established_peers | {peer})

        self.submit(completion)

    def promote_cold_failed(self, peer: Any) -> None:
        """An outbound connect or handshake failed: ``jobPromoteColdPeer``'s
        handler (GEP:470-632).

        ``reportFailures`` with ``policyMaxConnectionRetries`` and the
        backoff ``fuzz + 5 * 2^min(failCount - 1, 5)`` seconds, ``fuzz``
        drawn from ``(-2, 2)``. A peer not known is skipped (Haskell's
        precondition: the governor only dials known peers).
        """

        def completion(st: PeerSelectionState, now: Time) -> PeerSelectionState:
            if not kp.member(peer, st.known_peers):
                return st
            fuzz, gen = _random_r(-2.0, 2.0, st.std_gen)

            def delay(_p: Any, fail_count: int) -> float:
                return fuzz + BASE_COLD_PEER_RETRY_DIFF_TIME * 2 ** min(
                    fail_count - 1, MAX_COLD_PEER_RETRY_BACKOFF
                )

            known, _forgotten = kp.report_failures(
                now, POLICY_MAX_CONNECTION_RETRIES, {peer}, st.unforgettable, delay, st.known_peers
            )
            return replace(st, known_peers=known, std_gen=gen)

        self.submit(completion)

    def promote_warm_done(self, peer: Any) -> None:
        """The peer went hot: ``jobPromoteWarmPeer``'s completion (GAP:427-599).

        When the peer is still established, it joins the active peers and
        its fail count is scheduled to clear ``policyClearFailCountDelay``
        (120 s) from now (``setClearFailCountTime``, which replaces an
        earlier time; GAP:560-595, the insert at :575).
        """

        def completion(st: PeerSelectionState, now: Time) -> PeerSelectionState:
            if peer not in st.established_peers:
                return st
            known = kp.set_clear_fail_count_time(
                peer, now + POLICY_CLEAR_FAIL_COUNT_DELAY, st.known_peers
            )
            return replace(st, known_peers=known, active_peers=st.active_peers | {peer})

        self.submit(completion)

    def demoted_to_warm(self, peer: Any) -> None:
        """A hot connection went warm without the governor asking: the warm
        branch of ``Monitor.connections`` (GMO:114-257).

        The peer leaves the active peers (``activePeers'``, the active peers
        less the demoted ones) and stays established; nothing in the known peers
        changes. Haskell also records the peer's activate time there (its
        re-promote delay plus ``aFuzz``); vibe's connection re-promotes itself
        after that delay (:meth:`promote_warm_done` when it does).
        """

        def completion(st: PeerSelectionState, _now: Time) -> PeerSelectionState:
            if peer not in st.established_peers or peer not in st.active_peers:
                return st
            return replace(st, active_peers=st.active_peers - {peer})

        self.submit(completion)

    def use_bootstrap_peers(self, ubp: DontUseBootstrapPeers | UseBootstrapPeers) -> None:
        """The topology's bootstrap setting: Cardano's ``monitorBootstrapPeersFlag``
        decision (CMO:392-458).

        When ``ubp`` differs from the state's ``bootstrapPeersFlag``: the
        bootstrap peers that are not established leave the known peers and
        the bootstrap set, and the flag becomes ``ubp``. Haskell skips the
        decision in GenesisMode (CMO:427), so the caller does not report the
        flag there. The rest of the decision's ``ExtraState`` update (the
        ledger-state judgement, ``hasOnlyBootstrapPeers``, the bootstrap
        timeout) has no counterpart in vibe's governor.
        """

        def completion(st: PeerSelectionState, _now: Time) -> PeerSelectionState:
            if ubp == st.bootstrap_peers_flag:
                return st
            gone = st.bootstrap_peers - st.established_peers
            return replace(
                st,
                known_peers=kp.delete(gone, st.known_peers),
                bootstrap_peers=st.bootstrap_peers - gone,
                bootstrap_peers_flag=ubp,
            )

        self.submit(completion)

    def demoted_to_cold(self, peer: Any, repromote_delay: float | None) -> None:
        """An established connection ended without the governor asking:
        the cold branch of ``Monitor.connections`` (GMO:114-257).

        "Asynchronous transition to cold peer can only be a result of a
        failure": ``reportFailures`` with the exit policy's re-promote delay
        plus a fuzz drawn from ``(0.1, 4)`` (0 without a delay). The peer is
        no longer established, nor active.
        """

        def completion(st: PeerSelectionState, now: Time) -> PeerSelectionState:
            if peer not in st.established_peers:
                return st
            established = st.established_peers - {peer}
            active = st.active_peers - {peer}
            if not kp.member(peer, st.known_peers):
                return replace(st, established_peers=established, active_peers=active)
            _a_fuzz, gen1 = _random_r(0.1, 10.0, st.std_gen)
            r_fuzz, gen2 = _random_r(0.1, 4.0, gen1)
            d = 0.0 if repromote_delay is None else max(repromote_delay + r_fuzz, 0.0)
            known, _forgotten = kp.report_failures(
                now,
                POLICY_MAX_CONNECTION_RETRIES,
                {peer},
                st.unforgettable,
                lambda _p, _fc: d,
                st.known_peers,
            )
            return replace(
                st,
                known_peers=known,
                established_peers=established,
                active_peers=active,
                std_gen=gen2,
            )

        self.submit(completion)

    # -- the non-blocking decision ------------------------------------------

    def _read_inbound_peers(self, blocked_at: Time) -> dict[Any, PeerSharing]:
        """``readInboundPeers`` (DIF:635-664): none when our ``PeerSharing`` is disabled."""
        if self._peer_sharing is PeerSharing.DISABLED or self._inbound_peers is None:
            return {}
        return self._inbound_peers.read_inbound_peers(blocked_at)

    def _known_peers_below_target(
        self, blocked_at: Time, st: PeerSelectionState, inbound_peers: Mapping[Any, PeerSharing]
    ) -> Completion | None:
        """The light-peer-sharing branch of ``KnownPeers.belowTarget`` (GKP:56-226).

        Guards: our ``PeerSharingEnabled``; fewer known peers than the
        target; no peer-share request in flight (vibe sends none); the
        ``enableAction`` (not modelled: always on); ``blockedAt`` at or after
        ``inboundPeersRetryTime``; the coin flip, or no established peer
        available for a peer-share request (always the case: vibe has no
        peer-sharing client); and inbound peers that are not known yet.
        Up to ``min maxInboundPeers (target - known)`` of them are inserted
        with their agreed ``PeerSharing`` and ``DoAdvertisePeer`` and marked
        as successfully connected, so they are shared at once; the next
        insert waits ``inboundPeersRetryDelay``.
        """
        num_known = kp.size(st.known_peers)
        target = st.target_number_of_known_peers
        if self._peer_sharing is not PeerSharing.ENABLED or num_known >= target:
            return None
        if blocked_at < st.inbound_peers_retry_time:
            return None
        available = frozenset(inbound_peers) - kp.to_set(st.known_peers)
        if not available:
            return None
        n = min(MAX_INBOUND_PEERS, target - num_known)
        # ``(useInboundPeers, stdGen') = random stdGen``, then the policy's pick.
        r = random.Random(st.std_gen)
        _use_inbound = r.random() < 0.5
        gen = r.getrandbits(64)
        pool = sorted(available)
        r.shuffle(pool)
        selected = frozenset(pool[:n])
        selected_map = {p: inbound_peers[p] for p in selected}

        def decision(st1: PeerSelectionState, now: Time) -> PeerSelectionState:
            known = kp.set_successful_connection_flag(
                selected,
                kp.insert(
                    {p: (ps, PeerAdvertise.DO_ADVERTISE_PEER) for p, ps in selected_map.items()},
                    st1.known_peers,
                ),
            )
            return replace(
                st1,
                known_peers=known,
                inbound_peers_retry_time=now + INBOUND_PEERS_RETRY_DELAY,
                std_gen=gen,
            )

        return decision

    # -- the loop -----------------------------------------------------------

    def _publish(self, st: PeerSelectionState) -> None:
        """Write ``toPublicState st`` to ``publicStateVar``, as ``peerSelectionGovernorLoop``
        does first in each iteration (GOV:542-641).
        """
        public = to_public_state(st.known_peers)
        self._published = public
        atomically(lambda tx: tx.write(self.public_state_var, public))

    def _wakeup_time(
        self, blocked_at: Time, st: PeerSelectionState, inbound_peers: Mapping[Any, PeerSharing]
    ) -> Time | None:
        """When to wake with no completion: vibe's stand-in for the governor's
        other activity (the gap entry "the peer-selection governor stand-in
        wakes for the share set").
        """
        times: list[Time] = []
        if to_public_state(st.known_peers) != self._published:
            times.append(blocked_at)
        t = kp.min_clear_fail_count_time(st.known_peers)
        if t is not None:
            times.append(t)
        below = (
            self._peer_sharing is PeerSharing.ENABLED
            and kp.size(st.known_peers) < st.target_number_of_known_peers
        )
        if below and frozenset(inbound_peers) - kp.to_set(st.known_peers):
            times.append(st.inbound_peers_retry_time)
        if below and self._inbound_peers is not None:
            m = self._inbound_peers.next_maturation_time()
            if m is not None:
                times.append(m)
        return min(times) if times else None

    def _take_completion(self) -> Completion | None:
        try:
            return self._completions.get_nowait()
        except queue.Empty:
            return None

    def _iteration(self, wait: Callable[[Time | None], Completion | None]) -> None:
        """One turn of ``peerSelectionGovernorLoop``'s ``loop`` (GOV:512-641).

        After the decision, ``updateWithState`` runs with the new state in
        one transaction (GOV:618-631; the counters Haskell updates in the
        same transaction are not kept).
        """
        st = self._st
        self._publish(st)
        blocked_at = self._clock()
        st1 = replace(st, known_peers=kp.set_current_time(blocked_at, st.known_peers))
        inbound_peers = self._read_inbound_peers(blocked_at)
        decision = self._take_completion() or self._known_peers_below_target(
            blocked_at, st1, inbound_peers
        )
        if decision is None:
            decision = wait(self._wakeup_time(blocked_at, st1, inbound_peers)) or _wakeup_decision
        now = self._clock()
        st2 = decision(st1, now)
        self._st = st2
        self._run_update_with_state(st2)

    def _run_update_with_state(self, st: PeerSelectionState) -> None:
        """``updateWithState`` over ``st``, in one transaction; nothing without a hook."""
        hook = self._update_with_state
        if hook is not None:
            atomically(lambda tx: hook(tx, st))

    def step(self) -> None:
        """One loop iteration that never blocks: with nothing ready, a wakeup."""
        self._iteration(lambda _t: None)

    def run(self, shutdown: threading.Event, poll: float = 0.5) -> None:
        """The governor thread: iterate until ``shutdown`` is set.

        A wait for a completion polls ``shutdown`` every ``poll`` seconds; a
        poll is not a decision.
        """

        def wait(deadline: Time | None) -> Completion | None:
            while not shutdown.is_set():
                timeout = (
                    poll if deadline is None else max(0.0, min(poll, deadline - self._clock()))
                )
                try:
                    return self._completions.get(timeout=timeout)
                except queue.Empty:
                    if deadline is not None and self._clock() >= deadline:
                        return None
            raise _Stop

        # The state over the start-up sets (no established peer) before the first
        # wait: Haskell's governor has decisions ready as it starts, so
        # updateWithState runs at once (GOV:618-631); here the first completion
        # may be a while, and the rule is a function of the state, so this writes
        # what that first run would.
        self._run_update_with_state(self._st)
        try:
            while not shutdown.is_set():
                self._iteration(wait)
        except _Stop:
            pass
        logger.info("Peer selection governor stopped")
