"""Block-fetch client state: the pure records the fetch decision reads.

Records only, no client logic: the block-fetch client that maintains them
(``addNewFetchRequest``, ``completeBlockDownload``, the status transitions)
is M7.7.9b, which builds on this module.

Haskell counterparts (ouroboros-network at the pin, ``vendor/ouroboros-network``):

* ``Ouroboros.Network.BlockFetch.ClientState``
  (ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientState.hs):
  ``PeerFetchStatus`` (:145-182), ``IsIdle`` (:186-188), ``PeerFetchInFlight``
  (:198-235), ``initialPeerFetchInFlight`` (:237-244) and ``FetchRequest``
  (:326-328).
* ``PeerFetchInFlightLimits`` lives in ``Ouroboros.Network.BlockFetch.DeltaQ``
  (ouroboros-network/lib/Ouroboros/Network/BlockFetch/DeltaQ.hs:28-32); it is
  a plain record, so it sits with the others here.

``SizeInBytes`` is a ``Word32`` (ouroboros-network/api/lib/Ouroboros/Network/
SizeInBytes.hs:17-22): byte counts are ``int`` values in ``[0, 2**32)``, and
the decision code wraps its sums as ``Word32`` arithmetic does.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Generic, TypeVar

from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import NO_MAX_SLOT_NO, HasHeader, MaxSlotNo, Point

# Haskell counterpart: Ouroboros.Network.BlockFetch.ClientState. An implementation module, not a
# §2.2 contract, so no ``__haskell_api__`` marker.

__all__ = [
    "INITIAL_PEER_FETCH_IN_FLIGHT",
    "PEER_FETCH_STATUS_ABERRANT",
    "PEER_FETCH_STATUS_BUSY",
    "PEER_FETCH_STATUS_SHUTDOWN",
    "PEER_FETCH_STATUS_STARTING",
    "FetchRequest",
    "IsIdle",
    "PeerFetchInFlight",
    "PeerFetchInFlightLimits",
    "PeerFetchStatus",
    "PeerFetchStatusAberrant",
    "PeerFetchStatusBusy",
    "PeerFetchStatusReady",
    "PeerFetchStatusShutdown",
    "PeerFetchStatusStarting",
    "WORD32_MASK",
]

H = TypeVar("H", bound=HasHeader)

#: ``SizeInBytes`` is a ``Word32``: arithmetic on it wraps modulo ``2**32``.
WORD32_MASK: int = 0xFFFFFFFF


class IsIdle(enum.Enum):
    """Whether the mini-protocol instance is in its ``Idle`` state.

    Haskell: ``data IsIdle = IsIdle | IsNotIdle`` (ClientState.hs:186-188).
    """

    IS_IDLE = "IsIdle"
    IS_NOT_IDLE = "IsNotIdle"


class _Nullary:
    """A nullary ``PeerFetchStatus`` constructor: one instance per subclass."""

    __slots__ = ()
    _instances: dict[type, _Nullary] = {}

    def __new__(cls) -> _Nullary:
        inst = _Nullary._instances.get(cls)
        if inst is None:
            inst = super().__new__(cls)
            _Nullary._instances[cls] = inst
        return inst

    def __repr__(self) -> str:
        return type(self).__name__

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self)

    def __hash__(self) -> int:
        return hash(type(self).__name__)


class PeerFetchStatusShutdown(_Nullary):
    """The peer's fetch thread is shutting down (ClientState.hs:146-151)."""

    __slots__ = ()


class PeerFetchStatusStarting(_Nullary):
    """Block fetch is waiting on the peer's chain-sync (ClientState.hs:153-154)."""

    __slots__ = ()


class PeerFetchStatusAberrant(_Nullary):
    """The peer missed a soft response deadline (ClientState.hs:156-166)."""

    __slots__ = ()


class PeerFetchStatusBusy(_Nullary):
    """The peer is above its low watermark and takes no new requests (ClientState.hs:168-176)."""

    __slots__ = ()


@dataclass(frozen=True, slots=True)
class PeerFetchStatusReady:
    """The peer is ready for new requests.

    Haskell: ``PeerFetchStatusReady (Set (Point header)) IsIdle``
    (ClientState.hs:178-182).

    Attributes:
        blocks_in_flight: the points of the blocks in flight.
        is_idle: whether the protocol instance is idle.
    """

    blocks_in_flight: frozenset[Point]
    is_idle: IsIdle


PEER_FETCH_STATUS_SHUTDOWN = PeerFetchStatusShutdown()
PEER_FETCH_STATUS_STARTING = PeerFetchStatusStarting()
PEER_FETCH_STATUS_ABERRANT = PeerFetchStatusAberrant()
PEER_FETCH_STATUS_BUSY = PeerFetchStatusBusy()

#: Haskell ``data PeerFetchStatus header`` (ClientState.hs:145-183, ``deriving Eq``).
type PeerFetchStatus = (
    PeerFetchStatusShutdown
    | PeerFetchStatusStarting
    | PeerFetchStatusAberrant
    | PeerFetchStatusBusy
    | PeerFetchStatusReady
)


@dataclass(frozen=True, slots=True)
class PeerFetchInFlight:
    """What is in flight with one peer.

    Haskell: ``data PeerFetchInFlight header`` (ClientState.hs:198-235).

    Attributes:
        reqs_in_flight: ``peerFetchReqsInFlight`` (``Word``): requests, not blocks.
        bytes_in_flight: ``peerFetchBytesInFlight`` (``SizeInBytes``).
        blocks_in_flight: ``peerFetchBlocksInFlight``: the points in flight.
        max_slot_no: ``peerFetchMaxSlotNo``: the highest slot that has *ever*
            been in flight with this peer.
    """

    reqs_in_flight: int
    bytes_in_flight: int
    blocks_in_flight: frozenset[Point]
    max_slot_no: MaxSlotNo


#: ``initialPeerFetchInFlight`` (ClientState.hs:237-244).
INITIAL_PEER_FETCH_IN_FLIGHT = PeerFetchInFlight(
    reqs_in_flight=0,
    bytes_in_flight=0,
    blocks_in_flight=frozenset(),
    max_slot_no=NO_MAX_SLOT_NO,
)


@dataclass(frozen=True, slots=True)
class PeerFetchInFlightLimits:
    """The bytes-in-flight watermarks of one peer.

    Haskell: ``data PeerFetchInFlightLimits`` (DeltaQ.hs:28-32); computed by
    ``calculatePeerFetchInFlightLimits``
    (:func:`vibe.cardano.network.blockfetch_decision.calculate_peer_fetch_in_flight_limits`).

    Attributes:
        in_flight_bytes_high_watermark: ``inFlightBytesHighWatermark``.
        in_flight_bytes_low_watermark: ``inFlightBytesLowWatermark``.
    """

    in_flight_bytes_high_watermark: int
    in_flight_bytes_low_watermark: int


@dataclass(frozen=True, slots=True)
class FetchRequest(Generic[H]):
    """A fetch request: one range request per fragment.

    Haskell: ``newtype FetchRequest header = FetchRequest
    { fetchRequestFragments :: [AnchoredFragment header] }`` (ClientState.hs:326-328).
    Its ``Semigroup`` (request merging) belongs to the client (M7.7.9b).

    Attributes:
        fragments: ``fetchRequestFragments``.
    """

    fragments: tuple[AnchoredFragment[H], ...]
