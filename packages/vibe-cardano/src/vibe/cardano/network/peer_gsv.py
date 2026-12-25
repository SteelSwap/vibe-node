"""PeerGSV: per-peer network delay estimates fed by keep-alive round trips.

Haskell counterparts (ouroboros-network at the pin, ``vendor/ouroboros-network``):

* ``Ouroboros.Network.DeltaQ`` (ouroboros-network/lib/Ouroboros/Network/DeltaQ.hs):
  ``GSV`` (:173-180), ``ballisticGSV`` (:190-194), ``gsvTrailingEdgeArrive``
  (:228-229), ``PeerGSV`` with its EWMA ``Semigroup`` (:238-281),
  ``gsvRequestResponseDuration`` (:303-311), ``defaultGSV`` (:314-321) and
  ``fromSample`` (:323-331).
* ``Ouroboros.Network.KeepAlive.Registry``
  (ouroboros-network/lib/Ouroboros/Network/KeepAlive/Registry.hs:28-109): the
  ``dqRegistry`` map, ``bracketKeepAliveClient`` and ``readPeerGSVs``.
* the sample update in ``keepAliveClient``
  (ouroboros-network/lib/Ouroboros/Network/KeepAlive.hs:77-92).

Block-fetch's decision logic reads these estimates; that consumer is not wired
yet (the block-fetch decision port), so nothing reads the registry today.

Representation:

* Time is Haskell's ``DiffTime``/``Time``, a ``Pico`` fixed-point number. It
  is held here as an ``int`` of picoseconds and every operation follows GHC
  base's ``Data.Fixed``: ``a * b = div (a * b) 10^12`` and
  ``a / b = div (a * 10^12) b``, ``div`` flooring (Python's ``//``).
* The distributions are degenerate (``DegenerateDistribution``, the only
  constructor, DeltaQ.hs:104), so V is one number.
* S is a function of the size in Haskell. Every GSV the node builds is
  ballistic (``ballisticGSV``: S linear in the size) and the ``Semigroup`` adds
  S pointwise, which keeps it linear, so S is held as its slope (picoseconds
  per byte).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Hashable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass

__all__ = [
    "DEFAULT_GSV",
    "GSV",
    "PICO",
    "PeerGSV",
    "PeerGSVRegistry",
    "ballistic_gsv",
    "from_sample",
    "gsv_request_response_duration",
    "gsv_trailing_edge_arrive",
    "monotonic_time",
]

PICO: int = 10**12
"""Picoseconds per second: ``resolution`` of ``Pico`` (``E12``)."""

#: ``timeConstant = 1000 :: DiffTime`` of the PeerGSV EWMA (DeltaQ.hs:273).
_TIME_CONSTANT: int = 1000 * PICO


def _mul(a: int, b: int) -> int:
    """``(*)`` on ``Pico``: ``MkFixed (div (a * b) res)``."""
    return (a * b) // PICO


def _div(a: int, b: int) -> int:
    """``(/)`` on ``Pico``: ``MkFixed (div (a * res) b)``."""
    return (a * PICO) // b


def monotonic_time() -> int:
    """``getMonotonicTime``, in picoseconds (the clock's nanoseconds times 1000)."""
    return time.monotonic_ns() * 1000


@dataclass(frozen=True, slots=True)
class GSV:
    """``data GSV = GSV G S V`` (DeltaQ.hs:173-175), in picoseconds.

    ``g``: the size-independent delay. ``s``: the serialisation delay per byte
    (the slope of a ballistic S). ``v``: the variable delay (degenerate).
    """

    g: int
    s: int
    v: int

    def combine(self, other: GSV) -> GSV:
        """``GSV g1 s1 v1 <> GSV g2 s2 v2`` (DeltaQ.hs:179-180): componentwise sums."""
        return GSV(self.g + other.g, self.s + other.s, self.v + other.v)

    def s_for(self, size: int) -> int:
        """S applied to a size in bytes (``s * fromIntegral sz``, exact in ``Pico``)."""
        return self.s * size


def ballistic_gsv(g: int, s: int, v: int) -> GSV:
    """``ballisticGSV g s v`` (DeltaQ.hs:190-194): S proportional to the size."""
    return GSV(g, s, v)


def gsv_trailing_edge_arrive(gsv: GSV, size: int) -> int:
    """``gsvTrailingEdgeArrive`` (DeltaQ.hs:228-229) of a degenerate V: ``g + s size + v``."""
    return gsv.g + gsv.s_for(size) + gsv.v


@dataclass(frozen=True, slots=True)
class PeerGSV:
    """``data PeerGSV = PeerGSV { sampleTime, outboundGSV, inboundGSV }`` (DeltaQ.hs:238-243)."""

    sample_time: int
    outbound: GSV
    inbound: GSV

    def combine(self, older: PeerGSV) -> PeerGSV:
        """``self <> older`` (DeltaQ.hs:272-281), the EWMA. Not commutative: ``self`` is the new value.

        ``alpha = (sampleInterval / 1000 s) `min` 1``; G moves ``alpha`` of the way
        from the old to the new value, S and V are the new sample's. A negative
        interval is not guarded, as in Haskell.
        """
        interval = self.sample_time - older.sample_time
        alpha = min(_div(interval, _TIME_CONSTANT), PICO)

        def update_g(new: GSV, old: GSV) -> GSV:
            return GSV(old.g + _mul(alpha, new.g - old.g), new.s, new.v)

        return PeerGSV(
            sample_time=self.sample_time,
            outbound=update_g(self.outbound, older.outbound),
            inbound=update_g(self.inbound, older.inbound),
        )


def gsv_request_response_duration(peer: PeerGSV, request_size: int, response_size: int) -> int:
    """``gsvRequestResponseDuration`` (DeltaQ.hs:303-311), in picoseconds.

    The 99th percentile of a degenerate distribution is its value
    (``deltaqQ99thPercentile``, DeltaQ.hs:70-71), and convolution adds.
    """
    return gsv_trailing_edge_arrive(peer.outbound, request_size) + gsv_trailing_edge_arrive(
        peer.inbound, response_size
    )


#: ``defaultGSV`` (DeltaQ.hs:314-321): G 500e-3 s, S 2e-6 s per byte, V 0, at ``Time 0``.
_DEFAULT_G: int = PICO // 2
_DEFAULT_S: int = 2 * 10**6
DEFAULT_GSV = PeerGSV(
    sample_time=0,
    outbound=ballistic_gsv(_DEFAULT_G, _DEFAULT_S, 0),
    inbound=ballistic_gsv(_DEFAULT_G, _DEFAULT_S, 0),
)


def from_sample(start: int, end: int, _size: int) -> PeerGSV:
    """``fromSample`` (DeltaQ.hs:323-331): G is half the round trip, S 2e-6 s/byte, V 0.

    The sample time is the *start* of the round trip; the size is unused.
    """
    g = _div(end - start, 2 * PICO)
    gsv = ballistic_gsv(g, _DEFAULT_S, 0)
    return PeerGSV(sample_time=start, outbound=gsv, inbound=gsv)


#: ``payloadSize = 2`` in ``keepAliveClient`` (KeepAlive.hs:61).
_KEEP_ALIVE_PAYLOAD_SIZE = 2


class PeerGSVRegistry:
    """The ``dqRegistry`` half of ``KeepAliveRegistry`` (Registry.hs:28-41).

    One entry per peer with a running keep-alive client. Haskell's registry
    also holds the block-fetch clients (``keepRegistry``, ``dyingRegistry``)
    and ``unregister`` cancels a peer's fetch client; vibe has no block-fetch
    client registry yet, so callers pass the set of hot peers to
    :meth:`read_peer_gsvs` instead. Single event loop only.
    """

    __slots__ = ("_changed", "_dq")

    def __init__(self) -> None:
        self._dq: dict[Hashable, PeerGSV] = {}
        self._changed: asyncio.Condition | None = None

    def _cond(self) -> asyncio.Condition:
        if self._changed is None:
            self._changed = asyncio.Condition()
        return self._changed

    async def register(self, peer: Hashable) -> None:
        """``register`` (Registry.hs:53-62): wait until the peer has no entry, then insert ``defaultGSV``."""
        cond = self._cond()
        async with cond:
            await cond.wait_for(lambda: peer not in self._dq)
            self._dq[peer] = DEFAULT_GSV

    async def unregister(self, peer: Hashable) -> None:
        """``unregister`` (Registry.hs:66-96), the branch with no fetch client: delete the entry.

        Haskell's ``assert (peer `Map.member` m)`` is compiled out of an
        optimised build, where deleting a missing peer is a no-op; so it is here.
        """
        cond = self._cond()
        async with cond:
            self._dq.pop(peer, None)
            cond.notify_all()

    @asynccontextmanager
    async def bracket(self, peer: Hashable) -> AsyncIterator[PeerGSVRegistry]:
        """``bracketKeepAliveClient`` (Registry.hs:43-50): register, run, unregister."""
        await self.register(peer)
        try:
            yield self
        finally:
            await self.unregister(peer)

    def add_sample(self, peer: Hashable, start: int, end: int) -> PeerGSV:
        """Fold one keep-alive round trip into the peer's entry (KeepAlive.hs:79-91).

        ``start``/``end`` are monotonic times in picoseconds. An entry whose
        sample time is ``Time 0`` (``defaultGSV``, and also a first sample that
        started at time 0) is replaced; otherwise the result is ``sample <> old``.

        Raises:
            KeyError: the peer is not registered (Haskell's ``assert`` and ``fromJust``).
        """
        old = self._dq[peer]
        sample = from_sample(start, end, _KEEP_ALIVE_PAYLOAD_SIZE)
        new = sample if old.sample_time == 0 else sample.combine(old)
        self._dq[peer] = new
        return new

    def read_peer_gsvs(self, hot: Iterable[Hashable] | None = None) -> dict[Hashable, PeerGSV]:
        """``readPeerGSVs`` (Registry.hs:101-109): a snapshot, limited to ``hot`` when given.

        Haskell intersects with the peers that have a block-fetch client.
        """
        if hot is None:
            return dict(self._dq)
        keep = set(hot)
        return {p: g for p, g in self._dq.items() if p in keep}
