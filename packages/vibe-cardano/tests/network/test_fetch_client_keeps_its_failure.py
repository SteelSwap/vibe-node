"""A fetch client that fails keeps its failure when keep-alive kills it as it cleans up (m7.8.16c).

The n2n shape of ``packages/vibe-core/tests/test_inflight_exception.py``,
over the real registries, each client in its own linked-thread runner
(``vibe.core.resource_registry._OSThread``, io-classes ``async``).

Haskell: ``bracketFetchClient``'s ``unregister`` runs under
``uninterruptibleMask`` (ouroboros-network f4bf3dd0,
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientRegistry.hs:157-207``);
after a failure it waits ``onExceptionTimeout`` for the chain-sync client,
kills it and waits for it uninterruptibly. If keep-alive's ``unregister``
(``ouroboros-network/lib/Ouroboros/Network/KeepAlive/Registry.hs:66-96``)
throws ``AsyncCancelled`` to the fetch client meanwhile, the throw stays
pending (``uninterruptibleMask``, then the release's ``mask``, then
``generalBracket``'s ``throwIO e``, then the mini-protocol job's masked
handler), so the fetch client ends with its own exception. network-mux
relies on that to keep the failure for the layer above
(``network-mux/src/Network/Mux.hs:1036-1047``, ``536-546``). The throw does
replace the failure when it interrupts the interruptible ``unmask $ timeout``
wait instead: ``onException`` rethrows it (CR:186-191).

Before m7.8.16c vibe raised the held throw inside the release, so the fetch
client ended with ``AsyncCancelled``: the load-flaky outcome of the n2n
harness's invalid-block test (PR #289 review).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from vibe.cardano.network import blockfetch_client_state, keepalive_registry
from vibe.cardano.network.blockfetch_client_registry import (
    bracket_fetch_client,
    bracket_sync_with_fetch_client,
    new_fetch_client_registry,
    set_fetch_client_context,
)
from vibe.cardano.network.blockfetch_client_state import (
    PEER_FETCH_STATUS_SHUTDOWN,
    FetchClientPolicy,
)
from vibe.cardano.network.keepalive_registry import (
    ThreadHandle,
    bracket_keep_alive_client,
    new_keep_alive_registry,
)
from vibe.core import resource_registry as rr
from vibe.core.resource_registry import AsyncCancelled
from vibe.core.stm import BLOCKING, TMVar, atomically, put_tmvar, read_tmvar

pytestmark = pytest.mark.unit

PEER = "thepeer"
_BOUND_S = 10.0


class PeerSentAnInvalidBlockError(Exception):
    """Stands in for block-fetch's ``PeerSentAnInvalidBlockException``: the client's own failure."""


@pytest.fixture(autouse=True)
def _assertions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the registries' compiled-out ``assert`` s, as Haskell's test build does."""
    monkeypatch.setattr(blockfetch_client_state, "ASSERTIONS", True)


def _policy(_tx: Any) -> FetchClientPolicy[Any, Any, Any]:
    async def add_fetched_block(_p: Any, _b: Any) -> None:
        return None

    return FetchClientPolicy(
        block_fetch_size=lambda _h: 1024,
        block_matches_header=lambda _h, b: b,
        add_fetched_block=add_fetched_block,
        header_forge_utc_time=lambda _h: datetime(2000, 1, 1, tzinfo=UTC),
    )


def _until(cond: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + _BOUND_S
    while not cond():
        assert time.monotonic() < deadline, what
        time.sleep(0.001)


def _read(var: Any) -> Any:
    return atomically(lambda tx: tx.read(var))


class _Peer:
    """One peer's keep-alive, chain-sync and block-fetch clients, each in a runner thread."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, on_exception_timeout: float) -> None:
        self.fetch_registry = new_fetch_client_registry()
        self.keep_alive_registry = new_keep_alive_registry()
        set_fetch_client_context(self.fetch_registry, lambda _e: None, _policy)
        self.stop_keep = TMVar()
        self.never = TMVar()
        self.sync_cancelled = threading.Event()
        self.let_sync_go = threading.Event()
        self.fetch_ident: int | None = None
        self.fetch_status: Any = None
        self.thrown_to: list[int] = []
        original = ThreadHandle.throw

        def recording_throw(handle: ThreadHandle, exc: BaseException) -> None:
            original(handle, exc)
            self.thrown_to.append(handle.ident)

        monkeypatch.setattr(keepalive_registry.ThreadHandle, "throw", recording_throw)
        self.on_exception_timeout = on_exception_timeout

    def keep(self) -> None:
        bracket_keep_alive_client(
            self.keep_alive_registry,
            PEER,
            lambda _dq: atomically(
                lambda tx: read_tmvar(tx, self.stop_keep), max_retries=BLOCKING
            ),
        )

    def sync(self) -> None:
        def action() -> None:
            try:
                atomically(lambda tx: read_tmvar(tx, self.never), max_retries=BLOCKING)
            except AsyncCancelled:
                # Killed by the fetch client's release; hold it there until the test says so.
                self.sync_cancelled.set()
                assert self.let_sync_go.wait(_BOUND_S)
                raise

        bracket_sync_with_fetch_client(self.fetch_registry, PEER, action)

    def fetch(self) -> None:
        self.fetch_ident = threading.get_ident()

        def action(ctx: Any) -> None:
            self.fetch_status = ctx.state_vars.status_var
            raise PeerSentAnInvalidBlockError("the peer sent an invalid block")

        bracket_fetch_client(
            self.fetch_registry,
            self.keep_alive_registry,
            None,
            PEER,
            action,
            deactivate_timeout=_BOUND_S,
            on_exception_timeout=self.on_exception_timeout,
        )

    def start(self) -> tuple[Any, Any, Any]:
        threads = (
            rr._OSThread("keep-alive", self.keep),  # noqa: SLF001
            rr._OSThread("chain-sync", self.sync),  # noqa: SLF001
            rr._OSThread("block-fetch", self.fetch),  # noqa: SLF001
        )
        for t in threads:
            t.start()
        return threads

    def stop_keep_alive(self) -> None:
        atomically(lambda tx: put_tmvar(tx, self.stop_keep, ()))

    def assert_no_state_leak(self) -> None:
        assert _read(self.fetch_registry.fetch_registry) == {}
        assert _read(self.fetch_registry.sync_registry) == {}
        assert _read(self.keep_alive_registry.dq_registry) == {}
        assert _read(self.keep_alive_registry.keep_registry) == {}
        assert _read(self.keep_alive_registry.dying_registry) == frozenset()


def _outcome(thread: Any) -> BaseException | None:
    assert thread._done.wait(_BOUND_S), f"{thread.thread_label} did not finish"  # noqa: SLF001
    return thread._exception  # type: ignore[no-any-return]  # noqa: SLF001


def _run_kill_during_the_uninterruptible_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    peer = _Peer(monkeypatch, on_exception_timeout=0.05)
    keep, sync, fetch = peer.start()
    # The fetch client failed, waited 50 ms for chain-sync, killed it, and now
    # waits for it uninterruptibly (CR:198-200).
    assert peer.sync_cancelled.wait(_BOUND_S)
    peer.stop_keep_alive()  # keep-alive's unregister: dying, then throwTo the fetch client
    _until(lambda: peer.fetch_ident in peer.thrown_to, "keep-alive never killed the fetch client")
    _until(
        lambda: peer.fetch_ident not in rr._deferred,  # noqa: SLF001
        "the uninterruptible wait never took the throw",
    )
    peer.let_sync_go.set()
    fetch_exc = _outcome(fetch)
    assert isinstance(fetch_exc, PeerSentAnInvalidBlockError), repr(fetch_exc)
    assert isinstance(_outcome(sync), AsyncCancelled)
    assert _outcome(keep) is None
    peer.assert_no_state_leak()
    assert peer.fetch_ident not in rr._deferred  # noqa: SLF001
    assert peer.fetch_ident not in rr._held  # noqa: SLF001


def test_keep_alive_killing_a_failed_fetch_client_leaves_it_its_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The throw arrives during the uninterruptible wait: the fetch client still ends with its failure."""
    _run_kill_during_the_uninterruptible_wait(monkeypatch)


def test_the_outcome_is_stable_under_repetition(monkeypatch: pytest.MonkeyPatch) -> None:
    """The interleaving is fixed by events, not timing: the same outcome every run."""
    for _ in range(10):
        with monkeypatch.context() as m:
            m.setattr(blockfetch_client_state, "ASSERTIONS", True)
            _run_kill_during_the_uninterruptible_wait(m)


def test_a_kill_that_interrupts_the_on_exception_wait_replaces_the_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``onException (unmask $ timeout ...)`` rethrows what interrupted the wait (CR:186-191).

    That wait is interruptible in Haskell too, so there the kill replaces the
    fetch client's failure, as it does here.
    """
    peer = _Peer(monkeypatch, on_exception_timeout=_BOUND_S)
    peer.let_sync_go.set()
    keep, sync, fetch = peer.start()
    # The fetch client failed and its release is in the onExceptionTimeout wait.
    _until(lambda: peer.fetch_status is not None, "the fetch client never ran")
    _until(
        lambda: _read(peer.fetch_status) == PEER_FETCH_STATUS_SHUTDOWN,
        "the fetch client never signalled its shutdown",
    )
    peer.stop_keep_alive()
    assert isinstance(_outcome(fetch), AsyncCancelled)
    assert isinstance(_outcome(sync), AsyncCancelled)
    assert _outcome(keep) is None
    peer.assert_no_state_leak()
