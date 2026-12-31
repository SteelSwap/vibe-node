"""Throw-safe locks in the node's runtime (M7.7.12f lane S2/S8: survey rows 5, 21, 22 and 23).

Haskell: GHC base ``mask``, ``bracket``, ``withMVar`` and ``throwTo`` (not
vendored): a ``throwTo`` to a masked thread waits until it unmasks or blocks
interruptibly, so no lock acquire or release can be cut in half, and an STM
transaction is never interrupted half-way.

CPython raises an asynchronous exception at the eval-breaker check that ends
a call, so a throw that is pending while a thread blocks in a bare lock's C
acquire lands right after the acquire returns, before the ``with`` body, and
``__exit__`` never runs. Pattern P1 of the survey forces exactly that: hold
the site's real lock, let the target block in the real code path's acquire,
throw, release, then check that the lock can still be taken (and that the
thread that needs it next is not wedged). Row 22 is a lazy import instead of
a lock: its test recomputes, from the sources, every module the worker paths
import inside a function and checks that :func:`run._preimport_modules`
loads them all. Each test is deterministic (no randomness; row 23's hand-over
test pauses the waiter at the lock's entry with a trace hook) and ends within
about a second on the fixed code, the row 22 test's fresh interpreter aside.
"""

from __future__ import annotations

import ast
import asyncio
import concurrent.futures
import importlib.util
import io
import json
import logging
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.consensus import blockchain_time as bt
from vibe.cardano.consensus.blockchain_time import SystemStart
from vibe.cardano.node import run as node_run
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.logging_config import configure_logging
from vibe.cardano.serialization import legacy_cbor
from vibe.core import resource_registry as rr
from vibe.core import stm, timer
from vibe.core.resource_registry import AsyncCancelled, masked, with_registry

pytestmark = pytest.mark.unit


class _Holder:
    """A thread that holds ``lock`` (a ``with`` context) until released."""

    def __init__(self, lock: Any) -> None:
        self.holding = threading.Event()
        self.release = threading.Event()

        def run() -> None:
            with lock:
                self.holding.set()
                self.release.wait(5)

        self.thread = threading.Thread(target=run, name="holder", daemon=True)
        self.thread.start()
        assert self.holding.wait(2)

    def let_go(self) -> None:
        self.release.set()
        self.thread.join(2)


class _Target:
    """A plain thread running ``fn``; records the exception it ended with."""

    def __init__(self, fn: Callable[[], Any], name: str = "target") -> None:
        self.error: BaseException | None = None
        self.started = threading.Event()

        def run() -> None:
            self.started.set()
            try:
                fn()
            except BaseException as exc:  # noqa: BLE001 - the thrown cancel is what we expect
                self.error = exc

        self.thread = threading.Thread(target=run, name=name, daemon=True)
        self.thread.start()
        assert self.started.wait(2)

    @property
    def ident(self) -> int:
        ident = self.thread.ident
        assert ident is not None
        return ident


def _takes_within(lock: Any, bound: float) -> bool:
    """Whether a fresh thread can take ``lock`` (``with``) within ``bound`` seconds (P1 step 6)."""
    took = threading.Event()

    def take() -> None:
        with lock:
            took.set()

    threading.Thread(target=take, name="fresh", daemon=True).start()
    return took.wait(bound)


def _finishes_within(fn: Callable[[], Any], bound: float) -> bool:
    """Whether ``fn`` returns within ``bound`` seconds on a daemon thread (P1 step 7)."""
    done = threading.Event()

    def run() -> None:
        fn()
        done.set()

    threading.Thread(target=run, name="after", daemon=True).start()
    return done.wait(bound)


def _throw_soon(ident: int, exc: BaseException) -> threading.Thread:
    """``_throw_to`` from a helper thread: the throw's STM wake may wait for a lock the test holds."""
    thrower = threading.Thread(target=rr._throw_to, args=(ident, exc), name="thrower", daemon=True)
    thrower.start()
    return thrower


def _blocked_entering_a_with(ident: int) -> bool:
    """Whether thread ``ident`` sits in the acquire of a ``with`` statement's entry.

    That is ``threading.Condition.__enter__`` (the Python frame around a bare
    lock's C acquire) or ``MaskedLock.__enter__`` (around its interruptible
    acquire, one frame down). Blocked in the ``finally`` of
    ``Condition.wait`` instead, a thread's frames are ``wait`` or
    ``_acquire_restore``.
    """
    frame = sys._current_frames().get(ident)
    for _ in range(2):
        if frame is None:
            return False
        code = frame.f_code
        if code.co_name == "__enter__" and code.co_filename.endswith(
            ("threading.py", "resource_registry.py")
        ):
            return True
        frame = frame.f_back
    return False


# ---------------------------------------------------------------------------
# Row 5: the logging handlers' I/O lock (D4 (a))
# ---------------------------------------------------------------------------


@pytest.fixture
def our_handlers(tmp_path: Path) -> Iterator[list[logging.Handler]]:
    """``configure_logging`` 's stderr and error-file handlers; the root logger is restored after."""
    root = logging.getLogger()
    saved, level = root.handlers[:], root.level
    try:
        configure_logging(level=logging.INFO, fmt="text", error_log_path=str(tmp_path / "err.log"))
        handlers = root.handlers[:]
        handlers[0].setStream(io.StringIO())  # type: ignore[attr-defined]
        yield handlers
    finally:
        for handler in root.handlers:
            if handler not in saved:
                if not _takes_within(handler.lock, 0.2):
                    # Owned by a dead thread (the failure under test): a fresh lock, so
                    # that this close and logging.shutdown() at exit do not hang.
                    handler.createLock()
                handler.close()
        root.handlers[:] = saved
        root.setLevel(level)


def _log_error() -> None:
    logging.getLogger("vibe.test.m7712f").error("a line both handlers write")


def _acquire_and_release(handler: logging.Handler) -> Callable[[], None]:
    def run() -> None:
        handler.acquire()
        try:
            pass
        finally:
            handler.release()

    return run


@pytest.mark.parametrize("which", ["stderr", "error file"])
@pytest.mark.parametrize("entry", ["handle", "acquire"])
def test_a_throw_to_a_logger_blocked_on_the_handler_lock_leaves_it_free(
    our_handlers: list[logging.Handler], which: str, entry: str
) -> None:
    """P1 on a handler's I/O lock through ``Handler.handle`` (a log line) and ``Handler.acquire``.

    Haskell: trace output goes through GHC ``Handle`` operations, whose
    ``withHandle_`` takes and puts the handle's ``MVar`` under ``mask``
    (``withMVar``), so a ``throwTo`` cannot leave a ``Handle`` locked. Survey
    row 5: the bare ``RLock`` was left owned by a dead thread, and every later
    log line through the handler, ``logging.shutdown()`` included, blocked.
    """
    handler = our_handlers[0 if which == "stderr" else 1]
    holder = _Holder(handler.lock)
    fn = _log_error if entry == "handle" else _acquire_and_release(handler)
    target = _Target(fn, "logging thread")
    time.sleep(0.05)  # the target is blocked in the lock's acquire
    rr._throw_to(target.ident, AsyncCancelled())
    time.sleep(0.02)
    holder.let_go()
    target.thread.join(2)
    assert isinstance(target.error, AsyncCancelled)
    assert _takes_within(handler.lock, 1.0), (
        "the handler's lock was left held by the cancelled thread"
    )
    assert _finishes_within(_log_error, 1.0), "a later log line blocked"
    assert _finishes_within(handler.flush, 1.0), "the handler's flush (logging.shutdown) blocked"


def test_a_log_line_in_a_masked_section_waits_for_the_lock_and_never_raises_the_deferred_throw(
    our_handlers: list[logging.Handler],
) -> None:
    """A masked caller's log line waits for a busy handler and returns; the throw comes at the unmask.

    The handler lock's wait is not interruptible (vibe-only, unlike
    ``MaskedLock`` 's ``with``), so a log line in a release cannot raise a
    deferred throw and cut the release short. Haskell: ``uninterruptibleMask_``
    around a short critical wait; the throw is delivered as the mask ends
    (GHC base ``mask``).
    """
    handler = our_handlers[0]
    logged = threading.Event()

    def masked_logger() -> None:
        with masked():
            _log_error()
            logged.set()

    holder = _Holder(handler.lock)
    target = _Target(masked_logger, "masked logger")
    time.sleep(0.05)  # the target is blocked in the lock's acquire, masked
    rr._throw_to(target.ident, AsyncCancelled())
    time.sleep(0.1)  # longer than an interruptible wait's poll slice
    assert not logged.is_set()
    holder.let_go()
    target.thread.join(2)
    assert logged.is_set(), "the log line raised the deferred throw inside the masked section"
    assert isinstance(target.error, AsyncCancelled)
    assert _takes_within(handler.lock, 1.0)


def test_our_handlers_lock_is_reentrant_and_survives_a_fork_reinit(
    our_handlers: list[logging.Handler],
) -> None:
    """``setStream`` and ``close`` call ``flush`` with the lock held; ``os.fork`` re-inits it.

    Haskell: a ``Handle`` 's lock is not re-entrant, but ``hFlush`` inside
    ``withHandle_`` works on the handle it already holds; the re-entrant lock
    is CPython ``logging`` 's own contract (``Handler.createLock``).
    """
    for handler in our_handlers:
        with handler.lock:
            handler.acquire()
            handler.release()
            handler.flush()
        handler._at_fork_reinit()  # type: ignore[attr-defined]
        assert _takes_within(handler.lock, 1.0)


# ---------------------------------------------------------------------------
# Row 21: legacy_cbor's deep-stack retry
# ---------------------------------------------------------------------------


def _bare(lock: Any) -> Any:
    return getattr(lock, "_lock", lock)


def test_a_throw_to_a_deep_encode_blocked_on_its_lock_leaves_it_free() -> None:
    """P1 on ``_deep_stack_lock`` through the real ``_dumps_on_deep_stack``.

    Haskell: ``withMVarMasked`` (GHC base): the take is interruptible while it
    waits and ends without the ``MVar``; GHC grows a thread's stack on the
    heap, so there is no process-wide stack setting to guard. Survey row 21:
    the bare ``Lock`` was left held, so every later deep encode, on any N2C or
    N2N worker, blocked.
    """
    lock = legacy_cbor._deep_stack_lock
    stack = threading.stack_size()
    holder = _Holder(lock)
    target = _Target(lambda: legacy_cbor._dumps_on_deep_stack([1, 2]), "deep encoder")
    time.sleep(0.05)  # the target is blocked in the lock's acquire
    rr._throw_to(target.ident, AsyncCancelled())
    time.sleep(0.02)
    holder.let_go()
    target.thread.join(2)
    free = _takes_within(lock, 1.0)
    if not free and _bare(lock).locked():
        _bare(lock).release()  # a plain Lock: freed so that later tests are not wedged
    assert isinstance(target.error, AsyncCancelled)
    assert free, "the deep-stack lock was left held by the cancelled encoder"
    assert threading.stack_size() == stack
    assert legacy_cbor._dumps_on_deep_stack([1, 2]) == legacy_cbor.dumps([1, 2])


def test_a_throw_between_the_stack_size_set_and_its_try_still_restores_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A throw that lands just after ``stack_size(256 MB)`` returns: the setting is restored.

    The throw is made to land there: ``threading.stack_size`` is wrapped so
    that, once it has set the deep stack, a helper thread throws to the
    encoder and is joined, and the throw lands in that join, before the
    ``try`` whose ``finally`` restores the size. Haskell: ``mask_`` around a
    set-and-restore (GHC base ``bracket_``); GHC has no process-wide stack
    size. Survey row 21: unmasked, every thread started afterwards got a
    256 MB stack.
    """
    real = threading.stack_size
    before = real()
    thrown: list[bool] = []

    def stack_size(*size: int) -> int:
        previous = real(*size)
        if size == (legacy_cbor.DEEP_ENCODE_STACK_SIZE,) and not thrown:
            thrown.append(True)
            _throw_soon(threading.get_ident(), AsyncCancelled()).join(2)
        return previous

    monkeypatch.setattr(threading, "stack_size", stack_size)
    target = _Target(lambda: legacy_cbor._dumps_on_deep_stack([3]), "deep encoder")
    target.thread.join(2)
    after = real()
    real(before)  # put it back whatever happened, before asserting
    monkeypatch.undo()
    assert thrown
    assert isinstance(target.error, AsyncCancelled)
    assert after == before, f"the process-wide stack size was left at {after} (was {before})"
    assert _takes_within(legacy_cbor._deep_stack_lock, 1.0)


# ---------------------------------------------------------------------------
# Row 22: lazy first imports on worker threads
# ---------------------------------------------------------------------------

#: The worker paths of row 22: the mempool, the local state query and the
#: other N2C servers, the ledger rules and the Plutus evaluation.
_WORKER_ROOTS = (
    "vibe.cardano.mempool",
    "vibe.cardano.ledger.api.mempool",
    "vibe.cardano.ledger.api.state_query",
    "vibe.cardano.ledger.api.query_codec",
    "vibe.cardano.consensus.miniprotocol",
    "vibe.cardano.node.inbound_server",
    "vibe.cardano.consensus.shelley.mempool",
    "vibe.cardano.ledger.core.plutus",
    "vibe.cardano.ledger.eras.alonzo.plutus",
    "vibe.cardano.ledger.eras.shelley.rules",
    "vibe.cardano.ledger.eras.alonzo.rules",
    "vibe.cardano.ledger.eras.babbage.rules",
    "vibe.cardano.ledger.eras.conway.rules",
)
#: Not on a node path: the sqlite LedgerDB flavor (not selectable, D6), test
#: helpers and Mithril.
_LEFT_OUT = (
    "vibe.cardano.testing",
    "vibe.cardano.storage.ledger_db.v2.sqlite",
    "vibe.cardano.sync",
)


def _package_root() -> Path:
    spec = importlib.util.find_spec("vibe.cardano")
    assert spec is not None and spec.origin is not None
    return Path(spec.origin).parent


def _source(root: Path, module: str) -> Path | None:
    path = root.joinpath(*module.split(".")[2:])
    if (path / "__init__.py").exists():
        return path / "__init__.py"
    if path.with_suffix(".py").exists():
        return path.with_suffix(".py")
    return None


def _is_type_checking(node: ast.If) -> bool:
    """Whether ``node`` is ``if TYPE_CHECKING:`` (its body never runs)."""
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _imports(root: Path, module: str) -> set[str]:
    """The non-stdlib modules ``module`` imports (``from a import b``: ``a.b`` too).

    At its top level and inside its functions alike, but not in an ``if
    TYPE_CHECKING:`` body. The top-level imports are followed too: a module
    the worker paths load at top level can itself import lazily (the LSQ
    codec loads ``consensus.ledger.query`` at its top level, whose
    ``answer_query`` imports ``query_answer`` inside the function).
    """
    source = _source(root, module)
    if source is None:
        return set()
    package = module if source.name == "__init__.py" else module.rpartition(".")[0]
    found: set[str] = set()
    todo: list[ast.AST] = [ast.parse(source.read_text())]
    while todo:
        node = todo.pop()
        if isinstance(node, ast.If) and _is_type_checking(node):
            todo.extend(node.orelse)
            continue
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                base = ".".join(
                    parts[: len(parts) - (node.level - 1)] + ([node.module] if node.module else [])
                )
            else:
                base = node.module or ""
            found.add(base)
            for alias in node.names:
                sub = f"{base}.{alias.name}"
                if sub.startswith("vibe.cardano.") and _source(root, sub) is not None:
                    found.add(sub)
        todo.extend(ast.iter_child_nodes(node))
    return {m for m in found if m and m.split(".")[0] not in sys.stdlib_module_names}


def _lazy_closure() -> set[str]:
    """Every module reached from :data:`_WORKER_ROOTS` through imports, top-level or not, transitively."""
    root = _package_root()
    todo: list[str] = []
    for name in _WORKER_ROOTS:
        todo.append(name)
        source = _source(root, name)
        if source is not None and source.name == "__init__.py":
            for path in sorted(source.parent.rglob("*.py")):
                parts = path.relative_to(root.parent.parent).with_suffix("").parts
                todo.append(".".join(parts).removesuffix(".__init__"))
    seen: set[str] = set()
    while todo:
        module = todo.pop()
        if module in seen or module.startswith(_LEFT_OUT):
            continue
        seen.add(module)
        if module.startswith("vibe.cardano."):
            todo.extend(_imports(root, module))
    return seen


def test_preimport_loads_every_module_the_worker_paths_import_lazily() -> None:
    """After ``_preimport_modules`` no worker-path module is left for a first import on a worker.

    A first import takes the import system's per-module lock and runs the
    module's top level under it; a cancel that lands there can leave the lock
    held, and the next importer deadlocks. Haskell has no counterpart: GHC
    links and initialises every module before ``main`` runs. Survey row 22:
    the pre-import list did not cover the mempool, LSQ, ledger-rule or Plutus
    modules. Run in a fresh interpreter, since this process has imported
    whatever other tests needed.
    """
    closure = _lazy_closure()
    # The closure is not vacuous: it reaches the LSQ server and the Plutus evaluator,
    # and, through a top-level import (the LSQ codec's consensus.ledger.query), the
    # query answering that answer_query imports inside the function.
    assert "vibe.cardano.consensus.miniprotocol.local_state_query.server" in closure
    assert "vibe.cardano.ledger.core.plutus.evaluate" in closure
    assert "vibe.cardano.consensus.hardfork.combinator.query_answer" in closure
    program = (
        "import json, sys\n"
        "from vibe.cardano.node import run\n"
        "run._preimport_modules()\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, timeout=60, check=True
    )
    loaded = set(json.loads(out.stdout.splitlines()[-1]))
    missing = sorted(closure - loaded)
    assert not missing, f"{len(missing)} modules are left to a lazy import on a worker: {missing}"


# ---------------------------------------------------------------------------
# Row 23: the main thread's waits (the BlockchainTime hand-over, NodeThreads.stop)
# ---------------------------------------------------------------------------


def _config() -> NodeConfig:
    start = SystemStart(datetime(2022, 6, 1, tzinfo=UTC))
    block = SimpleNamespace(get_system_start=lambda: start)
    return NodeConfig(
        network_magic=42,
        system_start=datetime(2000, 1, 1, tzinfo=UTC),
        cardano_protocol_params=None,
        protocol_info=SimpleNamespace(pinfo_config=SimpleNamespace(block=block, ledger=object())),
    )


class _ChainDb:
    def get_current_ledger(self) -> Any:
        return SimpleNamespace(ledger_state=object())


def _thread_named(name: str) -> threading.Thread | None:
    return next((t for t in threading.enumerate() if t.name == name), None)


def _ends_within(name: str, bound: float) -> bool:
    deadline = time.monotonic() + bound
    while time.monotonic() < deadline:
        thread = _thread_named(name)
        if thread is None or not thread.is_alive():
            return True
        time.sleep(0.005)
    return False


class _EntryGate:
    """A trace hook that pauses its thread as it calls ``__enter__`` on a chosen lock.

    Installed with ``sys.settrace`` in the waiting thread itself. Once
    :meth:`arm` names the lock, the next ``__enter__`` call on it (the
    ``Condition`` 's, or the ``MaskedLock`` 's or its ``masked()`` section's
    Python ``__enter__``: each wraps the same bare ``_lock``) waits at
    its ``call`` event, before any of its code runs, until :meth:`proceed`:
    the test takes the lock meanwhile, so the waiter then blocks in that
    entry's acquire, the window P1 needs.
    """

    def __init__(self) -> None:
        self._lock: Any = None
        self.at_entry = threading.Event()
        self._go = threading.Event()

    def trace(self, frame: Any, event: str, _arg: Any) -> None:
        if (
            event == "call"
            and self._lock is not None
            and not self.at_entry.is_set()
            and frame.f_code.co_name == "__enter__"
            and getattr(frame.f_locals.get("self"), "_lock", None) is self._lock._lock
        ):
            self.at_entry.set()
            self._go.wait(2)

    def arm(self, lock: Any) -> None:
        self._lock = lock
        assert self.at_entry.wait(2), "the waiter never entered its wait's lock"

    def proceed(self) -> None:
        self._go.set()


def test_a_throw_to_the_main_thread_entering_the_hand_over_wait_leaves_the_slot_thread_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 on the lock the main thread takes as it enters its wait for the ``BlockchainTime``.

    That lock was the hand-over ``Future`` 's ``Condition`` before M7.7.12f;
    since, the wait is a ``timeout`` over an STM ``retry``, whose first lock
    is the timer's (``register_delay``, a ``MaskedCondition``). The main
    thread waits in slices of ``_MAIN_WAIT_SLICE_S`` (2 ms here), entering
    the lock each time; a trace hook pauses it at one entry while the test
    takes the lock (:class:`_EntryGate`). Then the slot loop's thread hands
    over and must end at shutdown. Haskell: the main
    thread runs ``hardForkBlockchainTime`` itself (Node.hs:547-563 at
    88ae3dbc), and an ``Async`` 's result ``TMVar`` is read with STM. Survey
    row 23: a throw that landed in the ``Future`` 's ``__enter__`` left its
    lock owned by the main thread, and ``set_result`` blocked for good.
    """
    go = threading.Event()

    async def fake(_args: Any) -> Any:
        while not go.is_set():
            await asyncio.sleep(0.005)
        return object()

    futures: list[concurrent.futures.Future[Any]] = []
    waiter: list[int] = []
    real_future = concurrent.futures.Future

    class _Recorded(real_future):  # type: ignore[valid-type, misc]
        def __init__(self) -> None:
            super().__init__()
            if waiter and threading.get_ident() == waiter[0]:
                futures.append(self)

    monkeypatch.setattr(bt, "hard_fork_blockchain_time", fake)
    monkeypatch.setattr(node_run, "_MAIN_WAIT_SLICE_S", 0.002)
    monkeypatch.setattr(concurrent.futures, "Future", _Recorded)
    outcome: list[BaseException | None] = []
    with with_registry() as reg:
        threads = node_run.NodeThreads(reg)

        gate = _EntryGate()

        def main_stand_in() -> None:
            waiter.append(threading.get_ident())
            sys.settrace(gate.trace)
            try:
                node_run._start_blockchain_time(_config(), _ChainDb(), threads)
                outcome.append(None)
            except BaseException as exc:  # noqa: BLE001 - the thrown cancel is what we expect
                outcome.append(exc)
            finally:
                sys.settrace(None)

        reg.fork_thread("main stand-in", main_stand_in)
        deadline = time.monotonic() + 2
        while not (waiter and _thread_named("hardForkBlockchainTime")):
            assert time.monotonic() < deadline
            time.sleep(0.005)
        time.sleep(0.02)  # the wait loop runs
        lock = futures[0]._condition if futures else timer._lock
        gate.arm(lock)  # the main stand-in is paused entering it
        holder = _Holder(lock)
        gate.proceed()
        deadline = time.monotonic() + 1
        while not _blocked_entering_a_with(waiter[0]):
            assert time.monotonic() < deadline, "the waiter never blocked entering its wait's lock"
            time.sleep(0.001)
        thrower = _throw_soon(waiter[0], AsyncCancelled())
        time.sleep(0.02)
        holder.let_go()
        thrower.join(2)
        deadline = time.monotonic() + 1
        while not outcome and time.monotonic() < deadline:
            time.sleep(0.005)
        go.set()
        time.sleep(0.05)  # the slot loop's thread hands over
        threads.shutdown.set()
        ended = _ends_within("hardForkBlockchainTime", 1.0)
        assert outcome and isinstance(outcome[0], AsyncCancelled), outcome
        assert ended, "the slot loop's thread could not hand over: the wait's lock was left held"
        # P1 step 6: the lock the throw hit (the timer's, since M7.7.12f) is free, so
        # every later register_delay and timeout in the process still works.
        assert _takes_within(lock, 1.0), "the wait's lock was left held by the main thread"


def test_a_throw_to_the_main_thread_entering_the_stop_wait_leaves_the_threads_free_to_end() -> (
    None
):
    """P1 on the lock ``NodeThreads.stop`` takes as it starts to wait for the node's threads.

    Before M7.7.12f that lock was the first thread's ``stopped`` ``Event`` 's;
    since, the wait is an STM ``retry`` on the threads' ``TVar`` s, and the
    lock it takes first is the STM commit lock (``wake_retrying``), masked.
    The lock is held before ``stop`` starts, so the main thread blocks
    entering it. Haskell: an ``Async`` 's result ``TMVar`` is filled under
    ``mask`` and read with STM (``waitCatch``). Survey row 23: a throw that
    landed after the ``Event`` 's acquire left it held, and the thread's own
    ``set`` blocked for good, past the registry's cancel.
    """
    with with_registry() as reg:
        threads = node_run.NodeThreads(reg)
        go = threading.Event()
        threads.fork_linked_thread("m7712f worker", lambda: go.wait(5))
        first = threads._stopped[0]
        lock = first._cond if isinstance(first, threading.Event) else stm._retry_cond
        holder = _Holder(lock)
        outcome: list[BaseException | None] = []
        waiter: list[int] = []

        def main_stand_in() -> None:
            waiter.append(threading.get_ident())
            try:
                threads.stop(5.0)
                outcome.append(None)
            except BaseException as exc:  # noqa: BLE001 - the thrown cancel is what we expect
                outcome.append(exc)

        reg.fork_thread("main stand-in", main_stand_in)
        deadline = time.monotonic() + 1
        while not (waiter and _blocked_entering_a_with(waiter[0])):
            assert time.monotonic() < deadline, "stop never blocked entering its wait's lock"
            time.sleep(0.001)
        thrower = _throw_soon(waiter[0], AsyncCancelled())
        time.sleep(0.02)
        holder.let_go()
        thrower.join(2)
        deadline = time.monotonic() + 1
        while not outcome and time.monotonic() < deadline:
            time.sleep(0.005)
        go.set()
        ended = _ends_within("m7712f worker", 1.0)
        if not ended and isinstance(first, threading.Event) and first._cond._lock.locked():
            first._cond._lock.release()  # a plain Lock: freed so that the registry can close
        assert outcome and isinstance(outcome[0], AsyncCancelled), outcome
        assert ended, "the thread could not record its end: the stop wait's lock was left held"


def test_stop_returns_once_every_thread_has_ended_and_waits_no_longer_than_the_grace() -> None:
    """``NodeThreads.stop`` 's STM wait: early when the threads end, bounded by the grace otherwise.

    Haskell: ``timeout grace (atomically (mapM_ waitSTM threads))`` (io-classes
    ``timeout``, ``MonadAsync.waitSTM``); the grace itself is vibe-only.
    """
    with with_registry() as reg:
        threads = node_run.NodeThreads(reg)
        threads.fork_linked_thread("m7712f quick", lambda: threads.shutdown.wait(5))
        t0 = time.monotonic()
        threads.stop(5.0)
        assert time.monotonic() - t0 < 1.0
        stuck = threading.Event()
        threads.fork_linked_thread("m7712f stuck", lambda: stuck.wait(5))
        t0 = time.monotonic()
        threads.stop(0.2)
        assert 0.15 < time.monotonic() - t0 < 1.0
        stuck.set()
