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

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.17,
part 3.17a (m7.3.17a-hardfork-time-library); the ChainSync client wires it in
plan system 7.
It is a peer-disconnect decision, so it goes live only at checkpoint C2 (§4.4).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Protocol

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.blockchain_time import RelativeTime, SystemTime

if TYPE_CHECKING:
    from vibe.cardano.consensus.hardfork.combinator.state import (
        HardForkLedgerConfig,
        HardForkLedgerState,
    )
    from vibe.cardano.network.block import HasHeader

__haskell_api__ = "Ouroboros.Consensus.MiniProtocol.ChainSync.Client.InFutureCheck"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2). ``Header blk`` is bounded by what
# ``realHeaderInFutureCheck`` asks of it, ``HasHeader (Header blk)``
# (InFutureCheck.hs:134-140); a Cardano header is
# ``consensus.hardfork.combinator.block.HardForkHeader``. The ledger config and
# state are the hard fork block's (``LedgerConfig`` and ``LedgerState blk
# EmptyMK`` of ``CardanoBlock``).
type Header = HasHeader
type LedgerConfig = HardForkLedgerConfig
type LedgerState = HardForkLedgerState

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


@dataclass(frozen=True, slots=True)
class _RealHeaderInFutureCheck:
    """The record :func:`real_header_in_future_check` returns.

    Haskell: the ``HeaderInFutureCheck`` value built by ``realHeaderInFutureCheck``
    (InFutureCheck.hs:143-176). ``arrival`` is ``(RealPoint, RelativeTime)``;
    ``judgment`` is ``(RealPoint, RelativeTime, RelativeTime)``, the arrival
    with the slot onset.
    """

    record_header_arrival: Callable[[Header], Awaitable[tuple[RealPoint, RelativeTime]]]
    judge_header_arrival: Callable[
        [LedgerConfig, LedgerState, tuple[RealPoint, RelativeTime]],
        tuple[RealPoint, RelativeTime, RelativeTime],
    ]
    handle_header_arrival: Callable[
        [tuple[RealPoint, RelativeTime, RelativeTime]], Awaitable[RelativeTime]
    ]


def real_header_in_future_check(
    skew: ClockSkew,
    system_time: SystemTime,
    *,
    hard_fork_summary: Callable[[Any, Any], Any] | None = None,
) -> HeaderInFutureCheck[Any, Any]:
    """The real check: onset from the ledger's ``hardForkSummary``, delay or reject.

    * ``record_header_arrival hdr``: ``(headerRealPoint hdr, now)``; call it as
      soon as the header arrives.
    * ``judge_header_arrival lcfg lst (p, arrival)``: the slot onset
      ``slotToWallclock (realPointSlot p)`` against ``hardForkSummary lcfg
      lst``; raises ``hardfork.history.PastHorizonException`` when the ledger
      cannot place the slot yet (the client waits for its selection to move).
    * ``handle_header_arrival (p, arrival, onset)``: ``ageUponArrival = arrival
      - onset`` (the *arrival* time, not the time of judging); too early when
      ``skew < -ageUponArrival``. Too early raises
      :class:`FarFutureHeaderException` without waiting. Otherwise it sleeps
      until the onset (``onset - now``; no sleep if the onset has passed) and
      returns the onset.

    ``hardForkSummary`` is the block's ``HasHardForkHistory`` method, a
    dictionary here: ``None`` is the hard fork block's
    (``vibe.cardano.consensus.hardfork.combinator.ledger.hard_fork_summary``,
    Cardano blocks), the node's; a test block passes its own (Haskell's
    ``TestBlock`` uses ``neverForksHardForkSummary``). The
    delay is ``asyncio.sleep``, the Python ``threadDelay``; only its length is
    a float, the judgement is exact.

    Haskell: ``realHeaderInFutureCheck`` (InFutureCheck.hs:134-176).
    """
    import asyncio

    from vibe.cardano.consensus.block.real_point import header_real_point, real_point_slot
    from vibe.cardano.consensus.blockchain_time import diff_rel_time

    async def record_header_arrival(hdr: Header) -> tuple[RealPoint, RelativeTime]:
        return header_real_point(hdr), await system_time.system_time_current()

    def judge_header_arrival(
        lcfg: LedgerConfig, lst: LedgerState, arrival: tuple[RealPoint, RelativeTime]
    ) -> tuple[RealPoint, RelativeTime, RelativeTime]:
        from vibe.cardano.consensus.hardfork.history.qry import run_query, slot_to_wallclock

        summary_of = hard_fork_summary
        if summary_of is None:
            from vibe.cardano.consensus.hardfork.combinator.ledger import (
                hard_fork_summary as summary_of,
            )

        p, arrival_time = arrival
        onset, _slot_length = run_query(
            slot_to_wallclock(real_point_slot(p)), summary_of(lcfg, lst)
        )
        return p, arrival_time, onset

    async def handle_header_arrival(
        judgment: tuple[RealPoint, RelativeTime, RelativeTime],
    ) -> RelativeTime:
        p, arrival_time, onset = judgment
        age_upon_arrival = diff_rel_time(arrival_time, onset)
        too_early = skew.seconds < -age_upon_arrival
        # this delay is the simple part of Ouroboros Chronos
        if not too_early:
            now = await system_time.system_time_current()
            synthetic_delay = -diff_rel_time(now, onset)
            if synthetic_delay > 0:
                await asyncio.sleep(float(synthetic_delay))
        if too_early:
            raise FarFutureHeaderException(
                age_upon_arrival=age_upon_arrival,
                arrived_point=p,
                arrival_time=arrival_time,
                tolerable_clock_skew=skew.seconds,
            )
        # no exception if within skew
        return onset

    return _RealHeaderInFutureCheck(
        record_header_arrival=record_header_arrival,
        judge_header_arrival=judge_header_arrival,
        handle_header_arrival=handle_header_arrival,
    )
