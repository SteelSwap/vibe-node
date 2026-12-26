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

from vibe.cardano.storage.chain_db import background as bg
from vibe.cardano.storage.chain_db.chain_sel_types import ChainVar
from vibe.core import stm
from vibe.core.resource_registry import with_registry

from .test_impl import Fs, add_all, chain, env_of, mk_args, open_internal, pt, run_runner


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


def test_a_chain_switch_invalidates_a_transaction_that_read_the_chain() -> None:
    """``switchTo``'s ``writeTVar cdbChain`` is a commit: an earlier read fails validation.

    A transaction that read only other ``TVar`` s stays valid: the switch commits
    ``cdbChain`` alone (and the commit is exactly one version step per switch).
    """
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, Fs(), []))
        runner = run_runner(reg, internal)
        blocks = chain(3)
        add_all(db, blocks[:1])
        cvar = env_of(db).cdb_chain
        tx = stm.Transaction()
        assert db.get_tip_point(tx) == pt(blocks[0])
        other = stm.TVar(0)
        unrelated = stm.Transaction()
        unrelated.read(other)
        before = cvar.tvar._read()[1]
        add_all(db, blocks[1:2])
        assert cvar.tvar._read()[1] == before + 1
        assert not tx._validate()
        assert unrelated._validate()
        assert stm.atomically(lambda t: db.get_tip_point(t)) == pt(blocks[1])
        runner.cancel_thread()


def test_a_retrying_reader_wakes_at_the_switch_commit() -> None:
    """A transaction ``retry``-ing until the tip changes wakes at the switch, not the 1 s recheck.

    ``vibe.core.stm.atomically`` re-runs a retried transaction on a commit's
    ``notify_all``, or after one second without one; the reader here is woken
    well inside that second, so the switch was a ``vibe.core.stm`` commit.
    """
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, Fs(), []))
        runner = run_runner(reg, internal)
        blocks = chain(2)
        add_all(db, blocks[:1])
        old = db.get_tip_point()
        started = threading.Event()
        woke: list[float] = []

        def wait_for_switch(tx: stm.Transaction) -> Any:
            tip = db.get_tip_point(tx)
            started.set()
            stm.check(tip != old)
            return tip

        def reader() -> None:
            tip = stm.atomically(wait_for_switch)
            woke.append(time.monotonic())
            assert tip == pt(blocks[1])

        t = threading.Thread(target=reader)
        t.start()
        assert started.wait(5)
        time.sleep(0.05)  # the reader is in ``retry``
        t0 = time.monotonic()
        add_all(db, blocks[1:])
        t.join(5)
        assert woke, "the reader never woke"
        assert woke[0] - t0 < 0.5
        runner.cancel_thread()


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
