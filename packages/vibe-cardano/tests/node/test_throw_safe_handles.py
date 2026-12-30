"""``myThreadId``/``throwTo`` through a pinned thread handle (M7.7.12f core-A, survey rows 1 and 24).

Haskell: a ``ThreadId`` names one thread for good (GHC never reuses one), and
``throwTo`` to a thread that has finished returns without delivering (GHC base
``Control.Concurrent``). ``mkPunishThisThread`` captures ``myThreadId`` in the
fetch client and chain selection throws ``PeerSentAnInvalidBlockException``
to it later (ouroboros-consensus 88ae3dbc,
``Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:48-53``);
``bracketFetchClient`` and ``bracketKeepAliveClient`` keep the chain-sync and
fetch clients' ``ThreadId`` in their registries and ``throwTo`` them
``AsyncCancelled`` on the way out (ouroboros-network f4bf3dd0,
``BlockFetch/ClientRegistry.hs:157-207`` and ``KeepAlive/Registry.hs:43-96``).

Before M7.7.12f these handles held a bare ``threading.get_ident()``. CPython
reuses an ident as soon as the OS thread is gone, so a throw enacted after
the peer's thread ended landed in whichever new thread got the ident (the
survey measured 200 of 200). Pattern P2 of the survey: end the target, start
plain threads until one has its ident, then enact; the new thread must get
nothing. Each test is deterministic apart from the OS's choice of idents, and
skips if no new thread got the old ident within the bound.
"""

from __future__ import annotations

import asyncio
import gc
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from vibe.cardano.network.keepalive_registry import ThreadHandle, my_thread_id
from vibe.cardano.storage.chain_db.api import (
    Invalidity,
    PeerSentAnInvalidBlockException,
    mk_punish_this_thread,
)
from vibe.core.resource_registry import AsyncCancelled, with_registry

_REUSE_TRIES = 300
#: Threads that missed the ident, kept running while the search goes on (see _innocent_with_ident).
_KEEP_MISSED = 32


class _Innocent:
    """A plain thread that idles until stopped and records any exception thrown into it."""

    def __init__(self) -> None:
        self.got: BaseException | None = None
        self.stop = threading.Event()
        started = threading.Event()

        def run() -> None:
            started.set()
            try:
                while not self.stop.is_set():
                    time.sleep(0.0005)
            except BaseException as exc:  # noqa: BLE001 - what an innocent thread must never see
                self.got = exc

        self.thread = threading.Thread(target=run, name="innocent", daemon=True)
        self.thread.start()
        assert started.wait(2)

    def end(self) -> None:
        self.stop.set()
        self.thread.join(2)


def _ended_registry_thread[A](make: Callable[[], A]) -> tuple[A, int]:
    """Run ``make`` in a thread of a per-connection registry, as the node's apps run; let it end.

    Returns ``make``'s result and the ident the thread had. The OS thread is
    joined, so its ident is free for the OS to hand out again.
    """
    with with_registry() as conn:
        thread = conn.fork_thread("BlockFetchClient old-peer", make)
        result = thread.wait_thread()
        os_thread = thread._thread  # type: ignore[attr-defined]
        ident = os_thread.ident
    os_thread.join(2)
    assert not os_thread.is_alive()
    del thread, os_thread
    gc.collect()
    return result, ident


def _innocent_with_ident(ident: int) -> _Innocent:
    """Start plain threads until one has ``ident`` (the OS reuses a freed ident); skip if none does.

    A thread that misses is kept running until the search ends: ended at
    once, its stack would be the next one handed out, and every later start
    would get that stack instead of the old thread's (seen once other tests
    had run in the same process: the search then never found the ident).
    """
    missed: list[_Innocent] = []
    try:
        for _ in range(_REUSE_TRIES):
            innocent = _Innocent()
            if innocent.thread.ident == ident:
                return innocent
            missed.append(innocent)
            if len(missed) >= _KEEP_MISSED:
                for other in missed:
                    other.end()
                missed.clear()
    finally:
        for other in missed:
            other.end()
    pytest.skip(f"no new thread got the old ident within {_REUSE_TRIES} starts")


def _settle(innocent: _Innocent) -> None:
    """Give a delivered throw time to land in the idling thread, then stop it."""
    deadline = time.monotonic() + 0.2
    while innocent.got is None and time.monotonic() < deadline:
        time.sleep(0.005)
    innocent.end()


def test_punishment_after_the_peer_thread_ended_hits_no_other_thread() -> None:
    """``mkPunishThisThread`` then ``throwTo`` a finished thread: a no-op, never another thread.

    Haskell: ``InvalidBlockPunishment.hs:48-53`` (``myThreadId`` then
    ``throwTo tid PeerSentAnInvalidBlockException``); ``ThreadId`` s are
    unique and ``throwTo`` to a finished thread returns. Survey row 1: 200 of
    200 deliveries to a new thread with the old ident before the fix.
    """
    punishment, ident = _ended_registry_thread(mk_punish_this_thread)
    innocent = _innocent_with_ident(ident)
    try:
        asyncio.run(punishment.enact(Invalidity.BlockItself))  # chain selection finds it invalid
    finally:
        _settle(innocent)
    assert innocent.got is None, f"an innocent thread received {innocent.got!r}"


def test_registry_handle_after_its_thread_ended_hits_no_other_thread() -> None:
    """``ThreadHandle.throw`` (``throwTo`` of the fetch and keep-alive registries) to a finished thread.

    Haskell: ``bracketKeepAliveClient``'s ``throwTo tid AsyncCancelled``
    (``KeepAlive/Registry.hs:67-96``) and ``bracketFetchClient``'s
    (``BlockFetch/ClientRegistry.hs:157-207``) read the ``ThreadId`` in one
    transaction and throw after it: the target may have ended in between,
    and ``throwTo`` then does nothing. Survey row 24 (same mechanism as row 1).
    """
    handle, ident = _ended_registry_thread(my_thread_id)
    innocent = _innocent_with_ident(ident)
    try:
        handle.throw(AsyncCancelled())
    finally:
        _settle(innocent)
    assert innocent.got is None, f"an innocent thread received {innocent.got!r}"


def test_punishment_still_kills_the_live_peer_thread() -> None:
    """The live case is unchanged: the punished fetch thread gets the exception (``throwTo``)."""
    box: dict[str, Any] = {}
    ready = threading.Event()

    def peer() -> None:
        box["p"] = mk_punish_this_thread()
        ready.set()
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                time.sleep(0.002)
        except PeerSentAnInvalidBlockException:
            box["killed"] = True
            return
        box["survived"] = True

    with with_registry() as reg:
        thread = reg.fork_thread("BlockFetchClient peer", peer)
        assert ready.wait(5)
        asyncio.run(box["p"].enact(Invalidity.BlockPrefix))
        thread.wait_thread()
    assert box.get("killed") is True and "survived" not in box


def test_my_thread_id_refuses_a_thread_the_registry_did_not_fork() -> None:
    """D2 (Elder, 2026-12-30): only registry threads hand out a ``ThreadId``; others fail loudly.

    A plain thread's ident can be reused after it ends, so a handle to it
    could hit another thread. Every live caller (the fetch, chain-sync and
    keep-alive apps) runs in a registry thread.
    """
    with pytest.raises(AssertionError):
        my_thread_id()
    with pytest.raises(AssertionError):
        mk_punish_this_thread()


def test_handle_names_the_thread_that_made_it() -> None:
    """``myThreadId`` in a registry thread: the handle's ident is that thread's, while it runs."""
    seen: dict[str, Any] = {}

    def body() -> None:
        seen["handle"] = my_thread_id()
        seen["ident"] = threading.get_ident()
        seen["handle_ident"] = seen["handle"].ident

    with with_registry() as reg:
        reg.fork_thread("handle", body).wait_thread()
    assert isinstance(seen["handle"], ThreadHandle)
    assert seen["handle_ident"] == seen["ident"]
