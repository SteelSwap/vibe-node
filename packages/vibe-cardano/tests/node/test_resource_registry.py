"""The thread supervisor behaves as Haskell's resource registry and linked threads do.

Every expectation below comes from the Haskell sources, cited per test:

* ``RR`` = resource-registry 0.4.0.0 ``src/Control/ResourceRegistry.hs`` and
  ``MA`` = io-classes 1.8.0.1 ``src/Control/Monad/Class/MonadAsync.hs`` (the
  versions cardano-node 11.2.4 builds with; not vendored);
* ``STM.hs`` = vendor/ouroboros-consensus/.../Ouroboros/Consensus/Util/STM.hs;
* ``TopLevel.hs`` = vendor/cardano-node/cardano-node/src/Cardano/Node/Handlers/
  TopLevel.hs, which fixes the node's exit status after a linked thread dies;
* GHC base ``Control.Exception`` (``bracket``, ``mask``, ``throwTo``) and
  ``Control.Concurrent.MVar`` (``withMVar``, ``withMVarMasked``), not vendored,
  and ``RAWLock.withWriteAccess`` (the in-tree RAWLock.hs at the parent of
  vendored ouroboros-consensus commit ``9913ef54b``, lines 185-198), for the
  masked locks (m7.8.16b, VNODE-641).

The process-level tests run a small program in a subprocess and check its
exit status, as the Haskell node's would be: a crashed linked thread ends the
process with status 1 (``ExceptionInLinkedThread`` reaches GHC's top handler,
TopLevel.hs:151-161), a linked thread that exits with ``ExitSuccess`` ends it
with status 0 (TopLevel.hs:158-160).
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable

import pytest

from vibe.core.resource_registry import (
    AsyncCancelled,
    ExceptionInLinkedThread,
    MaskedLock,
    RegistryClosedException,
    ResourceRegistryClosedFromWrongThread,
    ResourceRegistryUsedFromUntrackedThread,
    Thread,
    Watcher,
    _deferred,
    fork_linked_watcher,
    fork_linked_watcher_allocate,
    link,
    with_registry,
    with_watcher,
)
from vibe.core.stm import RetryTransaction, TVar, atomically

pytestmark = pytest.mark.conformance

# The acceptance bound of plan module 8.16: a crashed node thread ends the
# process within 2 s.
EXIT_BOUND_S = 2.0


def _run(program: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(program)],
        capture_output=True,
        text=True,
        timeout=30,
    )


_CRASH_PROGRAM = """
    import asyncio, atexit, sys, threading, time
    from vibe.core.resource_registry import with_registry

    crashed = []
    atexit.register(lambda: print(f"ELAPSED {{time.monotonic() - crashed[0]}}", file=sys.stderr))

    def crasher():
        time.sleep(0.2)
        crashed.append(time.monotonic())
        {raise_stmt}

    with with_registry() as registry:
        if {blocked}:  # a thread blocked in C, which no exception can interrupt
            registry.fork_linked_thread("blocked", lambda: threading.Event().wait())
        registry.fork_linked_thread("crasher", crasher)
        {main_wait}
    print("UNREACHABLE")
"""

_MAIN_WAITS = {
    "blocked-in-event-wait": "threading.Event().wait()",
    "swallowing-exceptions": (
        "while True:\n"
        "            try:\n"
        "                time.sleep(0.05)\n"
        "            except Exception:\n"
        "                pass"
    ),
    "running-asyncio": "asyncio.run(asyncio.Event().wait())",
}


@pytest.mark.parametrize("main_wait", sorted(_MAIN_WAITS))
def test_crashed_linked_thread_ends_the_process_with_status_1(main_wait: str) -> None:
    """RR:1431-1449 + TopLevel.hs:151-161: the owner gets ExceptionInLinkedThread; exit 1.

    The main thread may be blocked, may catch every ordinary exception
    (``ExceptionInLinkedThread`` is asynchronous, MA:447-449) or may run an
    asyncio loop; another linked thread is stuck in a C call.
    """
    result = _run(
        _CRASH_PROGRAM.format(
            raise_stmt="raise ZeroDivisionError('boom')",
            main_wait=_MAIN_WAITS[main_wait],
            blocked=main_wait == "blocked-in-event-wait",
        )
    )
    assert result.returncode == 1, result.stderr
    assert "UNREACHABLE" not in result.stdout
    assert "ExceptionInLinkedThread 'crasher' ZeroDivisionError('boom')" in result.stderr
    elapsed = float(result.stderr.split("ELAPSED ")[1].split()[0])
    assert elapsed < EXIT_BOUND_S


@pytest.mark.parametrize(
    ("raise_stmt", "status"),
    [("sys.exit(0)", 0), ("sys.exit()", 0), ("sys.exit(3)", 1)],
)
def test_exit_status_after_a_linked_thread_exits(raise_stmt: str, status: int) -> None:
    """TopLevel.hs:158-161: ``ExitSuccess`` in a linked thread exits 0; any other exit is 1."""
    result = _run(
        _CRASH_PROGRAM.format(
            raise_stmt=raise_stmt, main_wait=_MAIN_WAITS["running-asyncio"], blocked=False
        )
    )
    assert result.returncode == status, result.stderr
    assert "UNREACHABLE" not in result.stdout


def test_crashed_linked_task_ends_the_process_with_status_1() -> None:
    """``fork_linked_task`` links asyncio tasks as ``forkLinkedThread`` links threads."""
    result = _run(
        """
        import asyncio
        from vibe.core.resource_registry import with_registry

        async def crash():
            await asyncio.sleep(0.1)
            raise KeyError("task")

        async def main(registry):
            registry.fork_linked_task(asyncio.get_running_loop(), "n2n-task", crash())
            await asyncio.Event().wait()

        with with_registry() as registry:
            asyncio.run(main(registry))
        print("UNREACHABLE")
        """
    )
    assert result.returncode == 1, result.stderr
    assert "ExceptionInLinkedThread 'n2n-task' KeyError('task')" in result.stderr
    assert "UNREACHABLE" not in result.stdout


# ---------------------------------------------------------------------------
# In-process semantics
# ---------------------------------------------------------------------------


def _sleep_forever() -> None:
    while True:
        time.sleep(0.01)


class _UnprintableError(Exception):
    def __repr__(self) -> str:
        raise RuntimeError("no repr")


@pytest.mark.parametrize("error", [ZeroDivisionError, _UnprintableError])
@pytest.mark.parametrize("swallow", [False, True])
def test_linked_failure_is_raised_in_the_owner(swallow: bool, error: type[Exception]) -> None:
    """RR:1425-1449, 1538-1567: the failure reaches the registry's creator thread.

    ``linkTo`` throws whatever the thread died with, so an exception whose
    ``repr`` fails must arrive too. Catching it in the block does not keep
    the node alive either: vibe raises it again on leaving the block. That
    part is vibe-only (Haskell's ``linkTo`` throws once; recorded in
    docs/specs/gaps/block_production.md).
    """

    def crash() -> None:
        time.sleep(0.05)
        raise error("boom")

    start = time.monotonic()
    with pytest.raises(ExceptionInLinkedThread) as info:
        with with_registry() as registry:
            registry.fork_linked_thread("crasher", crash)
            try:
                time.sleep(5)
            except BaseException:
                if not swallow:
                    raise
    assert time.monotonic() - start < EXIT_BOUND_S
    assert info.value.label == "crasher"
    assert isinstance(info.value.exception, error)
    assert info.value.__cause__ is info.value.exception


def test_cancelled_thread_does_not_fail_the_registry() -> None:
    """RR:1278-1289, RR:1569-1572: ``cancelThread`` ends it; links skip ``AsyncCancelled``."""
    with with_registry() as registry:
        thread = registry.fork_linked_thread("worker", _sleep_forever)
        thread.cancel_thread()
        with pytest.raises(AsyncCancelled):
            thread.wait_thread()
        time.sleep(0.1)  # a wrongly delivered failure would land here


def test_resources_are_released_newest_first_and_once() -> None:
    """RR:389-391, 617-627, 673-701, 1181-1219, 581-600.

    Resource ids count from 1; ``release`` frees now; closing frees the rest
    newest first; a closed registry refuses allocations without running
    ``alloc``.
    """
    freed: list[str] = []
    with with_registry() as registry:
        keys = [registry.allocate(lambda rid, n=n: (n, rid), freed.append)[0] for n in "abc"]
        assert [k.resource_id for k in keys] == [1, 2, 3]
        registry.release(keys[1])
        registry.release(keys[1])
        assert freed == [("b", 2)]
    assert freed == [("b", 2), ("c", 3), ("a", 1)]
    allocs: list[int] = []
    with pytest.raises(RegistryClosedException):
        registry.allocate(allocs.append, freed.append)
    assert allocs == []


def test_closing_cancels_threads_before_freeing_resources() -> None:
    """RR:350-365, 673-701: threads are cancelled first, so none outlives a resource it uses."""
    log: list[str] = []

    def worker() -> None:
        try:
            _sleep_forever()
        finally:
            log.append("thread ended")

    with with_registry() as registry:
        registry.allocate(lambda _rid: None, lambda _r: log.append("resource freed"))
        registry.fork_thread("worker", worker)
        time.sleep(0.05)
    assert log == ["thread ended", "resource freed"]


def test_a_waiter_sees_the_thread_unregistered() -> None:
    """RR:1077-1084, 1289, 1333-1337: a thread counts as a resource until its ``finally unregisterThread``.

    ``countResources`` counts it while it runs; ``cancelThread``,
    ``waitThread`` and the vibe-only ``add_done_callback`` (``waitThread``
    for a waiter that must not block) all see it gone, as Haskell's
    ``waitThread`` returns only once ``body'`` has unregistered it.
    """
    seen: list[tuple[str, int, str]] = []
    with with_registry() as registry:
        base = registry.count_resources()
        key, _ = registry.allocate(lambda _rid: None, lambda _r: None)
        assert registry.count_resources() == base + 1
        registry.release(key)
        assert registry.count_resources() == base
        started = threading.Event()

        def worker() -> str:
            started.set()
            _sleep_forever()
            return "unreachable"

        def on_done(name: str, thread: Thread[object]) -> Callable[[], None]:
            def callback() -> None:
                try:
                    outcome = repr(thread.wait_thread())  # does not block: it has ended
                except BaseException as exc:
                    outcome = type(exc).__name__
                seen.append((name, registry.count_resources(), outcome))

            return callback

        thread = registry.fork_thread("worker", worker)
        thread.add_done_callback(on_done("in the thread", thread))
        started.wait(10)
        assert registry.count_resources() == base + 1
        thread.cancel_thread()
        assert registry.count_resources() == base
        # The callback runs in the thread just after the end cancel_thread waits for.
        _wait_for(lambda: len(seen) == 1)
        assert seen == [("in the thread", base, "AsyncCancelled")]
        thread.add_done_callback(on_done("at once", thread))
        assert seen[1:] == [("at once", base, "AsyncCancelled")]
        done = registry.fork_thread("returns", lambda: 7)
        assert done.wait_thread() == 7
        assert registry.count_resources() == base


def test_registry_refuses_untracked_threads() -> None:
    """RR:1451-1472 and RR:657-671: only the owner and its forked threads may use it."""
    errors: list[BaseException] = []
    with with_registry() as registry:

        def from_outside() -> None:
            for action in (
                lambda: registry.allocate(lambda _rid: None, lambda _r: None),
                registry.close_registry,
            ):
                try:
                    action()
                except BaseException as exc:
                    errors.append(exc)

        outsider = threading.Thread(target=from_outside)
        outsider.start()
        outsider.join()
        forked = registry.fork_thread(
            "forked", lambda: registry.allocate(lambda rid: rid, lambda _r: None)
        )
        assert forked.wait_thread()[0].resource_id == 2
    assert [type(e) for e in errors] == [
        ResourceRegistryUsedFromUntrackedThread,
        ResourceRegistryClosedFromWrongThread,
    ]


def test_failing_release_does_not_stop_the_others() -> None:
    """RR:703-731: every resource is released; one failure is rethrown, async ones first."""

    class Async(BaseException):
        pass

    freed: list[int] = []

    def free(n: int) -> None:
        freed.append(n)
        if n == 1:
            raise ValueError("sync")
        if n == 2:
            raise Async

    with pytest.raises(Async):
        with with_registry() as registry:
            for n in range(4):
                registry.allocate(lambda _rid, n=n: n, free)
    assert freed == [3, 2, 1, 0]


# ---------------------------------------------------------------------------
# Watchers (STM.hs)
# ---------------------------------------------------------------------------


def _wait_for(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


@pytest.mark.parametrize(("initial", "expected_first"), [(None, [3]), (0, [])])
def test_watcher_notifies_on_fingerprint_changes(initial, expected_first) -> None:
    """STM.hs:124-151 and blockUntilChanged STM.hs:47-56.

    With ``wInitial = Nothing`` the current value is notified first; then
    only values whose fingerprint differs from the last one are notified.
    """
    var = TVar(3)
    seen: list[int] = []
    watcher = Watcher(
        w_fingerprint=lambda a: a // 10,
        w_initial=initial,
        w_notify=seen.append,
        w_reader=lambda tx: tx.read(var),
    )
    with with_registry() as registry:
        fork_linked_watcher(registry, "watcher", watcher)
        _wait_for(lambda: seen == expected_first)
        atomically(lambda tx: tx.write(var, 7))  # same fingerprint: no notification
        atomically(lambda tx: tx.write(var, 12))
        _wait_for(lambda: seen == [*expected_first, 12])
        atomically(lambda tx: tx.write(var, 25))
        _wait_for(lambda: seen == [*expected_first, 12, 25])


def test_a_watcher_with_no_initial_fingerprint_waits_without_bound_for_its_first_value() -> None:
    """STM.hs:132-136: with ``wInitial = Nothing`` the first read is ``atomically getA``.

    GHC's ``atomically`` has no retry limit, so a reader that ``retry``-s (as
    ``ledgerDbTaskWatcher``'s ``blockUntilJust`` does while its trigger is
    ``Origin``, Background.hs:331-335) waits however many commits wake it.
    Here 1,100 commits wake the first read, past ``atomically``'s default of
    1000 attempts (KERN-1, the watcher's first read); then the value arrives
    and is notified.
    """
    noise = TVar(0)
    ready = TVar(None)
    attempts = [0]
    woke = threading.Event()
    seen: list[int] = []

    def reader(tx) -> int:
        attempts[0] += 1
        woke.set()
        tx.read(noise)  # read, so a commit to it can never be a lost wake-up
        value = tx.read(ready)
        if value is None:
            raise RetryTransaction
        return value

    watcher = Watcher(lambda a: a, None, seen.append, reader)
    with with_registry() as registry:
        fork_linked_watcher(registry, "watcher", watcher)
        assert woke.wait(3.0)
        for i in range(1, 1101):
            woke.clear()
            atomically(lambda tx, i=i: tx.write(noise, i))
            assert woke.wait(3.0), f"no new attempt after commit {i} ({attempts[0]} attempts)"
        assert attempts[0] > 1000 and seen == []
        atomically(lambda tx: tx.write(ready, 5))
        _wait_for(lambda: seen == [5])


def test_watcher_allocate_finalizes_its_resource() -> None:
    """STM.hs:168-186: the resource is finalized however the watcher thread ends."""
    var = TVar(0)
    finalized: list[str] = []
    with with_registry() as registry:
        fork_linked_watcher_allocate(
            registry,
            "NodeKernel.blockForging",
            lambda: "kes-key",
            finalized.append,
            lambda key: Watcher(lambda a: a, 0, lambda _a: None, lambda tx: tx.read(var)),
        )
        time.sleep(0.05)
        assert finalized == []
    assert finalized == ["kes-key"]


def test_with_watcher_links_the_watcher_to_its_caller() -> None:
    """STM.hs:204-221 with MA:227-230, 452-473: a failing watcher interrupts ``inner``."""
    var = TVar(0)

    def notify(a: int) -> None:
        if a:
            raise RuntimeError("watcher failed")

    watcher = Watcher(lambda a: a, 0, notify, lambda tx: tx.read(var))

    def inner() -> None:
        atomically(lambda tx: tx.write(var, 1))
        _wait_for(lambda: False)  # interrupted by the watcher's failure

    with pytest.raises(ExceptionInLinkedThread) as info:
        with_watcher("Mempool.syncWithLedger", watcher, inner)
    assert info.value.label == "Mempool.syncWithLedger"
    assert isinstance(info.value.exception, RuntimeError)


# ---------------------------------------------------------------------------
# Masked locks (m7.8.16b, VNODE-641)
#
# Haskell guards shared state with ``withMVar`` / ``RAWLock.withWriteAccess``,
# both a ``bracket``: ``mask $ \restore -> do { a <- acquire; r <- restore
# (body a) `onException` release a; release a; return r }``. GHC delivers a
# ``throwTo`` to a masked thread only when it unmasks or blocks (an
# interruptible operation such as a ``takeMVar`` that has to wait). So
# whichever phase a linked failure hits (the owner waiting for the lock,
# holding it, or releasing it), the owner gets ``ExceptionInLinkedThread``
# and the lock is not left held. The node then exits non-zero within plan
# module 8.16's 2 s bound. No Haskell oracle vector exists for this: the
# checks are behavioural, many runs per phase.
# ---------------------------------------------------------------------------


def _owner(owner: str, body: Callable[[], None]) -> tuple[BaseException | None, float]:
    """Run ``body`` as the registry owner in the main thread or a worker; its exception and time."""
    out: dict[str, object] = {"exc": None}

    def run() -> None:
        start = time.monotonic()
        try:
            body()
        except BaseException as exc:
            out["exc"] = exc
        out["elapsed"] = time.monotonic() - start

    if owner == "main":
        run()
    else:
        worker = threading.Thread(target=run, name="registry-owner")
        worker.start()
        worker.join(30)
        assert not worker.is_alive(), "registry owner hung"
    return out["exc"], out["elapsed"]  # type: ignore[return-value]


def _busy_until(deadline: float) -> None:
    """Non-blocking Python code: under ``mask`` GHC does not interrupt it."""
    while time.monotonic() < deadline:
        pass


def _crash_after(delay: float) -> Callable[[], None]:
    def crash() -> None:
        time.sleep(delay)
        raise ZeroDivisionError("boom")

    return crash


@pytest.mark.parametrize("owner", ["main", "worker"])
@pytest.mark.parametrize("phase", ["waiting", "woken", "holding", "looping"])
def test_linked_failure_never_leaves_a_masked_lock_held(phase: str, owner: str) -> None:
    """``withMVar``/``bracket``: the failure reaches the owner and the lock is released.

    * ``waiting``: another thread holds the lock; the owner's acquire has to
      wait, so it is interruptible (GHC: a blocking ``takeMVar`` under
      ``mask``). The owner gets the failure without the lock, within 2 s.
    * ``woken``: the holder releases the lock just as the failure is thrown,
      so the owner either is interrupted or acquires and gets it at
      ``restore``; ``onException`` releases.
    * ``holding``: the body runs unmasked (``restore``) and is interrupted;
      ``onException`` releases.
    * ``looping``: ``with lock: pass`` in a tight loop, so the failure lands
      at random points of acquire, body and release; 40 seeded runs.
    """
    runs = 40 if phase == "looping" else 3
    rng = random.Random(f"{phase}-{owner}")
    for _ in range(runs):
        lock = MaskedLock()
        holding = threading.Event()
        crashing = threading.Event()

        def holder() -> None:
            with lock:
                holding.set()
                while not (phase == "woken" and crashing.is_set()):
                    time.sleep(0.001)

        def crash() -> None:
            time.sleep(0.05 if phase != "looping" else rng.uniform(0, 0.005))
            crashing.set()
            raise ZeroDivisionError("boom")

        def body() -> None:
            with with_registry() as registry:
                if phase in ("waiting", "woken"):
                    registry.fork_thread("holder", holder)
                    assert holding.wait(2)
                registry.fork_linked_thread("crasher", crash)
                if phase == "looping":
                    while True:
                        with lock:
                            pass
                with lock:
                    _busy_until(time.monotonic() + 5)

        exc, elapsed = _owner(owner, body)
        assert isinstance(exc, ExceptionInLinkedThread), exc
        assert isinstance(exc.exception, ZeroDivisionError)
        assert elapsed < EXIT_BOUND_S
        assert not lock.locked()  # the holder was cancelled, and released too


@pytest.mark.parametrize("owner", ["main", "worker"])
def test_failure_in_a_masked_section_arrives_after_the_release(owner: str) -> None:
    """``withMVarMasked``: the body runs masked; the failure is delivered once it unmasks.

    GHC defers a ``throwTo`` to a masked thread until it unmasks; the
    section's release runs before that, so the failure arrives with the lock
    already free. The registry's own state updates rely on this, as
    Haskell's do on ``atomically``.
    """
    lock = MaskedLock()
    finished: list[float] = []

    def body() -> None:
        with with_registry() as registry:
            registry.fork_linked_thread("crasher", _crash_after(0.02))
            with lock.masked():
                _busy_until(time.monotonic() + 0.3)
                finished.append(time.monotonic())
            time.sleep(5)  # pragma: no cover -- the failure arrives first

    exc, elapsed = _owner(owner, body)
    assert isinstance(exc, ExceptionInLinkedThread), exc
    assert len(finished) == 1, "a masked section was interrupted"
    assert not lock.locked()
    assert elapsed < EXIT_BOUND_S


def test_body_of_a_lock_inside_a_masked_section_stays_masked() -> None:
    """``restore`` returns to the masking state of the enclosing ``mask`` (base ``mask``).

    A ``with lock:`` inside another lock's masked section runs its body
    masked, so the failure waits for the outer section; then both locks are
    free.
    """
    outer, inner = MaskedLock(), MaskedLock()
    finished: list[str] = []
    with pytest.raises(ExceptionInLinkedThread):
        with with_registry() as registry:
            registry.fork_linked_thread("crasher", _crash_after(0.02))
            with outer.masked():
                with inner:
                    _busy_until(time.monotonic() + 0.2)
                    finished.append("inner")
                finished.append("outer")
            time.sleep(5)
    assert finished == ["inner", "outer"]
    assert not outer.locked() and not inner.locked()


def test_a_free_lock_is_taken_and_its_body_runs_with_a_failure_pending() -> None:
    """GHC: a ``takeMVar`` that does not block is not interruptible, even with a ``throwTo`` pending.

    GHC base ``Control.Concurrent.MVar.withMVar`` is
    ``mask $ \\restore -> do { a <- takeMVar m; b <- restore (io a)
    `onException` putMVar m a; putMVar m a; return b }``. Inside an enclosing
    ``mask`` (here another lock's masked section), ``restore`` returns to that
    masked state, so with a failure already deferred: the take of a free
    lock is not interrupted, the body runs once, masked, with the lock held,
    the lock is put back, and the failure is delivered only when the
    enclosing mask ends. A port that raised the deferred failure at the
    acquire of a free lock would skip the body and fail here.
    """
    outer, lock = MaskedLock(), MaskedLock()
    started = threading.Event()
    body: list[bool] = []
    deferred_before: list[bool] = []
    deferred_after: list[bool] = []

    def crash() -> None:
        started.wait()
        raise KeyError("pending")

    with pytest.raises(ExceptionInLinkedThread) as info:
        with with_registry() as registry:
            thread = registry.fork_thread("crasher", crash)
            link(thread)
            me = threading.get_ident()
            with outer.masked():
                started.set()
                deadline = time.monotonic() + 5
                while me not in _deferred and time.monotonic() < deadline:
                    time.sleep(0.001)
                deferred_before.append(me in _deferred)
                with lock:  # free: taken, not interrupted; the body runs masked
                    body.append(lock.locked())
                deferred_after.append(me in _deferred)
            time.sleep(5)  # pragma: no cover -- the failure arrives at the unmask
    assert deferred_before == [True], "the linked failure was never deferred"
    assert body == [True], "the body of a free lock did not run once with the lock held"
    assert deferred_after == [True], "the failure was delivered inside the enclosing mask"
    assert isinstance(info.value.exception, KeyError)
    assert not lock.locked() and not outer.locked()


def test_reentrant_masked_lock() -> None:
    """``reentrant=True`` (vibe-only, for code built on ``threading.RLock``): nests in one thread."""
    lock = MaskedLock(reentrant=True)
    with lock:
        with lock:
            assert lock.locked()
        with lock.masked():
            assert lock.locked()
        assert lock.locked()
    assert not lock.locked()


@pytest.mark.parametrize("reentrant", [False, True])
def test_a_masked_lock_in_an_exit_stack_is_refused_before_it_is_taken(reentrant: bool) -> None:
    """``ExitStack.enter_context`` refuses a ``MaskedLock`` and leaves it free.

    ``enter_context`` looks ``__exit__`` up on the class and calls ``__enter__``
    before it calls that. With ``__exit__`` a property, the class lookup gave the
    property object: the lock was taken, and the exit then failed with a
    ``TypeError`` and left it held. The class lookup now raises
    ``AttributeError``, which ``enter_context`` turns into its "does not support
    the context manager protocol" ``TypeError`` before ``__enter__`` runs.
    """
    lock = MaskedLock(reentrant=reentrant)
    with (
        pytest.raises(TypeError, match="context manager protocol"),
        contextlib.ExitStack() as stack,
    ):
        stack.enter_context(lock)
    assert not lock.locked()
    with lock:  # the with statement looks __exit__ up on the instance: unaffected
        assert lock.locked()
    assert not lock.locked()


def test_masked_lock_probes() -> None:
    """``try_acquire`` (``tryTakeMVar``), ``release`` and the re-entrant probes.

    ``owned``, ``held`` and ``release_to`` exist for re-entrant locks only (a
    plain lock has no owner); ``try_acquire`` never waits and, like
    ``tryTakeMVar``, is not masked, so its caller restores the count itself.
    """
    lock = MaskedLock(reentrant=True)
    assert not lock.owned() and lock.held() == 0
    assert lock.try_acquire() and lock.try_acquire()
    assert lock.owned() and lock.held() == 2
    seen: list[tuple[bool, bool, int]] = []

    def other() -> None:
        seen.append((lock.try_acquire(), lock.owned(), lock.held()))

    t = threading.Thread(target=other)
    t.start()
    t.join()
    assert seen == [(False, False, 0)], "another thread took or saw itself owning a held lock"
    with lock:
        assert lock.held() == 3
        lock.release_to(1)  # released twice, kept once (the with's own hold)
        assert lock.held() == 1 and lock.owned()
    assert not lock.locked() and lock.held() == 0

    plain = MaskedLock()
    assert plain.try_acquire()
    assert not plain.try_acquire(), "a plain lock was taken twice"
    plain.release()
    assert not plain.locked()
    for probe in (plain.owned, plain.held, lambda: plain.release_to(0)):
        with pytest.raises(TypeError, match="reentrant=True"):
            probe()


_REGISTRY_STRESS_PROGRAM = """
    import os, random, sys, threading, time
    from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry

    rng = random.Random({seed})
    worst = 0.0

    def watchdog(deadline):
        while time.monotonic() < deadline[0]:
            time.sleep(0.05)
        print(f"HUNG after {{time.monotonic() - deadline[1]:.2f}} s", file=sys.stderr, flush=True)
        os._exit(3)

    deadline = [time.monotonic() + 30, time.monotonic()]
    threading.Thread(target=watchdog, args=(deadline,), daemon=True).start()

    def crash(delay):
        time.sleep(delay)
        raise ZeroDivisionError("boom")

    for run in range({runs}):
        start = time.monotonic()
        deadline[:] = [start + 5, start]
        try:
            with with_registry() as registry:
                registry.fork_linked_thread("crasher", lambda d=rng.uniform(0, 0.004): crash(d))
                while True:  # every allocation and release takes the registry's own lock
                    key, _ = registry.allocate(lambda rid: rid, lambda _r: None)
                    registry.release(key)
        except ExceptionInLinkedThread:
            pass
        worst = max(worst, time.monotonic() - start)
        assert not registry._lock.locked(), "registry lock left held"
    print(f"WORST {{worst}}", file=sys.stderr, flush=True)
    deadline[:] = [time.monotonic() + 5, time.monotonic()]
    with with_registry() as registry:  # the last one is not caught: the process exits 1
        registry.fork_linked_thread("crasher", lambda: crash(0.001))
        while True:
            key, _ = registry.allocate(lambda rid: rid, lambda _r: None)
            registry.release(key)
"""


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_registry_lock_survives_a_linked_failure_at_any_point(seed: int) -> None:
    """RR's state updates are ``atomically``: a ``throwTo`` cannot cut one in half.

    The owner allocates and releases in a tight loop while a linked thread
    fails at a random moment; 150 runs per seed. Every run must end with
    ``ExceptionInLinkedThread`` within 2 s and the registry's lock free; the
    last, uncaught, ends the process with status 1 (TopLevel.hs:151-161).
    With a bare ``threading.Lock`` (before m7.8.16b) the failure could land
    just after the lock's acquire, leave it held, and hang the close.
    """
    result = _run(_REGISTRY_STRESS_PROGRAM.format(seed=seed, runs=150))
    assert "HUNG" not in result.stderr, result.stderr
    assert result.returncode == 1, result.stderr
    assert "ExceptionInLinkedThread 'crasher' ZeroDivisionError('boom')" in result.stderr
    worst = float(result.stderr.split("WORST ")[1].split()[0])
    assert worst < EXIT_BOUND_S


_ALLOCATE_LEAK_PROGRAM = """
    import os, random, sys, threading, time
    from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry

    rng = random.Random({seed})
    live = set()  # resources made and not yet freed
    serial = [0]

    def watchdog(deadline):
        while time.monotonic() < deadline[0]:
            time.sleep(0.05)
        print("HUNG", file=sys.stderr, flush=True)
        os._exit(3)

    deadline = [time.monotonic() + 60]
    threading.Thread(target=watchdog, args=(deadline,), daemon=True).start()

    def crash(delay):
        time.sleep(delay)
        raise ZeroDivisionError("boom")

    def make(_rid):
        serial[0] += 1
        r = serial[0]
        live.add(r)  # made: from here on only its free may drop it
        for _ in range(200):  # bytecodes: a throw can land in here, unmasked
            pass
        return r

    leaked = 0
    for run in range({runs}):
        deadline[0] = time.monotonic() + 5
        try:
            with with_registry() as registry:
                registry.fork_linked_thread("crasher", lambda d=rng.uniform(0, 0.004): crash(d))
                while True:
                    registry.allocate(make, live.discard)
        except ExceptionInLinkedThread:
            pass
        leaked += len(live)
        live.clear()
    deadline[0] = time.monotonic() + 5
    print(f"LEAKED {{leaked}}", flush=True)
"""


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_allocate_never_leaks_a_resource_under_a_linked_failure(seed: int) -> None:
    """``allocateEither`` runs ``alloc`` and the registration under ``mask_`` (RR:1109-1153).

    The owner allocates in a tight loop while a linked thread fails at a
    random moment; 150 runs per seed. A throw cannot land inside ``alloc`` or
    between ``alloc`` and the registration, so every resource made is
    registered and freed when the registry closes: none leaks. Unmasked
    (before m7.8.16b part c), the failure could land after the resource was
    made and before it was registered, and nothing would ever free it.
    """
    result = _run(_ALLOCATE_LEAK_PROGRAM.format(seed=seed, runs=150))
    assert "HUNG" not in result.stderr, result.stderr
    assert result.stdout.strip() == "LEAKED 0", (result.stdout, result.stderr)


_THROW_DURING_ALLOC_PROGRAM = """
    import threading, time
    from vibe.core.resource_registry import _throw_to, with_registry

    class Stop(BaseException):
        pass

    me = threading.get_ident()
    inside, thrown = threading.Event(), threading.Event()
    freed = []

    def alloc(_rid):
        inside.set()
        assert thrown.wait(5)  # the throw is pending while alloc runs
        time.sleep(0.05)
        return "res"

    def thrower():
        inside.wait()
        _throw_to(me, Stop())
        thrown.set()

    threading.Thread(target=thrower, daemon=True).start()
    with with_registry() as registry:
        try:
            registry.allocate(alloc, freed.append)
            print("NOT-DELIVERED", flush=True)
        except Stop:
            print("DELIVERED", len(registry._resources), flush=True)
    print("FREED", freed, flush=True)
"""


def test_a_throw_during_alloc_lands_once_the_resource_is_registered() -> None:
    """``mask_`` around ``alloc`` and the registration (RR:1127): the throw waits for both.

    The throw arrives while ``alloc`` runs. It lands as ``allocate``
    returns, with the resource already registered, so closing the registry
    frees it; nothing is made and lost.
    """
    result = _run(_THROW_DURING_ALLOC_PROGRAM)
    assert result.stdout.split("\n")[:2] == ["DELIVERED 1", "FREED ['res']"], (
        result.stdout,
        result.stderr,
    )


_SWALLOWED_THROW_PROGRAM = """
    import sys, threading, time, weakref
    from vibe.core.resource_registry import ExceptionInLinkedThread, _throw_to

    me = threading.get_ident()
    inside = threading.Event()

    def callback(_ref):
        inside.set()
        end = time.monotonic() + 2
        while time.monotonic() < end:  # bytecodes: the throw lands in here
            pass

    class Obj:
        pass

    obj = Obj()
    ref = weakref.ref(obj, callback)

    def thrower():
        inside.wait()
        _throw_to(me, ExceptionInLinkedThread("crasher", ZeroDivisionError("boom")))

    threading.Thread(target=thrower, daemon=True).start()
    try:
        del obj  # the callback runs here, in this thread
        end = time.monotonic() + 3
        while time.monotonic() < end:
            time.sleep(0.01)
        print("LOST", flush=True)
    except ExceptionInLinkedThread as exc:
        print("DELIVERED", exc.label, flush=True)
"""


def test_a_throw_that_lands_in_a_weakref_callback_is_delivered_after_it() -> None:
    """GHC's ``throwTo`` is never lost; CPython swallows an exception raised in a callback.

    A weakref callback (``threading`` runs them as Thread objects are freed),
    a ``__del__`` or a gc callback hands an exception raised inside it to
    ``sys.unraisablehook`` and carries on. An asynchronous exception that
    lands there would be dropped and the owner would never stop (the full
    suite hung that way once, in ``WeakSet._remove``). The throw is delivered
    again, after the callback, and nothing is reported as ignored.
    """
    result = _run(_SWALLOWED_THROW_PROGRAM)
    assert result.stdout.strip() == "DELIVERED crasher", (result.stdout, result.stderr)
    assert "Exception ignored" not in result.stderr, result.stderr


_SWALLOWED_TWICE_PROGRAM = """
    import sys, threading, time, weakref
    from vibe.core.resource_registry import ExceptionInLinkedThread, _throw_to

    me = threading.get_ident()
    inside = threading.Event()
    seen = []

    def spin(name):
        def callback(_ref):
            seen.append(name)
            inside.set()
            end = time.monotonic() + 2
            while time.monotonic() < end:  # bytecodes: a throw lands in here
                pass
        return callback

    class Obj:
        pass

    a, b = Obj(), Obj()
    refs = [weakref.ref(a, spin("first")), weakref.ref(b, spin("second"))]
    pair = [a, b]
    del a, b

    def thrower():
        inside.wait()
        _throw_to(me, ExceptionInLinkedThread("crasher", ZeroDivisionError("boom")))

    threading.Thread(target=thrower, daemon=True).start()
    t0 = time.monotonic()
    try:
        del pair  # one decref frees both: the second callback runs as the first ends
        end = time.monotonic() + 5
        while time.monotonic() < end:
            time.sleep(0.01)
        print("LOST", sorted(seen), flush=True)
    except ExceptionInLinkedThread as exc:
        # Each callback spins 2 s unless a throw lands in it: both were cut short.
        cut = time.monotonic() - t0 < 1.0
        print("DELIVERED", exc.label, sorted(seen), "both-cut" if cut else "slow", flush=True)
"""


def test_a_throw_swallowed_twice_is_still_delivered() -> None:
    """The throw lands in a callback, again in the next one, then after both."""
    result = _run(_SWALLOWED_TWICE_PROGRAM)
    assert result.stdout.strip() == "DELIVERED crasher ['first', 'second'] both-cut", (
        result.stdout,
        result.stderr,
    )
    assert "Exception ignored" not in result.stderr, result.stderr


_SWALLOWED_CANCEL_PROGRAM = """
    import threading, time, weakref
    from vibe.core.resource_registry import AsyncCancelled, with_registry

    inside = threading.Event()

    def callback(_ref):
        inside.set()
        time.sleep(0.3)  # a C call: the cancel lands at its return, in here

    class Obj:
        pass

    def body():
        obj = Obj()
        ref = weakref.ref(obj, callback)
        del obj  # the cancel is swallowed here ...
        return "returned"  # ... and the body ends before it lands again

    with with_registry() as registry:
        th = registry.fork_thread("worker", body)
        assert inside.wait(5)
        th.cancel_thread()
    try:
        print("RESULT", th.wait_thread(), flush=True)
    except AsyncCancelled:
        print("CANCELLED", flush=True)
"""


def test_a_cancel_swallowed_as_the_body_ends_is_the_threads_outcome() -> None:
    """It arrived (only CPython dropped it), so the thread ends cancelled, not with its result."""
    result = _run(_SWALLOWED_CANCEL_PROGRAM)
    assert result.stdout.strip() == "CANCELLED", (result.stdout, result.stderr)
    assert "Exception ignored" not in result.stderr, result.stderr


_SWALLOWED_THEN_MASKED_PROGRAM = """
    import threading, time, weakref
    from vibe.core import resource_registry as rr
    from vibe.core.resource_registry import ExceptionInLinkedThread, MaskedLock, _throw_to

    rr._THROW_AGAIN_DELAY_S = 0.3  # the target is masked well before the helper throws
    me = threading.get_ident()
    inside = threading.Event()
    lock = MaskedLock()
    steps = []

    def callback(_ref):
        inside.set()
        end = time.monotonic() + 2
        while time.monotonic() < end:  # bytecodes: the throw lands in here
            pass

    class Obj:
        pass

    obj = Obj()
    ref = weakref.ref(obj, callback)

    def thrower():
        inside.wait()
        _throw_to(me, ExceptionInLinkedThread("crasher", ZeroDivisionError("boom")))

    threading.Thread(target=thrower, daemon=True).start()
    try:
        del obj  # swallowed in the callback; the helper throws again in 0.3 s
        with lock.masked():  # withMVarMasked: acquire, block and release all masked
            for i in range(8):
                time.sleep(0.1)  # spans the helper's throw
                steps.append(i)
        print("LOST", flush=True)
    except ExceptionInLinkedThread as exc:
        print("DELIVERED", exc.label, len(steps), "held" if lock._lock.locked() else "free", flush=True)
"""


def test_a_throw_delivered_again_waits_for_the_mask_to_end() -> None:
    """The second throw honours ``mask``: it lands after the masked block, with the lock free.

    GHC base ``throwTo`` to a masked thread is delivered when it unmasks.
    The helper's throw goes through ``_throw_to``, so it is deferred like any
    other: the whole masked block runs, the lock is released, then it lands.
    """
    result = _run(_SWALLOWED_THEN_MASKED_PROGRAM)
    assert result.stdout.strip() == "DELIVERED crasher 8 free", (result.stdout, result.stderr)
    assert "Exception ignored" not in result.stderr, result.stderr


def test_the_hook_passes_on_what_is_not_its_own() -> None:
    """A throw marked for another thread, or an unmarked cancel, goes to the previous hook."""
    from types import SimpleNamespace

    from vibe.core import resource_registry as rr

    passed: list[BaseException] = []
    hook = rr._redelivering_hook(lambda u: passed.append(u.exc_value))
    elsewhere = rr.AsyncCancelled()
    setattr(elsewhere, rr._THROW_TARGET_ATTR, threading.get_ident() + 1)
    unmarked = rr.AsyncCancelled()
    for exc in (elsewhere, unmarked):
        hook(SimpleNamespace(exc_value=exc))
    hook(SimpleNamespace(exc_value=None))
    assert passed == [elsewhere, unmarked, None]
    assert threading.get_ident() not in rr._swallowed
    assert threading.get_ident() not in rr._rethrow_pending


# ---------------------------------------------------------------------------
# asyncio_run: an event loop in a thread a registry cancels
# ---------------------------------------------------------------------------

_CANCEL_IN_CALL_SOON_PROGRAM = """
    import asyncio, sys, threading, time
    from vibe.core import resource_registry as rr
    from vibe.core.resource_registry import AsyncCancelled, with_registry

    RUN = {run}
    CALL_SOON = asyncio.BaseEventLoop.call_soon.__code__
    arrived = threading.Event()
    cleaned = []

    def tracer(frame, event, arg):
        # The sleep timer's future scheduling its task's wake-up: hold the loop
        # at the start of that call_soon until the cancel has been thrown.
        if (
            event == "call"
            and frame.f_code is CALL_SOON
            and frame.f_back.f_code.co_name == "_set_result_unless_cancelled"
            and not arrived.is_set()
        ):
            me = threading.get_ident()
            arrived.set()
            end = time.monotonic() + 5
            while me not in rr._in_flight and me not in rr._deferred and time.monotonic() < end:
                time.sleep(0.001)
        return None

    async def serve():
        try:
            while True:
                await asyncio.sleep(0.01)
        finally:
            cleaned.append(True)

    with with_registry() as registry:
        threading.settrace(tracer)
        th = registry.fork_thread("loop", lambda: RUN(serve()))
        threading.settrace(None)
        if not arrived.wait(5):
            print("NO-TRIGGER", flush=True)
            sys.exit(0)
    end = time.monotonic() + 3
    while th._thread.is_alive() and time.monotonic() < end:
        time.sleep(0.01)
    if th._thread.is_alive():
        print("WEDGED", flush=True)
    else:
        try:
            th.wait_thread()
            print("RETURNED", flush=True)
        except AsyncCancelled:
            print("CANCELLED", cleaned, flush=True)
"""


def test_asyncio_run_ends_when_the_cancel_arrives_inside_asyncio() -> None:
    """``cancelThread`` ends a thread whatever it runs (RR:1278-1279); ``asyncio.run`` could wedge.

    The cancel is thrown while the loop is at the start of the ``call_soon``
    by which the sleep timer's future schedules its task's wake-up. Raised
    there (plain ``asyncio.run``), it leaves the future done and the task
    never woken, and ``asyncio.run``'s clean-up waits for that task forever
    (``WEDGED``). Under :func:`asyncio_run` the throw is deferred, cancels the
    task from the loop, and the thread ends with ``AsyncCancelled`` after the
    coroutine's ``finally``.
    """
    result = _run(_CANCEL_IN_CALL_SOON_PROGRAM.format(run="rr.asyncio_run"))
    assert result.stdout.strip() == "CANCELLED [True]", (result.stdout, result.stderr)


def test_asyncio_run_returns_mains_result_and_unregisters() -> None:
    from vibe.core import resource_registry as rr

    async def main() -> int:
        await asyncio.sleep(0)
        return 7

    assert rr.asyncio_run(main()) == 7
    assert threading.get_ident() not in rr._interrupters
    assert threading.get_ident() not in rr._mask_depth


def test_asyncio_run_delivers_the_throw_not_cancelled_error() -> None:
    """A throw to the loop's thread ends ``main`` from the loop and is raised as the mask ends.

    ``main``'s ``finally`` runs (asyncio shuts down as for any cancel), and
    the thread ends with the thrown exception, not ``CancelledError``.
    """
    from vibe.core import resource_registry as rr

    started = threading.Event()
    steps: list[str] = []
    outcome: list[BaseException] = []

    async def main() -> None:
        started.set()
        try:
            await asyncio.get_running_loop().create_future()
        finally:
            await asyncio.sleep(0)  # the loop still runs the clean-up
            steps.append("finally")

    def body() -> None:
        try:
            rr.asyncio_run(main())
        except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
            outcome.append(exc)

    worker = threading.Thread(target=body, daemon=True)
    worker.start()
    assert started.wait(5)
    failure = ExceptionInLinkedThread("crasher", ZeroDivisionError("boom"))
    rr._throw_to(worker.ident, failure)
    worker.join(5)
    assert not worker.is_alive()
    assert outcome == [failure] and steps == ["finally"]


def test_asyncio_run_thrown_to_before_the_loop_runs_main_never_starts() -> None:
    """A throw deferred before the loop runs ``main``: ``main`` is never started."""
    from vibe.core import resource_registry as rr

    ran: list[bool] = []

    async def main() -> None:
        ran.append(True)

    coro = main()
    failure = ExceptionInLinkedThread("crasher", ZeroDivisionError("boom"))
    me = threading.get_ident()
    with pytest.raises(ExceptionInLinkedThread) as info:
        with rr.masked():
            thrower = threading.Thread(target=rr._throw_to, args=(me, failure))
            thrower.start()
            thrower.join()
            assert me in _deferred
            rr.asyncio_run(coro)
    assert info.value is failure and ran == []
    assert coro.cr_frame is None  # closed, not left un-awaited


# ---------------------------------------------------------------------------
# closeRegistry is masked, cancelThread uninterruptible
# ---------------------------------------------------------------------------

_THROW_DURING_CLOSE_PROGRAM = """
    import threading, time
    from vibe.core import resource_registry as rr
    from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry

    me = threading.get_ident()
    elsewhere = ExceptionInLinkedThread("elsewhere", ZeroDivisionError("boom"))
    original_remove = rr._Registry._remove
    fired = []

    def remove(self, rid):
        resource = original_remove(self, rid)
        if self._closing and threading.get_ident() == me and not fired:
            # Another thread's throw to the owner arrives just as the close
            # has taken the worker out of the registry, before cancelling it.
            fired.append(rid)
            thrower = threading.Thread(target=rr._throw_to, args=(me, elsewhere))
            thrower.start()
            thrower.join()
            {after_throw}
        return resource

    rr._Registry._remove = remove
    held = threading.Event()

    def hold(lock):
        with lock.masked():
            held.set()
            time.sleep(0.2)

    def worker():
        while True:
            time.sleep(0.01)

    try:
        with with_registry() as registry:
            th = registry.fork_thread("worker", worker)
            time.sleep(0.05)
    except ExceptionInLinkedThread as exc:
        print("RAISED", exc.label, flush=True)
    end = time.monotonic() + 2
    while th._thread.is_alive() and time.monotonic() < end:
        time.sleep(0.01)
    print("ALIVE" if th._thread.is_alive() else "CANCELLED", flush=True)
"""


@pytest.mark.parametrize(
    "after_throw",
    [
        "pass",
        # The thread's own lock is held for a moment: cancel_thread's masked
        # acquire has to wait, a wait the deferred throw interrupts.
        "threading.Thread(target=hold, args=(th._lock,)).start(); held.wait()",
    ],
    ids=["after-remove", "cancel-acquire-waits"],
)
def test_a_throw_to_the_owner_during_close_still_cancels_every_thread(after_throw: str) -> None:
    """``closeRegistry = mask_ $ ...`` and ``cancelThread = uninterruptibleCancel`` (RR).

    A throw to the owner while it closes (a ``link`` delivery, another
    registry's failure) waits until every thread is cancelled and waited for
    and every resource freed, then is raised. Unmasked, it landed between
    taking the thread out of the registry and cancelling it: that thread was
    never cancelled and outlived its registry.
    """
    result = _run(_THROW_DURING_CLOSE_PROGRAM.format(after_throw=after_throw))
    assert result.stdout.split() == ["RAISED", "elsewhere", "CANCELLED"], (
        result.stdout,
        result.stderr,
    )


# ---------------------------------------------------------------------------
# A throw's carrier always brings its exception, never a stray RuntimeError
# ---------------------------------------------------------------------------

_TWO_THROWS_PROGRAM = """
    import threading, time
    from vibe.core import resource_registry as rr
    from vibe.core.resource_registry import ExceptionInLinkedThread

    first = ExceptionInLinkedThread("first", ZeroDivisionError("1"))
    second = ExceptionInLinkedThread("second", ZeroDivisionError("2"))
    ready, caught = threading.Event(), threading.Event()
    seen = []

    def target():
        try:
            ready.set()
            time.sleep(0.5)  # a C call: both throws are made before either lands
            end = time.monotonic() + 1
            while time.monotonic() < end:
                pass
            seen.append("nothing")
        except BaseException as exc:
            seen.append(getattr(exc, "label", type(exc).__name__))
            caught.set()
        try:
            end = time.monotonic() + 2.5
            while time.monotonic() < end:  # bytecodes: a stray would land here
                pass
            seen.append("clean")
        except BaseException as exc:
            seen.append("stray " + type(exc).__name__)

    worker = threading.Thread(target=target)
    worker.start()
    ready.wait()
    rr._throw_to(worker.ident, first)
    real_set_async_exc = rr._set_async_exc

    def set_async_exc(ident, exc):
        # The second thrower has put its exception in flight; it calls
        # PyThreadState_SetAsyncExc only once the target took that exception
        # (or 1 s on).
        if exc is not None and threading.current_thread().name == "second":
            caught.wait(1.0)
        return real_set_async_exc(ident, exc)

    rr._set_async_exc = set_async_exc
    threading.Thread(target=rr._throw_to, args=(worker.ident, second), name="second").start()
    worker.join(10)
    print(*seen, flush=True)
"""


def test_two_throws_racing_to_one_thread_bring_one_exception() -> None:
    """GHC delivers each ``throwTo`` once; a second throw before the first lands replaces it.

    The second throw puts its exception in flight while the first throw's
    carrier is still pending; the carrier lands and takes the second
    exception, then the second throw's own ``PyThreadState_SetAsyncExc``
    left a carrier with nothing in flight. It became a ``RuntimeError``
    ("stray asynchronous exception"), which ``except Exception`` swallows
    (``runInLoop``'s retry would have). The carrier now waits for throws
    under way and clears what they left pending, so the thread gets the
    second exception once and nothing after it.
    """
    result = _run(_TWO_THROWS_PROGRAM)
    assert result.stdout.split() == ["second", "clean"], (result.stdout, result.stderr)
