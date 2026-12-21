"""The thread supervisor behaves as Haskell's resource registry and linked threads do.

Every expectation below comes from the Haskell sources, cited per test:

* ``RR`` = resource-registry 0.4.0.0 ``src/Control/ResourceRegistry.hs`` and
  ``MA`` = io-classes 1.8.0.1 ``src/Control/Monad/Class/MonadAsync.hs`` (the
  versions cardano-node 11.2.4 builds with; not vendored);
* ``STM.hs`` = vendor/ouroboros-consensus/.../Ouroboros/Consensus/Util/STM.hs;
* ``TopLevel.hs`` = vendor/cardano-node/cardano-node/src/Cardano/Node/Handlers/
  TopLevel.hs, which fixes the node's exit status after a linked thread dies.

The process-level tests run a small program in a subprocess and check its
exit status, as the Haskell node's would be: a crashed linked thread ends the
process with status 1 (``ExceptionInLinkedThread`` reaches GHC's top handler,
TopLevel.hs:151-161), a linked thread that exits with ``ExitSuccess`` ends it
with status 0 (TopLevel.hs:158-160).
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
import threading
import time

import pytest

from vibe.core.resource_registry import (
    AsyncCancelled,
    ExceptionInLinkedThread,
    RegistryClosedException,
    ResourceRegistryClosedFromWrongThread,
    ResourceRegistryUsedFromUntrackedThread,
    Watcher,
    fork_linked_watcher,
    fork_linked_watcher_allocate,
    with_registry,
    with_watcher,
)
from vibe.core.stm import TVar, atomically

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
