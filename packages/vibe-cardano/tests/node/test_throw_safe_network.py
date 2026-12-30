"""Throw-safe network locks and waits (M7.7.12f lane S7: survey rows 3, 7, 9, 16 and 17).

Haskell: GHC base ``mask``, ``bracket``, ``withMVar`` and ``throwTo`` (not
vendored): a ``throwTo`` to a thread is delivered only where it is unmasked or
blocked interruptibly, so no lock's acquire and release can be cut apart, and
an exception handler runs masked. The network sites this file covers keep
their state in ``StrictTVar`` s in ouroboros-network f4bf3dd0 (the control
message variables, ``ControlMessage.hs:27-55``; the fetch request variable,
``BlockFetch/ClientState.hs:760-792``), record a mini-protocol's result from a
masked job handler (``Control/Concurrent/JobPool.hs:117-163``), stop a mux
with one ``atomically`` (``Network/Mux.hs:195-197``), and build codecs as pure
values (``defaultCodecs``, ouroboros-consensus 88ae3dbc NTN:434-544).

CPython raises an asynchronous exception at the eval-breaker check that ends
a call, so a throw pending while a thread blocks in a bare lock's C acquire
lands right after the acquire returns, before the ``with`` body, and
``__exit__`` never runs. Pattern P1 of the survey forces exactly that: hold
the site's real lock, let the target block in the real code path's acquire,
throw, release, then check that the lock can still be taken. Every test here
is deterministic, uses the real module code, and ends within about a second;
a test that finds a lock leaked frees it so that a failure cannot spill into
the tests after it.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from vibe.cardano.network.blockfetch_client_state import TFetchRequestVar
from vibe.cardano.network.chainsync_client import ControlMessage
from vibe.cardano.network.control_message import ControlMessageVar
from vibe.cardano.node import n2n_apps
from vibe.core.resource_registry import AsyncCancelled, thread_id, with_registry

pytestmark = pytest.mark.unit


class _Holder:
    """A plain thread that holds ``lock`` (a ``with`` context) until let go."""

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


def _takes_within(lock: Any, bound: float) -> bool:
    """Whether a fresh thread can take ``lock`` (``with``) within ``bound`` seconds (P1 step 6)."""
    took = threading.Event()

    def take() -> None:
        with lock:
            took.set()

    threading.Thread(target=take, name="fresh", daemon=True).start()
    return took.wait(bound)


def _free_leaked(lock: Any) -> None:
    """Release a lock a dead thread left held (a bare lock, or a ``MaskedLock``'s inner one)."""
    inner = getattr(lock, "_lock", lock)
    if isinstance(inner, type(threading.Lock())) and inner.locked():
        inner.release()


class _Registered:
    """``fn`` on a thread of its own registry, as the node's app threads run.

    The throw goes through the thread's :class:`~vibe.core.resource_registry.ThreadId`,
    so a throw after the thread has ended reaches nobody (M7.7.12f core-A).
    """

    def __init__(self, fn: Callable[[], Any], label: str) -> None:
        self.error: BaseException | None = None
        self.ended = threading.Event()
        self._started = threading.Event()
        self._go = threading.Event()
        self._registry = with_registry()
        reg = self._registry.__enter__()

        def body() -> None:
            self._started.set()
            try:
                fn()
            except BaseException as exc:  # noqa: BLE001 - the thrown cancel is what we expect
                self.error = exc
            finally:
                self.ended.set()

        self.thread = reg.fork_thread(label, body)
        self.handle = thread_id(self.thread)
        assert self._started.wait(2)

    def throw(self, exc: BaseException) -> None:
        self.handle.throw_to(exc)

    def close(self) -> None:
        self.ended.wait(2)
        self._registry.__exit__(None, None, None)


def _p1(lock: Any, target: Callable[[], Any], label: str) -> tuple[_Registered, bool]:
    """Survey pattern P1 on ``lock``: hold it, block ``target`` in it, throw, release.

    Returns the target and whether a fresh thread could take the lock after.
    """
    holder = _Holder(lock)
    t = _Registered(target, label)
    time.sleep(0.05)  # the target is blocked in the lock's acquire
    t.throw(AsyncCancelled())
    time.sleep(0.02)
    holder.let_go()
    assert t.ended.wait(2), "the target never ended"
    free = _takes_within(lock, 1.0)
    if not free:
        _free_leaked(lock)
    t.close()
    return t, free


# ---------------------------------------------------------------------------
# Row 3: the codec registration locks
# ---------------------------------------------------------------------------


@pytest.fixture
def registered() -> Iterator[None]:
    """The strict decoders registered, as the node registers them at start (run.py)."""
    n2n_apps._cardano_codecs(None)
    yield


@pytest.mark.usefixtures("registered")
def test_an_apps_codecs_take_no_lock_once_the_decoders_are_registered() -> None:
    """Building an app's codecs does not wait on the registration lock once all is registered.

    Haskell: ``defaultCodecs`` (NTN:434-544) builds pure codec values, so an
    app's start never blocks on, or holds, anything there. Survey row 3: the
    bare lock was taken at every chain-sync and block-fetch app's start,
    before its bracket, so a cancel landing right after the acquire left it
    held (150 of 200 trials) and no later app on any connection started.
    """
    lock = n2n_apps._CODEC_REGISTRATION_LOCK
    holder = _Holder(lock)
    try:
        t = _Registered(lambda: n2n_apps._cardano_codecs(None), "ChainSyncClient codecs")
        finished = t.ended.wait(0.5)
    finally:
        holder.let_go()
    t.close()
    assert t.error is None
    assert finished, "the app's codecs waited on the registration lock"


def test_a_throw_to_an_app_registering_its_codecs_leaves_the_lock_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 on ``_CODEC_REGISTRATION_LOCK`` through the real ``_cardano_codecs`` slow path.

    Haskell: ``withMVarMasked`` (GHC base): the acquire is interruptible and
    nothing after it can be cut off from the release. The slow path runs
    when something is still unregistered; the check is forced to say so here
    so that the real lock is taken.
    """
    from vibe.cardano.ledger.eras import block

    monkeypatch.setattr(block, "decoders_registered", lambda: False, raising=False)
    lock = n2n_apps._CODEC_REGISTRATION_LOCK
    t, free = _p1(lock, lambda: n2n_apps._cardano_codecs(None), "ChainSyncClient codecs")
    assert isinstance(t.error, AsyncCancelled)
    assert free, "the codec registration lock was left held by the cancelled app"


def test_a_throw_to_a_header_registration_leaves_its_lock_free() -> None:
    """P1 on ``_HEADER_REGISTRATION_LOCK`` through the real ``register_header_decoders``.

    Haskell: ``withMVarMasked`` (GHC base); the header codec itself is pure
    (``Shelley/Ledger/Block.hs:347-357``). The lock is taken on every call,
    registered or not.
    """
    from vibe.cardano.ledger.eras import block

    t, free = _p1(
        block._HEADER_REGISTRATION_LOCK, block.register_header_decoders, "header decoders"
    )
    assert isinstance(t.error, AsyncCancelled)
    assert free, "the header registration lock was left held by the cancelled caller"


# ---------------------------------------------------------------------------
# Row 7: ControlMessageVar's watcher lock
# ---------------------------------------------------------------------------


def test_a_throw_to_a_control_message_write_leaves_the_watcher_lock_free() -> None:
    """P1 on ``ControlMessageVar._lock`` through the real ``write`` (its ``_notify``).

    Haskell: the control message is a ``StrictTVar`` written with
    ``atomically`` (``PeerStateActions.hs:968-969, 1057-1060``): nothing a
    ``throwTo`` can leave half done. Survey row 7: the connection's thread
    writes ``Terminate`` unmasked, and a cancel landing after the bare
    acquire left the lock held (4 of 200), so the peer's apps hung in a
    masked ``watch``.
    """
    var = ControlMessageVar()
    t, free = _p1(var._lock, lambda: var.write(ControlMessage.TERMINATE), "Connection")
    assert isinstance(t.error, AsyncCancelled)
    assert free, "the control message's watcher lock was left held by the cancelled writer"
    assert var() is ControlMessage.TERMINATE  # the write committed before the wake-up
    # A watcher still registers and is woken afterwards.
    loop = asyncio.new_event_loop()
    try:
        event = asyncio.Event()
        with var.watch(loop, event):
            var.write(ControlMessage.CONTINUE)
            loop.run_until_complete(asyncio.wait_for(event.wait(), 1))
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# Row 17: TFetchRequestVar's waiter lock
# ---------------------------------------------------------------------------


def test_a_throw_to_a_fetch_request_notify_leaves_the_waiter_lock_free() -> None:
    """P1 on ``TFetchRequestVar._lock`` through the real ``notify``.

    Haskell: ``TFetchRequestVar`` is a ``TMergeVar`` of ``StrictTVar`` s
    (``BlockFetch/ClientState.hs:760-792``): writing it is one ``atomically``.
    Survey row 17: the decision thread's notify runs unmasked, and a bare lock
    left held there blocked the client's next ``waiter`` for good.
    """
    var = TFetchRequestVar()
    t, free = _p1(var._lock, var.notify, "blockFetchLogic")
    assert isinstance(t.error, AsyncCancelled)
    assert free, "the fetch request's waiter lock was left held by the cancelled notify"
