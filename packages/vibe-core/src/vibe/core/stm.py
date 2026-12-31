"""Software Transactional Memory (STM) for Python.

Provides composable atomic transactions over shared mutable state,
matching the semantics of Haskell's STM:

- **TVar**: A transactional variable (shared mutable reference)
- **atomically**: Run a transaction function atomically
- **retry**: Abort and retry when a TVar changes (blocking read)

Transactions are optimistic: they read a consistent snapshot, compute
freely (no locks held), then attempt to commit. If any read TVar was
modified by another thread between read and commit, the transaction
retries automatically.

No deadlocks. No lock ordering. No starvation (fair retry via Condition).

Haskell reference:
    Control.Concurrent.STM (atomically, TVar, readTVar, writeTVar, retry)

Usage:
    tip = TVar(initial_tip)
    nonce = TVar(initial_nonce)

    def forge_tx(tx):
        t = tx.read(tip)
        n = tx.read(nonce)
        block = forge_block(t, n)  # pure computation
        tx.write(tip, new_tip)
        tx.write(nonce, new_nonce)
        return block

    result = atomically(forge_tx)  # atomic, retries on conflict
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from typing import Any, Protocol, TypeVar

__all__ = [
    "TVar",
    "Transaction",
    "atomically",
    "RetryTransaction",
    "wake_retrying",
    "BLOCKING",
    "TMVar",
    "check",
    "is_empty_tmvar",
    "put_tmvar",
    "read_tmvar",
    "take_tmvar",
    "with_tmvar",
    "with_tmvar_and",
    "RetryObserver",
    "set_retry_observer",
]

T = TypeVar("T")


class RetryTransaction(Exception):
    """Raised inside a transaction to abort and retry.

    Haskell ref: retry :: STM a
    The transaction will block until one of its read TVars changes,
    then re-execute from the beginning.
    """


class TVar:
    """Transactional variable — a shared mutable reference.

    Thread-safe. Reads and writes are only valid inside a Transaction
    (via tx.read/tx.write). Direct access is available via .value for
    non-transactional reads (e.g., logging).

    Haskell ref: Control.Concurrent.STM.TVar
    """

    __slots__ = ("_value", "_version", "_lock")

    def __init__(self, value: Any = None) -> None:
        self._value = value
        self._version: int = 0
        self._lock = threading.Lock()  # Per-TVar lock for version checks

    @property
    def value(self) -> Any:
        """Non-transactional read (for logging/debugging only)."""
        return self._value

    def _read(self) -> tuple[Any, int]:
        """Read value + version atomically."""
        with self._lock:
            return self._value, self._version

    def _write(self, value: Any) -> int:
        """Write value, increment version, return new version."""
        with self._lock:
            self._value = value
            self._version += 1
            return self._version


# Global commit lock — held only during the commit phase (microseconds).
# Ensures no two transactions commit simultaneously.
_commit_lock = threading.Lock()

# Condition variable for retry — notified when any TVar changes.
_retry_cond = threading.Condition(_commit_lock)


class Transaction:
    """A running STM transaction.

    Tracks reads (TVar → version at read time) and writes (TVar → new value).
    The transaction function receives this object and uses tx.read/tx.write.

    Haskell ref: The STM monad's internal state.
    """

    __slots__ = ("_reads", "_writes")

    def __init__(self) -> None:
        self._reads: dict[int, tuple[TVar, int]] = {}  # id(tvar) → (tvar, version)
        self._writes: dict[int, tuple[TVar, Any]] = {}  # id(tvar) → (tvar, new_value)

    def read(self, tvar: TVar) -> Any:
        """Read a TVar's value within this transaction.

        Returns the written value if this transaction already wrote to
        it (read-your-own-writes). Otherwise reads the current value
        and records the version for conflict detection.
        """
        tid = id(tvar)

        # Read-your-own-writes
        if tid in self._writes:
            return self._writes[tid][1]

        # First read — snapshot the value and version
        if tid not in self._reads:
            value, version = tvar._read()
            self._reads[tid] = (tvar, version)
            return value

        # Already read — return same snapshot (consistent reads)
        tvar_ref, _ = self._reads[tid]
        return tvar_ref._value  # May have changed, but we check at commit

    def write(self, tvar: TVar, value: Any) -> None:
        """Stage a write to a TVar within this transaction.

        The write is not applied until commit. Multiple writes to the
        same TVar within one transaction keep only the last value.
        """
        tid = id(tvar)
        self._writes[tid] = (tvar, value)

        # Also record a read if we haven't yet (for conflict detection)
        if tid not in self._reads:
            _, version = tvar._read()
            self._reads[tid] = (tvar, version)

    def _validate(self) -> bool:
        """Check that all read TVars still have the same version.

        Called under _commit_lock. Returns True if the snapshot is
        still consistent (no other transaction committed changes to
        our read set since we read them).
        """
        for tid, (tvar, read_version) in self._reads.items():
            with tvar._lock:
                if tvar._version != read_version:
                    return False
        return True

    def _commit(self) -> None:
        """Apply all staged writes. Called under _commit_lock after validation."""
        for tid, (tvar, new_value) in self._writes.items():
            tvar._write(new_value)


def _masked_or_none() -> Any:
    """The registry's ``masked()`` once ``vibe.core.resource_registry`` is loaded, else ``None``.

    Only that module throws asynchronous exceptions (``_throw_to``), so until it
    is imported no throw can land and nothing needs masking. Looked up in
    ``sys.modules``, as :func:`_masked_interrupt_pending` is: this module does
    not import the registry.
    """
    registry = sys.modules.get("vibe.core.resource_registry")
    return None if registry is None else registry.masked()


def atomically(fn: Callable[[Transaction], T], max_retries: int = 1000) -> T:
    """Run a transaction function atomically.

    Runs masked against ``throwTo`` (``vibe.core.resource_registry``), with a
    blocking ``retry`` still interruptible. A throw that arrives meanwhile is
    raised when the transaction ends, committed or not. GHC never delivers an
    asynchronous exception inside a commit; vibe's ``throwTo``
    (``PyThreadState_SetAsyncExc``) could, at the return of the C ``acquire``
    inside ``threading.Condition.__enter__``. The commit lock was then held,
    the ``with`` block never started, nothing released the lock, and every
    later transaction in the process blocked
    (``tests/test_stm_async_exceptions.py``). Deferring a throw that lands
    while the transaction runs is timing GHC allows too: the exception could
    have arrived just after the commit.

    The function receives a Transaction object for reading/writing TVars.
    If a conflict is detected at commit time (another thread modified a
    TVar we read), the transaction retries from the beginning.

    If the function raises RetryTransaction, the transaction blocks
    until one of its read TVars changes, then retries.

    Haskell ref: atomically :: STM a -> IO a

    Args:
        fn: Transaction function. Receives a Transaction, returns a result.
        max_retries: Safety limit to prevent infinite retry loops.

    Returns:
        The result of the transaction function.

    Raises:
        RuntimeError: If max_retries exceeded.
    """
    mask = _masked_or_none()
    if mask is None:
        return _atomically(fn, max_retries)
    with mask:
        return _atomically(fn, max_retries)


def _atomically(fn: Callable[[Transaction], T], max_retries: int) -> T:
    """:func:`atomically`'s loop, run masked once the registry is loaded."""
    for attempt in range(max_retries):
        tx = Transaction()

        try:
            result = fn(tx)
        except RetryTransaction:
            # Block until a read TVar changes, then retry
            with _retry_cond:
                # Re-validate — if already invalid, retry immediately
                if not tx._validate():
                    continue
                # Under ``mask`` a blocking ``retry`` is interruptible (GHC
                # base): a throw deferred for this masked thread ends the wait
                # here, with nothing committed (m7.8.7c).
                interrupted = _masked_interrupt_pending()
                if not interrupted:
                    observer = _retry_observer
                    if observer is None:
                        # Wait for any TVar change notification
                        _retry_cond.wait(timeout=1.0)
                    else:
                        _observed_wait(observer)
            if interrupted:
                _raise_masked_interrupt()
            continue

        # Attempt to commit
        with _retry_cond:
            if tx._validate():
                tx._commit()
                # Notify any retrying transactions that TVars changed
                if tx._writes:
                    observer = _retry_observer
                    if observer is not None:
                        observer.waking_all()
                    _retry_cond.notify_all()
                return result
            # Validation failed — retry
            continue

    raise RuntimeError(f"STM transaction failed after {max_retries} retries")


class RetryObserver(Protocol):
    """Watches the threads blocked in ``retry``: the hook a simulated clock needs.

    io-sim knows when every thread is blocked, because it schedules them, and
    only then moves its clock (``IOSim``'s role in the consensus tests;
    ``vibe.core.sim_clock``). With OS threads the simulated clock has to be
    told. Every method is called with the commit lock held, so a thread's
    "blocked" and a commit's "wake everyone" are ordered: a commit that could
    change what a blocked transaction read is seen after the thread said it
    blocks, or the thread re-validates and does not block.

    No observer is installed by default, and then :func:`atomically` runs
    exactly as it does without this hook.
    """

    def retry_blocked(self) -> None:
        """The calling thread is about to wait in ``retry`` (its read set is still valid)."""
        ...

    def retry_woken(self) -> None:
        """The calling thread's wait in ``retry`` ended (woken, or the 1 s re-check). May raise."""
        ...

    def waking_all(self) -> None:
        """A commit with writes, or :func:`wake_retrying`, is about to wake every waiter."""
        ...


_retry_observer: RetryObserver | None = None


def set_retry_observer(observer: RetryObserver | None) -> RetryObserver | None:
    """Install ``observer`` (``None`` removes it); return the one it replaces.

    Used by ``vibe.core.sim_clock.SimClock`` only; production code installs
    none. Installed under the commit lock, so no transaction sees half of a
    change.
    """
    global _retry_observer
    mask = _masked_or_none()
    if mask is None:
        with _retry_cond:
            previous = _retry_observer
            _retry_observer = observer
        return previous
    with mask, _retry_cond:
        previous = _retry_observer
        _retry_observer = observer
    return previous


def _observed_wait(observer: RetryObserver) -> None:
    """``_retry_cond.wait(timeout=1.0)``, told to ``observer``. Called with the commit lock held."""
    observer.retry_blocked()
    try:
        _retry_cond.wait(timeout=1.0)
    finally:
        observer.retry_woken()


def _masked_interrupt_pending() -> bool:
    """Whether this thread is masked with a throw deferred (``vibe.core.resource_registry``).

    Only that module masks threads, so until it is imported nothing is
    pending. Looked up in ``sys.modules`` rather than imported: the registry
    imports this module lazily, and this module does not import it.
    """
    registry = sys.modules.get("vibe.core.resource_registry")
    return registry is not None and registry._masked_interrupt_pending()


def _raise_masked_interrupt() -> None:
    """Raise the deferred throw of this masked thread (see :func:`_masked_interrupt_pending`)."""
    sys.modules["vibe.core.resource_registry"]._raise_masked_interrupt()


def wake_retrying() -> None:
    """Wake every transaction blocked in ``retry`` so that it runs again now.

    Used by ``vibe.core.resource_registry`` after it throws an asynchronous
    exception into a thread: a thread blocked in ``retry`` re-runs Python code
    at once and sees the exception, instead of after the 1 s re-check. GHC's
    ``throwTo`` wakes a thread blocked in ``retry`` the same way. Waiters whose
    TVars did not change just block again.
    """
    mask = _masked_or_none()
    if mask is None:
        _wake_all()
        return
    with mask:
        _wake_all()


def _wake_all() -> None:
    with _retry_cond:
        observer = _retry_observer
        if observer is not None:
            observer.waking_all()
        _retry_cond.notify_all()


# ---------------------------------------------------------------------------
# Blocking transactions, TMVar and withTMVar (additions for the mempool, m7.8.7a)
# ---------------------------------------------------------------------------

BLOCKING = sys.maxsize
"""``max_retries`` for a transaction that may ``retry`` without bound.

Haskell's ``atomically`` has no retry limit: a transaction that calls
``retry`` blocks until a ``TVar`` it read changes, however long that takes.
:func:`atomically` stops after ``max_retries`` attempts (default 1000), and
every commit anywhere wakes every retrying transaction, so a transaction that
waits on a busy system would give up. Pass ``max_retries=BLOCKING`` for one
that must wait like Haskell's (the mempool's ``addTx`` waiting for space, a
writer waiting for the state ``TMVar``).
"""


def check(condition: bool) -> None:
    """``check b = if b then return () else retry``.

    Haskell: ``Control.Monad.STM.check`` (stm).
    """
    if not condition:
        raise RetryTransaction


class _Empty:
    """The contents of an empty :class:`TMVar`."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<empty>"


_EMPTY = _Empty()


class TMVar:
    """A transactional ``MVar``: a ``TVar`` that is either empty or holds one value.

    Haskell: ``Control.Concurrent.STM.TMVar`` (``newtype TMVar a = TMVar (TVar (Maybe a))``)
    and its strict wrapper ``StrictTMVar`` (io-classes ``strict-stm``). Taking
    an empty one, or putting into a full one, ``retry``-es.
    """

    __slots__ = ("_tvar",)

    def __init__(self, value: Any = _EMPTY) -> None:
        """``newTMVarIO value`` (or ``newEmptyTMVarIO`` when no value is given)."""
        self._tvar = TVar(value)


def take_tmvar(tx: Transaction, tmvar: TMVar) -> Any:
    """``takeTMVar``: the value, leaving the ``TMVar`` empty; ``retry`` if it is empty."""
    value = tx.read(tmvar._tvar)
    if value is _EMPTY:
        raise RetryTransaction
    tx.write(tmvar._tvar, _EMPTY)
    return value


def put_tmvar(tx: Transaction, tmvar: TMVar, value: Any) -> None:
    """``putTMVar``: fill an empty ``TMVar``; ``retry`` if it is full."""
    if tx.read(tmvar._tvar) is not _EMPTY:
        raise RetryTransaction
    tx.write(tmvar._tvar, value)


def read_tmvar(tx: Transaction, tmvar: TMVar) -> Any:
    """``readTMVar``: the value, leaving it in place; ``retry`` if it is empty."""
    value = tx.read(tmvar._tvar)
    if value is _EMPTY:
        raise RetryTransaction
    return value


def is_empty_tmvar(tx: Transaction, tmvar: TMVar) -> bool:
    """``isEmptyTMVar``."""
    return tx.read(tmvar._tvar) is _EMPTY


def with_tmvar_and[A, B, C](
    tmvar: TMVar,
    guard: Callable[[Transaction, A], B],
    action: Callable[[A, B], tuple[C, A]],
) -> C:
    """``withTMVarAnd``: take the ``TMVar`` with an extra STM action, run ``action``, put back.

    In one transaction the value is taken and ``guard(tx, value)`` runs (it
    may ``retry``, for example through :func:`check`); ``action(value,
    guarded)`` then runs outside any transaction and returns ``(result,
    new_value)``. ``new_value`` is put back on success; on any exception the
    original value is put back and the exception propagates. The transaction
    that takes waits without bound (:data:`BLOCKING`), as Haskell's does.

    Haskell: ``Ouroboros.Consensus.Util.STM.withTMVarAnd`` (ouroboros-consensus
    ``Ouroboros/Consensus/Util/STM.hs:236-264``), a ``generalBracket``: the
    take and the put run masked, the action in the caller's masking state, so
    an asynchronous exception can never leave the ``TMVar`` empty. Here it is
    ``vibe.core.resource_registry.general_bracket`` (m7.8.7c): the take is
    masked, and its wait (an STM ``retry``) is interruptible, so a cancel ends
    a waiting take with nothing taken.
    """
    from vibe.core.resource_registry import ExitCaseSuccess, general_bracket

    def take(tx: Transaction) -> tuple[A, B]:
        value = take_tmvar(tx, tmvar)
        return value, guard(tx, value)

    def acquire() -> tuple[A, B]:
        return atomically(take, max_retries=BLOCKING)

    def release(acquired: tuple[A, B], exit_case: Any) -> None:
        if isinstance(exit_case, ExitCaseSuccess):
            value = exit_case.value[1]  # ExitCaseSuccess (_, newState)
        else:
            value = acquired[0]  # ExitCaseException _: origState
        atomically(lambda tx: put_tmvar(tx, tmvar, value), max_retries=BLOCKING)

    def use(acquired: tuple[A, B]) -> tuple[C, A]:
        return action(acquired[0], acquired[1])

    (result, _new_value), _ = general_bracket(acquire, release, use)
    return result


def with_tmvar[A, C](tmvar: TMVar, action: Callable[[A], tuple[C, A]]) -> C:
    """``withTMVar tv f = withTMVarAnd tv (const $ pure ()) (\\a -> const $ f a)``.

    Haskell: ``Ouroboros.Consensus.Util.STM.withTMVar`` (``Util/STM.hs:229-234``).
    """
    return with_tmvar_and(tmvar, lambda _tx, _value: None, lambda value, _: action(value))
