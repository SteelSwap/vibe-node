"""TxSubmission's view of the mempool: ``getMempoolReader``, ``getMempoolWriter`` and the thread bridge (m7.8.7b).

Haskell (ouroboros-consensus 88ae3dbc, 5.5.0.0; ouroboros-network f4bf3dd0):

* ``NodeKernel.hs`` = ``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/
  Ouroboros/Consensus/NodeKernel.hs``: ``getMempoolReader`` (576-609),
  ``getMempoolWriter`` and ``partitionTxIds`` (611-634);
* ``NodeToNode.hs`` = ``.../Ouroboros/Consensus/Network/NodeToNode.hs``: the V1
  inbound gets ``mapTxSubmissionMempoolReader txForgetValidated $ getMempoolReader
  getMempool`` and ``getMempoolWriter getMempool`` (364-374);
* ``API.hs`` = ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/
  Mempool/API.hs``: ``addTxs = mapM (addTx mempool AddTxForRemotePeer)`` (354-360);
* ``Update.hs`` = ``.../Mempool/Update.hs``: the two FIFOs (81-110), ``throwIO
  MkExnMempoolTimeout`` for a remote peer past the hard limit (284-292);
* ``V1.hs`` = ouroboros-network ``ouroboros-network/lib/Ouroboros/Network/
  TxSubmission/Inbound/V1.hs``: ``mempoolAddTxs`` and its traces (310-329),
  ``acknowledgeTxIds`` asks ``mempoolHasTx`` (345-402);
* ``Block.hs`` / ``State.hs`` = ``ouroboros-consensus/src/unstable-mock-block/
  Ouroboros/Consensus/Mock/Ledger/{Block,State}.hs``: the mock block's
  ``txWireSize = fromIntegral . unByteSize32 . genTxSize`` (Block.hs:636),
  ``txMeasurePhase1 = checkTxSize`` (Block.hs:644-647), ``genTxSize = txSize .
  simpleGenTx`` (Block.hs:709-710) and ``checkTxSize`` returning ``txSize tx``
  (State.hs:148-155). So for this block a tx's wire size is its measured byte
  size, which Haskell's snapshots in the vectors record.

The reader and writer are checked against Haskell's own mempool: every
script of 8.7a's vectors (``tests/conformance/vectors/mempool/traces.jsonl``,
produced by ``vibe-node/mempool-traces:11.2.4-m787a`` running ouroboros-consensus's
``openMempoolWithoutSyncThread`` over the mock ledger) is replayed with
every remote production add sent through the writer, and every
``getSnapshot`` step read through the reader. The reader must give, for every
ticket, exactly the ``(txId, ticket, txWireSize)`` triples, lookups and
``snapshotHasTx`` answers Haskell's snapshot gave; the writer must give the
partition of Haskell's ``addTx`` results. Haskell's one blocked remote add is
sent through the writer, cancelled, and must leave both FIFOs free.

The bridge (vibe-only: Haskell's inbound thread runs ``addTxs`` itself) is
checked for what Haskell's single thread gives: the hard timeout's
``ExnMempoolTimeout`` leaves the inbound and takes it down, a cancelled
peer's blocked add leaves the FIFOs, and closing the registry cancels it too.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.consensus.ledger.supports_mempool import ApplyTxErrException, ByteSize32
from vibe.cardano.mempool import tx_submission
from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    ExnMempoolTimeout,
    MempoolCapacityBytesOverride,
    MempoolTimeoutConfig,
    MempoolTxAdded,
    NoMempoolCapacityBytesOverride,
    zero_ticket_no,
)
from vibe.cardano.mempool.init import MempoolImpl, open_mempool_without_sync_thread
from vibe.cardano.mempool.internal_state import MempoolClock, TraceMempoolAttemptingAdd
from vibe.cardano.mempool.tx_submission import BRIDGE_THREAD_LABEL, READER_THREAD_LABEL
from vibe.cardano.network.txsubmission import codec as ts
from vibe.cardano.network.txsubmission import inbound_v1 as v1
from vibe.cardano.network.txsubmission.mempool import map_tx_submission_mempool_reader
from vibe.cardano.node.kernel_api import get_mempool_reader, get_mempool_writer
from vibe.cardano.testing import mock_ledger as m
from vibe.core.protocols.agency import PeerRole
from vibe.core.protocols.runner import ProtocolRunner
from vibe.core.resource_registry import ResourceRegistry, with_registry
from vibe.core.stm import TVar, atomically, put_tmvar, take_tmvar

REPO = Path(__file__).resolve().parents[4]
VECTORS = REPO / "tests/conformance/vectors/mempool/traces.jsonl"
LINES = [json.loads(x) for x in VECTORS.read_text().splitlines()]

LOCAL = AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT
REMOTE = AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER
INST = m.SimpleBlockMempool()
CFG = m.MockConfig()


def _ms(x: int) -> Fraction:
    return Fraction(x, 1000)


def _wait(pred: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.005)


async def _await(pred: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.005)


def _bridge_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == BRIDGE_THREAD_LABEL]


def _ended(threads: list[threading.Thread]) -> list[threading.Thread]:
    """Those of ``threads`` still alive once each is joined (at most 10 s) (m7.8.11b).

    A cancel or a registry close returns once the thread has ended in the
    registry's sense, its resource removed (RR:1278-1279, 1333-1337); the OS
    thread runs its last statements just after that, which Haskell cannot
    observe. So a check that no OS thread is left joins them first.
    """
    for t in threads:
        t.join(10)
    return [t for t in threads if t.is_alive()]


def _fifos_free(mp: MempoolImpl) -> bool:
    env = mp.mp_env
    return (
        env.mp_env_add_txs_remote_fifo._state.value == (False, ())  # noqa: SLF001
        and env.mp_env_add_txs_all_fifo._state.value == (False, ())  # noqa: SLF001
    )


# --------------------------------------------------------------------------
# Replaying Haskell's mempool scripts through the reader and the writer
# --------------------------------------------------------------------------


def _tx(j: dict[str, Any]) -> m.SimpleGenTx:
    """A script tx (the exporter's JSON form, Main.hs; as tests/conformance/test_mempool_traces.py)."""
    expiry = m.DO_NOT_EXPIRE if j["expiry"] is None else m.ExpireAtOnsetOf(j["expiry"])
    ins = frozenset((bytes.fromhex(h), ix) for h, ix in j["ins"])
    return m.mk_simple_gen_tx(m.MockTx(expiry, ins, tuple((a, n) for a, n in j["outs"])))


def _expected_partition(result: dict[str, Any]) -> tuple[list[bytes], list[tuple[bytes, Any]]]:
    """``partitionTxIds`` of one Haskell ``addTx`` result (NodeKernel.hs:626-634)."""
    if "added" in result:
        return [bytes.fromhex(result["added"])], []
    return [], [(bytes.fromhex(result["rejected"]), ())]


async def _check_reader_snapshot(
    reader: Any, known: list[m.SimpleGenTx], expected: dict[str, Any], where: str
) -> None:
    """``convertSnapshot`` of Haskell's ``getSnapshot`` answer (NodeKernel.hs:590-609).

    ``mempoolTxIdsAfter idx`` is ``[(txId (txForgetValidated tx), idx',
    txWireSize (txForgetValidated tx)) | (tx, idx', _) <- snapshotTxsAfter
    idx]``: the tickets Haskell's ``snapshotTxsAfter`` gave for ``idx``,
    each with the id and the byte size Haskell's ``snapshotTxs`` gave for
    that ticket (the mock's wire size, module docstring).
    """
    assert reader.mempool_zero_idx == zero_ticket_no == 0, where
    snap = await reader.mempool_get_snapshot()
    by_ticket = {t: (bytes.fromhex(txid), t, size) for txid, t, size in expected["txs"]}
    assert snap.mempool_tx_ids_after(reader.mempool_zero_idx) == list(by_ticket.values()), where
    for n, tickets in enumerate(expected["after"]):
        assert snap.mempool_tx_ids_after(n) == [by_ticket[t] for t in tickets], (
            f"{where} after {n}"
        )
    for n, txid in enumerate(expected["lookup"]):
        vtx = snap.mempool_lookup_tx(n)
        got = None if vtx is None else vtx.forget_validated_simple_gen_tx.simple_gen_tx_id.hex()
        assert got == txid, f"{where} lookup {n}"
    has = [snap.mempool_has_tx(tx.simple_gen_tx_id) for tx in known]
    assert has == expected["has"], where


class _Replay:
    """One script's mempool and ledger, as Main.hs ``execScript`` sets them up (see test_mempool_traces.py)."""

    def __init__(self, script: dict[str, Any], registry: ResourceRegistry) -> None:
        self.cfg = m.MockConfig(script["max_tx_size"])
        self.ledger_var = TVar(m.test_init_ledger())
        self.events: list[Any] = []
        self.known: list[m.SimpleGenTx] = []
        self.clock = m.SimClock()
        override = (
            NoMempoolCapacityBytesOverride()
            if script["capacity_override"] is None
            else MempoolCapacityBytesOverride(ByteSize32(script["capacity_override"]))
        )
        to = script["timeouts_ms"]
        timeouts = None if to is None else MempoolTimeoutConfig(_ms(to[0]), _ms(to[1]), _ms(to[2]))
        self.mempool = open_mempool_without_sync_thread(
            INST,
            m.mock_ledger_interface(self.ledger_var),
            self.cfg,
            override,
            timeouts,  # type: ignore[arg-type]
            self.events.append,
            MempoolClock(self.clock.get_monotonic_time, self.clock.thread_delay),
        )
        self.reader = get_mempool_reader(self.mempool, INST, registry)
        self.writer = get_mempool_writer(self.mempool, INST, registry)
        self.writer_calls = 0
        self.blocked_cancelled = 0

    def note(self, tx: m.SimpleGenTx) -> None:
        if all(k.simple_gen_tx_id != tx.simple_gen_tx_id for k in self.known):
            self.known.append(tx)

    async def run(
        self, steps: list[dict[str, Any]], answers: list[dict[str, Any]], *, batch: bool
    ):
        i = 0
        while i < len(steps):
            step, expected = steps[i], answers[i]
            where = f"step {i} {step['op']}"
            if "tx" in step:
                self.note(_tx(step["tx"]))
            if step["op"] == "add" and step["who"] == "remote":
                if expected["result"] == "blocked":
                    await self._blocked_remote_add(_tx(step["tx"]))
                    i += 1
                    continue
                # A run of remote adds Haskell answered; batched, they are one ``addTxs``.
                j = i + 1
                if batch:
                    while (
                        j < len(steps)
                        and steps[j]["op"] == "add"
                        and steps[j]["who"] == "remote"
                        and answers[j]["result"] != "blocked"
                    ):
                        self.note(_tx(steps[j]["tx"]))
                        j += 1
                txs = [_tx(s["tx"]) for s in steps[i:j]]
                want_ok: list[bytes] = []
                want_bad: list[tuple[bytes, Any]] = []
                for a in answers[i:j]:
                    ok, bad = _expected_partition(a["result"])
                    want_ok += ok
                    want_bad += bad
                got = await self.writer.mempool_add_txs(txs)
                self.writer_calls += 1
                assert got == (want_ok, want_bad), where
                assert [self.writer.tx_id(tx) for tx in txs] == [
                    tx.simple_gen_tx_id for tx in txs
                ], where
                i = j
                continue
            await self._step(step, expected, where)
            i += 1

    async def _step(self, step: dict[str, Any], expected: dict[str, Any], where: str) -> None:
        op, mp = step["op"], self.mempool
        tx = _tx(step["tx"]) if "tx" in step else None
        if op == "add":  # a local client's add: not TxSubmission's
            if expected["result"] == "blocked":
                return  # stays out of the mempool; checked by 8.7a's replay
            mp.add_tx(LOCAL, tx)
        elif op == "try_add":
            try:
                mp.test_try_add_tx(
                    _ms(step["dt_ms"]),
                    LOCAL if step["who"] == "local" else REMOTE,
                    tx,
                )
            except ExnMempoolTimeout:
                pass
        elif op == "remove":
            mp.remove_txs_even_if_valid([bytes.fromhex(h) for h in step["txids"]])
        elif op == "apply_to_ledger":
            st = self.ledger_var.value
            try:
                st2 = m.apply_tx_to_ledger(self.cfg, st, tx)
            except ApplyTxErrException:
                return
            atomically(lambda t: t.write(self.ledger_var, st2))
        elif op == "bump_tip":
            st = self.ledger_var.value
            atomically(lambda t: t.write(self.ledger_var, m.bump_tip(st)))
        elif op == "sync":
            mp.test_sync_with_ledger()
        elif op == "snapshot":
            await _check_reader_snapshot(self.reader, self.known, expected["result"], where)
        elif op in ("snapshot_for", "capacity"):
            pass  # no state change; not read by TxSubmission
        else:
            raise AssertionError(op)

    async def _blocked_remote_add(self, tx: m.SimpleGenTx) -> None:
        """Haskell left this remote add blocked (Update.hs:196-205); the writer's must block, then cancel cleanly."""
        n0 = len(self.events)
        task = asyncio.ensure_future(self.writer.mempool_add_txs([tx]))
        await _await(
            lambda: (
                len([e for e in self.events[n0:] if isinstance(e, TraceMempoolAttemptingAdd)]) >= 2
            )
        )
        await asyncio.sleep(0.2)
        assert not task.done()
        assert len(_bridge_threads()) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The worker thread was cancelled through the registry and both FIFOs are free.
        assert _ended(_bridge_threads()) == []
        assert _fifos_free(self.mempool)
        self.blocked_cancelled += 1


def _replay(line: dict[str, Any], *, batch: bool) -> _Replay:
    script, answer = line["script"], line["answer"]

    async def main(reg: ResourceRegistry) -> _Replay:
        r = _Replay(script, reg)
        await r.run(script["steps"], answer["steps"], batch=batch)
        return r

    with with_registry() as reg:
        return asyncio.run(main(reg))


@pytest.mark.parametrize("line", LINES, ids=[x["script"]["name"] for x in LINES])
def test_reader_and_writer_match_haskell(line: dict[str, Any]) -> None:
    """Every remote add through ``getMempoolWriter``, every ``getSnapshot`` through ``getMempoolReader``, as Haskell answered."""
    r = _replay(line, batch=False)
    steps = line["script"]["steps"]
    assert r.writer_calls == sum(
        1
        for s, a in zip(steps, line["answer"]["steps"], strict=True)
        if s["op"] == "add" and s["who"] == "remote" and a["result"] != "blocked"
    )


@pytest.mark.parametrize("line", LINES, ids=[x["script"]["name"] for x in LINES])
def test_writer_batches_are_map_m_add_tx(line: dict[str, Any]) -> None:
    """``addTxs = mapM (addTx mempool AddTxForRemotePeer)`` (API.hs:354-360): a batch is its adds, in order."""
    _replay(line, batch=True)


def test_vectors_cover_the_reader_and_writer() -> None:
    """The scripts reach every branch of ``getTxId`` and a blocked remote add (NodeKernel.hs:631-634)."""
    added = rejected = blocked = snapshots = 0
    for line in LINES:
        for s, a in zip(line["script"]["steps"], line["answer"]["steps"], strict=True):
            if s["op"] == "snapshot":
                snapshots += 1
            if s["op"] == "add" and s["who"] == "remote":
                res = a["result"]
                blocked += res == "blocked"
                added += isinstance(res, dict) and "added" in res
                rejected += isinstance(res, dict) and "rejected" in res
    assert (added, rejected, blocked) == (119, 227, 1)
    assert snapshots == 141
    r = _replay(next(x for x in LINES if x["script"]["name"] == "fill_then_block"), batch=False)
    assert r.blocked_cancelled == 1


# --------------------------------------------------------------------------
# A mempool over the mock ledger with a fan-out of independent outputs
# --------------------------------------------------------------------------


def _genesis_in(ix: int) -> tuple[bytes, int]:
    return (m.mock_tx_id(m.genesis_tx(m.mk_addr_dist(5))), ix)


def _mk(ins: list[tuple[bytes, int]], outs: list[tuple[str, int]]) -> m.SimpleGenTx:
    return m.mk_simple_gen_tx(m.MockTx(m.DO_NOT_EXPIRE, frozenset(ins), tuple(outs)))


FAN_OUT = _mk([_genesis_in(0)], [("a", 50)] * 20)


def _spend(ix: int, addr: str = "b") -> m.SimpleGenTx:
    """A 49-byte tx spending fan-out output ``ix`` whole."""
    return _mk([(FAN_OUT.simple_gen_tx_id, ix)], [(addr, 50)])


#: Spends an output that does not exist: ``MissingInput``.
MISSING = _mk([(bytes(32), 0)], [("b", 1)])


class _SlowInstances(m.SimpleBlockMempool):
    """The mock ledger with an ``applyTx`` that takes ``seconds`` on the simulated clock."""

    def __init__(self, clock: m.SimClock, seconds: Fraction) -> None:
        self.clock = clock
        self.seconds = seconds

    def apply_tx(self, *args: Any) -> Any:
        self.clock.thread_delay(self.seconds)
        return super().apply_tx(*args)


def _mempool(
    *,
    override: int | None = None,
    inst: Any = INST,
    clock: m.SimClock | None = None,
    timeouts: MempoolTimeoutConfig | None = None,
    events: list[Any] | None = None,
) -> MempoolImpl:
    clock = clock if clock is not None else m.SimClock()
    st0 = m.apply_tx_to_ledger(CFG, m.test_init_ledger(), FAN_OUT)
    ov = (
        NoMempoolCapacityBytesOverride()
        if override is None
        else MempoolCapacityBytesOverride(ByteSize32(override))
    )
    return open_mempool_without_sync_thread(
        inst,
        m.mock_ledger_interface(TVar(st0)),
        CFG,
        ov,
        timeouts,
        (events if events is not None else []).append,
        MempoolClock(clock.get_monotonic_time, clock.thread_delay),
    )


def _ids(mp: MempoolImpl) -> list[bytes]:
    snap = atomically(mp.get_snapshot)
    return [v.forget_validated_simple_gen_tx.simple_gen_tx_id for v, _, _ in snap.snapshot_txs]


def _timeout_mempool() -> MempoolImpl:
    """Validation takes 300 ms against a 200 ms hard limit (as test_mempool_impl.test_production_hard_timeout)."""
    clock = m.SimClock()
    return _mempool(
        inst=_SlowInstances(clock, _ms(300)),
        clock=clock,
        timeouts=MempoolTimeoutConfig(_ms(100), _ms(200), _ms(500)),
    )


# --------------------------------------------------------------------------
# The reader
# --------------------------------------------------------------------------


def _reader_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == READER_THREAD_LABEL]


def test_reader_waits_for_a_writer_holding_the_state() -> None:
    """``getSnapshot = snapshotFromIS <$> readTMVar istate`` (Init.hs:116) waits while an add holds the state.

    ``mempoolGetSnapshot`` runs it in ``atomically`` (Inbound/V1.hs:250),
    which retries without bound; the default retry limit of
    ``vibe.core.stm.atomically`` must not turn the wait into an error. The
    wait is the inbound thread's alone: in Haskell every other thread keeps
    running, so here every other coroutine on the event loop must (m7.8.7c).
    """
    mp = _mempool()
    mp.add_tx(REMOTE, _spend(0))
    var = mp.mp_env.mp_env_state_var

    async def main(reg: ResourceRegistry) -> tuple[Any, int, int]:
        reader = get_mempool_reader(mp, INST, reg)
        held = atomically(lambda t: take_tmvar(t, var))
        task = asyncio.ensure_future(reader.mempool_get_snapshot())
        ticks = 0
        for _ in range(30):  # another coroutine runs while the read waits
            await asyncio.sleep(0.01)
            ticks += 1
        assert not task.done()
        waiting = len(_reader_threads())
        atomically(lambda t: put_tmvar(t, var, held))
        return await asyncio.wait_for(task, 10), ticks, waiting

    with with_registry() as reg:
        snap, ticks, waiting = asyncio.run(main(reg))
    assert ticks == 30
    assert waiting == 1  # the wait ran in a registry thread
    tx = _spend(0)
    assert snap.mempool_tx_ids_after(0) == [(tx.simple_gen_tx_id, 1, m.gen_tx_size(tx))]
    assert _ended(_reader_threads()) == []


def test_reader_reads_on_the_loop_when_nothing_holds_the_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the state free the read needs no thread (it does not wait in Haskell either)."""
    mp = _mempool()
    mp.add_tx(REMOTE, _spend(1))

    async def no_thread(*_a: Any) -> Any:
        raise AssertionError("a free state needs no registry thread")

    monkeypatch.setattr(tx_submission, "call_in_registry_thread", no_thread)

    async def main(reg: ResourceRegistry) -> Any:
        return await get_mempool_reader(mp, INST, reg).mempool_get_snapshot()

    with with_registry() as reg:
        snap = asyncio.run(main(reg))
    assert snap.mempool_has_tx(_spend(1).simple_gen_tx_id)


def test_cancelling_a_waiting_read_ends_its_thread() -> None:
    """A peer's connection going down kills its inbound thread, waiting read included (RR:1312-1359)."""
    mp = _mempool()
    var = mp.mp_env.mp_env_state_var

    async def main(reg: ResourceRegistry) -> None:
        held = atomically(lambda t: take_tmvar(t, var))
        task = asyncio.ensure_future(get_mempool_reader(mp, INST, reg).mempool_get_snapshot())
        await _await(lambda: len(_reader_threads()) == 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _ended(_reader_threads()) == []
        atomically(lambda t: put_tmvar(t, var, held))

    with with_registry() as reg:
        asyncio.run(main(reg))


def test_mapped_reader_is_what_the_v1_inbound_gets() -> None:
    """``mapTxSubmissionMempoolReader txForgetValidated $ getMempoolReader getMempool`` (NodeToNode.hs:373)."""
    mp = _mempool()
    tx = _spend(3)
    mp.add_tx(REMOTE, tx)

    async def main(reg: ResourceRegistry) -> tuple[Any, Any]:
        reader = map_tx_submission_mempool_reader(
            INST.tx_forget_validated, get_mempool_reader(mp, INST, reg)
        )
        return reader, await reader.mempool_get_snapshot()

    with with_registry() as reg:
        reader, snap = asyncio.run(main(reg))
    assert reader.mempool_zero_idx == 0
    assert snap.mempool_tx_ids_after(0) == [(tx.simple_gen_tx_id, 1, m.gen_tx_size(tx))]
    assert snap.mempool_lookup_tx(1) == tx
    assert snap.mempool_lookup_tx(2) is None
    assert snap.mempool_has_tx(tx.simple_gen_tx_id)
    assert not snap.mempool_has_tx(_spend(4).simple_gen_tx_id)


# --------------------------------------------------------------------------
# The writer and the bridge: timeouts and cancels
# --------------------------------------------------------------------------


def test_writer_raises_exn_mempool_timeout_and_stops_the_batch() -> None:
    """Past the hard limit a remote add throws (Update.hs:284-292); ``mapM`` stops there (API.hs:360).

    The exception leaves ``mempoolAddTxs``; the next tx of the batch is never
    tried (no ``TraceMempoolAttemptingAdd`` for it) and nothing is added.
    """
    clock = m.SimClock()
    events: list[Any] = []
    mp = _mempool(
        inst=_SlowInstances(clock, _ms(300)),
        clock=clock,
        timeouts=MempoolTimeoutConfig(_ms(100), _ms(200), _ms(500)),
        events=events,
    )

    async def main(reg: ResourceRegistry) -> None:
        writer = get_mempool_writer(mp, INST, reg)
        with pytest.raises(ExnMempoolTimeout) as exc:
            await writer.mempool_add_txs([_spend(0), _spend(1)])
        assert exc.value.duration == Fraction(3, 10)
        assert exc.value.tx == _spend(0)

    with with_registry() as reg:
        asyncio.run(main(reg))
    attempts = [e.tx for e in events if isinstance(e, TraceMempoolAttemptingAdd)]
    assert attempts == [_spend(0)]
    assert _ids(mp) == []
    assert _fifos_free(mp)
    assert _ended(_bridge_threads()) == []


def test_cancelled_blocked_add_leaves_both_fifos() -> None:
    """A cancelled peer's add, blocked on a full mempool, is cancelled through the registry.

    Haskell's inbound thread is the one blocked in ``addTx``; killing it
    unwinds ``withMVar remoteFifo``/``withMVar allFifo`` (Update.hs:98-102).
    Capacity 512 (override 100, rounded up to one block, Capacity.hs:71-90)
    holds ten 49-byte txs; the eleventh blocks holding both FIFOs and a
    second peer's add queues on the remote FIFO. Cancelling both leaves the
    FIFOs free, adds nothing, and the mempool takes adds again.
    """
    mp = _mempool(override=100)
    for i in range(10):
        assert isinstance(mp.add_tx(REMOTE, _spend(i)), MempoolTxAdded)

    async def main(reg: ResourceRegistry) -> None:
        w = get_mempool_writer(mp, INST, reg)
        env = mp.mp_env
        first = asyncio.ensure_future(w.mempool_add_txs([_spend(10)]))
        await _await(lambda: env.mp_env_add_txs_all_fifo._state.value[0])  # noqa: SLF001
        second = asyncio.ensure_future(w.mempool_add_txs([_spend(11)]))
        await _await(lambda: len(env.mp_env_add_txs_remote_fifo._state.value[1]) == 1)  # noqa: SLF001
        assert len(_bridge_threads()) == 2
        for task in (second, first):
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert _ended(_bridge_threads()) == []
        assert _fifos_free(mp)
        assert len(_ids(mp)) == 10
        mp.remove_txs_even_if_valid([_spend(0).simple_gen_tx_id])
        assert await w.mempool_add_txs([_spend(12)]) == ([_spend(12).simple_gen_tx_id], [])

    with with_registry() as reg:
        asyncio.run(main(reg))


def test_closing_the_registry_cancels_a_blocked_add() -> None:
    """The bridge's thread belongs to the registry: closing it cancels the add (RR ``closeRegistry``) and frees the FIFOs.

    The registry closes while the loop is stopped; when the loop runs again
    the awaiting coroutine ends with ``CancelledError`` on its own (no
    ``task.cancel()``), never with the worker's ``AsyncCancelled``.
    """
    mp = _mempool(override=100)
    for i in range(10):
        mp.add_tx(REMOTE, _spend(i))
    loop = asyncio.new_event_loop()
    try:
        with with_registry() as reg:
            w = get_mempool_writer(mp, INST, reg)
            task = loop.create_task(w.mempool_add_txs([_spend(10)]))

            async def blocked() -> None:
                await _await(lambda: mp.mp_env.mp_env_add_txs_all_fifo._state.value[0])  # noqa: SLF001

            loop.run_until_complete(blocked())
            assert len(_bridge_threads()) == 1
        assert _ended(_bridge_threads()) == []
        assert _fifos_free(mp)
        assert len(_ids(mp)) == 10
        with pytest.raises(asyncio.CancelledError):
            loop.run_until_complete(task)
        assert task.cancelled()
    finally:
        loop.close()


def test_closing_the_registry_while_the_loop_runs_ends_only_that_add() -> None:
    """``closeRegistry`` cancels only the threads the registry owns (RR:1312-1359, ``closeRegistry``).

    In Haskell the thread running ``addTxs`` is the inbound mini-protocol
    thread itself (NodeKernel.hs:622-623; V1.hs:314), so closing its registry
    ends that one mini-protocol and every other thread keeps running. Here the
    registry is closed on the event loop's thread while the loop runs and an
    unrelated coroutine is active: the bridge's coroutine must end with
    ``CancelledError``, the bystander must complete, and both FIFOs must be free.
    """
    mp = _mempool(override=100)
    for i in range(10):
        mp.add_tx(REMOTE, _spend(i))

    async def bystander() -> str:
        for _ in range(20):
            await asyncio.sleep(0.005)
        return "done"

    async def main() -> None:
        other = asyncio.ensure_future(bystander())
        with with_registry() as reg:
            w = get_mempool_writer(mp, INST, reg)
            task = asyncio.ensure_future(w.mempool_add_txs([_spend(10)]))
            await _await(lambda: mp.mp_env.mp_env_add_txs_all_fifo._state.value[0])  # noqa: SLF001
            assert len(_bridge_threads()) == 1
            assert not other.done()
        assert _ended(_bridge_threads()) == []
        assert _fifos_free(mp)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 10)
        assert task.cancelled()
        assert await other == "done"
        assert len(_ids(mp)) == 10

    asyncio.run(main())


class _GatedRegistry:
    """A registry whose forked threads wait at a gate before running the given body.

    A cancel that lands at the gate ends the thread before the bridge's action
    runs (the case where ``forkThread``'s thread is cancelled before its
    action starts, RR:1312-1359).
    """

    def __init__(self, reg: ResourceRegistry) -> None:
        self._reg = reg
        self.gate = threading.Event()

    def fork_thread(self, label: str, body: Callable[[], Any]) -> Any:
        def gated() -> Any:
            while not self.gate.is_set():  # a Python-level wait, so a cancel lands here
                time.sleep(0.001)
            return body()

        return self._reg.fork_thread(label, gated)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._reg, name)


def test_closing_the_registry_before_the_add_starts_ends_the_coroutine() -> None:
    """A bridge thread cancelled before its body runs still ends the awaiting coroutine (no hang)."""
    mp = _mempool()

    async def main() -> None:
        with with_registry() as reg:
            gated = _GatedRegistry(reg)
            w = get_mempool_writer(mp, INST, gated)  # type: ignore[arg-type]
            task = asyncio.ensure_future(w.mempool_add_txs([_spend(0)]))
            await _await(lambda: len(_bridge_threads()) == 1)
        assert _ended(_bridge_threads()) == []
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 10)
        assert task.cancelled()
        assert _ids(mp) == []
        assert _fifos_free(mp)

    asyncio.run(main())


def test_a_second_cancel_still_waits_for_the_thread() -> None:
    """Cancelling the coroutine again while it waits for its thread does not end it early.

    The Haskell inbound thread unwinds ``withMVar`` before it is gone
    (Update.hs:98-102); the coroutine standing for it must not finish before
    the add's thread has released both FIFOs.
    """
    mp = _mempool(override=100)
    for i in range(10):
        mp.add_tx(REMOTE, _spend(i))
    release = threading.Event()

    class _SlowCancelRegistry:
        """Delays each thread's cancel until ``release`` is set."""

        def __init__(self, reg: ResourceRegistry) -> None:
            self._reg = reg

        def fork_thread(self, label: str, body: Callable[[], Any]) -> Any:
            inner = self._reg.fork_thread(label, body)

            class _T:
                thread_label = inner.thread_label

                def cancel_thread(self) -> None:
                    release.wait(10)
                    inner.cancel_thread()

                def wait_thread(self) -> Any:
                    return inner.wait_thread()

                def add_done_callback(self, callback: Callable[[], None]) -> None:
                    inner.add_done_callback(callback)

            return _T()

        def __getattr__(self, name: str) -> Any:
            return getattr(self._reg, name)

    async def main(reg: ResourceRegistry) -> None:
        w = get_mempool_writer(mp, INST, _SlowCancelRegistry(reg))  # type: ignore[arg-type]
        task = asyncio.ensure_future(w.mempool_add_txs([_spend(10)]))
        await _await(lambda: mp.mp_env.mp_env_add_txs_all_fifo._state.value[0])  # noqa: SLF001
        task.cancel()
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _ended(_bridge_threads()) == []
        assert _fifos_free(mp)

    with with_registry() as reg:
        asyncio.run(main(reg))


@pytest.mark.parametrize("fails", [False, True])
def test_the_coroutine_gets_the_outcome_only_once_the_thread_is_unregistered(
    monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """The bridge hands over the outcome as ``waitThread`` would: after ``unregisterThread`` (m7.8.11b).

    ``waitThread = wait . threadAsync`` (RR:1289) returns once the Async's
    action is over, and the action is ``body'``, whose ``finally
    unregisterThread`` removes the thread's resource (RR:1333-1337). So a
    coroutine that has the result counts no resource for the thread
    (``countResources``, RR:1077-1084). The thread's unregistering is slowed
    here, so a bridge that handed the outcome over from inside the body
    would be seen with the thread still counted.
    """
    from vibe.core import resource_registry as rr

    label = "test.bridge.ordering"
    remove = rr._Registry._remove  # noqa: SLF001

    def slow_remove(self: Any, rid: int) -> Any:
        if threading.current_thread().name == label:  # the thread's own unregisterThread
            time.sleep(0.2)
        return remove(self, rid)

    monkeypatch.setattr(rr._Registry, "_remove", slow_remove)  # noqa: SLF001

    def action() -> int:
        if fails:
            raise ValueError("the action's own failure")
        return 42

    async def main(reg: ResourceRegistry) -> int:
        base = reg.count_resources()
        try:
            got = await tx_submission.call_in_registry_thread(reg, label, action)
        except ValueError:
            got = -1
        assert reg.count_resources() == base
        return got

    with with_registry() as reg:
        assert asyncio.run(main(reg)) == (-1 if fails else 42)


def test_empty_batch_adds_nothing() -> None:
    """``mapM`` over ``[]`` is ``pure []`` (API.hs:360): ``([], [])``, no attempt, no thread."""
    events: list[Any] = []
    mp = _mempool(events=events)

    async def main(reg: ResourceRegistry) -> Any:
        return await get_mempool_writer(mp, INST, reg).mempool_add_txs([])

    with with_registry() as reg:
        assert asyncio.run(main(reg)) == ([], [])
    assert events == []


# --------------------------------------------------------------------------
# The V1 inbound over the real mempool
# --------------------------------------------------------------------------


def _codec(table: dict[bytes, m.SimpleGenTx]) -> Any:
    """A TxSubmission2 codec for mock txs: txids as CBOR bytes, txs as their ``serialise`` bytes."""

    def enc_tx(tx: m.SimpleGenTx) -> bytes:
        raw = m.encode_mock_tx(tx.simple_gen_tx)
        table[raw] = tx
        return cbor2.dumps(raw)

    def dec_tx(d: Decoder) -> m.SimpleGenTx:
        return table[d.decode_bytes()]

    return ts.codec_tx_submission2(cbor2.dumps, lambda d: d.decode_bytes(), enc_tx, dec_tx)


class _End:
    def __init__(self, out: asyncio.Queue[bytes], inp: asyncio.Queue[bytes]) -> None:
        self._out, self._in = out, inp

    async def send(self, data: bytes) -> None:
        await self._out.put(data)

    async def recv(self) -> bytes:
        return await self._in.get()


def _channel_pair() -> tuple[_End, _End]:
    a: asyncio.Queue[bytes] = asyncio.Queue()
    b: asyncio.Queue[bytes] = asyncio.Queue()
    return _End(a, b), _End(b, a)


async def _outbound(
    channel: _End, codec: Any, out_mempool: MempoolImpl, reg: ResourceRegistry
) -> None:
    """A scripted outbound peer serving its mempool through the mapped reader (NodeToNode.hs:345).

    It announces the txs after the last index it announced, as many as
    asked, and serves the txs asked for by id; with nothing left for a
    blocking request it ends the protocol (``MsgDone``).
    """
    reader = map_tx_submission_mempool_reader(
        INST.tx_forget_validated, get_mempool_reader(out_mempool, INST, reg)
    )
    runner: ProtocolRunner[Any] = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=ts.TxSubmissionProtocol(),
        codec=codec,
        channel=channel,
        size_limits=ts.byte_limits_tx_submission2(),
        time_limits=ts.time_limits_tx_submission2(),
    )
    last = reader.mempool_zero_idx
    by_id: dict[bytes, int] = {}
    try:
        await runner.send_message(ts.MsgInit())
        while True:
            req = await runner.recv_message()
            snap = await reader.mempool_get_snapshot()
            if isinstance(req, ts.MsgRequestTxIds):
                new = snap.mempool_tx_ids_after(last)[: req.req]
                if req.blocking and not new:
                    await runner.send_message(ts.MsgDone())
                    return
                for txid, idx, _ in new:
                    by_id[txid] = idx
                if new:
                    last = new[-1][1]
                await runner.send_message(ts.MsgReplyTxIds(tuple((t, s) for t, _, s in new)))
            else:
                txs = (snap.mempool_lookup_tx(by_id[t]) for t in req.txids)
                await runner.send_message(ts.MsgReplyTxs(tuple(t for t in txs if t is not None)))
    finally:
        await runner.aclose()


async def _inbound_session(
    reg: ResourceRegistry, out_mempool: MempoolImpl, in_mempool: MempoolImpl
) -> tuple[list[object], BaseException | None]:
    """The V1 inbound with NodeToNode.hs:364-374's reader and writer, against :func:`_outbound`."""
    out_end, in_end = _channel_pair()
    codec = _codec({})
    traces: list[object] = []
    reader = map_tx_submission_mempool_reader(
        INST.tx_forget_validated, get_mempool_reader(in_mempool, INST, reg)
    )
    writer = get_mempool_writer(in_mempool, INST, reg)
    outbound = asyncio.ensure_future(_outbound(out_end, codec, out_mempool, reg))
    inbound = asyncio.ensure_future(
        v1.run_tx_submission_inbound(
            in_end, codec, reader, writer, init_delay=None, tracer=traces.append
        )
    )
    err: BaseException | None = None
    try:
        await asyncio.wait_for(inbound, 20)
    except Exception as e:  # noqa: BLE001 - the inbound's exit is what is checked
        err = e
    finally:
        outbound.cancel()
        await asyncio.gather(outbound, return_exceptions=True)
    return traces, err


def test_inbound_adds_through_the_writer_and_skips_known_txs() -> None:
    """V1 over the real mempool: rejections are only traced (V1.hs:314-329); known txs are not fetched (V1.hs:345-402).

    The outbound has four txs: one the inbound's mempool already holds
    (``mempoolHasTx``: acknowledged without a request), two valid spends and
    one with a missing input. The inbound adds the spends, traces the
    rejection, and the session ends cleanly at ``MsgDone``.
    """
    known, a, b = _spend(0), _spend(1), _spend(2)
    out_mp = _OutMempool([known, a, MISSING, b])
    in_mp = _mempool()
    in_mp.add_tx(REMOTE, known)

    async def main(reg: ResourceRegistry) -> Any:
        return await _inbound_session(reg, out_mp, in_mp)  # type: ignore[arg-type]

    with with_registry() as reg:
        traces, err = asyncio.run(main(reg))
    assert err is None
    assert _ids(in_mp) == [known.simple_gen_tx_id, a.simple_gen_tx_id, b.simple_gen_tx_id]
    collected = [t.txids for t in traces if isinstance(t, v1.TraceTxSubmissionCollected)]
    assert known.simple_gen_tx_id not in {i for c in collected for i in c}
    added = [i for t in traces if isinstance(t, v1.TraceTxInboundAddedToMempool) for i in t.txids]
    rejected = [
        i for t in traces if isinstance(t, v1.TraceTxInboundRejectedFromMempool) for i in t.txids
    ]
    assert sorted(added) == sorted([a.simple_gen_tx_id, b.simple_gen_tx_id])
    assert rejected == [MISSING.simple_gen_tx_id]
    processed = [t.count for t in traces if isinstance(t, v1.TraceTxSubmissionProcessed)]
    assert sum(c.ptxc_accepted for c in processed) == 2
    assert sum(c.ptxc_rejected for c in processed) == 1
    assert isinstance(traces[-1], v1.TraceTxInboundTerminated)


def test_hard_timeout_takes_the_inbound_down() -> None:
    """``ExnMempoolTimeout`` leaves ``mempoolAddTxs`` and the inbound (V1.hs:314; Update.hs:292).

    In Haskell it ends the mini-protocol thread and the mux takes the
    connection down (ouroboros-network ``tracing/Network/Mux/Tracing.hs:356-369``
    counts such exits as ``txsMempoolTimeoutHard``). The inbound traced the
    collection but never reached ``TraceTxSubmissionProcessed`` (V1.hs:310-329).
    """
    out_mp = _OutMempool([_spend(5)])
    in_mp = _timeout_mempool()

    async def main(reg: ResourceRegistry) -> Any:
        return await _inbound_session(reg, out_mp, in_mp)  # type: ignore[arg-type]

    with with_registry() as reg:
        traces, err = asyncio.run(main(reg))
    assert isinstance(err, ExnMempoolTimeout)
    assert err.tx == _spend(5)
    assert any(isinstance(t, v1.TraceTxSubmissionCollected) for t in traces)
    assert not any(isinstance(t, v1.TraceTxSubmissionProcessed) for t in traces)
    assert _ids(in_mp) == []
    assert _fifos_free(in_mp)


class _OutMempool:
    """An outbound peer's mempool holding exactly ``txs`` (valid or not), as Haskell's test mempool does.

    It answers ``getSnapshot`` with tickets 1.. in order; the reader under
    test converts it, so the outbound's announcements go through
    ``getMempoolReader`` too.
    """

    def __init__(self, txs: list[m.SimpleGenTx]) -> None:
        self.txs = [m.ValidatedSimpleGenTx(t) for t in txs]

    def get_snapshot(self, _stm: Any) -> Any:
        return _Snap(self.txs)


class _Snap:
    def __init__(self, txs: list[m.ValidatedSimpleGenTx]) -> None:
        self.txs = txs

    def snapshot_txs_after(self, ticket: int) -> list[tuple[Any, int, Any]]:
        return [(v, i, None) for i, v in enumerate(self.txs, 1) if i > ticket]

    def snapshot_lookup_tx(self, ticket: int) -> Any:
        return self.txs[ticket - 1] if 1 <= ticket <= len(self.txs) else None

    def snapshot_has_tx(self, txid: bytes) -> bool:
        return any(v.forget_validated_simple_gen_tx.simple_gen_tx_id == txid for v in self.txs)
