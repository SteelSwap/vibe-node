"""Self-forged block deferred apply tests (VNODE-416 Phase 2B).

Validates the forge_loop -> asyncio main loop marshalling pattern that
keeps post-adoption bookkeeping on the single writer thread.

The full integration is exercised by the conformance test suite; the
unit tests here cover the primitives:

  * call_soon_threadsafe + threading.Event handshake structure
  * require_block_on_chain_hash short-circuit
"""

from __future__ import annotations

import asyncio
import threading

import pytest


def test_self_forged_block_marshals_apply_to_main_loop() -> None:
    """call_soon_threadsafe + Event barrier round-trips correctly."""
    loop = asyncio.new_event_loop()
    done = threading.Event()
    result = {"ran": False, "thread": None}

    def _runner():
        try:
            loop.run_forever()
        finally:
            loop.close()

    runner_thread = threading.Thread(target=_runner, daemon=True)
    runner_thread.start()

    def _on_loop():
        async def _work():
            result["ran"] = True
            result["thread"] = threading.current_thread().name

        asyncio.ensure_future(_work()).add_done_callback(lambda _f: done.set())

    loop.call_soon_threadsafe(_on_loop)
    assert done.wait(timeout=2.0)
    assert result["ran"] is True
    # The work ran on the runner thread, NOT the test thread.
    assert result["thread"] is not None
    assert result["thread"] != threading.current_thread().name

    loop.call_soon_threadsafe(loop.stop)
    runner_thread.join(timeout=2.0)


def test_forge_thread_blocks_until_threading_event_set() -> None:
    """The forge thread MUST block on the Event before polling next slot."""
    apply_done = threading.Event()
    barrier_completed = {"value": False}

    def _forge_thread():
        # Mimic the forge_loop pattern: wait on the event.
        ok = apply_done.wait(timeout=1.0)
        barrier_completed["value"] = ok

    t = threading.Thread(target=_forge_thread)
    t.start()

    # The forge thread is currently blocked.
    assert not barrier_completed["value"]

    # Simulate the deferred-apply callback firing.
    apply_done.set()
    t.join(timeout=2.0)
    assert barrier_completed["value"] is True


@pytest.mark.asyncio
async def test_deferred_apply_skips_if_block_no_longer_on_chain() -> None:
    """When require_block_on_chain_hash isn't in fragment_tvar, helper returns."""
    from vibe.cardano.node.kernel import NodeKernel
    from vibe.cardano.node.ledger_updater import (
        InlineEpochCursor,
        apply_adopted_block,
    )
    from vibe.core.stm import TVar

    kernel = NodeKernel(chain_db=None)
    kernel._replay_complete = True

    # Build a chain_db stub with an empty fragment.
    class _FakeChainDB:
        fragment_tvar = TVar(([], 0))

    kernel._chain_db = _FakeChainDB()

    # The forged block hash is NOT in the (empty) fragment, so the
    # helper should detect this and return without mutating state.
    forged_hash = b"\xff" * 32
    cursor = InlineEpochCursor()
    # Capture state BEFORE call.
    before_cred_stakes = dict(kernel._cred_stakes)
    await apply_adopted_block(
        node_kernel=kernel,
        ledger_db=None,
        block_body=None,
        slot=100,
        epoch_cursor=cursor,
        epoch_length=432000,
        body=None,
        track_certs=False,
        near_tip=True,
        rollback_depth=0,
        path_label="forge_self",
        require_block_on_chain_hash=forged_hash,
    )
    # State unchanged -- the helper short-circuited.
    assert kernel._cred_stakes == before_cred_stakes
