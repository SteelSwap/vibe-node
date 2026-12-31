"""``cdbChain`` is a ``vibe.core.stm`` ``TVar`` written by ``switchTo``'s commit (m7.6.9c).

Haskell: ``cdbChain :: StrictTVar m (InternalChain blk)`` (Impl/Types.hs:300),
written by ``switchTo``'s ``atomically`` block (Impl/ChainSel.hs:884-903) and
``copyToImmutableDB``'s ``removeFromChain`` (Impl/Background.hs:200-212), and
read by ``getCurrentChain`` / ``getTipPoint`` / ``getMaxSlotNo``
(Impl/Query.hs:141-310) inside a caller's ``STM`` block: block fetch's
``defaultChainDbView`` (MiniProtocol/BlockFetch/ClientInterface.hs:74-84)
reads them in the decision loop's transaction, which ``retry``\\s until the
fingerprint changes (``fetchDecisionPolicy``). So a transaction that read
``cdbChain`` must be invalidated by a chain switch, and one blocked in
``retry`` on it must wake at the switch's commit, not at a poll.

Findings: RUN-2 and CDB-03 (library form; they close live at the M7.6.9d cutover).
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from vibe.cardano.storage.chain_db import background as bg
from vibe.cardano.storage.chain_db import impl
from vibe.cardano.storage.chain_db.api import ClosedDBError
from vibe.cardano.storage.chain_db.chain_sel_types import ChainVar
from vibe.core import stm
from vibe.core.resource_registry import with_registry

from .test_impl import Fs, add_all, chain, env_of, mk_args, open_internal, pt, run_runner

#: Each ``cdbChain`` reader of the record, reduced to a value that moves when
#: a block extends the chain. Block fetch's ``defaultChainDbView`` reads the
#: first two (``readCurrentChain``) and the last in its transaction
#: (MiniProtocol/BlockFetch/ClientInterface.hs:74-84, 169-170, 232-233).
READERS: dict[str, Any] = {
    "get_current_chain": lambda db, tx: db.get_current_chain(tx).head_point(),
    "get_current_chain_with_time": lambda db, tx: db.get_current_chain_with_time(tx).head_point(),
    "get_tip_point": lambda db, tx: db.get_tip_point(tx),
    "get_max_slot_no": lambda db, tx: db.get_max_slot_no(tx),
}


def test_stm_reads_equal_the_committed_reads() -> None:
    """``readTVar cdbChain`` in a transaction and ``readTVarIO`` give one chain."""
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, Fs(), []))
        runner = run_runner(reg, internal)
        blocks = chain(3)
        add_all(db, blocks)

        def read(tx: stm.Transaction) -> Any:
            return (
                db.get_current_chain(tx),
                db.get_current_chain_with_time(tx),
                db.get_tip_point(tx),
                db.get_max_slot_no(tx),
            )

        frag, frag_t, tip, max_slot = stm.atomically(read)
        assert tip == db.get_tip_point() == pt(blocks[-1])
        assert frag.to_oldest_first() == db.get_current_chain().to_oldest_first()
        assert frag_t.to_oldest_first() == db.get_current_chain_with_time().to_oldest_first()
        assert max_slot == db.get_max_slot_no()
        cvar = env_of(db).cdb_chain
        assert stm.atomically(cvar.read_stm) is cvar.read() is cvar.tvar.value
        runner.cancel_thread()


@pytest.mark.parametrize("reader", sorted(READERS))
def test_a_chain_switch_invalidates_a_transaction_that_read_the_chain(reader: str) -> None:
    """``switchTo``'s ``writeTVar cdbChain`` is a commit: an earlier read fails validation.

    For every ``cdbChain`` reader: a reader that dropped its transaction would
    leave ``tx`` valid. A transaction that read only other ``TVar`` s stays
    valid: the switch commits ``cdbChain`` alone (and the commit is exactly
    one version step per switch).
    """
    read = READERS[reader]
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, Fs(), []))
        runner = run_runner(reg, internal)
        blocks = chain(3)
        add_all(db, blocks[:1])
        cvar = env_of(db).cdb_chain
        tx = stm.Transaction()
        first = read(db, tx)
        assert first == read(db, None)
        assert tx._reads, "the reader read nothing in the transaction"
        other = stm.TVar(0)
        unrelated = stm.Transaction()
        unrelated.read(other)
        before = cvar.tvar._read()[1]
        add_all(db, blocks[1:2])
        assert cvar.tvar._read()[1] == before + 1
        assert not tx._validate()
        assert unrelated._validate()
        assert stm.atomically(lambda t: read(db, t)) == read(db, None) != first
        runner.cancel_thread()


@pytest.mark.parametrize("reader", sorted(READERS))
def test_a_retrying_reader_wakes_at_the_switch_commit(reader: str) -> None:
    """A transaction ``retry``-ing until the chain changes wakes at the switch, not the 1 s recheck.

    ``vibe.core.stm.atomically`` re-runs a retried transaction on a commit's
    ``notify_all``, or after one second without one; the reader here is woken
    well inside that second, so the switch was a ``vibe.core.stm`` commit
    that the reader's transaction had read.
    """
    read = READERS[reader]
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, Fs(), []))
        runner = run_runner(reg, internal)
        blocks = chain(2)
        add_all(db, blocks[:1])
        old = read(db, None)
        started = threading.Event()
        woke: list[float] = []
        got: list[Any] = []

        def wait_for_switch(tx: stm.Transaction) -> Any:
            now = read(db, tx)
            started.set()
            stm.check(now != old)
            return now

        def reader_thread() -> None:
            got.append(stm.atomically(wait_for_switch, max_retries=stm.BLOCKING))
            woke.append(time.monotonic())

        t = threading.Thread(target=reader_thread)
        t.start()
        assert started.wait(5)
        time.sleep(0.05)  # the reader is in ``retry``
        t0 = time.monotonic()
        add_all(db, blocks[1:])
        t.join(5)
        assert woke, "the reader never woke"
        assert woke[0] - t0 < 0.5
        assert got == [read(db, None)]
        runner.cancel_thread()


def test_close_db_wakes_a_reader_retrying_on_the_chain() -> None:
    """``closeDB``'s ``writeTVar varState ChainDbClosed`` is a commit: a transaction that read the
    ChainDB through ``getEnvSTM`` is invalidated by it, and one ``retry``-ing on ``cdbChain``
    wakes, re-runs, reads the closed state and throws ``ClosedDBError`` (Impl/Types.hs:224-233;
    Impl.hs:430-466). A handle state read outside the transaction would leave the first
    transaction valid, and a close that is no commit would leave the reader asleep until
    the 1 s re-check.
    """
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, Fs(), []))
        runner = run_runner(reg, internal)
        add_all(db, chain(1))
        old = db.get_tip_point()
        started = threading.Event()
        outcome: list[tuple[Exception, float]] = []

        def never_changes(tx: stm.Transaction) -> Any:
            tip = db.get_tip_point(tx)
            started.set()
            stm.check(tip != old)
            return tip

        def reader_thread() -> None:
            try:
                stm.atomically(never_changes, max_retries=stm.BLOCKING)
            except Exception as e:
                outcome.append((e, time.monotonic()))

        t = threading.Thread(target=reader_thread)
        t.start()
        assert started.wait(5)
        time.sleep(0.05)  # the reader is in ``retry``
        runner.cancel_thread()
        earlier = stm.Transaction()
        assert db.get_tip_point(earlier) == old
        t0 = time.monotonic()
        impl.close_db(db.handle)
        t.join(5)
        assert not earlier._validate()
        with pytest.raises(ClosedDBError):
            stm.atomically(lambda tx: db.get_current_chain(tx))
        assert outcome, "the reader never woke"
        exc, woke = outcome[0]
        assert isinstance(exc, ClosedDBError)
        assert woke - t0 < 0.5


def test_switch_to_and_copy_to_immutable_db_write_through_the_tvar(monkeypatch: Any) -> None:
    """Both writers of ``cdbChain`` commit the ``TVar`` under ``FollowerEnv.lock``.

    ``switchTo`` writes the diff's chain inside its publish section, after the
    LedgerDB commit (the forker's state is the LedgerDB tip at the write), and
    ``copyToImmutableDB``'s ``removeFromChain`` writes the chain without the
    copied header.
    """
    writes: list[tuple[Any, Any, bool]] = []
    real_write = ChainVar.write

    def spy(self: ChainVar[Any], ic: Any) -> None:
        env_obj = writes_env.get("env")
        ldb_tip = env_obj.cdb_ledger_db.get_volatile_tip() if env_obj is not None else None
        writes.append((ic.ic_without_time.head_point(), ldb_tip, self.lock._is_owned()))
        real_write(self, ic)

    writes_env: dict[str, Any] = {}
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, Fs(), []))
        env = env_of(db)
        writes_env["env"] = env
        runner = run_runner(reg, internal)
        monkeypatch.setattr(ChainVar, "write", spy)
        blocks = chain(4)
        add_all(db, blocks)
        switched = writes[:]
        assert [w[0] for w in switched] == [pt(b) for b in blocks]
        assert all(w[2] for w in switched)
        # At each write the LedgerDB already holds the new tip (``switchTo``'s commit).
        assert [w[1].ledger_state.last_applied_point for w in switched] == [pt(b) for b in blocks]
        version = env.cdb_chain.tvar._read()[1]
        tx = stm.Transaction()
        env.cdb_chain.read_stm(tx)
        bg.copy_to_immutable_db(env)
        copied = writes[len(switched) :]
        # k = 2: two blocks leave cdbChain, one removeFromChain write each.
        assert len(copied) == 2 and all(w[2] for w in copied)
        assert env.cdb_chain.tvar._read()[1] == version + 2
        assert not tx._validate()
        assert env.cdb_chain.read().ic_without_time.length() == 2
        runner.cancel_thread()


# ---------------------------------------------------------------------------
# Abandoned waiters (M7.6.5 held-off row, VNODE-542)
# ---------------------------------------------------------------------------


def test_a_timed_out_or_cancelled_wait_leaves_no_waiter(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ChainVar.wait_async`` drops its registration when it times out or is cancelled.

    A GHC transaction blocked in ``retry`` leaves its ``TVar`` watch queues
    when it is woken or interrupted. Before the fix, each re-check period added
    a waiter that stayed until the next ``cdbChain`` write, and a cancelled
    wait left its own.
    """
    import asyncio

    from vibe.cardano.storage.chain_db import chain_sel_types

    monkeypatch.setattr(chain_sel_types, "CHAIN_WAIT_RECHECK_S", 0.01)
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, Fs(), []))
        cvar = env_of(db).cdb_chain
        env = cvar.env

        async def scenario() -> tuple[int, int]:
            task = asyncio.ensure_future(cvar.wait_async(lambda _ic: None))
            await asyncio.sleep(0.2)  # some 20 re-check periods
            during = len(env._waiters)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return during, len(env._waiters)

        during, after = asyncio.run(scenario())
        assert during <= 1, during
        assert after == 0, after


def test_a_write_skips_a_waiter_whose_loop_has_closed() -> None:
    """A ``cdbChain`` write does not raise on a waiter registered from a loop that has closed.

    ``FollowerEnv._wake`` catches the ``RuntimeError`` of ``call_soon_threadsafe``
    on a closed loop, as ``chain_sel_types._wake_all`` does, so the write on
    the runner or copy thread goes on.
    """
    import asyncio

    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, Fs(), []))
        runner = run_runner(reg, internal)
        env = env_of(db).cdb_chain.env

        async def register() -> None:
            with env.lock:
                env._register_waiter()

        loop = asyncio.new_event_loop()
        loop.run_until_complete(register())
        loop.close()
        assert len(env._waiters) == 1
        blocks = chain(2)
        add_all(db, blocks)  # chain selection writes cdbChain on the runner
        assert db.get_tip_point() == pt(blocks[-1])
        assert env._waiters == []
        runner.cancel_thread()


def _read_ledger_state_mid_switch(monkeypatch: pytest.MonkeyPatch, *, locked: bool) -> list[Any]:
    """Run the chain-sync client's ``readLedgerState`` on another thread while ``switchTo``
    is between its LedgerDB publish and its ``cdbChain`` write (in ``check_internal_chain``).

    Our chain is g0-b1 and the client's intersection is b1; the switch is to g0-c1-c2. The
    first, lock-free read sees the old chain and the new LedgerDB, which no longer has b1.
    Returns ``[result]`` or ``[exception]``.
    """
    import asyncio

    from vibe.cardano.network.chainsync_client import (
        KnownIntersectionState,
        NoLongerIntersects,
        StillIntersects,
    )
    from vibe.cardano.network.chainsync_header_checks import ChainSyncHeaderChecks
    from vibe.cardano.storage.chain_db import chain_sel_types as cst
    from vibe.cardano.testing.chain_db_test_block import TestBody, mk_next_block

    g0, b1 = chain(2)
    c1 = mk_next_block(g0, g0.header.slot + 2, TestBody(1, True))
    c2 = mk_next_block(c1, c1.header.slot + 1, TestBody(0, True))
    out: list[Any] = []
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, Fs(), []))
        runner = run_runner(reg, internal)
        add_all(db, [g0, b1, c1])
        our_frag = db.get_current_chain()
        assert our_frag.head_point() == pt(b1)
        kis = KnownIntersectionState(
            most_recent_intersection=pt(b1),
            our_frag=our_frag,
            their_frag=None,  # type: ignore[arg-type]
            their_header_state_history=None,  # type: ignore[arg-type]
            k_best_block_no=0,
        )

        def intersects(k: KnownIntersectionState) -> Any:
            """``intersectsWithCurrentChain`` (C:944-993) for this chain: b1 is gone after the switch."""
            frag = db.get_current_chain()
            if frag.head_point() == k.our_frag.head_point():
                return StillIntersects(None, k)
            return NoLongerIntersects()

        first_read = threading.Event()

        def past_ledger(point: Any) -> Any:
            ext = db.get_past_ledger(point)
            first_read.set()
            return ext

        checks = ChainSyncHeaderChecks(
            in_future_check=None,
            ledger_config=None,
            ledger_view_forecast_at=lambda _c, _s: None,
            validate_header=lambda *_a: None,
            get_past_ledger=past_ledger,
            get_is_invalid_block=lambda: None,
            prefer_theirs=lambda _o, _t: True,
            wait_our_chain_moved=lambda _h: pytest.fail("no wait"),  # type: ignore[arg-type,return-value]
            pipelining=None,
            **({"chain_lock": db.chain_lock} if locked else {}),
        )

        def reader() -> None:
            try:
                out.append(asyncio.run(checks._read_ledger_state(kis, lambda st: st, intersects)))
            except Exception as e:  # noqa: BLE001 - the verdict under test
                out.append(e)

        real = cst.check_internal_chain
        armed = [True]
        t = threading.Thread(target=reader)

        def hooked(ic: Any) -> Any:
            if armed and armed.pop():
                t.start()
                assert first_read.wait(10)
                if locked:
                    # The re-read now waits on the cdbChain lock this thread holds.
                    time.sleep(0.2)
                else:
                    # A re-read that takes no lock finishes inside the window.
                    t.join(10)
                    assert not t.is_alive()
            return real(ic)

        monkeypatch.setattr(cst, "check_internal_chain", hooked)
        add_all(db, [c2])
        t.join(10)
        assert db.get_tip_point() == pt(c2)
        runner.cancel_thread()
    return out


def test_read_ledger_state_mid_switch_rereads_one_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``readLedgerState`` reads ``intersectsWithCurrentChain`` and ``getPastLedger`` in one
    ``atomically`` (Client.hs:1800-1825), and ``switchTo`` writes ``cdbChain`` and commits the
    LedgerDB in one (ChainSel.hs:907-935), so a switch never shows Haskell's client the old
    chain with the new ledger. Here the re-read under the ``cdbChain`` lock waits out the
    switch and sees the new chain: ``NoLongerIntersects``, not the ``error``.
    """
    from vibe.cardano.network.chainsync_client import NoLongerIntersects

    [result] = _read_ledger_state_mid_switch(monkeypatch, locked=True)
    assert isinstance(result, NoLongerIntersects), result


def test_read_ledger_state_mid_switch_without_the_lock_is_the_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The window is real: re-read without the lock, the client still sees the old chain
    and no ledger, and raises "intersection not within last k blocks" where Haskell's
    single transaction cannot.
    """
    [result] = _read_ledger_state_mid_switch(monkeypatch, locked=False)
    assert isinstance(result, RuntimeError) and "within last k" in str(result), result
