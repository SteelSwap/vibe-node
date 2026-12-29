"""``Ouroboros.Network.PeerSelection.State.KnownPeers``: the governor's known-peer set.

Haskell, ouroboros-network f4bf3dd0 (the 11.2.4 pin), ``KP`` =
vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/State/KnownPeers.hs.

The structure and every operation are ported as Haskell has them, as pure
functions over an immutable value (the governor replaces its value, Haskell
style; nothing here mutates):

* ``KnownPeers`` (KP:74-98): ``all_peers`` (a ``KnownPeerInfo`` per address),
  ``available_to_connect``, and two priority queues keyed by address with a
  time, ``next_connect_times`` and ``clear_fail_count_times``
  (:class:`OrdPSQ`, ``Data.OrdPSQ`` of the psqueues package, which is not
  vendored: only the operations KnownPeers uses are ported, with its
  semantics: one entry per key, ``insert`` replaces the priority, the minimum
  is the least ``(priority, key)``);
* ``KnownPeerInfo`` (KP:100-147) and ``alterKnownPeerInfo`` (KP:168-189),
  whose "pick first known value" rule keeps an old flag when the new one is
  ``Nothing`` (``None`` here);
* the container operations, ``setCurrentTime``, the fail-count operations
  (``reportFailures``, ``incrementFailCount``, ``resetFailCount``), the tepid
  and successful-connection flags, the connect and clear-fail-count times,
  and the two peer-sharing filters.

What decides peer sharing is ``getPeerSharingResponsePeers`` (KP:580-592):
an address is shared only when it is known with advertise ``DoAdvertisePeer``,
a successful connection, and fail count 0. The tepid flag, the remote's
``PeerSharing`` and the connect times play no part in it.

Haskell's ``assert`` calls are compiled out of an optimised build, so they
are preconditions here too: they are not checked at run time.
:func:`invariant` is the invariant as a function, for tests.

Time is monotonic seconds (``Time``, a ``DiffTime`` since an arbitrary
origin), a ``float``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
from vibe.cardano.node.topology import PeerAdvertise

__all__ = [
    "KnownPeerInfo",
    "KnownPeers",
    "OrdPSQ",
    "all_peers",
    "alter",
    "alter_known_peer_info",
    "available_to_connect",
    "can_peer_share_request",
    "can_share_peers",
    "clear_tepid_flag",
    "delete",
    "empty",
    "get_peer_sharing_request_peers",
    "get_peer_sharing_response_peers",
    "insert",
    "invariant",
    "lookup_connect_time",
    "lookup_fail_count",
    "lookup_tepid_flag",
    "member",
    "min_clear_fail_count_time",
    "min_connect_time",
    "report_failures",
    "set_clear_fail_count_time",
    "set_current_time",
    "set_successful_connection_flag",
    "set_tepid_flag",
    "size",
    "to_set",
]

#: Monotonic seconds, Haskell's ``Time``.
Time = float


# ---------------------------------------------------------------------------
# Data.OrdPSQ (psqueues): the operations KnownPeers uses
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OrdPSQ:
    """An immutable priority search queue: one ``(priority, value)`` per key.

    The psqueues ``Data.OrdPSQ`` operations ``KnownPeers`` and the inbound
    governor use: ``insert`` (replaces an existing priority), ``delete``,
    ``lookup``, ``findMin``/``minView`` (the least ``(priority, key)``),
    ``atMostView`` (every entry whose priority is at most a bound, inclusive)
    and ``keys``. Keys must be hashable and ordered, as ``Ord k`` requires.
    """

    entries: Mapping[Any, tuple[float, Any]] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.entries)

    def __contains__(self, key: object) -> bool:
        return key in self.entries

    def keys(self) -> frozenset[Any]:
        """``keys``, as a set."""
        return frozenset(self.entries)

    def lookup(self, key: Any) -> tuple[float, Any] | None:
        """``lookup``: the key's priority and value."""
        return self.entries.get(key)

    def insert(self, key: Any, priority: float, value: Any = None) -> OrdPSQ:
        """``insert``: add the key, or replace its priority and value."""
        entries = dict(self.entries)
        entries[key] = (priority, value)
        return OrdPSQ(entries)

    def delete(self, key: Any) -> OrdPSQ:
        """``delete``: drop the key; a missing key is a no-op."""
        if key not in self.entries:
            return self
        entries = dict(self.entries)
        del entries[key]
        return OrdPSQ(entries)

    def find_min(self) -> tuple[Any, float, Any] | None:
        """``findMin``: the entry of least ``(priority, key)``, or ``None`` when empty."""
        if not self.entries:
            return None
        k, (p, v) = min(self.entries.items(), key=lambda kv: (kv[1][0], kv[0]))
        return (k, p, v)

    def at_most_view(self, bound: float) -> tuple[list[tuple[Any, float, Any]], OrdPSQ]:
        """``atMostView``: the entries with priority ``<= bound`` (ascending), and the rest."""
        due = sorted(
            ((k, p, v) for k, (p, v) in self.entries.items() if p <= bound),
            key=lambda e: (e[1], e[0]),
        )
        if not due:
            return [], self
        rest = {k: pv for k, pv in self.entries.items() if pv[0] > bound}
        return due, OrdPSQ(rest)


# ---------------------------------------------------------------------------
# KnownPeerInfo and KnownPeers
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KnownPeerInfo:
    """``KnownPeerInfo`` (KP:100-147).

    A ``StrictMaybe`` field is ``None`` for ``SNothing``.
    """

    known_peer_fail_count: int = 0
    """Consecutive connection failures; only a due clear resets it."""
    known_peer_tepid: bool = False
    """Hot, then demoted. No effect on sharing."""
    known_peer_sharing: PeerSharing | None = None
    """The remote's agreed ``PeerSharing``; gates our requests only."""
    known_peer_advertise: PeerAdvertise | None = None
    """Our willingness to share this address."""
    known_successful_connection: bool = False
    """We connected to it once. Set, never cleared."""


@dataclass(frozen=True, slots=True)
class KnownPeers:
    """``KnownPeers`` (KP:74-98). Build it with :func:`empty` and the operations below."""

    all_peers: Mapping[Any, KnownPeerInfo] = field(default_factory=dict)
    available_to_connect: frozenset[Any] = frozenset()
    next_connect_times: OrdPSQ = field(default_factory=OrdPSQ)
    clear_fail_count_times: OrdPSQ = field(default_factory=OrdPSQ)


def all_peers(kp: KnownPeers) -> Mapping[Any, KnownPeerInfo]:
    """The ``allPeers`` field (KP:74-98, exported as ``allPeers``)."""
    return kp.all_peers


def available_to_connect(kp: KnownPeers) -> frozenset[Any]:
    """The ``availableToConnect`` field (KP:74-98, exported as ``availableToConnect``)."""
    return kp.available_to_connect


def invariant(kp: KnownPeers) -> bool:
    """``invariant`` (KP:150-161).

    ``available_to_connect`` and the keys of ``next_connect_times`` partition
    the known peers. ``clear_fail_count_times`` is not covered.
    """
    psq_keys = kp.next_connect_times.keys()
    return (kp.available_to_connect | psq_keys) == frozenset(kp.all_peers) and not (
        kp.available_to_connect & psq_keys
    )


def alter_known_peer_info(
    flags: tuple[PeerSharing | None, PeerAdvertise | None],
    peer_lookup_result: KnownPeerInfo | None,
) -> KnownPeerInfo:
    """``alterKnownPeerInfo`` (KP:168-189).

    A new peer gets the given values (``None`` stays ``None``, Haskell's
    ``SNothing``: an advertise of ``None`` is not shared, the same as
    ``DoNotAdvertisePeer``), fail count 0, not tepid, no successful
    connection. A known peer keeps everything but the two flags, and of
    those the given value wins when it is not ``None`` ("pick first known
    value", ``maybeToStrictMaybe new <|> old``).
    """
    peer_sharing, peer_advertise = flags
    if peer_lookup_result is None:
        return KnownPeerInfo(
            known_peer_fail_count=0,
            known_peer_tepid=False,
            known_peer_sharing=peer_sharing,
            known_peer_advertise=peer_advertise,
            known_successful_connection=False,
        )
    kpi = peer_lookup_result
    return replace(
        kpi,
        known_peer_sharing=peer_sharing if peer_sharing is not None else kpi.known_peer_sharing,
        known_peer_advertise=(
            peer_advertise if peer_advertise is not None else kpi.known_peer_advertise
        ),
    )


def empty() -> KnownPeers:
    """``empty`` (KP:192-202)."""
    return KnownPeers()


def size(kp: KnownPeers) -> int:
    """``size`` (KP:204-205)."""
    return len(kp.all_peers)


def to_set(kp: KnownPeers) -> frozenset[Any]:
    """``toSet`` (KP:207-209)."""
    return frozenset(kp.all_peers)


def member(peeraddr: Any, kp: KnownPeers) -> bool:
    """``member`` (KP:211-216)."""
    return peeraddr in kp.all_peers


def insert(
    peeraddrs: Mapping[Any, tuple[PeerSharing | None, PeerAdvertise | None]],
    kp: KnownPeers,
) -> KnownPeers:
    """``insert`` (KP:229-247).

    Each address goes through :func:`alter_known_peer_info` with its flags.
    Only the addresses that were not known become available to connect; a
    known one keeps its connect time.
    """
    new_all = dict(kp.all_peers)
    for peer, flags in peeraddrs.items():
        new_all[peer] = alter_known_peer_info(flags, new_all.get(peer))
    fresh = frozenset(p for p in peeraddrs if p not in kp.all_peers)
    return replace(kp, all_peers=new_all, available_to_connect=kp.available_to_connect | fresh)


def alter(
    f: Callable[[KnownPeerInfo | None], KnownPeerInfo | None],
    ks: Iterable[Any],
    kp: KnownPeers,
) -> KnownPeers:
    """``alter`` (KP:249-275).

    ``f`` is ``Map.alter``'s function: ``None`` in is an unknown address,
    ``None`` out deletes it. Every key becomes available to connect (unless
    deleted) and loses its connect time; ``clear_fail_count_times`` is left
    as it is, even for a deleted key.
    """
    keys = frozenset(ks)
    new_all = dict(kp.all_peers)
    for k in keys:
        v = f(new_all.get(k))
        if v is None:
            new_all.pop(k, None)
        else:
            new_all[k] = v
    deleted = frozenset(k for k in keys if k not in new_all)
    nct = kp.next_connect_times
    for k in keys:
        nct = nct.delete(k)
    return replace(
        kp,
        all_peers=new_all,
        available_to_connect=(kp.available_to_connect | keys) - deleted,
        next_connect_times=nct,
    )


def delete(peeraddrs: Iterable[Any], kp: KnownPeers) -> KnownPeers:
    """``delete`` (KP:277-300): forget the addresses, from every field."""
    keys = frozenset(peeraddrs)
    nct, cfct = kp.next_connect_times, kp.clear_fail_count_times
    for k in keys:
        nct = nct.delete(k)
        cfct = cfct.delete(k)
    return KnownPeers(
        all_peers={p: i for p, i in kp.all_peers.items() if p not in keys},
        available_to_connect=kp.available_to_connect - keys,
        next_connect_times=nct,
        clear_fail_count_times=cfct,
    )


def set_current_time(now: Time, kp: KnownPeers) -> KnownPeers:
    """``setCurrentTime`` (KP:307-345).

    Every connect time at or before ``now`` (inclusive) makes its peer
    available to connect again, and every clear-fail-count time at or before
    ``now`` resets its peer's fail count to 0 (``resetFailCount``) and leaves
    the queue. Nothing due: the value is returned as it is.
    """

    def none_due(q: OrdPSQ) -> bool:
        m = q.find_min()
        return m is None or m[1] > now

    if none_due(kp.next_connect_times) and none_due(kp.clear_fail_count_times):
        return kp
    now_available, nct = kp.next_connect_times.at_most_view(now)
    now_clear, cfct = kp.clear_fail_count_times.at_most_view(now)
    out = replace(
        kp,
        available_to_connect=kp.available_to_connect | frozenset(p for p, _, _ in now_available),
        next_connect_times=nct,
        clear_fail_count_times=cfct,
    )
    for p, _, _ in now_clear:
        out = _reset_fail_count(p, out)
    return out


def _increment_fail_count(peeraddr: Any, kp: KnownPeers) -> tuple[int, KnownPeers]:
    """``incrementFailCount`` (KP:347-361).

    The new count, and the peer's pending clear-fail-count time dropped.
    Precondition: the peer is known.
    """
    kpi = kp.all_peers[peeraddr]
    fc = kpi.known_peer_fail_count + 1
    new_all = dict(kp.all_peers)
    new_all[peeraddr] = replace(kpi, known_peer_fail_count=fc)
    return fc, replace(
        kp,
        all_peers=new_all,
        clear_fail_count_times=kp.clear_fail_count_times.delete(peeraddr),
    )


def _reset_fail_count(peeraddr: Any, kp: KnownPeers) -> KnownPeers:
    """``resetFailCount`` (KP:364-372): fail count 0, nothing else. Precondition: known."""
    kpi = kp.all_peers.get(peeraddr)
    if kpi is None:  # Map.update of a missing key
        return kp
    new_all = dict(kp.all_peers)
    new_all[peeraddr] = replace(kpi, known_peer_fail_count=0)
    return replace(kp, all_peers=new_all)


def lookup_fail_count(peeraddr: Any, kp: KnownPeers) -> int | None:
    """``lookupFailCount`` (KP:374-379)."""
    kpi = kp.all_peers.get(peeraddr)
    return None if kpi is None else kpi.known_peer_fail_count


def lookup_tepid_flag(peeraddr: Any, kp: KnownPeers) -> bool | None:
    """``lookupTepidFlag`` (KP:382-387)."""
    kpi = kp.all_peers.get(peeraddr)
    return None if kpi is None else kpi.known_peer_tepid


def _set_tepid_flag(val: bool, peeraddr: Any, kp: KnownPeers) -> KnownPeers:
    """``setTepidFlag'`` (KP:389-397); a missing key is a no-op (``Map.update``)."""
    kpi = kp.all_peers.get(peeraddr)
    if kpi is None:
        return kp
    new_all = dict(kp.all_peers)
    new_all[peeraddr] = replace(kpi, known_peer_tepid=val)
    return replace(kp, all_peers=new_all)


def clear_tepid_flag(peeraddr: Any, kp: KnownPeers) -> KnownPeers:
    """``clearTepidFlag`` (KP:399-403)."""
    return _set_tepid_flag(False, peeraddr, kp)


def set_tepid_flag(peeraddr: Any, kp: KnownPeers) -> KnownPeers:
    """``setTepidFlag`` (KP:405-409)."""
    return _set_tepid_flag(True, peeraddr, kp)


def set_successful_connection_flag(peers: Iterable[Any], kp: KnownPeers) -> KnownPeers:
    """``setSuccessfulConnectionFlag`` (KP:413-421).

    Precondition: every peer is known; a missing one is a no-op (``Map.update``).
    """
    new_all = dict(kp.all_peers)
    for p in peers:
        kpi = new_all.get(p)
        if kpi is not None:
            new_all[p] = replace(kpi, known_successful_connection=True)
    return replace(kp, all_peers=new_all)


def min_connect_time(kp: KnownPeers, fn: Callable[[Any], bool]) -> Time | None:
    """``minConnectTime`` (KP:427-438): the least connect time of a peer ``fn`` accepts."""
    times = [p for k, (p, _) in kp.next_connect_times.entries.items() if fn(k)]
    return min(times) if times else None


def lookup_connect_time(peeraddr: Any, kp: KnownPeers) -> Time | None:
    """``lookupConnectTime`` (KP:440-445)."""
    e = kp.next_connect_times.lookup(peeraddr)
    return None if e is None else e[0]


def report_failures(
    now: Time,
    max_fail: int,
    peers: Iterable[Any],
    unforgetable: Callable[[Any], bool],
    calc_delay: Callable[[Any, int], float],
    kp: KnownPeers,
) -> tuple[KnownPeers, frozenset[Any]]:
    """``reportFailures`` (KP:452-506): the new value and the forgotten peers.

    Each peer's fail count goes up by one and its pending clear-fail-count
    time is dropped (``incrementFailCount``). A peer is kept when its fail
    count *before* this failure is below ``max_fail``, or it is unforgettable:
    the partition reads the input's ``allPeers``, not the incremented count,
    so with ``max_fail`` 5 a forgettable peer is forgotten on its sixth
    consecutive failure. A kept peer leaves ``available_to_connect`` and gets
    the connect time ``now + calc_delay(peer, new_count)``; a forgotten one is
    deleted. Precondition: every peer is known.
    """
    peer_set = frozenset(peers)
    counts: dict[Any, int] = {}
    kp1 = kp
    for p in peer_set:
        fc, kp1 = _increment_fail_count(p, kp1)
        counts[p] = fc

    def part_fn(p: Any) -> bool:
        k = kp.all_peers.get(p)
        if k is None:  # impossible
            return False
        return k.known_peer_fail_count < max_fail or unforgetable(p)

    kept = {p: fc for p, fc in counts.items() if part_fn(p)}
    forgets = frozenset(p for p in counts if p not in kept)
    times = {p: now + calc_delay(p, fc) for p, fc in kept.items()}
    nct = kp.next_connect_times
    for p, t in times.items():
        nct = nct.insert(p, t)
    kp2 = replace(
        kp1,
        available_to_connect=kp.available_to_connect - frozenset(times),
        next_connect_times=nct,
    )
    return delete(forgets, kp2), forgets


def min_clear_fail_count_time(kp: KnownPeers) -> Time | None:
    """``minClearFailCountTime`` (KP:512-520). No caller in the Haskell governor."""
    m = kp.clear_fail_count_times.find_min()
    return None if m is None else m[1]


def set_clear_fail_count_time(peer: Any, time: Time, kp: KnownPeers) -> KnownPeers:
    """``setClearFailCountTime`` (KP:523-537): schedule (or move) the peer's fail-count reset.

    Precondition: the peer is known.
    """
    return replace(kp, clear_fail_count_times=kp.clear_fail_count_times.insert(peer, time))


def can_peer_share_request(pa: Any, kp: KnownPeers) -> bool:
    """``canPeerShareRequest`` (KP:546-552): the remote agreed ``PeerSharingEnabled``."""
    kpi = kp.all_peers.get(pa)
    return kpi is not None and kpi.known_peer_sharing is PeerSharing.ENABLED


def _shareable(kpi: KnownPeerInfo) -> bool:
    return (
        kpi.known_peer_advertise is PeerAdvertise.DO_ADVERTISE_PEER
        and kpi.known_successful_connection
        and kpi.known_peer_fail_count == 0
    )


def can_share_peers(pa: Any, kp: KnownPeers) -> bool:
    """``canSharePeers`` (KP:557-565).

    Known with ``DoAdvertisePeer``, a successful connection and fail count 0.
    """
    kpi = kp.all_peers.get(pa)
    return kpi is not None and _shareable(kpi)


def get_peer_sharing_request_peers(
    available_for_peer_share: Iterable[Any], kp: KnownPeers
) -> frozenset[Any]:
    """``getPeerSharingRequestPeers`` (KP:570-575)."""
    return frozenset(p for p in available_for_peer_share if can_peer_share_request(p, kp))


def get_peer_sharing_response_peers(kp: KnownPeers) -> frozenset[Any]:
    """``getPeerSharingResponsePeers`` (KP:580-592): the addresses the server may share."""
    return frozenset(p for p, kpi in kp.all_peers.items() if _shareable(kpi))
