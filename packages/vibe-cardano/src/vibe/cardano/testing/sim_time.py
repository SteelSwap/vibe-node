"""A simulated monotonic clock for the ChainDB's background threads (tests only).

The LedgerDB's ``getMonotonicTime`` (seconds, ``LedgerDBEnv.clock``) and the
ChainDB's :class:`~vibe.cardano.storage.chain_db.background.IOLike`
(picoseconds) read one time, and only ``threadDelay`` moves it, as in
io-sim, where Haskell's ``LedgerSnapshots`` test runs the ChainDB
(vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/LedgerSnapshots.hs:337-366,
``runSim``). Used by the snapshot runner tests (m7.6.7c).
"""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
from typing import Any

from vibe.cardano.storage.chain_db.background import PICOSECONDS_PER_SECOND, IOLike
from vibe.core import stm

__all__ = ["SimTime"]


class SimTime:
    """One simulated clock: ``ledger_clock`` in seconds, ``io()`` in picoseconds.

    ``thread_delay(d)`` logs ``("thread_delay", d)`` and moves the clock by
    ``d``; ``gate``, when given, is called first and may block (an
    interruptible ``vibe.core.stm`` wait), so a test can hold a thread inside
    its delay. :meth:`tracer` logs ``(now, event)`` to the same list.
    """

    def __init__(self, start: int = 1000) -> None:
        self.now: Fraction = Fraction(start)
        self.log: list[Any] = []

    def ledger_clock(self) -> Fraction:
        """``getMonotonicTime`` for ``LedgerDBEnv.clock``, in seconds."""
        return self.now

    def io(self, gate: Callable[[], None] | None = None) -> IOLike:
        """The ChainDB's ``IOLike`` on this clock."""

        def get_monotonic_time() -> int:
            return int(self.now * PICOSECONDS_PER_SECOND)

        def thread_delay(d: int) -> None:
            self.log.append(("thread_delay", d))
            if gate is not None:
                gate()
            if d > 0:
                self.now += Fraction(d, PICOSECONDS_PER_SECOND)

        def atomically(f: Callable[[stm.Transaction], Any]) -> Any:
            return stm.atomically(f, max_retries=stm.BLOCKING)

        return IOLike(get_monotonic_time, thread_delay, atomically)

    def tracer(self) -> Callable[[Any], None]:
        """A tracer that logs ``(now, event)``."""
        return lambda ev: self.log.append((self.now, ev))
