"""The traversing LocalStateQuery queries: range reads through the forker, on a worker thread (m7.8.13c).

Evidence, at the cardano-node 11.2.4 pins (ouroboros-consensus 88ae3dbc):

* ``GetUTxOWhole`` of the Conway era over the 11.2.4 devnet snapshot
  ``1349_db-analyser``, its ``tables`` file in a V2 LedgerDB read in chunks of
  two: the encoded result's SHA-256 and size are the ledger oracle's
  ``utxo_sha256``/``utxo_size`` of that snapshot (``digestNes``: ``serialize'
  eraProtVerLow (nes ^. utxoL)``, the bytes ``toEraCBOR @era`` writes for the
  query result, S:903-904);
* the reads are ``answerShelleyTraversingQueries``' ``loop`` (S:1130-1139):
  ``NoPreviousQuery``, then ``PreviousQueryWasUpTo`` the last key of each
  chunk, until an empty chunk;
* ``GetUTxOByAddress`` keeps exactly the outputs at the queried addresses
  (``shelleyQFTraverseTablesPredicate``, S:1053-1076); ``GetCBOR`` is
  ``mkSerialised (encodeShelleyResult maxBound q')`` (S:1104-1110);
* a query of an era before the ledger's fails with ``error "anachrony"`` on the
  first output it keeps (``ejectHardForkTxOut``, Cardano/Ledger.hs:149-162);
  Byron has no traversing query (QueryHF.hs:66, 115-119).

The byte-for-byte replies to cardano-cli's ``query utxo --whole-utxo`` and
``--address`` sessions, into the server and over the listener's socket, are
``tests/conformance/test_n2c_cli_vectors.py::test_lsq_session_through_vibe_server``.

The worker thread is vibe-only (gap entry "LocalStateQuery answers the
traversing queries on a worker thread"): Haskell answers in the connection's
own thread. These tests pin what the worker must preserve: the reply, an
exception ending the run with that exception, and the forker closed only after
the worker ended when the connection goes down mid-query. The ``MsgResult`` of
a traversing query is encoded on a worker thread too, and the peer sends the
same bytes the loop would have encoded.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano import query_hf
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import read_cardano_protocol_params
from vibe.cardano.consensus.hardfork.combinator.block import OneEraTipInfo
from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState, Past
from vibe.cardano.consensus.hardfork.history.summary import INIT_BOUND
from vibe.cardano.consensus.header_validation import AnnTip, HeaderState
from vibe.cardano.consensus.ledger import query as q
from vibe.cardano.consensus.ledger import snapshot as S
from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg, ExtLedgerState, TopLevelConfig
from vibe.cardano.consensus.ledger.tables import iter_tables
from vibe.cardano.consensus.miniprotocol.local_state_query import server as cs
from vibe.cardano.consensus.shelley import query as sq
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.consensus.shelley.query_result import encode_shelley_result
from vibe.cardano.consensus.shelley.snapshot_codec import decode_snapshot_tables
from vibe.cardano.ledger.core.address import decode_addr
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.network.node_to_client.local_state_query import codec as lsq_codec
from vibe.cardano.network.node_to_client.local_state_query import server as ns
from vibe.cardano.network.node_to_client.local_state_query import type as lsq
from vibe.cardano.network.node_to_client.local_state_query.type import VolatileTip
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.storage.ledger_db import api as ldb
from vibe.cardano.storage.ledger_db.ext_ledger import ExtLedgerApplyBlock
from vibe.cardano.testing.fakes.chain_db import FakeChainDB
from vibe.cardano.testing.ledger_db_v2 import open_ledger_db
from vibe.core.resource_registry import with_registry

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
LEDGER_VECTORS = ROOT / "tests/conformance/vectors/ledger"
SNAPSHOT = LEDGER_VECTORS / "devnet-conway/snapshot/1349_db-analyser"
ENV = LEDGER_VECTORS / "devnet-conway/env"
ORACLE_META = LEDGER_VECTORS / "apply_tx.meta.json"
NO_CFG = ExtLedgerCfg(TopLevelConfig(None, None, None, None, None, {}))
V15 = ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15
CONWAY = CardanoEra.CONWAY
BATCH = 2


def _whole(era: int = CONWAY) -> q.Query:
    return q.BlockQuery(q.QueryIfCurrent(era, sq.GetUTxOWhole()))


# ---------------------------------------------------------------------------
# A. The answers over the Haskell-written snapshot
# ---------------------------------------------------------------------------


class _Counting:
    """A read-only forker that records every range read's ``RangeQueryPrevious``."""

    def __init__(self, frk: Any) -> None:
        self.frk = frk
        self.prevs: list[Any] = []

    def roforker_get_ledger_state(self) -> Any:
        return self.frk.roforker_get_ledger_state()

    def roforker_range_read_tables(self, prev: Any) -> Any:
        self.prevs.append(prev)
        return self.frk.roforker_range_read_tables(prev)


@pytest.fixture(scope="module")
def snapshot_db() -> Any:
    """A V2 LedgerDB whose tip is the snapshot, its table the snapshot's ``tables`` file."""
    npc = build_node_configuration(["run", "--config", str(ENV / "configuration.yaml")])
    lcfg = cardano_ledger_config(read_cardano_protocol_params(npc.protocol_config))
    cfg = ExtLedgerCfg(TopLevelConfig(None, lcfg, None, None, None, {}))
    k = json.loads((ENV / "shelley-genesis.json").read_text())["securityParam"]
    ext = S.decode_ext_ledger_state((SNAPSHOT / "state").read_bytes())
    values = dict(
        iter_tables(decode_snapshot_tables(ext.ledger_state, (SNAPSHOT / "tables").read_bytes()))
    )
    db = open_ledger_db(
        int(k),
        ops=ExtLedgerApplyBlock(cfg),
        genesis_fn=lambda: (ext, values),
        query_batch_size=BATCH,
    )
    return db, values


def _answer(snapshot_db: Any, query: q.Query) -> tuple[Any, list[Any]]:
    """``answerQuery`` on a forker of the snapshot, allocated and freed in a registry."""
    db, _ = snapshot_db
    before = db.handle_balance()
    cdb = FakeChainDB([], codec=None, ledger_db=db.ldb)
    with with_registry() as rr:
        got = cs.chain_db_get_view(cdb, rr)(VolatileTip())
        assert not isinstance(got, (ldb.PointTooOld, ldb.PointNotOnChain))
        frk = _Counting(got[1])
        result = q.answer_query(NO_CFG, frk, query)
    assert db.handle_balance() == before
    return result, frk.prevs


def test_get_utxo_whole_is_the_haskell_utxo(snapshot_db: Any) -> None:
    """The whole Conway UTxO, read two entries at a time, encodes to the oracle's digest."""
    meta = json.loads(ORACLE_META.read_text())
    assert meta["chain"]["snapshot"] == SNAPSHOT.name
    want = meta["snapshot_digests"]
    utxo, prevs = _answer(snapshot_db, _whole())
    assert isinstance(utxo, UTxO)
    assert len(utxo.un_utxo) == want["utxo_size"] == 9
    data = encode_shelley_result(V15, CONWAY, sq.GetUTxOWhole(), utxo)
    assert hashlib.sha256(data).hexdigest() == want["utxo_sha256"]
    # loop (S:1130-1139): ceil(9 / 2) chunks, then the empty one that ends it.
    assert len(prevs) == 6
    assert prevs[0] == ldb.NoPreviousQuery()
    assert all(isinstance(p, ldb.PreviousQueryWasUpTo) for p in prevs[1:])
    assert len({p.tx_in for p in prevs[1:]}) == 5


def test_get_cbor_wraps_the_encoded_result(snapshot_db: Any) -> None:
    """``GetCBOR q``: ``mkSerialised (encodeShelleyResult maxBound q)`` of ``q``'s answer (S:1104-1110)."""
    whole, _ = _answer(snapshot_db, _whole())
    wrapped, _ = _answer(
        snapshot_db, q.BlockQuery(q.QueryIfCurrent(CONWAY, sq.GetCBOR(sq.GetUTxOWhole())))
    )
    assert wrapped == encode_shelley_result(V15, CONWAY, sq.GetUTxOWhole(), whole)


def test_get_utxo_by_address_keeps_the_outputs_at_those_addresses(snapshot_db: Any) -> None:
    """``shelleyQFTraverseTablesPredicate``: an output is kept iff its address was queried."""
    _, values = snapshot_db
    by_addr: dict[bytes, dict[Any, Any]] = {}
    for k, v in values.items():
        by_addr.setdefault(v.compact_addr(), {})[k] = v
    assert len(by_addr) > 1
    for raw, outs in by_addr.items():
        query = sq.GetUTxOByAddress(frozenset({decode_addr(raw)}))
        got, _ = _answer(snapshot_db, q.BlockQuery(q.QueryIfCurrent(CONWAY, query)))
        assert dict(got.un_utxo) == outs
    two = list(by_addr)[:2]
    query = sq.GetUTxOByAddress(frozenset(decode_addr(a) for a in two))
    got, _ = _answer(snapshot_db, q.BlockQuery(q.QueryIfCurrent(CONWAY, query)))
    assert dict(got.un_utxo) == by_addr[two[0]] | by_addr[two[1]]
    for addrs in (frozenset(), frozenset({decode_addr(bytes([0x60]) + bytes(28))})):
        got, prevs = _answer(
            snapshot_db, q.BlockQuery(q.QueryIfCurrent(CONWAY, sq.GetUTxOByAddress(addrs)))
        )
        assert got == UTxO({})
        assert len(prevs) == 6  # the whole table is still traversed


def test_an_earlier_eras_query_is_haskells_anachrony(snapshot_db: Any) -> None:
    """``ejectHardForkTxOut`` of a Conway output to Babbage is ``error "anachrony"`` (Ledger.hs:154-161).

    The walk answers at the query's era (HFQ:451-452); a query that keeps no
    output ejects nothing and answers the empty ``UTxO``.
    """
    with pytest.raises(query_hf.Anachrony, match="^anachrony$"):
        _answer(snapshot_db, _whole(CardanoEra.BABBAGE))
    got, _ = _answer(
        snapshot_db,
        q.BlockQuery(q.QueryIfCurrent(CardanoEra.BABBAGE, sq.GetUTxOByAddress(frozenset()))),
    )
    assert got == UTxO({})


def test_byron_has_no_traversing_query() -> None:
    """``answerCardanoQueryHF``'s Byron arm is ``case q' of {}`` (QueryHF.hs:66)."""
    with pytest.raises(TypeError, match="ByronBlock has no QFTraverseTables query"):
        query_hf.answer_block_query_hf_traverse(0, sq.GetUTxOWhole(), object())
    with pytest.raises(TypeError, match="ByronBlock has no QFTraverseTables query"):
        query_hf.query_ledger_get_traversing_filter(0)


# ---------------------------------------------------------------------------
# B. The worker thread of the LocalStateQuery server
# ---------------------------------------------------------------------------

GATE_TIMEOUT_S = 10.0  # generous: the gate is opened by the test as soon as the read is seen


def _conway_ext() -> ExtLedgerState:
    """A Conway-era hard fork ``ExtLedgerState`` whose header state is Conway's too."""
    past = tuple(Past(INIT_BOUND, INIT_BOUND) for _ in range(CONWAY))
    ledger = HardForkState(past, Current(INIT_BOUND, "conway-ledger"))
    cds = HardForkState(past, Current(INIT_BOUND, "conway-cds"))
    tip = AnnTip(1000, 5, OneEraTipInfo(CONWAY, b"\x11" * 32))
    return ExtLedgerState(ledger, HeaderState(tip, cds))


class _GatedForker:
    """A read-only forker whose first range read waits for ``gate`` and records the thread."""

    def __init__(self, fail: BaseException | None = None) -> None:
        self.ext = _conway_ext()
        self.values = {f"txin-{i}": f"txout-{i}" for i in range(3)}
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.events: list[str] = []
        self.read_threads: list[str] = []
        self.state_threads: list[str] = []
        self.fail = fail

    def roforker_get_ledger_state(self) -> ExtLedgerState:
        self.state_threads.append(threading.current_thread().name)
        return self.ext

    def roforker_range_read_tables(self, prev: Any) -> tuple[dict[Any, Any], Any]:
        self.read_threads.append(threading.current_thread().name)
        if isinstance(prev, ldb.NoPreviousQuery):
            self.events.append("enter")
            self.entered.set()
            try:
                deadline = time.monotonic() + GATE_TIMEOUT_S
                while not self.gate.wait(0.01):  # short waits: a cancel lands between them
                    if time.monotonic() > deadline:
                        raise TimeoutError("the gate was never opened")
                if self.fail is not None:
                    raise self.fail
            finally:
                self.events.append("exit")
            return dict(self.values), max(self.values)
        return {}, None

    def roforker_close(self) -> None:
        self.events.append("close")


def _get_view(frk: _GatedForker, rr: Any) -> cs.GetView:
    def get_view(_target: Any) -> Any:
        return rr.allocate(lambda _rid: frk, lambda f: f.roforker_close())

    return get_view


async def _acquired(frk: _GatedForker, rr: Any) -> Any:
    server = cs.local_state_query_server(NO_CFG, _get_view(frk, rr), rr)
    idle = await server.run_local_state_query_server()
    return (await idle.recv_msg_acquire(VolatileTip())).next


async def _until(flag: threading.Event) -> None:
    deadline = time.monotonic() + GATE_TIMEOUT_S
    while not flag.is_set():
        assert time.monotonic() < deadline, "the worker never started the read"
        await asyncio.sleep(0.005)


def test_a_traversing_query_runs_off_the_event_loop() -> None:
    """The loop keeps running while ``GetUTxOWhole`` reads; the read is in the run's worker thread."""
    frk = _GatedForker()

    async def main() -> Any:
        with with_registry() as rr:
            acquired = await _acquired(frk, rr)
            task = asyncio.create_task(acquired.recv_msg_query(_whole()))
            await _until(frk.entered)
            ticks = 0
            for _ in range(5):  # the loop is free while the worker waits at the gate
                await asyncio.sleep(0)
                ticks += 1
            assert not task.done()
            frk.gate.set()
            reply = await task
            assert ticks == 5
            return reply

    reply = asyncio.run(main())
    assert reply.result == UTxO(frk.values)
    assert set(frk.read_threads) == {cs.QUERY_THREAD_LABEL}
    assert frk.events == ["enter", "exit", "close"]


def test_the_other_queries_stay_on_the_event_loop() -> None:
    """``GetChainBlockNo`` (``QFNoTables``-like, O(1)) is answered in the loop's own thread."""
    frk = _GatedForker()

    async def main() -> Any:
        with with_registry() as rr:
            acquired = await _acquired(frk, rr)
            return threading.current_thread().name, await acquired.recv_msg_query(
                q.GetChainBlockNo()
            )

    loop_thread, reply = asyncio.run(main())
    assert reply.result == 5
    assert frk.state_threads == [loop_thread]
    assert frk.read_threads == []
    assert not cs.traverses_tables(q.GetChainBlockNo())
    assert not cs.traverses_tables(
        q.BlockQuery(q.QueryIfCurrent(CONWAY, sq.GetUTxOByTxIn(frozenset())))
    )
    assert cs.traverses_tables(
        q.BlockQuery(q.QueryIfCurrent(CONWAY, sq.GetCBOR(sq.GetUTxOWhole())))
    )


def test_the_workers_exception_ends_the_run_with_that_exception() -> None:
    """As an exception in Haskell's mini-protocol thread: this run ends, the registry closes the forker."""
    frk = _GatedForker(fail=RuntimeError("table read failed"))
    frk.gate.set()

    async def main() -> None:
        with with_registry() as rr:
            acquired = await _acquired(frk, rr)
            await acquired.recv_msg_query(_whole())

    with pytest.raises(RuntimeError, match="^table read failed$"):
        asyncio.run(main())
    assert frk.events == ["enter", "exit", "close"]


def test_a_closed_connection_cancels_the_worker_before_the_forker_closes() -> None:
    """Cancelling the server mid-query ends the worker first; the registry then closes the forker."""
    frk = _GatedForker()

    async def main() -> None:
        with with_registry() as rr:
            acquired = await _acquired(frk, rr)
            task = asyncio.create_task(acquired.recv_msg_query(_whole()))
            await _until(frk.entered)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert frk.events == ["enter", "exit"]  # the worker has ended, the forker is open

    asyncio.run(main())
    assert frk.events == ["enter", "exit", "close"]
    assert not frk.gate.is_set()


# ---------------------------------------------------------------------------
# C. The MsgResult of a traversing query is encoded on a worker thread too
# ---------------------------------------------------------------------------


class _GatedEncode:
    """A result encoder that waits for ``gate`` and records the thread it runs in.

    Run on ``loop_thread`` for a traversing answer, it fails at once instead of
    waiting: a gate the loop's own test code must open would never open.
    """

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.threads: list[str] = []
        self.events: list[str] = []
        self.loop_thread: str | None = None

    def __call__(self, _query: Any, result: Any) -> bytes:
        self.threads.append(threading.current_thread().name)
        if isinstance(result, UTxO) and not self.gate.is_set():
            self._wait_at_gate()  # the traversing query's answer, before the test opens the gate
        body = repr(sorted(result.un_utxo.items()) if isinstance(result, UTxO) else result)
        return b"\x59" + len(body).to_bytes(2, "big") + body.encode()  # a CBOR byte string

    def _wait_at_gate(self) -> None:
        self.events.append("enter")
        self.entered.set()
        if threading.current_thread().name == self.loop_thread:
            raise AssertionError("the traversing result was encoded on the event loop")
        try:
            deadline = time.monotonic() + GATE_TIMEOUT_S
            while not self.gate.wait(0.01):  # short waits: a cancel lands between them
                if time.monotonic() > deadline:
                    raise TimeoutError("the gate was never opened")
        finally:
            self.events.append("exit")


def _query_codec(enc: _GatedEncode) -> lsq_codec.LocalStateQueryCodec[Any, Any, Any]:
    """A codec whose one query is ``GetUTxOWhole`` (``[0]``) or ``GetChainBlockNo`` (``[1]``)."""

    def no_point(*_: Any) -> Any:
        raise AssertionError("no point is sent")

    def dec_query(d: Any) -> Any:
        assert d.decode_list_len() == 1
        return _whole() if d.decode_word() == 0 else q.GetChainBlockNo()

    def enc_query(query: Any) -> bytes:
        return b"\x81\x00" if cs.traverses_tables(query) else b"\x81\x01"

    return lsq_codec.codec_local_state_query(
        lsq.LocalStateQueryVersion.LocalStateQuery_V2,
        no_point,
        no_point,
        enc_query,
        dec_query,
        enc,
        no_point,
    )


class _Pipe:
    """One direction of an in-memory channel: ``send`` puts, ``recv`` takes."""

    def __init__(self) -> None:
        self.q: asyncio.Queue[bytes] = asyncio.Queue()

    async def send(self, data: bytes) -> None:
        await self.q.put(data)

    async def recv(self) -> bytes:
        return await self.q.get()


class _End:
    def __init__(self, out: _Pipe, inp: _Pipe) -> None:
        self.out, self.inp = out, inp

    async def send(self, data: bytes) -> None:
        await self.out.send(data)

    async def recv(self) -> bytes:
        return await self.inp.recv()


async def _peer_acquired(frk: _GatedForker, rr: Any, codec: Any) -> tuple[_End, asyncio.Task[Any]]:
    """The peer on a channel, its forker acquired; the client's end and the peer's task."""
    a, b = _Pipe(), _Pipe()
    client, server_end = _End(a, b), _End(b, a)
    server = cs.local_state_query_server(NO_CFG, _get_view(frk, rr), rr)
    peer = asyncio.create_task(ns.run_local_state_query_server_peer(server, codec, server_end))
    await client.send(codec.encode(lsq.STATE_IDLE, lsq.MsgAcquire(VolatileTip())))
    assert await client.recv() == codec.encode(lsq.STATE_ACQUIRING, lsq.MsgAcquired())
    return client, peer


def test_a_traversing_querys_result_is_encoded_off_the_event_loop() -> None:
    """The loop keeps running while ``MsgResult`` of ``GetUTxOWhole`` is encoded; the bytes are the loop's."""
    frk, enc = _GatedForker(), _GatedEncode()
    frk.gate.set()
    codec = _query_codec(enc)

    async def main() -> tuple[str, bytes, bytes, bytes]:
        loop_thread = enc.loop_thread = threading.current_thread().name
        with with_registry() as rr:
            client, peer = await _peer_acquired(frk, rr, codec)
            await client.send(codec.encode(lsq.STATE_ACQUIRED, lsq.MsgQuery(_whole())))
            reply = asyncio.create_task(client.recv())
            await _until(enc.entered)
            assert not peer.done(), peer.exception()
            for _ in range(5):  # the loop is free while the encoder waits at the gate
                await asyncio.sleep(0)
            assert not reply.done()
            enc.gate.set()
            got = await reply
            await client.send(codec.encode(lsq.STATE_ACQUIRED, lsq.MsgQuery(q.GetChainBlockNo())))
            small = await client.recv()
            await client.send(codec.encode(lsq.STATE_ACQUIRED, lsq.MsgRelease()))
            await client.send(codec.encode(lsq.STATE_IDLE, lsq.MsgDone()))
            await peer
        want = codec.encode(lsq.StateQuerying(_whole()), lsq.MsgResult(UTxO(frk.values)))
        return loop_thread, got, want, small

    loop_thread, got, want, small = asyncio.run(main())
    assert got == want
    assert small == _query_codec(_GatedEncode()).encode(
        lsq.StateQuerying(q.GetChainBlockNo()), lsq.MsgResult(5)
    )
    # The traversal's encode ran in the worker; the O(1) answer's on the loop,
    # and so did the test's own encode of ``want``.
    assert enc.threads == [cs.ENCODE_THREAD_LABEL, loop_thread, loop_thread]
    assert frk.events == ["enter", "exit", "close"]


def test_a_closed_connection_cancels_the_encoding_thread() -> None:
    """Cancelling the peer mid-encode ends the encoding thread before the cancellation propagates."""
    frk, enc = _GatedForker(), _GatedEncode()
    frk.gate.set()
    codec = _query_codec(enc)

    async def main() -> None:
        enc.loop_thread = threading.current_thread().name
        with with_registry() as rr:
            client, peer = await _peer_acquired(frk, rr, codec)
            await client.send(codec.encode(lsq.STATE_ACQUIRED, lsq.MsgQuery(_whole())))
            await _until(enc.entered)
            assert not peer.done(), peer.exception()
            peer.cancel()
            with pytest.raises(asyncio.CancelledError):
                await peer
            assert enc.events == ["enter", "exit"]  # the thread ended first
            assert frk.events == ["enter", "exit"]  # the forker is still open

    asyncio.run(main())
    assert frk.events == ["enter", "exit", "close"]
    assert not enc.gate.is_set()
