"""Clock fakes: a settable ``SystemTime`` and a settable ``BlockchainTime``.

``FakeClock`` stands in for ``defaultSystemTime`` (the OS clock minus the
system start) in consumer unit tests; time moves only when the test calls
:meth:`FakeClock.set` or :meth:`FakeClock.advance`. ``FakeBlockchainTime``
stands in for ``hardForkBlockchainTime``'s current-slot read.

Haskell's consensus tests use the same idea under io-sim (a simulated clock
and ``settableBlockchainTime``, ``Test.Util.*``).

A test that uses a fake is not verified against Haskell (see the package
docstring).
"""

from __future__ import annotations

import asyncio
from fractions import Fraction

from vibe.cardano.consensus.blockchain_time import (
    CurrentSlot,
    RelativeTime,
    add_rel_time,
)

__all__ = ["FakeBlockchainTime", "FakeClock"]


class FakeClock:
    """A ``SystemTime`` whose current time is set by the test.

    ``system_time_wait`` returns once the time is at or past the system start
    (``RelativeTime`` 0), as ``defaultSystemTime`` does; ``wait_until`` lets a
    test await a later time (the fake for ``threadDelay`` until a slot onset).
    """

    def __init__(self, now: RelativeTime | None = None) -> None:
        self._now = now if now is not None else RelativeTime(Fraction(0))
        self._changed = asyncio.Condition()

    @property
    def now(self) -> RelativeTime:
        """The current time (synchronous read for assertions)."""
        return self._now

    async def system_time_current(self) -> RelativeTime:
        """``systemTimeCurrent``."""
        return self._now

    async def system_time_wait(self) -> None:
        """``systemTimeWait``: return once the clock is at or past the system start."""
        await self.wait_until(RelativeTime(Fraction(0)))

    async def wait_until(self, t: RelativeTime) -> None:
        """Block until the clock reaches ``t``."""
        async with self._changed:
            await self._changed.wait_for(lambda: self._now >= t)

    async def set(self, t: RelativeTime) -> None:
        """Set the clock (it may move backwards, to test clock-rewind handling)."""
        async with self._changed:
            self._now = t
            self._changed.notify_all()

    async def advance(self, seconds: Fraction | int) -> None:
        """Move the clock forward by ``seconds``."""
        await self.set(add_rel_time(Fraction(seconds), self._now))


class FakeBlockchainTime:
    """A ``BlockchainTime`` whose current slot is set by the test."""

    def __init__(self, current_slot: CurrentSlot) -> None:
        self.current_slot = current_slot

    def get_current_slot(self) -> CurrentSlot:
        """``getCurrentSlot``."""
        return self.current_slot
