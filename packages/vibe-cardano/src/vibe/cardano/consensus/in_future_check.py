"""The ChainSync client's header-in-future check (the simple part of Ouroboros Chronos).

A header whose slot onset is more than the tolerable clock skew ahead of our
clock on arrival is a ``FarFutureHeaderException`` (the peer is disconnected);
a header that is only slightly early is *delayed* until its onset.

Haskell: ``Ouroboros.Consensus.MiniProtocol.ChainSync.Client.InFutureCheck``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/MiniProtocol/ChainSync/Client/InFutureCheck.hs):
``SomeHeaderInFutureCheck`` (:70-72), ``HeaderInFutureCheck`` (:79-103),
``HeaderArrivalException`` / ``FarFutureHeaderException`` (:109-132),
``realHeaderInFutureCheck`` (:134-176), ``ClockSkew`` (:200-201),
``defaultClockSkew`` (:206-207), ``clockSkewInSeconds`` (:210-211).

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.17
(m7.3.17-hardfork-time-wiring); the ChainSync client wires it in plan system 7.
It is a peer-disconnect decision, so it goes live only at checkpoint C2 (§4.4).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Protocol

from vibe.cardano.consensus.blockchain_time import RelativeTime, SystemTime

__haskell_api__ = "Ouroboros.Consensus.MiniProtocol.ChainSync.Client.InFutureCheck"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2); typing.Any until those merge.
type RealPoint = Any  # vibe.cardano.network.block.RealPoint (m7.7.0)
type Header = Any  # Header (CardanoBlock): vibe.cardano.serialization.cardano_block (m7.1.0)
type LedgerConfig = Any  # HardForkLedgerConfig (consensus.hardfork.combinator.state)
type LedgerState = Any  # HardForkLedgerState (consensus.hardfork.combinator.state)

__all__ = [
    "DEFAULT_CLOCK_SKEW",
    "ClockSkew",
    "FarFutureHeaderException",
    "HeaderArrivalException",
    "HeaderInFutureCheck",
    "clock_skew_in_seconds",
    "real_header_in_future_check",
]


@dataclass(frozen=True, slots=True, order=True)
class ClockSkew:
    """Maximum permissible clock skew, in seconds.

    Haskell: ``newtype ClockSkew = ClockSkew { unClockSkew :: NominalDiffTime }``
    (InFutureCheck.hs:200-201).
    """

    seconds: Fraction


_PICOS_PER_SECOND = 10**12
"""Resolution of ``NominalDiffTime`` (``Pico``)."""


def clock_skew_in_seconds(seconds: float | Fraction | int) -> ClockSkew:
    """``clockSkewInSeconds`` (InFutureCheck.hs:210-211).

    Haskell takes a ``Double`` and converts it with ``secondsToNominalDiffTime
    = realToFrac`` (Util/Time.hs:27-28): the exact value of the double, rounded
    down to whole picoseconds (``Data.Fixed`` ``fromRational`` floors). So
    ``0.1`` is exactly ``1/10`` here, as in Haskell, not the binary fraction
    the float holds.
    """
    picos = (Fraction(seconds) * _PICOS_PER_SECOND).__floor__()
    return ClockSkew(Fraction(picos, _PICOS_PER_SECOND))


DEFAULT_CLOCK_SKEW = clock_skew_in_seconds(2)
"""``defaultClockSkew = clockSkewInSeconds 2`` (InFutureCheck.hs:206-207)."""


class HeaderArrivalException(Exception):
    """Haskell ``HeaderArrivalException`` (InFutureCheck.hs:109-132)."""


class FarFutureHeaderException(HeaderArrivalException):
    """The header arrived further ahead of its slot onset than the tolerable skew.

    Invariant: ``tolerable_clock_skew < -age_upon_arrival``.

    Haskell: ``FarFutureHeaderException { ageUponArrival, arrivedPoint,
    arrivalTime, tolerableClockSkew }`` (InFutureCheck.hs:109-120).
    """

    def __init__(
        self,
        age_upon_arrival: Fraction,
        arrived_point: RealPoint,
        arrival_time: RelativeTime,
        tolerable_clock_skew: Fraction,
    ) -> None:
        super().__init__(
            f"FarFutureHeaderException ageUponArrival={age_upon_arrival} "
            f"arrivedPoint={arrived_point!r} arrivalTime={arrival_time!r} "
            f"tolerableClockSkew={tolerable_clock_skew}"
        )
        self.age_upon_arrival = age_upon_arrival
        self.arrived_point = arrived_point
        self.arrival_time = arrival_time
        self.tolerable_clock_skew = tolerable_clock_skew


class HeaderInFutureCheck[Arrival, Judgment](Protocol):
    """What the ChainSync client calls for each header, in this order.

    ``judge_header_arrival`` may raise ``PastHorizonException`` (the client
    then waits for the selection to move); ``handle_header_arrival`` delays
    until onset and returns the slot onset, or raises
    :class:`FarFutureHeaderException`.

    Haskell: ``HeaderInFutureCheck { proxyArrival, recordHeaderArrival,
    judgeHeaderArrival, handleHeaderArrival }`` (InFutureCheck.hs:79-103).
    """

    record_header_arrival: Callable[[Header], Awaitable[Arrival]]
    judge_header_arrival: Callable[[LedgerConfig, LedgerState, Arrival], Judgment]
    handle_header_arrival: Callable[[Judgment], Awaitable[RelativeTime]]


def real_header_in_future_check(
    skew: ClockSkew, system_time: SystemTime
) -> HeaderInFutureCheck[Any, Any]:
    """The real check: onset from the ledger's ``hardForkSummary``, delay or reject.

    ``too_early = skew < -(arrival - onset)``; otherwise wait until onset.

    Haskell: ``realHeaderInFutureCheck`` (InFutureCheck.hs:134-176).
    """
    raise NotImplementedError("real_header_in_future_check lands in m7.3.17-hardfork-time-wiring")
