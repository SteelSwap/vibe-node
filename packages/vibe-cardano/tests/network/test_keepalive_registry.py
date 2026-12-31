"""The keep-alive registry against Haskell's ``Ouroboros.Network.KeepAlive.Registry``.

Haskell (ouroboros-network f4bf3dd0, ``vendor/ouroboros-network``):

* ``ouroboros-network/lib/Ouroboros/Network/KeepAlive/Registry.hs`` (R):
  ``bracketKeepAliveClient`` (R:43-96) and ``readPeerGSVs`` (R:101-109).
* the sample update of ``keepAliveClient``
  (``ouroboros-network/lib/Ouroboros/Network/KeepAlive.hs:79-91``) and its
  convergence property ``prop_keepAlive_convergence``
  (``ouroboros-network/tests/lib/Test/Ouroboros/Network/KeepAlive.hs:151-192``).

The registry is shared by threads (each client is one), so the brackets run
in real threads here. The block-fetch side of the handshake is
``test_blockfetch_client_registry.py``.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from vibe.cardano.network.keepalive_registry import (
    add_sample,
    bracket_keep_alive_client,
    my_thread_id,
    new_keep_alive_registry,
    read_peer_gsvs,
)
from vibe.cardano.network.peer_gsv import DEFAULT_GSV, PICO, from_sample
from vibe.core import resource_registry as rr
from vibe.core.resource_registry import AsyncCancelled
from vibe.core.stm import TMVar, atomically, put_tmvar

pytestmark = pytest.mark.unit

S = PICO  # one second in picoseconds


def _read(var: Any) -> Any:
    return atomically(lambda tx: tx.read(var))


def _write(var: Any, value: Any) -> None:
    atomically(lambda tx: tx.write(var, value))


def _until(cond: Any, bound: float = 2.0) -> bool:
    deadline = time.monotonic() + bound
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


class _Runner:
    """``async``: run a function in its own thread and keep its result or exception."""

    def __init__(self, fn: Any) -> None:
        self.result: Any = None
        self.error: BaseException | None = None
        self.ident: int | None = None
        self._started = threading.Event()
        # A thread of vibe.core.resource_registry, as the node's client apps
        # run in (``my_thread_id`` names only those, M7.7.12f core-A).
        self.os_thread = rr._OSThread("runner", lambda: self._run(fn))  # noqa: SLF001
        self.thread = self.os_thread._thread  # noqa: SLF001
        self.os_thread.start()
        self._started.wait(1)

    def _run(self, fn: Any) -> None:
        self.ident = threading.get_ident()
        self._started.set()
        try:
            self.result = fn()
        except BaseException as exc:  # AsyncCancelled is a SystemExit
            self.error = exc

    def join(self, bound: float = 5.0) -> None:
        self.thread.join(bound)
        assert not self.thread.is_alive(), "thread did not finish"


class _RecordingHandle:
    """A fake fetch-client ``ThreadId``: records the ``throwTo`` instead of raising."""

    def __init__(self) -> None:
        self.thrown: list[BaseException] = []

    def throw(self, exc: BaseException) -> None:
        self.thrown.append(exc)


def test_bracket_registers_default_then_removes() -> None:
    """Register inserts ``defaultGSV`` (R:53-62); unregister with no fetch client deletes it (R:68-76)."""
    reg = new_keep_alive_registry()
    seen: list[Any] = []
    out = bracket_keep_alive_client(reg, "p", lambda dq: seen.append(_read(dq)) or "done")
    assert out == "done"
    assert seen == [{"p": DEFAULT_GSV}]
    assert _read(reg.dq_registry) == {}
    assert _read(reg.keep_registry) == {}
    assert _read(reg.dying_registry) == frozenset()


def test_the_action_gets_dq_registry() -> None:
    """``action dqRegistry`` (R:50): the client is handed the registry's own ``TVar``."""
    reg = new_keep_alive_registry()
    got = bracket_keep_alive_client(reg, "p", lambda dq: dq)
    assert got is reg.dq_registry


def test_register_waits_for_the_previous_client() -> None:
    """register: ``check (peer `Map.notMember` dr)`` blocks until the old entry is gone (R:57-58)."""
    reg = new_keep_alive_registry()
    release = threading.Event()
    entered = threading.Event()

    def first() -> None:
        def body(_dq: Any) -> None:
            entered.set()
            release.wait(5)

        bracket_keep_alive_client(reg, "p", body)

    second_in = threading.Event()
    a = _Runner(first)
    assert entered.wait(2)
    b = _Runner(lambda: bracket_keep_alive_client(reg, "p", lambda _dq: second_in.set()))
    time.sleep(0.1)
    assert not second_in.is_set()
    release.set()
    a.join()
    b.join()
    assert second_in.is_set()
    assert a.error is None and b.error is None
    assert _read(reg.dq_registry) == {}


def test_add_sample_needs_a_registered_peer() -> None:
    """Haskell asserts ``peer `M.member` m`` (compiled out), then ``fromJust``: an error."""
    reg = new_keep_alive_registry()
    with pytest.raises(KeyError):
        atomically(lambda tx: add_sample(tx, reg.dq_registry, "p", 0, S))


def test_add_sample_replaces_the_dummy_then_combines() -> None:
    """An entry with ``sampleTime a == Time 0`` is replaced; otherwise ``sample <> a`` (KeepAlive.hs:83-88)."""
    reg = new_keep_alive_registry()

    def body(dq: Any) -> None:
        first = atomically(lambda tx: add_sample(tx, dq, "p", 10 * S, 11 * S))
        assert first == from_sample(10 * S, 11 * S, 2)
        second = atomically(lambda tx: add_sample(tx, dq, "p", 510 * S, 510 * S + S // 5))
        assert second == from_sample(510 * S, 510 * S + S // 5, 2).combine(first)
        assert second.outbound.g == (S // 2 + S // 10) // 2  # alpha 0.5
        assert _read(dq)["p"] == second

    bracket_keep_alive_client(reg, "p", body)


def test_add_sample_at_time_zero_is_replaced_again() -> None:
    """A first sample that starts at ``Time 0`` looks like the dummy, so the next replaces it."""
    reg = new_keep_alive_registry()

    def body(dq: Any) -> None:
        atomically(lambda tx: add_sample(tx, dq, "p", 0, S))
        got = atomically(lambda tx: add_sample(tx, dq, "p", 11 * S, 11 * S + S // 2))
        assert got == from_sample(11 * S, 11 * S + S // 2, 2)

    bracket_keep_alive_client(reg, "p", body)


def test_read_peer_gsvs_is_the_intersection_with_keep_registry() -> None:
    """``readPeerGSVs``: ``Map.intersection dr kr``, only peers with a fetch client (R:105-109)."""
    reg = new_keep_alive_registry()
    _write(reg.dq_registry, {"a": DEFAULT_GSV, "b": DEFAULT_GSV})
    _write(reg.keep_registry, {"b": (object(), TMVar()), "c": (object(), TMVar())})
    assert atomically(lambda tx: read_peer_gsvs(tx, reg)) == {"b": DEFAULT_GSV}
    _write(reg.keep_registry, {})
    assert atomically(lambda tx: read_peer_gsvs(tx, reg)) == {}


def test_unregister_with_a_fetch_client_marks_dying_throws_and_waits() -> None:
    """Unregister with a fetch client (R:77-96): add to ``dyingRegistry``, ``throwTo tid
    AsyncCancelled``, wait for ``doneVar``, then drop the ``PeerGSV`` and the dying mark.
    """
    reg = new_keep_alive_registry()
    handle = _RecordingHandle()
    done = TMVar()
    ended = threading.Event()

    def body(_dq: Any) -> None:
        # A fetch client registers itself (bracketFetchClient, ClientRegistry.hs:112-114).
        atomically(lambda tx: tx.write(reg.keep_registry, {"p": (handle, done)}))

    def run() -> None:
        bracket_keep_alive_client(reg, "p", body)
        ended.set()

    r = _Runner(run)
    assert _until(lambda: handle.thrown)
    assert isinstance(handle.thrown[0], AsyncCancelled)
    assert _read(reg.dying_registry) == frozenset({"p"})
    time.sleep(0.1)
    assert not ended.is_set()  # still waiting for the fetch client
    assert "p" in _read(reg.dq_registry)

    def fetch_client_gone(tx: Any) -> None:
        # bracketFetchClient's cleanup (ClientRegistry.hs:197-207)
        put_tmvar(tx, done, ())
        tx.write(reg.keep_registry, {})

    atomically(fetch_client_gone)
    r.join()
    assert r.error is None
    assert _read(reg.dq_registry) == {}
    assert _read(reg.dying_registry) == frozenset()


def test_unregister_wait_is_uninterruptible() -> None:
    """``uninterruptibleMask_`` (R:67): a throw to the keep-alive thread while it waits for the
    fetch client does not end the wait; it is raised once the cleanup is done.
    """
    reg = new_keep_alive_registry()
    handle = _RecordingHandle()
    done = TMVar()

    def body(_dq: Any) -> None:
        atomically(lambda tx: tx.write(reg.keep_registry, {"p": (handle, done)}))

    r = _Runner(lambda: bracket_keep_alive_client(reg, "p", body))
    assert _until(lambda: handle.thrown)
    assert r.ident is not None
    from vibe.cardano.network.keepalive_registry import ThreadHandle

    ThreadHandle(rr.thread_id(r.os_thread)).throw(AsyncCancelled())
    time.sleep(0.2)
    assert r.thread.is_alive()  # the throw did not end the wait
    assert _read(reg.dying_registry) == frozenset({"p"})
    atomically(lambda tx: (put_tmvar(tx, done, ()), tx.write(reg.keep_registry, {})))
    r.join()
    assert isinstance(r.error, AsyncCancelled)  # delivered after the cleanup
    assert _read(reg.dq_registry) == {}
    assert _read(reg.dying_registry) == frozenset()


def test_my_thread_id_is_the_calling_thread() -> None:
    """``myThreadId`` in a registry thread names that thread (M7.7.12f core-A: registry threads only)."""
    seen: dict[str, Any] = {}

    def body() -> None:
        seen["handle"], seen["me"] = my_thread_id().ident, threading.get_ident()

    with rr.with_registry() as reg:
        reg.fork_thread("caller", body).wait_thread()
    assert seen["handle"] == seen["me"]


@pytest.mark.parametrize("delay_ms", [1, 37, 250, 1000])
def test_keep_alive_convergence(delay_ms: int) -> None:
    """``prop_keepAlive_convergence`` (Test/Ouroboros/Network/KeepAlive.hs:151-192).

    IOSim starts at Time 0; the client pings, the reply comes ``nd`` later,
    then it waits the 10 s interval and pings again from ``now``. Over 1000
    samples every G is in [0, 2 nd) and the last within 5 % of nd / 2.
    """
    nd = delay_ms * S // 1000
    reg = new_keep_alive_registry()
    gs: list[tuple[int, int]] = []

    def body(dq: Any) -> None:
        start = 0
        for _ in range(1000):
            s = start
            p = atomically(lambda tx: add_sample(tx, dq, "client", s, s + nd))
            gs.append((p.outbound.g, p.inbound.g))
            start = start + nd + 10 * S

    bracket_keep_alive_client(reg, "client", body)
    assert all(0 <= g < 2 * nd and 0 <= h < 2 * nd for g, h in gs)
    last_g, last_h = gs[-1]
    for g in (last_g, last_h):
        assert 0.95 * nd / 2 <= g <= 1.05 * nd / 2
