"""The LedgerDB lock order (L0 → L1 → L2 → L3) and a checker for it.

Haskell gets most of its atomicity from STM and has one real lock in the
LedgerDB, ``ldbOpenHandlesLock`` (a ``RAWLock``). Python has no STM, so the
same guarantees come from four lock levels, always taken in increasing order
(handle-style design note §1.3):

====  ==========================  ========================================
L0    ChainDB ``chain_sel_lock``  ChainSel, one block at a time (6.6)
L1    ``open_handles_lock``        :class:`vibe.core.rwlock.RWLock`; read: open a
                                  state ref; write: GC prune swap, commit cleanup,
                                  ``close_db``. Not reentrant, never nested.
L2    ``PublishCell.lock``         one reference swap per transaction
L3    leaf locks                   a table, the previously-applied set; never
                                  nested, no I/O
====  ==========================  ========================================

Readers of published values take no lock. :func:`ordered` wraps every
acquisition in the LedgerDB and raises :class:`LockOrderViolation` when a
thread takes a lock at a level not above every lock it already holds, so a
deadlock-prone order fails the first test that exercises it.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.ldbOpenHandlesLock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2.hs:489), the RAWLock it ports.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from enum import IntEnum

from vibe.core.resource_registry import masked

__all__ = ["LockLevel", "LockOrderViolation", "held_levels", "ordered"]


class LockLevel(IntEnum):
    """The four lock levels, in acquisition order."""

    L0_CHAIN_SEL = 0
    L1_OPEN_HANDLES = 1
    L2_PUBLISH = 2
    L3_LEAF = 3


class LockOrderViolation(AssertionError):
    """A thread took a lock out of order; a programming error."""


_held = threading.local()


def held_levels() -> tuple[LockLevel, ...]:
    """The levels of the LedgerDB locks the calling thread holds, oldest first."""
    return tuple(getattr(_held, "stack", ()))


@contextmanager
def ordered(level: LockLevel, cm: AbstractContextManager[object]) -> Iterator[None]:
    """Enter ``cm`` (a lock or lock context) at ``level``, checking the order first.

    L1 to L3 sections run masked (``mask_``, :func:`vibe.core.resource_registry.masked`):
    the order check, the acquire, the bookkeeping, the body and the release.
    A ``throwTo`` from the resource registry (a linked thread's failure, a
    cancel) that arrives meanwhile is raised once the lock is released and
    the level popped, so it can never leave the lock held or the level
    recorded as held. Their bodies are short and never wait on I/O, and what
    they guard cannot be cut in half in Haskell: ``StrictTVar``\\s updated
    with ``atomically`` (``ldbPrevApplied``, ``ldbNextForkerKey``, the
    ``LedgerDBEnv`` record, V2.hs:466-511), immutable tables the in-memory
    handle closes over (``newInMemoryLedgerTablesHandle``,
    V2/InMemory.hs:75-103), or the ``RAWLock`` ``ldbOpenHandlesLock``, whose
    ``withReadAccess`` and ``withWriteAccess`` acquire and release masked
    (``generalBracket``; the ``RAWLock`` package is not vendored). A wait
    for a contended lock is not interruptible here; it lasts at most the
    holder's section, which is masked too and so finishes
    (``docs/specs/gaps/storage.md``, "LedgerDB lock sections run masked").

    L0 is not masked: ChainSel's body awaits, and a mask held across an
    ``await`` would mask every task of the event loop thread.
    """
    if level is LockLevel.L0_CHAIN_SEL:
        with _held_at(level, cm):
            yield
        return
    with masked(), _held_at(level, cm):
        yield


@contextmanager
def _held_at(level: LockLevel, cm: AbstractContextManager[object]) -> Iterator[None]:
    stack: list[LockLevel] = getattr(_held, "stack", None) or []
    if stack and stack[-1] >= level:
        raise LockOrderViolation(f"taking {level.name} while holding {[s.name for s in stack]}")
    with cm:
        stack.append(level)
        _held.stack = stack
        try:
            yield
        finally:
            stack.pop()
