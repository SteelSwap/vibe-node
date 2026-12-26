"""The chain-selection fuse: at most one runner at a time, or a fatal exception.

Haskell: ``Ouroboros.Consensus.Util``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util.hs,
``U`` below), ouroboros-consensus 5.5.0.0 (88ae3dbc): ``Fuse``, ``newFuse``,
``withFuse`` and ``FuseBlownException`` (U:474-509). Plan module 6.7, part b
(m7.6.7b).

Python shape. ``Fuse`` is a name and a ``StrictMVar m ()``: full while no
``withFuse`` holds it. ``tryTakeMVar`` and ``tryPutMVar`` are the
non-blocking take and put of :class:`Fuse`, one step under a leaf lock.
Haskell's ``Electric m a`` is a ``newtype`` around ``m a`` that only
``withFuse`` can run; here ``with_fuse`` takes the action as a plain callable
(Python cannot hide a constructor), so ``Electric`` and ``electric`` are not
ported.
"""

# Haskell counterpart: Ouroboros.Consensus.Util (Fuse). An implementation
# module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

import threading
from collections.abc import Callable

__all__ = ["Fuse", "FuseBlownException", "new_fuse", "with_fuse"]


class FuseBlownException(Exception):
    """Too much electrical load was put on the fuse (two ``with_fuse`` at once).

    Haskell: ``newtype FuseBlownException = FuseBlownException Text`` (U:505-508).
    """

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __repr__(self) -> str:
        return f"FuseBlownException {self.name!r}"


class Fuse:
    """A named semaphore of one that throws instead of blocking.

    Haskell: ``data Fuse m = Fuse !Text !(StrictMVar m ())`` (U:479-481).
    """

    __slots__ = ("_full", "_lock", "name")

    def __init__(self, name: str) -> None:
        self.name = name
        self._lock = threading.Lock()
        self._full = True  # ``newMVar ()``

    def try_take(self) -> bool:
        """``tryTakeMVar``: empty the variable; ``False`` if it was already empty."""
        with self._lock:
            was_full, self._full = self._full, False
        return was_full

    def try_put(self) -> bool:
        """``tryPutMVar m ()``: fill the variable; ``False`` if it was already full."""
        with self._lock:
            was_empty, self._full = not self._full, True
        return was_empty


def new_fuse(name: str) -> Fuse:
    """Haskell: ``newFuse name = Fuse name <$> newMVar ()`` (U:485-486)."""
    return Fuse(name)


def with_fuse[A](fuse: Fuse, action: Callable[[], A]) -> A:
    """Run ``action`` with full load on the fuse; a second concurrent load blows it.

    Takes the fuse (``FuseBlownException`` if another ``with_fuse`` holds
    it), runs ``action``, puts the fuse back (``FuseBlownException`` if it
    was put back meanwhile). WARNING, as Haskell's: if ``action`` raises,
    the fuse is never put back, so every later ``with_fuse`` on it raises
    ``FuseBlownException``.

    Haskell: ``withFuse`` (U:488-503).
    """
    if not fuse.try_take():
        raise FuseBlownException(fuse.name)
    a = action()
    if not fuse.try_put():
        raise FuseBlownException(fuse.name)
    return a
