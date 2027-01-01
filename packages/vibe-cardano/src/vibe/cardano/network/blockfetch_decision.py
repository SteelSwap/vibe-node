"""The Praos block-fetch decision: which blocks to fetch from which peer.

A pure port (no asyncio, no state) of the Praos branch of
``Ouroboros.Network.BlockFetch.Decision`` and of
``Ouroboros.Network.BlockFetch.DeltaQ``. The decision loop that calls it
(``fetchLogicIterations``, :mod:`vibe.cardano.network.blockfetch_state`) and
the client registries are m7.7.12a; the node's wiring is the m7.7.12 cutover,
so there is no live change yet.

Haskell counterparts (ouroboros-network f4bf3dd0 = 2.1.1.0, the version
cardano-node 11.2.4 links; ``D`` = ouroboros-network/lib/Ouroboros/Network/
BlockFetch/Decision.hs, ``Q`` = ouroboros-network/lib/Ouroboros/Network/
BlockFetch/DeltaQ.hs, ``N`` = ouroboros-network/lib/Ouroboros/Network/DeltaQ.hs):

* :func:`fetch_decisions`: ``fetchDecisions`` (D:251-318), the pipeline of
  :func:`filter_plausible_candidates` (D:405-417),
  :func:`select_fork_suffixes` / :func:`chain_fork_suffix` (D:524-558),
  :func:`filter_not_already_fetched` (D:599-618),
  :func:`filter_not_already_in_flight_with_peer` (D:621-640),
  :func:`prioritise_peer_chains` (D:731-833),
  :func:`filter_not_already_in_flight_with_other_peers` (D:651-692) and
  :func:`fetch_request_decisions` (D:923-1041), with
  :func:`fetch_request_decision` (D:1044-1135) and
  :func:`select_blocks_up_to_limits` (D:1144-1186);
  :func:`filter_with_max_slot_no` (D:722-729).
* ``fetchDecisionsForStateSnapshot`` (ouroboros-network/lib/Ouroboros/Network/
  BlockFetch/State.hs:204-280) calls ``fetchDecisions`` only for a
  ``PraosFetchMode``; a ``GenesisFetchMode`` runs the Genesis decision
  (Decision/Genesis.hs), :mod:`vibe.cardano.network.blockfetch_decision_genesis`
  (M7.7.16a), which reuses this module's stages.
* DeltaQ: :func:`compare_peer_gsv` (Q:38-67), :func:`compare_peer_gsv_prime`
  (Q:71-79), :func:`calculate_peer_fetch_in_flight_limits` (Q:82-138),
  :func:`estimate_response_deadline_probability` (Q:148-160, with
  ``deltaqProbabilityMassBeforeDeadline``, N:85-90) and
  :func:`estimate_expected_response_duration` (Q:171-182, with
  ``deltaqQ50thPercentile``, N:73-74), over
  :mod:`vibe.cardano.network.peer_gsv`.
* The policy defaults: :func:`default_fetch_decision_policy` is
  ``defaultBlockFetchConfiguration`` (cardano-diffusion/lib/Cardano/Network/
  Diffusion/Configuration.hs:89-99) turned into a ``FetchDecisionPolicy`` as
  ``blockFetchLogic`` does (ouroboros-network/lib/Ouroboros/Network/
  BlockFetch.hs:219-232).

Representation:

* ``FetchDecision a = Either FetchDecline a``: a :class:`FetchDecline`
  instance is ``Left``; anything else is ``Right``.
* Times are ``DiffTime`` as ``int`` picoseconds and follow ``Pico``
  arithmetic (see :mod:`vibe.cardano.network.peer_gsv`). Sizes are
  ``SizeInBytes`` (``Word32``): every sum wraps modulo ``2**32``.
* ``Ordering`` is ``-1`` / ``0`` / ``1``. Sorting and grouping follow GHC
  base's ``Data.List`` exactly (:func:`_sort_by`, :func:`_group_by`,
  :func:`_transpose`): ``comparePeerGSV`` is not transitive (its 5% band), so
  a different sort algorithm could order peers differently.
* The ``assert`` calls of D are compiled out of the release build
  (ouroboros-network is built with ``-asserts``) and are not checked here.
* ``peer`` must have Haskell's ``Hashable`` instance for the tiebreak: the
  policy's ``peer_hash`` (default :func:`hash_with_salt`, hashable's ``Int``
  instance). Which peers win a tie depends only on this node's random salt,
  so other nodes cannot observe it (docs/specs/gaps/networking.md,
  "BlockFetch decision").
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import (
    NO_MAX_SLOT_NO,
    HasHeader,
    MaxSlotNo,
    Origin,
    Point,
    PointOrOrigin,
    block_point,
    block_slot,
)
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainComparison,
    FetchMode,
    PraosFetchMode,
)
from vibe.cardano.network.blockfetch_client_state import (
    WORD32_MASK,
    FetchRequest,
    PeerFetchInFlight,
    PeerFetchInFlightLimits,
    PeerFetchStatus,
    PeerFetchStatusAberrant,
    PeerFetchStatusBusy,
    PeerFetchStatusShutdown,
    PeerFetchStatusStarting,
)
from vibe.cardano.network.peer_gsv import PICO, PeerGSV, gsv_trailing_edge_arrive

# Haskell counterpart: Ouroboros.Network.BlockFetch.Decision. An implementation module, not a
# §2.2 contract, so no ``__haskell_api__`` marker.

__all__ = [
    "CandidateFragments",
    "ChainSuffix",
    "FetchDecision",
    "FetchDecisionPolicy",
    "FetchDecline",
    "FetchDeclineAlreadyFetched",
    "FetchDeclineBytesInFlightLimit",
    "FetchDeclineChainIntersectionTooDeep",
    "FetchDeclineChainNotPlausible",
    "FetchDeclineConcurrencyLimit",
    "FetchDeclineInFlightOtherPeer",
    "FetchDeclineInFlightThisPeer",
    "FetchDeclinePeerBusy",
    "FetchDeclinePeerShutdown",
    "FetchDeclinePeerSlow",
    "FetchDeclinePeerStarting",
    "FetchDeclineReqsInFlightLimit",
    "PeerInfo",
    "ProbabilityBand",
    "calculate_peer_fetch_in_flight_limits",
    "chain_fork_suffix",
    "compare_peer_gsv",
    "compare_peer_gsv_prime",
    "default_fetch_decision_policy",
    "estimate_expected_response_duration",
    "estimate_response_deadline_probability",
    "fetch_decisions",
    "fetch_request_decision",
    "fetch_request_decisions",
    "filter_not_already_fetched",
    "filter_not_already_in_flight_with_other_peers",
    "filter_not_already_in_flight_with_peer",
    "filter_plausible_candidates",
    "filter_with_max_slot_no",
    "hash_with_salt",
    "prioritise_peer_chains",
    "probability_band",
    "select_blocks_up_to_limits",
    "select_fork_suffixes",
]

H = TypeVar("H", bound=HasHeader)
P = TypeVar("P", bound=Hashable)
X = TypeVar("X")
T = TypeVar("T")

_M64 = (1 << 64) - 1


# ---------------------------------------------------------------------------
# GHC base list functions (Data.OldList, base 4.18.3.0 / GHC 9.6.7)
# ---------------------------------------------------------------------------


def _sort_by(cmp: Callable[[T, T], int], xs: Sequence[T]) -> list[T]:
    """``Data.List.sortBy``: GHC's stable merge sort, step for step.

    ``sequences`` splits the list into runs (strictly descending runs are
    reversed, ascending runs are non-descending), then ``mergeAll`` merges
    adjacent pairs until one list is left; ``merge`` takes from the right
    list only when ``cmp a b == GT``. The order of comparisons is Haskell's,
    so a non-transitive ``cmp`` (``comparePeerGSV``) sorts the same way.
    """
    runs: list[list[T]] = []
    i, n = 0, len(xs)
    while i < n:
        if i + 1 >= n:
            runs.append([xs[i]])
            break
        a, b = xs[i], xs[i + 1]
        if cmp(a, b) > 0:
            # descending b [a] rest
            run = [a]
            cur = b
            j = i + 2
            while j < n and cmp(cur, xs[j]) > 0:
                run.append(cur)
                cur = xs[j]
                j += 1
            run.append(cur)
            run.reverse()
            runs.append(run)
        else:
            # ascending b (a:) rest
            run = [a]
            cur = b
            j = i + 2
            while j < n and cmp(cur, xs[j]) <= 0:
                run.append(cur)
                cur = xs[j]
                j += 1
            run.append(cur)
            runs.append(run)
        i = j
    if not runs:
        # sequences [] = [[]]; mergeAll [[]] = []
        return []
    while len(runs) > 1:
        merged: list[list[T]] = []
        for k in range(0, len(runs) - 1, 2):
            merged.append(_merge(cmp, runs[k], runs[k + 1]))
        if len(runs) % 2 == 1:
            merged.append(runs[-1])
        runs = merged
    return runs[0]


def _merge(cmp: Callable[[T, T], int], left: list[T], right: list[T]) -> list[T]:
    """``merge`` of ``sortBy``: the right head goes first only when ``cmp a b == GT``."""
    out: list[T] = []
    i = j = 0
    while i < len(left) and j < len(right):
        if cmp(left[i], right[j]) > 0:
            out.append(right[j])
            j += 1
        else:
            out.append(left[i])
            i += 1
    out.extend(left[i:])
    out.extend(right[j:])
    return out


def _group_by(eq: Callable[[T, T], bool], xs: Sequence[T]) -> list[list[T]]:
    """``Data.List.groupBy``: each group is its first element plus the ``span (eq first)`` after it."""
    groups: list[list[T]] = []
    i, n = 0, len(xs)
    while i < n:
        first = xs[i]
        group = [first]
        j = i + 1
        while j < n and eq(first, xs[j]):
            group.append(xs[j])
            j += 1
        groups.append(group)
        i = j
    return groups


def _transpose(rows: Sequence[Sequence[T]]) -> list[list[T]]:
    """``Data.List.transpose``: column ``k`` is the ``k``-th element of every row long enough."""
    width = max((len(r) for r in rows), default=0)
    return [[r[k] for r in rows if k < len(r)] for k in range(width)]


def _cmp(a: Any, b: Any) -> int:
    return -1 if a < b else (1 if a > b else 0)


def _compare_points(a: PointOrOrigin, b: PointOrOrigin) -> int:
    """``compare`` on ``Point``: ``Origin`` first, then by slot, then by hash."""
    if isinstance(a, Origin):
        return 0 if isinstance(b, Origin) else -1
    if isinstance(b, Origin):
        return 1
    return _cmp((a.slot, a.hash), (b.slot, b.hash))


# ---------------------------------------------------------------------------
# hashable's Int instance (the peer tiebreak's hashWithSalt)
# ---------------------------------------------------------------------------


def _mul_fold(x: int, y: int) -> int:
    """``mulFold``: xor of the high and low words of the 128-bit product (hashable Mix.hs)."""
    p = x * y
    return ((p >> 64) ^ p) & _M64


def _byte_swap(w: int) -> int:
    """``byteSwap#`` on a 64-bit ``Word``."""
    return int.from_bytes(w.to_bytes(8, "little"), "big")


def _shift_xor(n: int, w: int) -> int:
    return w ^ (w >> n)


def _shift_xor_multiply(n: int, k: int, w: int) -> int:
    return (_shift_xor(n, w) * k) & _M64


def _avalanche(z0: int) -> int:
    """``avalanche`` (64-bit ``WORD_SIZE_IN_BITS``)."""
    z1 = _shift_xor_multiply(33, 0xFF51AFD7ED558CCD, z0)
    z2 = _shift_xor_multiply(33, 0xC4CEB9FE1A85EC53, z1)
    return _shift_xor(33, z2)


def _mix_hash(hi: int, lo: int) -> int:
    """``mixHash hi lo = avalanche (byteSwap lo + hi + mulFold hi lo)``."""
    return _avalanche((_byte_swap(lo) + hi + _mul_fold(hi, lo)) & _M64)


def hash_with_salt(salt: int, peer: object) -> int:
    """``hashWithSalt salt peer`` for an ``Int`` peer, as hashable 1.5.1.0 computes it.

    ``instance Hashable Int`` is ``hashWithSalt = hashInt`` (hashable
    Data/Hashable/Class.hs:331-333); ``hashInt s x = fromIntegral (mixHash
    (fromIntegral s) (fromIntegral x))`` (Data/Hashable/LowLevel.hs:63-64) on a
    64-bit ``Word``, with ``mixHash`` from Data/Hashable/Mix.hs. The build of
    the fetch-decision exporter prints these sources (their SHA-256s are in
    infra/ledger-oracle/README.md, "Fetch-decision traces"), and the vectors
    record Haskell's answers. ``Salt`` is ``Ouroboros.Network.Hashable.Salt``
    (framework/lib/Ouroboros/Network/Hashable.hs:15-34).

    Raises:
        TypeError: ``peer`` is not an ``int``. The node's own peer type (a
            socket address) needs its own instance; pass ``peer_hash`` to the
            policy (it only has to be deterministic for this node).
    """
    if not isinstance(peer, int) or isinstance(peer, bool):
        raise TypeError(f"hash_with_salt: no Hashable instance for {type(peer).__name__}")
    r = _mix_hash(salt & _M64, peer & _M64)
    return r - (1 << 64) if r >= (1 << 63) else r


# ---------------------------------------------------------------------------
# Decline reasons
# ---------------------------------------------------------------------------


class FetchDecline:
    """Why the decision declines to fetch from a peer (Haskell's ``Left``).

    Haskell: ``data FetchDecline`` (D:147-228, ``deriving (Eq, Show)``).
    """

    __slots__ = ()

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and self._args() == other._args()  # type: ignore[attr-defined]

    def __hash__(self) -> int:
        return hash((type(self).__name__, self._args()))

    def _args(self) -> tuple[object, ...]:
        return ()

    def __repr__(self) -> str:
        args = self._args()
        name = type(self).__name__
        return name if not args else f"{name}{args!r}"


class FetchDeclineChainNotPlausible(FetchDecline):
    """The candidate is not preferred over our chain (D:148-153)."""

    __slots__ = ()


class FetchDeclineChainIntersectionTooDeep(FetchDecline):
    """Switching would roll back more than K blocks (D:155-158)."""

    __slots__ = ()


class FetchDeclineAlreadyFetched(FetchDecline):
    """Every block of the candidate is already fetched (D:160-162)."""

    __slots__ = ()


class FetchDeclineInFlightThisPeer(FetchDecline):
    """The rest is already requested from this peer (D:164-167)."""

    __slots__ = ()


class FetchDeclineInFlightOtherPeer(FetchDecline):
    """The rest is already requested from other peers (D:169-172)."""

    __slots__ = ()


class FetchDeclinePeerShutdown(FetchDecline):
    """The peer's fetch client is shutting down (D:174-177)."""

    __slots__ = ()


class FetchDeclinePeerStarting(FetchDecline):
    """The peer's fetch client is waiting on chain-sync (D:179-180)."""

    __slots__ = ()


class FetchDeclinePeerSlow(FetchDecline):
    """The peer is aberrant: it missed a soft deadline (D:187-191)."""

    __slots__ = ()


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class FetchDeclineReqsInFlightLimit(FetchDecline):
    """At ``maxInFlightReqsPerPeer`` requests (D:193-197). ``limit`` is that constant."""

    limit: int

    def _args(self) -> tuple[object, ...]:
        return (self.limit,)


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class FetchDeclineBytesInFlightLimit(FetchDecline):
    """At or over the high watermark (D:199-207): bytes in flight, low and high watermarks."""

    bytes_in_flight: int
    low_watermark: int
    high_watermark: int

    def _args(self) -> tuple[object, ...]:
        return (self.bytes_in_flight, self.low_watermark, self.high_watermark)


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class FetchDeclinePeerBusy(FetchDecline):
    """The peer is busy (above its low watermark) (D:209-217): bytes, low, high."""

    bytes_in_flight: int
    low_watermark: int
    high_watermark: int

    def _args(self) -> tuple[object, ...]:
        return (self.bytes_in_flight, self.low_watermark, self.high_watermark)


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class FetchDeclineConcurrencyLimit(FetchDecline):
    """Over the concurrent-peers limit (D:219-227).

    ``fetch_mode`` is the ``FetchMode``: a :class:`PraosFetchMode` member
    stands for ``PraosFetchMode m`` (``fetchRequestDecision``, D:1105-1121),
    ``GENESIS_FETCH_MODE`` for ``GenesisFetchMode`` (the Genesis decision
    declines every peer after the chosen one with limit 1, Decision/Genesis.hs:
    523-526). ``limit`` is the configured constant (``Word``).
    """

    fetch_mode: FetchMode
    limit: int

    def _args(self) -> tuple[object, ...]:
        return (self.fetch_mode, self.limit)


_NOT_PLAUSIBLE = FetchDeclineChainNotPlausible()
_TOO_DEEP = FetchDeclineChainIntersectionTooDeep()
_ALREADY_FETCHED = FetchDeclineAlreadyFetched()
_IN_FLIGHT_THIS_PEER = FetchDeclineInFlightThisPeer()
_IN_FLIGHT_OTHER_PEER = FetchDeclineInFlightOtherPeer()
_PEER_SHUTDOWN = FetchDeclinePeerShutdown()
_PEER_STARTING = FetchDeclinePeerStarting()
_PEER_SLOW = FetchDeclinePeerSlow()

#: ``type FetchDecision result = Either FetchDecline result`` (D:87).
type FetchDecision[A] = FetchDecline | A


# ---------------------------------------------------------------------------
# Policy and peer info
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FetchDecisionPolicy(Generic[H]):
    """The decision's configuration.

    Haskell: ``data FetchDecisionPolicy header`` (D:58-69). Times are
    picoseconds. ``peer_hash`` is not a Haskell field: it is the ``Hashable
    peer`` instance the tiebreak needs (see :func:`hash_with_salt`).
    """

    max_in_flight_reqs_per_peer: int
    max_concurrency_bulk_sync: int
    max_concurrency_deadline: int
    decision_loop_interval_genesis: int
    decision_loop_interval_praos: int
    peer_salt: int
    bulk_sync_grace_period: int
    block_fetch_size: Callable[[H], int]
    peer_hash: Callable[[int, Any], int] = field(default=hash_with_salt)


#: ``blockFetchPipeliningMax`` of ``defaultMiniProtocolParameters``
#: (cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:222).
BLOCK_FETCH_PIPELINING_MAX: int = 100


def default_fetch_decision_policy(
    salt: int,
    block_fetch_size: Callable[[H], int],
    peer_hash: Callable[[int, Any], int] = hash_with_salt,
) -> FetchDecisionPolicy[H]:
    """The node's policy: ``defaultBlockFetchConfiguration salt`` as ``blockFetchLogic`` reads it.

    Concurrency 1 in both Praos modes, 100 requests in flight per peer
    (``blockFetchPipeliningMax``), decision intervals 40 ms (Genesis) and 10 ms
    (Praos), Genesis grace period 10 s.

    Haskell: ``defaultBlockFetchConfiguration`` (Configuration.hs:89-99) and
    ``fetchDecisionPolicy`` in ``blockFetchLogic`` (BlockFetch.hs:219-232):
    :func:`vibe.cardano.network.blockfetch_logic.default_block_fetch_configuration`
    projected by :func:`vibe.cardano.network.blockfetch_logic.fetch_decision_policy`,
    the one source of the defaults.
    """
    from vibe.cardano.network.blockfetch_logic import (
        default_block_fetch_configuration,
        fetch_decision_policy,
    )

    return fetch_decision_policy(
        default_block_fetch_configuration(salt), block_fetch_size, peer_hash
    )


@dataclass(frozen=True, slots=True)
class PeerInfo(Generic[H, P, X]):
    """What the decision knows about one peer.

    Haskell: ``type PeerInfo header peer extra = (PeerFetchStatus header,
    PeerFetchInFlight header, PeerGSV, peer, extra)`` (D:72-78).
    """

    status: PeerFetchStatus
    in_flight: PeerFetchInFlight
    gsv: PeerGSV
    peer: P
    extra: X


# ---------------------------------------------------------------------------
# DeltaQ (Ouroboros.Network.BlockFetch.DeltaQ)
# ---------------------------------------------------------------------------

#: ``activeAdvantage = 0.8`` (Q:58-59), as ``Pico``.
_ACTIVE_ADVANTAGE: int = 8 * 10**11
#: ``0.05`` (Q:52), as ``Pico``.
_FIVE_PERCENT: int = 5 * 10**10
#: ``minLowWaterMark = 3 * 64 * 1024`` (Q:121-122).
MIN_LOW_WATER_MARK: int = 3 * 64 * 1024
#: ``d = 2e-2`` (Q:128), the scheduling margin, in picoseconds.
_SCHEDULE_MARGIN: int = 2 * 10**10
#: ``reqSize = 100`` (Q:159, Q:181).
_REQ_SIZE: int = 100
#: ``deadline = 2`` seconds (D:797).
_DEADLINE: int = 2 * PICO


def _pico_mul(a: int, b: int) -> int:
    """``(*)`` on ``Pico``: ``div (a * b) 10^12``."""
    return (a * b) // PICO


def _gs(gsv: PeerGSV) -> int:
    """``g_out + g_in`` (Q:64-67)."""
    return gsv.outbound.g + gsv.inbound.g


def compare_peer_gsv(
    active_peers: frozenset[Any] | set[Any],
    salt: int,
    a: tuple[PeerGSV, Any],
    b: tuple[PeerGSV, Any],
    peer_hash: Callable[[int, Any], int] = hash_with_salt,
) -> int:
    """Order two peers by ``g``; within 5% of each other, by the salted peer hash.

    An active peer's ``g`` counts 0.8 times. Not transitive (the 5% band).

    Haskell: ``comparePeerGSV`` (Q:38-67).
    """
    gsv_a, a_p = a
    gsv_b, b_p = b
    gs_a = _pico_mul(_ACTIVE_ADVANTAGE, _gs(gsv_a)) if a_p in active_peers else _gs(gsv_a)
    gs_b = _pico_mul(_ACTIVE_ADVANTAGE, _gs(gsv_b)) if b_p in active_peers else _gs(gsv_b)
    if abs(gs_a - gs_b) < _pico_mul(_FIVE_PERCENT, max(gs_a, gs_b)):
        return _cmp(peer_hash(salt, a_p), peer_hash(salt, b_p))
    return _cmp(gs_a, gs_b)


def compare_peer_gsv_prime(
    salt: int,
    a: tuple[PeerGSV, Any],
    b: tuple[PeerGSV, Any],
    peer_hash: Callable[[int, Any], int] = hash_with_salt,
) -> int:
    """``comparePeerGSV' = comparePeerGSV Set.empty`` (Q:71-79)."""
    return compare_peer_gsv(frozenset(), salt, a, b, peer_hash)


def calculate_peer_fetch_in_flight_limits(gsv: PeerGSV) -> PeerFetchInFlightLimits:
    """The bytes-in-flight watermarks of a peer.

    ``low = max (3 * 64 KiB) (ceiling ((g_out + g_in + 20 ms) / s_in 1))`` in
    ``Pico`` (the division floors to picoseconds, then ``ceiling`` to
    ``Word32``, which wraps), ``high = low * 2``. ``s_in 1`` is the inbound
    S slope; zero raises ``ZeroDivisionError`` as Haskell's ``divZeroError``.

    Haskell: ``calculatePeerFetchInFlightLimits`` (Q:82-138).
    """
    num = gsv.outbound.g + gsv.inbound.g + _SCHEDULE_MARGIN
    q = (num * PICO) // gsv.inbound.s_for(1)
    ceil = (-((-q) // PICO)) & WORD32_MASK
    low = max(MIN_LOW_WATER_MARK, ceil)
    return PeerFetchInFlightLimits(
        in_flight_bytes_high_watermark=(low * 2) & WORD32_MASK,
        in_flight_bytes_low_watermark=low,
    )


def _response_time(gsv: PeerGSV, bytes_in_flight: int, bytes_requested: int) -> int:
    """``gsvTrailingEdgeArrive outboundGSV 100 <> gsvTrailingEdgeArrive inboundGSV respSize``.

    ``respSize = bytesInFlight + bytesRequested`` in ``Word32`` (Q:153-160).
    """
    resp = (bytes_in_flight + bytes_requested) & WORD32_MASK
    return gsv_trailing_edge_arrive(gsv.outbound, _REQ_SIZE) + gsv_trailing_edge_arrive(
        gsv.inbound, resp
    )


def estimate_response_deadline_probability(
    gsv: PeerGSV, bytes_in_flight: int, bytes_requested: int, deadline: int
) -> float:
    """The probability the response arrives before ``deadline`` (picoseconds): 1 or 0.

    Degenerate distributions put all mass at one time
    (``deltaqProbabilityMassBeforeDeadline``, N:85-90: ``t < deadline``).

    Haskell: ``estimateResponseDeadlineProbability`` (Q:148-160).
    """
    return 1.0 if _response_time(gsv, bytes_in_flight, bytes_requested) < deadline else 0.0


def estimate_expected_response_duration(
    gsv: PeerGSV, bytes_in_flight: int, bytes_requested: int
) -> int:
    """The expected response time in picoseconds (the degenerate median, N:73-74).

    Haskell: ``estimateExpectedResponseDuration`` (Q:171-182).
    """
    return _response_time(gsv, bytes_in_flight, bytes_requested)


class ProbabilityBand(enum.IntEnum):
    """Haskell: ``data ProbabilityBand = ProbabilityLow | ProbabilityModerate | ProbabilityHigh``
    (D:895-898, ``deriving (Eq, Ord)``).
    """

    PROBABILITY_LOW = 0
    PROBABILITY_MODERATE = 1
    PROBABILITY_HIGH = 2


def probability_band(p: float) -> ProbabilityBand:
    """High above 98%, moderate above 75%, else low.

    Haskell: ``probabilityBand`` (D:888-892).
    """
    if p > 0.98:
        return ProbabilityBand.PROBABILITY_HIGH
    if p > 0.75:
        return ProbabilityBand.PROBABILITY_MODERATE
    return ProbabilityBand.PROBABILITY_LOW


# ---------------------------------------------------------------------------
# Chain suffixes and the per-peer filters
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChainSuffix(Generic[H]):
    """A candidate's suffix after its intersection with our chain.

    Haskell: ``data ChainSuffix header`` (D:480-488).

    Attributes:
        suffix: ``getChainSuffix``: the candidate after the intersection.
        full_candidate: ``getFullCandidate``: our chain's prefix up to the
            intersection joined with the suffix (same anchor as our chain),
            for ``compareCandidateChains``.
    """

    suffix: AnchoredFragment[H]
    full_candidate: AnchoredFragment[H]


#: ``type CandidateFragments header = (ChainSuffix header, [AnchoredFragment header])`` (D:248).
type CandidateFragments[A] = tuple[ChainSuffix[A], list[AnchoredFragment[A]]]


def filter_with_max_slot_no(
    p: Callable[[H], bool], max_slot_no: MaxSlotNo, frag: AnchoredFragment[H]
) -> list[AnchoredFragment[H]]:
    """``AF.filterWithStop p ((> maxSlotNo) . MaxSlotNo . blockSlot)``.

    Every header from the first one past ``max_slot_no`` on is kept without
    testing ``p``; with ``NoMaxSlotNo`` nothing is tested.

    Haskell: ``filterWithMaxSlotNo`` (D:722-729).
    """
    return frag.filter_with_stop(p, lambda h: MaxSlotNo(slot=block_slot(h)) > max_slot_no)


def filter_plausible_candidates(
    plausible_candidate_chain: Callable[[AnchoredFragment[H], AnchoredFragment[H]], bool],
    current_chain: AnchoredFragment[H],
    chains: Iterable[tuple[AnchoredFragment[H], X]],
) -> list[tuple[FetchDecision[AnchoredFragment[H]], X]]:
    """Decline candidates the consensus layer does not prefer to our chain.

    Haskell: ``filterPlausibleCandidates`` (D:405-417).
    """
    return [
        (chain if plausible_candidate_chain(current_chain, chain) else _NOT_PLAUSIBLE, peer)
        for chain, peer in chains
    ]


def chain_fork_suffix(
    current: AnchoredFragment[H], candidate: AnchoredFragment[H]
) -> ChainSuffix[H] | None:
    """The candidate's suffix after its most recent intersection with ``current``.

    ``None`` when they do not intersect (a fork deeper than our fragment).

    Haskell: ``chainForkSuffix`` (D:524-544).
    """
    result = current.intersect(candidate)
    if result is None:
        return None
    current_prefix, _, _, candidate_suffix = result
    full = current_prefix.join(candidate_suffix)
    if full is None:  # pragma: no cover - AF.intersect guarantees the join
        raise AssertionError("invariant violation of AF.intersect")
    return ChainSuffix(suffix=candidate_suffix, full_candidate=full)


def select_fork_suffixes(
    current: AnchoredFragment[H],
    chains: Iterable[tuple[FetchDecision[AnchoredFragment[H]], X]],
) -> list[tuple[FetchDecision[ChainSuffix[H]], X]]:
    """Haskell: ``selectForkSuffixes`` (D:547-558)."""
    out: list[tuple[FetchDecision[ChainSuffix[H]], X]] = []
    for mchain, peer in chains:
        if isinstance(mchain, FetchDecline):
            out.append((mchain, peer))
            continue
        suffix = chain_fork_suffix(current, mchain)
        out.append((_TOO_DEEP if suffix is None else suffix, peer))
    return out


def filter_not_already_fetched(
    already_downloaded: Callable[[Point], bool],
    fetched_max_slot_no: MaxSlotNo,
    chains: Iterable[tuple[FetchDecision[ChainSuffix[H]], X]],
) -> list[tuple[FetchDecision[CandidateFragments[H]], X]]:
    """Keep the runs of the suffix whose blocks are not downloaded yet.

    Haskell: ``filterNotAlreadyFetched`` (D:599-618).
    """
    out: list[tuple[FetchDecision[CandidateFragments[H]], X]] = []
    for mcandidate, peer in chains:
        if isinstance(mcandidate, FetchDecline):
            out.append((mcandidate, peer))
            continue
        fragments = filter_with_max_slot_no(
            lambda h: not already_downloaded(block_point(h)),
            fetched_max_slot_no,
            mcandidate.suffix,
        )
        out.append(((mcandidate, fragments) if fragments else _ALREADY_FETCHED, peer))
    return out


def filter_not_already_in_flight_with_peer(
    chains: Iterable[tuple[FetchDecision[CandidateFragments[H]], PeerFetchInFlight, X]],
) -> list[tuple[FetchDecision[CandidateFragments[H]], X]]:
    """Drop the blocks already in flight with this peer.

    Haskell: ``filterNotAlreadyInFlightWithPeer`` (D:621-640).
    """
    out: list[tuple[FetchDecision[CandidateFragments[H]], X]] = []
    for mcf, inflight, peer in chains:
        if isinstance(mcf, FetchDecline):
            out.append((mcf, peer))
            continue
        candidate, chainfragments = mcf
        blocks = inflight.blocks_in_flight
        fragments = [
            f
            for frag in chainfragments
            for f in filter_with_max_slot_no(
                lambda b: block_point(b) not in blocks, inflight.max_slot_no, frag
            )
        ]
        out.append(((candidate, fragments) if fragments else _IN_FLIGHT_THIS_PEER, peer))
    return out


def filter_not_already_in_flight_with_other_peers(
    fetch_mode: PraosFetchMode,
    chains: Sequence[
        tuple[FetchDecision[list[AnchoredFragment[H]]], PeerFetchStatus, PeerFetchInFlight, X]
    ],
) -> list[tuple[FetchDecision[list[AnchoredFragment[H]]], X]]:
    """In bulk sync, drop the blocks in flight with any (live) peer.

    Deadline mode keeps everything. Bulk sync unions the in-flight blocks of
    every peer that is not shut down, starting or aberrant, and the highest
    slot ever in flight with any peer.

    Haskell: ``filterNotAlreadyInFlightWithOtherPeers`` (D:651-692).
    """
    if fetch_mode is PraosFetchMode.FetchModeDeadline:
        return [(m, peer) for m, _, _, peer in chains]
    in_flight: set[Point] = set()
    for _, status, inflight, _ in chains:
        if not isinstance(
            status, PeerFetchStatusShutdown | PeerFetchStatusStarting | PeerFetchStatusAberrant
        ):
            in_flight |= inflight.blocks_in_flight
    max_slot = NO_MAX_SLOT_NO
    for _, _, inflight, _ in chains:
        max_slot = max(max_slot, inflight.max_slot_no)
    out: list[tuple[FetchDecision[list[AnchoredFragment[H]]], X]] = []
    for m, _, _, peer in chains:
        if isinstance(m, FetchDecline):
            out.append((m, peer))
            continue
        fragments = [
            f
            for frag in m
            for f in filter_with_max_slot_no(
                lambda b: block_point(b) not in in_flight, max_slot, frag
            )
        ]
        out.append((fragments if fragments else _IN_FLIGHT_OTHER_PEER, peer))
    return out


# ---------------------------------------------------------------------------
# Prioritising peers
# ---------------------------------------------------------------------------


def _total_fetch_size(
    block_fetch_size: Callable[[H], int], fragments: Iterable[AnchoredFragment[H]]
) -> int:
    """``totalFetchSize`` (D:835-841), a ``Word32`` sum."""
    total = 0
    for frag in fragments:
        for h in frag.to_oldest_first():
            total = (total + block_fetch_size(h)) & WORD32_MASK
    return total


def _comparing_right(cmp_b: Callable[[Any, Any], int]) -> Callable[[Any, Any], int]:
    """``comparingRight = comparingEither mempty`` (D:855-874): ``Left`` < ``Right``, Lefts equal."""

    def go(x: Any, y: Any) -> int:
        lx, ly = isinstance(x, FetchDecline), isinstance(y, FetchDecline)
        if lx and ly:
            return 0
        if lx:
            return -1
        if ly:
            return 1
        return cmp_b(x, y)

    return go


def _equating_right(eq_b: Callable[[Any, Any], bool]) -> Callable[[Any, Any], bool]:
    """``equatingRight = equatingEither (\\_ _ -> True)`` (D:861-877): every two Lefts are equal."""

    def go(x: Any, y: Any) -> bool:
        lx, ly = isinstance(x, FetchDecline), isinstance(y, FetchDecline)
        if lx and ly:
            return True
        if lx or ly:
            return False
        return eq_b(x, y)

    return go


def prioritise_peer_chains(
    fetch_mode: PraosFetchMode,
    salt: int,
    compare_candidate_chains: Callable[[AnchoredFragment[H], AnchoredFragment[H]], int],
    block_fetch_size: Callable[[H], int],
    chains: Sequence[
        tuple[FetchDecision[CandidateFragments[H]], PeerFetchInFlight, PeerGSV, Any, X]
    ],
    peer_hash: Callable[[int, Any], int] = hash_with_salt,
) -> list[tuple[FetchDecision[list[AnchoredFragment[H]]], X]]:
    """Order the peers for the request decisions.

    Both modes first sort by ``comparePeerGSV'``. Deadline then sorts by
    (probability band, candidate chain) descending, groups equal (band,
    chain) runs, and within each group interleaves the peers of the same
    suffix head (``transpose``) so that different peers are tried for the
    same chain. Bulk sync sorts by (candidate chain, expected duration),
    ascending, with declines first.

    Haskell: ``prioritisePeerChains`` (D:731-833).
    """

    def by_gsv(a: tuple[Any, ...], b: tuple[Any, ...]) -> int:
        return compare_peer_gsv_prime(salt, (a[2], a[3]), (b[2], b[3]), peer_hash)

    sorted_chains = _sort_by(by_gsv, chains)

    def chain_of(x: Any) -> AnchoredFragment[H]:
        return x[1].full_candidate

    if fetch_mode is PraosFetchMode.FetchModeDeadline:
        annotated: list[tuple[Any, X]] = []
        for decision, inflight, gsv, _, extra in sorted_chains:
            if isinstance(decision, FetchDecline):
                annotated.append((decision, extra))
                continue
            chain, fragments = decision
            band = probability_band(
                estimate_response_deadline_probability(
                    gsv,
                    inflight.bytes_in_flight,
                    _total_fetch_size(block_fetch_size, fragments),
                    _DEADLINE,
                )
            )
            annotated.append(((band, chain, fragments), extra))

        def band_chain_cmp(x: Any, y: Any) -> int:
            c = _cmp(x[0], y[0])
            return c if c != 0 else compare_candidate_chains(chain_of(x), chain_of(y))

        cmp_outer = _comparing_right(band_chain_cmp)

        def descending(a: tuple[Any, X], b: tuple[Any, X]) -> int:
            return cmp_outer(b[0], a[0])

        def band_chain_eq(x: Any, y: Any) -> bool:
            return x[0] == y[0] and compare_candidate_chains(chain_of(x), chain_of(y)) == 0

        eq_outer = _equating_right(band_chain_eq)
        groups = _group_by(lambda a, b: eq_outer(a[0], b[0]), _sort_by(descending, annotated))

        def head_point_cmp(x: Any, y: Any) -> int:
            return _compare_points(x[1].suffix.head_point(), y[1].suffix.head_point())

        cmp_head = _comparing_right(head_point_cmp)
        eq_head = _equating_right(lambda x, y: head_point_cmp(x, y) == 0)
        ordered: list[tuple[Any, X]] = []
        for group in groups:
            inner = _sort_by(lambda a, b: cmp_head(a[0], b[0]), group)
            for column in _transpose(_group_by(lambda a, b: eq_head(a[0], b[0]), inner)):
                ordered.extend(column)
    else:
        annotated = []
        for decision, inflight, gsv, _, extra in sorted_chains:
            if isinstance(decision, FetchDecline):
                annotated.append((decision, extra))
                continue
            chain, fragments = decision
            duration = estimate_expected_response_duration(
                gsv, inflight.bytes_in_flight, _total_fetch_size(block_fetch_size, fragments)
            )
            annotated.append(((duration, chain, fragments), extra))

        def chain_duration_cmp(x: Any, y: Any) -> int:
            c = compare_candidate_chains(chain_of(x), chain_of(y))
            return c if c != 0 else _cmp(x[0], y[0])

        cmp_bulk = _comparing_right(chain_duration_cmp)
        ordered = _sort_by(lambda a, b: cmp_bulk(a[0], b[0]), annotated)
    return [
        (d if isinstance(d, FetchDecline) else d[2], extra)  # type: ignore[misc]
        for d, extra in ordered
    ]


# ---------------------------------------------------------------------------
# Request decisions
# ---------------------------------------------------------------------------


def select_blocks_up_to_limits(
    block_fetch_size: Callable[[H], int],
    nreqs0: int,
    maxreqs: int,
    nbytes0: int,
    maxbytes: int,
    fragments: Sequence[AnchoredFragment[H]],
) -> FetchRequest[H]:
    """Take blocks, oldest first, while the request and byte limits allow.

    Each fragment is one more request; no more than ``maxreqs`` in all. The
    block that reaches or crosses ``maxbytes`` is still taken (so one very
    large block can be requested), and then selection stops.

    Haskell: ``selectBlocksUpToLimits`` (D:1144-1186).
    """
    out: list[AnchoredFragment[H]] = []
    nreqs, nbytes = nreqs0, nbytes0
    for c in fragments:
        if nreqs + 1 > maxreqs:
            break
        nreqs += 1
        taken: list[H] = []
        stopped = False
        for b in c.to_oldest_first():
            nbytes = (nbytes + block_fetch_size(b)) & WORD32_MASK
            taken.append(b)
            if nbytes >= maxbytes:
                stopped = True
                break
        out.append(AnchoredFragment(c.anchor, taken))
        if stopped:
            break
    return FetchRequest(fragments=tuple(out))


def fetch_request_decision(
    policy: FetchDecisionPolicy[H],
    fetch_mode: PraosFetchMode,
    n_concurrent_fetch_peers: int,
    limits: PeerFetchInFlightLimits | Callable[[], PeerFetchInFlightLimits],
    inflight: PeerFetchInFlight,
    status: PeerFetchStatus,
    mfragments: FetchDecision[list[AnchoredFragment[H]]],
) -> FetchDecision[FetchRequest[H]]:
    """Decide one peer's request, in Haskell's guard order.

    ``limits`` may be a thunk: Haskell passes ``calculatePeerFetchInFlightLimits
    gsvs`` lazily (D:962), so it is only evaluated (and an inbound S of zero
    only divides by zero) once the decline and status guards have passed.

    Haskell: ``fetchRequestDecision`` (D:1044-1135).
    """
    if isinstance(mfragments, FetchDecline):
        return mfragments
    if isinstance(status, PeerFetchStatusShutdown):
        return _PEER_SHUTDOWN
    if isinstance(status, PeerFetchStatusStarting):
        return _PEER_STARTING
    if isinstance(status, PeerFetchStatusAberrant):
        return _PEER_SLOW
    if callable(limits):
        limits = limits()
    reqs, nbytes = inflight.reqs_in_flight, inflight.bytes_in_flight
    low, high = limits.in_flight_bytes_low_watermark, limits.in_flight_bytes_high_watermark
    if reqs >= policy.max_in_flight_reqs_per_peer:
        return FetchDeclineReqsInFlightLimit(policy.max_in_flight_reqs_per_peer)
    if nbytes >= high:
        return FetchDeclineBytesInFlightLimit(nbytes, low, high)
    if isinstance(status, PeerFetchStatusBusy):
        return FetchDeclinePeerBusy(nbytes, low, high)
    max_concurrent = (
        policy.max_concurrency_bulk_sync
        if fetch_mode is PraosFetchMode.FetchModeBulkSync
        else policy.max_concurrency_deadline
    )
    if n_concurrent_fetch_peers > max_concurrent:
        return FetchDeclineConcurrencyLimit(fetch_mode, max_concurrent)
    if reqs == 0 and n_concurrent_fetch_peers == max_concurrent:
        return FetchDeclineConcurrencyLimit(fetch_mode, max_concurrent)
    return select_blocks_up_to_limits(
        policy.block_fetch_size,
        reqs,
        policy.max_in_flight_reqs_per_peer,
        nbytes,
        high,
        mfragments,
    )


def fetch_request_decisions(
    policy: FetchDecisionPolicy[H],
    fetch_mode: PraosFetchMode,
    chains: Sequence[
        tuple[
            FetchDecision[list[AnchoredFragment[H]]],
            PeerFetchStatus,
            PeerFetchInFlight,
            PeerGSV,
            Any,
            X,
        ]
    ],
) -> list[tuple[FetchDecision[FetchRequest[H]], X]]:
    """Walk the prioritised peers and decide each request in turn.

    The count of concurrently fetching peers starts at the peers with
    requests in flight and grows by one for each idle peer given a request;
    the best ``maxConcurrentFetchPeers`` peers by ``comparePeerGSV`` (active
    peers favoured) bypass the concurrency limit. In bulk sync, blocks given
    to an earlier peer in this round are not given again.

    Haskell: ``fetchRequestDecisions`` (D:923-1041).
    """
    salt, peer_hash = policy.peer_salt, policy.peer_hash
    active = frozenset(
        p
        for _, s, inflight, _, p, _ in chains
        if inflight.reqs_in_flight > 0 and not isinstance(s, PeerFetchStatusShutdown)
    )
    max_concurrent = (
        policy.max_concurrency_bulk_sync
        if fetch_mode is PraosFetchMode.FetchModeBulkSync
        else policy.max_concurrency_deadline
    )
    candidates = [
        (gsv, p) for _, s, _, gsv, p, _ in chains if not isinstance(s, PeerFetchStatusShutdown)
    ]
    preferred = [
        p
        for _, p in _sort_by(
            lambda a, b: compare_peer_gsv(active, salt, a, b, peer_hash), candidates
        )[:max_concurrent]
    ]

    n_concurrent = len(active)
    fetched_this_round: set[Point] = set()
    max_slot_this_round = NO_MAX_SLOT_NO
    out: list[tuple[FetchDecision[FetchRequest[H]], X]] = []
    for mfrags, status, inflight, gsv, peer, extra in chains:
        mfrags2: FetchDecision[list[AnchoredFragment[H]]] = mfrags
        if fetch_mode is PraosFetchMode.FetchModeBulkSync and not isinstance(mfrags, FetchDecline):
            round_blocks, round_max = fetched_this_round, max_slot_this_round
            fragments = [
                f
                for frag in mfrags
                for f in filter_with_max_slot_no(
                    lambda h: block_point(h) not in round_blocks, round_max, frag
                )
            ]
            mfrags2 = fragments if fragments else _IN_FLIGHT_OTHER_PEER
        decision = fetch_request_decision(
            policy,
            fetch_mode,
            0 if peer in preferred else n_concurrent,
            lambda gsv=gsv: calculate_peer_fetch_in_flight_limits(gsv),
            inflight,
            status,
            mfrags2,
        )
        out.append((decision, extra))
        if isinstance(decision, FetchDecline):
            continue
        if inflight.reqs_in_flight == 0:
            n_concurrent += 1
        for frag in decision.fragments:
            for h in frag.to_oldest_first():
                fetched_this_round.add(block_point(h))
            head_slot = frag.head_slot()
            if not isinstance(head_slot, Origin):
                max_slot_this_round = max(max_slot_this_round, MaxSlotNo(slot=head_slot))
    return out


# ---------------------------------------------------------------------------
# fetchDecisions
# ---------------------------------------------------------------------------


def fetch_decisions(
    policy: FetchDecisionPolicy[H],
    chain_comparison: ChainComparison[H],
    fetch_mode: PraosFetchMode,
    current_chain: AnchoredFragment[H],
    fetched_blocks: Callable[[Point], bool],
    fetched_max_slot_no: MaxSlotNo,
    chains: Iterable[tuple[AnchoredFragment[H], PeerInfo[H, Any, X]]],
) -> list[tuple[FetchDecision[FetchRequest[H]], PeerInfo[H, Any, X]]]:
    """Decide, for each (candidate chain, peer), what to request; in priority order.

    The stages, as composed in Haskell: plausible candidates, fork suffixes,
    not already fetched, not in flight with this peer, prioritised, not in
    flight with other peers (bulk sync), request decisions.

    Haskell: ``fetchDecisions`` (D:251-318).
    """
    s1 = filter_plausible_candidates(
        chain_comparison.plausible_candidate_chain, current_chain, list(chains)
    )
    s2 = select_fork_suffixes(current_chain, s1)
    s3 = filter_not_already_fetched(fetched_blocks, fetched_max_slot_no, s2)
    s4 = filter_not_already_in_flight_with_peer([(d, i.in_flight, i) for d, i in s3])
    s5 = prioritise_peer_chains(
        fetch_mode,
        policy.peer_salt,
        chain_comparison.compare_candidate_chains,
        policy.block_fetch_size,
        [(d, i.in_flight, i.gsv, i.peer, i) for d, i in s4],
        policy.peer_hash,
    )
    s6 = filter_not_already_in_flight_with_other_peers(
        fetch_mode, [(d, i.status, i.in_flight, i) for d, i in s5]
    )
    return fetch_request_decisions(
        policy, fetch_mode, [(d, i.status, i.in_flight, i.gsv, i.peer, i) for d, i in s6]
    )
