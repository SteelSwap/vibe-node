"""The fetch-client registry's handshake: a transcription of ``unit_bracketSyncWithFetchClient``.

Haskell: ``unit_bracketSyncWithFetchClient`` and its ``testSkeleton``
(ouroboros-network f4bf3dd0,
``ouroboros-network/tests/lib/Test/Ouroboros/Network/BlockFetch.hs:676-912``),
over ``bracketFetchClient``, ``bracketSyncWithFetchClient``
(``ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientRegistry.hs:75-257``)
and ``bracketKeepAliveClient``
(``ouroboros-network/lib/Ouroboros/Network/KeepAlive/Registry.hs:43-96``).

``testSkeleton`` runs a keep-alive client, a fetch client and a chain-sync
client for one peer, each in its own thread, each wrapped by the step's
``with*TestAction`` (a delay before the bracket, and the body's delay or
exception), plus a ``logic`` watcher that fails if a peer has a candidate
chain (the chain-sync client's ``bracket_``) without a fetch-client status.
It waits for the fetch or the sync thread to finish, gives the watcher 0.1 s,
collects all three, and fails on a state leak (any registry map not empty).
Each step checks Haskell's result class (A to E below).

IOSim's virtual time is real time here. Each step scales Haskell's delays
by its own factor, with ``deactivateTimeout`` (300 s) and
``onExceptionTimeout`` (1 s) scaled alike, so that every ordering the step
depends on keeps a margin of at least 50 ms and no step runs longer than a
few seconds. Delays sleep in slices of at most 10 ms, so a ``throwTo``
lands within 10 ms (``docs/specs/gaps/networking.md``, "the fetch-client
registry's ``throwTo`` is delayed by a blocking C call in the target
thread"). The two deadlock steps end in IOSim's ``FailureDeadlock``; here the
blocked brackets must still be blocked after a bound, and are then torn
down with ``AsyncCancelled``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest

from vibe.cardano.network import blockfetch_client_state
from vibe.cardano.network.blockfetch_client_registry import (
    DEACTIVATE_TIMEOUT,
    ON_EXCEPTION_TIMEOUT,
    bracket_fetch_client,
    bracket_sync_with_fetch_client,
    new_fetch_client_registry,
    read_fetch_clients_state_vars,
    read_fetch_clients_status,
    set_fetch_client_context,
)
from vibe.cardano.network.blockfetch_client_state import (
    PEER_FETCH_STATUS_SHUTDOWN,
    FetchClientPolicy,
    IsIdle,
    PeerFetchStatusReady,
)
from vibe.cardano.network.keepalive_registry import (
    ThreadHandle,
    bracket_keep_alive_client,
    new_keep_alive_registry,
)
from vibe.core import resource_registry as rr
from vibe.core.resource_registry import AsyncCancelled, general_bracket, thread_id
from vibe.core.stm import BLOCKING, TVar, atomically, check

pytestmark = pytest.mark.unit

PEER = "thepeer"


@pytest.fixture(autouse=True)
def _assertions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the registry's compiled-out ``assert`` s, as Haskell's test build does."""
    monkeypatch.setattr(blockfetch_client_state, "ASSERTIONS", True)


def _read(var: TVar) -> Any:
    return atomically(lambda tx: tx.read(var))


def delay(seconds: float) -> None:
    """``threadDelay``, in slices of at most 10 ms so a ``throwTo`` lands promptly."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        time.sleep(min(0.01, left))


def dummy_policy(_tx: Any) -> FetchClientPolicy[Any, Any, Any]:
    """``dummyPolicy`` (BlockFetch.hs:790-800)."""

    async def add_fetched_block(_p: Any, _b: Any) -> None:
        return None

    return FetchClientPolicy(
        block_fetch_size=lambda _h: 1024,
        block_matches_header=lambda _h, b: b,
        add_fetched_block=add_fetched_block,
        header_forge_utc_time=lambda _h: datetime(2000, 1, 1, tzinfo=UTC),
    )


@dataclass(frozen=True)
class W:
    """One ``with*TestAction``: ``threadDelay pre >> action (threadDelay body [>> throw])``.

    ``call=False`` is ``\\_action -> threadDelay pre``: the bracket never runs.
    Times are Haskell's seconds, multiplied by the step's scale.
    """

    pre: float = 0.0
    body: float = 0.0
    throw: bool = False
    call: bool = True

    def run(self, scale: float, bracket: Callable[[Callable[[], None]], Any]) -> Any:
        if self.pre:
            delay(self.pre * scale)
        if not self.call:
            return None

        def body() -> None:
            delay(self.body * scale)
            if self.throw:
                raise AsyncCancelled()  # throwIO AsyncCancelled

        return bracket(body)


class _Async:
    """``async``/``waitCatch``: a thread with its ``Either SomeException a`` result."""

    def __init__(self, label: str, fn: Callable[[], Any]) -> None:
        self.ok: bool | None = None
        self.value: Any = None
        self.ident: int | None = None
        self.done = threading.Event()
        ready = threading.Event()

        def run() -> None:
            self.ident = threading.get_ident()
            ready.set()
            try:
                self.value = fn()
                self.ok = True
            except BaseException as exc:  # AsyncCancelled is a SystemExit
                self.value = exc
                self.ok = False
            finally:
                self.done.set()

        # A thread of vibe.core.resource_registry, as the node's client apps
        # run in (``my_thread_id`` names only those, M7.7.12f core-A).
        self._os_thread = rr._OSThread(label, run)  # noqa: SLF001
        self.thread = self._os_thread._thread  # noqa: SLF001
        self._os_thread.start()
        ready.wait(1)

    def cancel(self) -> None:
        assert self.ident is not None
        ThreadHandle(thread_id(self._os_thread)).throw(AsyncCancelled())

    def wait(self, bound: float) -> None:
        assert self.done.wait(bound), f"{self.thread.name} did not finish"


@dataclass
class Outcome:
    fetch_ok: bool
    sync_ok: bool
    fetch: Any
    sync: Any


def skeleton(
    fetch_w: W,
    sync_w: W,
    keep_w: W,
    scale: float,
    *,
    deadlock: frozenset[str] = frozenset(),
) -> Outcome | None:
    """``testSkeleton`` (BlockFetch.hs:825-912).

    With ``deadlock`` naming threads (``"fetch"``, ``"sync"``), those must
    still be blocked well after every other thread has finished (IOSim's
    ``FailureDeadlock``); they are then torn down, and ``None`` is returned.
    """
    fetch_registry = new_fetch_client_registry()
    keep_alive_registry = new_keep_alive_registry()
    set_fetch_client_context(fetch_registry, lambda _e: None, dummy_policy)
    peer_chains = TVar({})

    def fetch() -> Any:
        return fetch_w.run(
            scale,
            lambda body: bracket_fetch_client(
                fetch_registry,
                keep_alive_registry,
                None,
                PEER,
                lambda _ctx: body(),
                deactivate_timeout=DEACTIVATE_TIMEOUT * scale,
                on_exception_timeout=ON_EXCEPTION_TIMEOUT * scale,
            ),
        )

    def sync() -> Any:
        def with_chain(body: Callable[[], None]) -> Any:
            # bracket_ (insert peer) (delete peer) body (BlockFetch.hs:853-858)
            def insert() -> None:
                atomically(lambda tx: tx.write(peer_chains, {**tx.read(peer_chains), PEER: ()}))

            def delete(_r: Any, _e: Any) -> None:
                atomically(
                    lambda tx: tx.write(
                        peer_chains, {p: v for p, v in tx.read(peer_chains).items() if p != PEER}
                    )
                )

            result, _ = general_bracket(insert, delete, lambda _r: body())
            return result

        return sync_w.run(
            scale,
            lambda body: bracket_sync_with_fetch_client(
                fetch_registry, PEER, lambda: with_chain(body)
            ),
        )

    def keep() -> Any:
        return keep_w.run(
            scale,
            lambda body: bracket_keep_alive_client(keep_alive_registry, PEER, lambda _dq: body()),
        )

    stop_logic = TVar(False)

    def logic() -> None:
        fingerprint: tuple[dict[Any, Any], dict[Any, Any]] = ({}, {})
        while True:

            def stm(tx: Any, fp: Any = fingerprint) -> Any:
                if tx.read(stop_logic):
                    return None
                statuses = read_fetch_clients_status(tx, fetch_registry)
                chains = dict(tx.read(peer_chains))
                new = (statuses, chains)
                check(new != fp)
                return new

            new = atomically(stm, max_retries=BLOCKING)
            if new is None:
                return
            statuses, chains = new
            if not set(chains) <= set(statuses):
                raise AssertionError("detected state mismatch")
            fingerprint = new

    keep_a = _Async("keep-alive", keep)
    fetch_a = _Async("fetch", fetch)
    sync_a = _Async("sync", sync)
    logic_a = _Async("logic", logic)
    try:
        if deadlock:
            threads = {"keep": keep_a, "fetch": fetch_a, "sync": sync_a}
            blocked = [a for name, a in threads.items() if name in deadlock]
            for name, a in threads.items():
                if name not in deadlock:
                    a.wait(30 * scale + 5)
            time.sleep(max(0.5, 3 * scale))
            for a in blocked:
                assert not a.done.is_set(), f"expected {a.thread.name} to stay blocked (deadlock)"
            for a in blocked:
                a.cancel()
                a.wait(5)
            assert logic_a.ok is None, f"logic failed: {logic_a.value!r}"
            return None

        # waitEitherCatchSTM fetchAsync syncAsync, unless the watcher failed.
        deadline = time.monotonic() + 1000 * scale + 10
        while not (fetch_a.done.is_set() or sync_a.done.is_set() or logic_a.done.is_set()):
            assert time.monotonic() < deadline, "neither fetch nor sync finished"
            time.sleep(0.005)
        assert not logic_a.done.is_set(), f"logic failed: {logic_a.value!r}"
        delay(0.1)  # give the logic thread a chance to detect any final problems
        assert not logic_a.done.is_set(), f"logic failed: {logic_a.value!r}"
        fetch_a.wait(1000 * scale + 10)
        sync_a.wait(1000 * scale + 10)
        keep_a.wait(1000 * scale + 10)
        assert not logic_a.done.is_set(), f"logic failed: {logic_a.value!r}"
        # No state leak.
        assert _read(fetch_registry.fetch_registry) == {}
        assert _read(fetch_registry.sync_registry) == {}
        assert _read(keep_alive_registry.dq_registry) == {}
        assert _read(keep_alive_registry.keep_registry) == {}
        assert _read(keep_alive_registry.dying_registry) == frozenset()
        return Outcome(bool(fetch_a.ok), bool(sync_a.ok), fetch_a.value, sync_a.value)
    finally:
        atomically(lambda tx: tx.write(stop_logic, True))
        logic_a.wait(5)


# (step, fetch, sync, keep-alive, scale, expected class) from BlockFetch.hs:679-766.
# A: fetch succeeds. B: fetch fails. C: fetch succeeds, sync fails.
# D: both succeed. E: both fail.
STEPS = [
    ("Starting fetch before sync", W(0.1, 0.2), W(0.2, 0.2), W(0.1, 1.1), 1.0, "A"),
    ("Start and kill fetch before sync", W(0, 3), W(3, call=False), W(0.1, 1.1), 0.5, "B"),
    ("Starting sync before fetch", W(0.2, 0.2), W(0.1, 0.2), W(0.1, 0.5), 1.0, "A"),
    ("Stopping fetch before sync", W(0, 0.1), W(0, 10), W(0.1, 300), 0.01, "D"),
    ("Stopping fetch before sync, sync timeout", W(0, 0.1), W(0, 600), W(0.1, 400), 0.01, "C"),
    ("Stopping fetch before sync, keepalive exits", W(0, 0.1), W(0, 600), W(0.1, 1), 0.1, "E"),
    ("Stopping sync before fetch", W(0, 1.0), W(0, 0.1), W(0, 1.5), 0.5, "D"),
    ("Exception in fetch", W(0, 0.1, throw=True), W(0, 0.2), W(0.1, 0.3), 1.0, "B"),
    ("Exception in sync", W(0, 0.2), W(0, 0.1, throw=True), W(0.1, 0.3), 1.0, "C"),
    ("Exception in keepalive", W(0, 0.2), W(0, 0.2), W(0, 0.1, throw=True), 1.0, "E"),
    ("Keep alive kills fetch", W(0.1, 60), W(0.1, 60), W(0.1, 1.3), 0.5, "E"),
]


@pytest.mark.parametrize(
    ("fetch_w", "sync_w", "keep_w", "scale", "expect"),
    [pytest.param(*s[1:], id=s[0]) for s in STEPS],
)
def test_bracket_sync_with_fetch_client(
    fetch_w: W, sync_w: W, keep_w: W, scale: float, expect: str
) -> None:
    out = skeleton(fetch_w, sync_w, keep_w, scale)
    assert out is not None
    if expect == "A":  # checkResultA
        assert out.fetch_ok, f"unexpected fetch failure {out.fetch!r}"
    elif expect == "B":  # checkResultB
        assert not out.fetch_ok, "unexpected fetch success"
    elif expect == "C":  # checkResultC
        assert out.fetch_ok, f"unexpected fetch failure {out.fetch!r}"
        assert not out.sync_ok, "unexpected sync success"
    elif expect == "D":  # checkResultD
        assert out.fetch_ok, f"unexpected fetch failure {out.fetch!r}"
        assert out.sync_ok, f"unexpected sync failure {out.sync!r}"
    else:  # checkResultE
        assert not out.fetch_ok and not out.sync_ok, "unexpected success"


def test_deadlock_without_keep_alive() -> None:
    """``Deadlock without keep alive`` (BlockFetch.hs:768-775): the fetch client waits for a
    keep-alive registration that never comes; the sync client waits for the fetch client.
    """
    assert (
        skeleton(
            W(0.1, 60), W(0.1, 60), W(3.1, call=False), 0.1, deadlock=frozenset({"fetch", "sync"})
        )
        is None
    )


def test_deadlock_without_fetch() -> None:
    """``Deadlock without fetch`` (BlockFetch.hs:777-784): the sync client waits for a fetch
    client that never starts.
    """
    assert (
        skeleton(W(3, call=False), W(0.1, 60), W(0.1, 1.3), 0.1, deadlock=frozenset({"sync"}))
        is None
    )


# ---------------------------------------------------------------------------
# The registry's smaller pieces (ClientRegistry.hs:259-284)
# ---------------------------------------------------------------------------


def test_set_fetch_client_context_twice_is_an_error() -> None:
    """``setFetchClientContext`` (CR:259-267): ``tryPutTMVar``, then ``error`` on a second call."""
    registry = new_fetch_client_registry()
    set_fetch_client_context(registry, lambda _e: None, dummy_policy)
    with pytest.raises(RuntimeError, match="setFetchClientContext: called more than once"):
        set_fetch_client_context(registry, lambda _e: None, dummy_policy)


def test_fetch_client_waits_for_the_context() -> None:
    """``readTMVar ctxVar`` (CR:107): registration blocks until the context is set."""
    registry = new_fetch_client_registry()
    kar = new_keep_alive_registry()
    entered = threading.Event()
    statuses: list[Any] = []
    seen_ctx: list[Any] = []

    def fetch() -> None:
        def body(ctx: Any) -> None:
            seen_ctx.append(ctx)
            statuses.append(_read(ctx.state_vars.status_var))
            entered.set()

        bracket_fetch_client(registry, kar, None, PEER, body)
        fetch_done.set()

    fetch_done = threading.Event()
    events: list[Any] = []
    keep = _Async(
        "keep", lambda: bracket_keep_alive_client(kar, PEER, lambda _dq: fetch_done.wait(5))
    )
    sync = _Async("sync", lambda: bracket_sync_with_fetch_client(registry, PEER, lambda: None))
    f = _Async("fetch", fetch)
    time.sleep(0.1)
    assert not entered.is_set()
    assert _read(registry.fetch_registry) == {}
    set_fetch_client_context(registry, events.append, dummy_policy)
    for a in (f, sync, keep):
        a.wait(5)
    assert f.ok and sync.ok and keep.ok
    # The sync handshake set the status Ready <empty> IsIdle (CR:137-138).
    assert statuses == [PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)]
    # The context's tracer labels events with the peer (CR:124).
    seen_ctx[0].tracer("event")
    assert events == [blockfetch_client_state.TraceLabelPeer(PEER, "event")]
    assert _read(registry.fetch_registry) == {}


def test_read_fetch_clients_status_and_state_vars() -> None:
    """``readFetchClientsStatus`` / ``readFetchClientsStateVars`` (CR:272-284)."""
    registry = new_fetch_client_registry()
    vars_a = blockfetch_client_state.new_fetch_client_state_vars()
    vars_b = blockfetch_client_state.new_fetch_client_state_vars()
    atomically(lambda tx: tx.write(registry.fetch_registry, {"a": vars_a, "b": vars_b}))
    atomically(lambda tx: tx.write(vars_b.status_var, PEER_FETCH_STATUS_SHUTDOWN))
    assert atomically(lambda tx: read_fetch_clients_status(tx, registry)) == {
        "a": blockfetch_client_state.PEER_FETCH_STATUS_STARTING,
        "b": PEER_FETCH_STATUS_SHUTDOWN,
    }
    assert atomically(lambda tx: read_fetch_clients_state_vars(tx, registry)) == {
        "a": vars_a,
        "b": vars_b,
    }


def test_timeouts_follow_haskell() -> None:
    """``deactivateTimeout = 300`` (Diffusion/Policies.hs:31-32), ``onExceptionTimeout = 1`` (CR:89-90)."""
    assert DEACTIVATE_TIMEOUT == 300.0
    assert ON_EXCEPTION_TIMEOUT == 1.0
