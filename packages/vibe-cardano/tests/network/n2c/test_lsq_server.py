"""The LocalStateQuery server against the Haskell tests and the live 11.2.4 session (m7.8.12b).

Three kinds of evidence, at the cardano-node 11.2.4 pins:

1. ``prop_localStateQueryServer`` (ouroboros-consensus 88ae3dbc,
   ``ouroboros-consensus/test/consensus-test/Test/Consensus/MiniProtocol/LocalStateQuery/Server.hs:97-300``),
   transcribed: a random ``BlockTree`` (``mkTree 0.2``, ``Test/Util/TestBlock.hs:902-990``),
   its preferred chain pushed into a real V2 LedgerDB with security
   parameter ``k``, and a permutation of ``n`` ``VolatileTip`` targets plus the
   ``SpecificPoint`` of every block of the tree, each acquired and queried by
   the Examples client. ``checkOutcome`` is verbatim (Server.hs:136-185).
2. ``prop_direct``/``prop_connect`` of ouroboros-network f4bf3dd0
   (``ouroboros-network/protocols/tests-lib/Ouroboros/Network/Protocol/LocalStateQuery/Test.hs:139-200``)
   with the Examples client and server (``.../LocalStateQuery/Examples.hs``),
   run through vibe's server loop and codec over a channel.
3. The frozen LocalStateQuery session of a live 11.2.4 node
   (``tests/conformance/vectors/network/n2c_sessions.jsonl``, rows 0-10, tip
   slot 1326, magic 42): the same bytes sent to vibe's server give
   Haskell's reply bytes.

Hypothesis runs derandomized (deterministic for a seed, as Antithesis needs).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import random
import shutil
import tempfile
from collections.abc import AsyncIterator, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import MIN_VERSION, Decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.blockchain_time import SystemStart
from vibe.cardano.consensus.config.supports_node import ByronBlockConfig, ShelleyBlockConfig
from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.header_validation import AnnTip, HeaderState
from vibe.cardano.consensus.ledger import query as q
from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg, ExtLedgerState, TopLevelConfig
from vibe.cardano.consensus.miniprotocol.local_state_query import server as cs
from vibe.cardano.consensus.miniprotocol.local_state_query.codec import (
    default_codec_local_state_query,
)
from vibe.cardano.network.block import (
    ORIGIN,
    HeaderFields,
    Origin,
    Point,
    encode_point,
    read_point,
)
from vibe.cardano.network.node_to_client.local_state_query import codec as lsq_codec
from vibe.cardano.network.node_to_client.local_state_query import server as ns
from vibe.cardano.network.node_to_client.local_state_query import type as lsq
from vibe.cardano.storage.ledger_db.api import ValidateSuccessful
from vibe.cardano.testing.fakes.chain_db import FakeChainDB
from vibe.cardano.testing.ledger_db_test_block import (
    TestBlock,
    TestBlockError,
    TestBlockLedger,
    TestLedger,
    gen_block,
    genesis,
)
from vibe.cardano.testing.ledger_db_v2 import open_ledger_db
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.resource_registry import with_registry

ROOT = Path(__file__).resolve().parents[5]
SESSIONS = ROOT / "tests/conformance/vectors/network/n2c_sessions.jsonl"
SESSIONS_META = ROOT / "tests/conformance/vectors/network/n2c_sessions.meta.json"

V19 = CARDANO_NODE_TO_CLIENT_VERSION_19


# ---------------------------------------------------------------------------
# Channels and the Examples client (LocalStateQuery/Examples.hs:21-66)
# ---------------------------------------------------------------------------


class _Pipe:
    """One direction of an in-memory channel: ``send`` puts, ``recv`` takes (``None`` at the end)."""

    def __init__(self) -> None:
        self.q: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def send(self, data: bytes) -> None:
        await self.q.put(data)

    async def recv(self) -> bytes | None:
        return await self.q.get()


class _End:
    """A channel end: sends on one pipe, receives from the other (``createConnectedChannels``)."""

    def __init__(self, out: _Pipe, inp: _Pipe) -> None:
        self.out, self.inp = out, inp

    async def send(self, data: bytes) -> None:
        await self.out.send(data)

    async def recv(self) -> bytes | None:
        return await self.inp.recv()


def _connected() -> tuple[_End, _End]:
    a, b = _Pipe(), _Pipe()
    return _End(a, b), _End(b, a)


async def _example_client(
    codec: lsq_codec.LocalStateQueryCodec[Any, Any, Any],
    channel: _End,
    inputs: list[tuple[lsq.Target, Any]],
) -> list[tuple[lsq.Target, lsq.AcquireFailure | Any]]:
    """``localStateQueryClient`` (Examples.hs:21-66) as raw messages through ``codec``.

    Acquire each target (``MsgAcquire`` from idle, ``MsgReAcquire`` once
    acquired); on ``MsgAcquired`` run the query; at the end ``MsgRelease`` if
    acquired, then ``MsgDone``.
    """
    from vibe.core.protocols.runner import ChannelReader

    reader = ChannelReader(channel)

    async def send(f: lsq.State, msg: object) -> None:
        await channel.send(codec.encode(f, msg))  # type: ignore[arg-type]

    async def recv(stok: lsq.LocalStateQueryState, f: lsq.State) -> object:
        msg, rest = codec.decode(stok, f, await reader.read(stok))
        assert rest == b""
        return msg

    acc: list[tuple[lsq.Target, Any]] = []
    acquired = False
    for tgt, query in inputs:
        if acquired:
            await send(lsq.STATE_ACQUIRED, lsq.MsgReAcquire(tgt))
        else:
            await send(lsq.STATE_IDLE, lsq.MsgAcquire(tgt))
        reply = await recv(lsq.StAcquiring, lsq.STATE_ACQUIRING)
        if isinstance(reply, lsq.MsgFailure):
            acc.append((tgt, reply.failure))
            acquired = False
            continue
        assert isinstance(reply, lsq.MsgAcquired)
        await send(lsq.STATE_ACQUIRED, lsq.MsgQuery(query))
        result = await recv(lsq.StQuerying, lsq.StateQuerying(query))
        assert isinstance(result, lsq.MsgResult)
        acc.append((tgt, result.result))
        acquired = True
    if acquired:
        await send(lsq.STATE_ACQUIRED, lsq.MsgRelease())
    await send(lsq.STATE_IDLE, lsq.MsgDone())
    return acc


async def _connect(
    codec: lsq_codec.LocalStateQueryCodec[Any, Any, Any],
    server: ns.LocalStateQueryServer[Any],
    inputs: list[tuple[lsq.Target, Any]],
) -> tuple[list[tuple[lsq.Target, Any]], Any]:
    """``runConnectedPeers`` of the Examples client and ``server`` (Test.hs:202-224)."""
    client_end, server_end = _connected()
    client = asyncio.create_task(_example_client(codec, client_end, inputs))
    done, trailing = await ns.run_local_state_query_server_peer(server, codec, server_end)
    assert trailing == b""
    return await client, done


# ---------------------------------------------------------------------------
# 2. prop_direct / prop_connect (ouroboros-network LocalStateQuery/Test.hs)
# ---------------------------------------------------------------------------


def _example_server(acquire: Any, answer: Any) -> ns.LocalStateQueryServer[None]:
    """``localStateQueryServer acquire answer`` of Examples.hs:68-100, as vibe's server records."""

    async def done() -> None:
        return None

    async def go_acquiring(tgt: lsq.Target) -> ns.ServerStAcquiring[None]:
        r = acquire(tgt)
        if isinstance(r, lsq.AcquireFailure):
            return ns.SendMsgFailure(r, idle)
        return ns.SendMsgAcquired(go_acquired(r))

    def go_acquired(state: Any) -> ns.ServerStAcquired[None]:
        async def on_query(query: Any) -> ns.SendMsgResult[None]:
            return ns.SendMsgResult(answer(state, query), go_acquired(state))

        async def on_release() -> ns.ServerStIdle[None]:
            return idle

        return ns.ServerStAcquired(on_query, go_acquiring, on_release)

    idle = ns.ServerStIdle(go_acquiring, done)

    async def run() -> ns.ServerStIdle[None]:
        return idle

    return ns.LocalStateQueryServer(run)


GET_THE_LEDGER_STATE = "GetTheLedgerState"  # Test.hs:111-113, the one query


def _enc_target(t: lsq.Target) -> bytes:
    """A ``MockLedgerState`` (a ``Target``) as CBOR for the test codec."""
    e = Encoder(MIN_VERSION)
    match t:
        case lsq.VolatileTip():
            e.encode_list_len(1)
            e.encode_word(0)
        case lsq.SpecificPoint(point=pt):
            e.encode_list_len(2)
            e.encode_word(1)
            e.encode_pre_encoded(encode_point(pt))
        case lsq.ImmutableTip():
            e.encode_list_len(1)
            e.encode_word(2)
    return e.result()


def _dec_target(d: Decoder) -> lsq.Target:
    n = d.decode_list_len()
    tag = d.decode_word()
    if (n, tag) == (1, 0):
        return lsq.VOLATILE_TIP
    if (n, tag) == (2, 1):
        return lsq.SpecificPoint(read_point(d, hash_size=None))
    assert (n, tag) == (1, 2)
    return lsq.IMMUTABLE_TIP


def _enc_query(_query: str) -> bytes:
    return b"\x80"


def _dec_query(d: Decoder) -> str:
    assert d.decode_list_len() == 0
    return GET_THE_LEDGER_STATE


MOCK_CODEC = lsq_codec.codec_local_state_query(
    lsq.LocalStateQueryVersion.LocalStateQuery_V2,
    encode_point,
    lambda d: read_point(d, hash_size=None),
    _enc_query,
    _dec_query,
    lambda _q, r: _enc_target(r),
    lambda _q, d: _dec_target(d),
)

_points = st.one_of(
    st.just(ORIGIN),
    st.builds(Point, st.integers(0, 2**64 - 1), st.binary(min_size=0, max_size=32)),
)
_targets = st.one_of(
    st.just(lsq.IMMUTABLE_TIP), st.builds(lsq.SpecificPoint, _points), st.just(lsq.VOLATILE_TIP)
)
_setup_data = st.dictionaries(
    _targets,
    st.one_of(st.none(), st.sampled_from(list(lsq.AcquireFailure))),
    max_size=12,
)


def _target_key(t: lsq.Target) -> tuple[int, Any]:
    """Derived ``Ord (Target point)``: ``VolatileTip < SpecificPoint p < ImmutableTip``; Origin first."""
    match t:
        case lsq.VolatileTip():
            return (0, ())
        case lsq.SpecificPoint(point=pt):
            return (1, (0,) if isinstance(pt, Origin) else (1, pt.slot, pt.hash))
        case lsq.ImmutableTip():
            return (2, ())
    raise TypeError(t)


@settings(max_examples=60, deadline=None, derandomize=True)
@given(_setup_data)
def test_prop_connect_examples_client_and_server(data: dict) -> None:
    """``prop_connect``/``prop_channel`` (Test.hs:172-224): the client gets exactly ``expected``."""
    items = sorted(data.items(), key=lambda kv: _target_key(kv[0]))  # Map.toList
    inputs = [(tgt, GET_THE_LEDGER_STATE) for tgt, _ in items]

    def acquire(tgt: lsq.Target) -> Any:
        failure = data[tgt]
        return failure if failure is not None else tgt  # MockLedgerState tgt

    expected = [(tgt, f if f is not None else tgt) for tgt, f in items]
    result, done = asyncio.run(
        _connect(MOCK_CODEC, _example_server(acquire, lambda s, _q: s), inputs)
    )
    assert result == expected
    assert done is None


def test_server_loop_rejects_a_message_of_the_wrong_state() -> None:
    """A client message the state does not allow is a codec failure: the connection ends."""

    async def run() -> None:
        client, server_end = _connected()
        server = _example_server(lambda t: t, lambda s, _q: s)
        task = asyncio.create_task(
            ns.run_local_state_query_server_peer(server, MOCK_CODEC, server_end)
        )
        await client.send(bytes.fromhex("8105"))  # MsgRelease in StIdle
        with pytest.raises(Exception, match="codecLocalStateQuery"):
            await task

    asyncio.run(run())


def test_server_loop_end_of_input_is_a_decoder_failure() -> None:
    """``recv`` returning ``Nothing`` while the server awaits fails the decoder (Driver.Simple)."""

    async def run() -> None:
        client, server_end = _connected()
        server = _example_server(lambda t: t, lambda s, _q: s)
        task = asyncio.create_task(
            ns.run_local_state_query_server_peer(server, MOCK_CODEC, server_end)
        )
        await client.out.q.put(None)
        with pytest.raises(DecoderFailure):
            await task

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 1. prop_localStateQueryServer (ouroboros-consensus LocalStateQuery/Server.hs)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Tree:
    """``Tree TestBlock`` of ``blockTree`` (TestBlock.hs:905-916)."""

    block: TestBlock
    children: tuple[_Tree, ...]


def _mk_tree(rnd: random.Random, n: int) -> list:
    """``mkTree 0.2 (replicate n ())`` (TestBlock.hs:953-976): a shape of nested lists."""

    def split(xs: list[int]) -> tuple[list[int], list[int]]:
        return xs[0::2], xs[1::2]

    def go(xs: list[int]) -> list:
        if len(xs) == 1:
            return []
        rest = xs[1:]
        left, right = split(rest)
        if rnd.random() >= 0.2 or not right:
            return [go(rest)]
        return [go(left), go(right)]

    return go(list(range(max(1, n))))


def _block_tree(shape: list) -> _Tree:
    """``blockTree``: the first child is the successor, each next child a fork (TestBlock.hs:905-916)."""

    def go(b: TestBlock, kids: list) -> _Tree:
        return _Tree(b, tuple(go(gen_block(b.point(), i), k) for i, k in enumerate(kids)))

    return go(gen_block(ORIGIN, 0), shape)


def _flatten(t: _Tree) -> list[TestBlock]:
    """``treeToBlocks = Tree.flatten``: preorder."""
    return [t.block, *(b for c in t.children for b in _flatten(c))]


def _paths(t: _Tree) -> list[list[TestBlock]]:
    """``nonEmptyPaths`` (TestBlock.hs:984-988), oldest first."""
    return [[t.block], *([t.block, *p] for c in t.children for p in _paths(c))]


def _preferred_chain(t: _Tree) -> list[TestBlock]:
    """``treePreferredChain emptyPerasWeightSnapshot``: the first longest path (stable ``sortOn Down``)."""
    best: list[TestBlock] = []
    for p in _paths(t):
        if len(p) > len(best):
            best = p
    return best


class _ExtTestBlockLedger:
    """``TestBlock``'s ledger with a header state: ``ExtLedgerState TestBlock`` for ``answerQuery``.

    The Haskell test asks ``BlockQuery QueryLedgerTip``, the ``TestBlock``
    ledger's own query; vibe answers for the Cardano block only, so this
    asks ``GetChainPoint``, the header state's tip, which here is always the
    last applied block's point too.
    """

    ledger_error = TestBlockError

    def __init__(self) -> None:
        self._inner = TestBlockLedger()

    def get_tip(self, state: ExtLedgerState) -> Any:
        return state.ledger_state.last_applied_point

    def get_block_key_sets(self, blk: TestBlock) -> Collection[Any]:
        return self._inner.get_block_key_sets(blk)

    @staticmethod
    def _ext(ls: TestLedger, blk: TestBlock) -> ExtLedgerState:
        f = blk.get_header_fields()
        return ExtLedgerState(ls, HeaderState(AnnTip(f.slot, f.block_no, f.hash), None))

    def tick_then_apply(
        self, evs: Any, blk: TestBlock, state: ExtLedgerState, values: Mapping[Any, Any]
    ) -> tuple[ExtLedgerState, dict]:
        ls, diffs = self._inner.tick_then_apply(evs, blk, state.ledger_state, values)
        return self._ext(ls, blk), diffs

    def tick_then_reapply(
        self, evs: Any, blk: TestBlock, state: ExtLedgerState, values: Mapping[Any, Any]
    ) -> tuple[ExtLedgerState, dict]:
        ls, diffs = self._inner.tick_then_reapply(evs, blk, state.ledger_state, values)
        return self._ext(ls, blk), diffs


def _ext_genesis() -> tuple[ExtLedgerState, dict]:
    ls, tables = genesis()
    return ExtLedgerState(ls, HeaderState(ORIGIN, None)), tables


def _top_level_codec() -> lsq_codec.LocalStateQueryCodec[Any, Any, Any]:
    """The node's codec, the listener's: ``cStateQueryCodec`` (NodeToClient.hs:215-223) at V19 and ``NodeToClientV_23``."""
    return default_codec_local_state_query(V19)


def _check_outcome(k: int, chain: list[TestBlock], outcome: list[tuple[lsq.Target, Any]]) -> None:
    """``checkOutcome`` (Server.hs:136-185), verbatim."""
    dropped = chain[: max(0, len(chain) - k)]  # Chain.drop k: the newest k go
    immutable_slot = dropped[-1].slot if dropped else None  # WithOrigin SlotNo
    on_chain = {b.point() for b in chain}
    for tgt, res in outcome:
        match tgt:
            case lsq.SpecificPoint(point=pt):
                if res is lsq.AcquireFailure.AcquireFailurePointNotOnChain:
                    assert pt not in on_chain, f"Point {pt} on chain, but got PointNotOnChain"
                elif res is lsq.AcquireFailure.AcquireFailurePointTooOld:
                    # pointSlot pt >= immutableSlot (Origin is the least WithOrigin)
                    newer = immutable_slot is None or pt.slot >= immutable_slot
                    assert not newer, f"Point {pt} newer than or at the immutable tip"
                else:
                    assert res == pt
            case lsq.VolatileTip() | lsq.ImmutableTip():
                assert not isinstance(res, lsq.AcquireFailure), f"acquire tip resulted in {res}"


@settings(max_examples=40, deadline=None, derandomize=True)
@given(
    st.integers(1, 100),  # SecurityParam: choose (1, 100) (Server.hs:321-323)
    st.integers(1, 100),  # QuickCheck's size for BlockTree (TestBlock.hs:943-945)
    st.randoms(use_true_random=False),
    st.integers(1, 10),  # Positive (Small Int)
    st.integers(0, 3),  # vibe: ImmutableTip targets too (checkOutcome's ImmutableTip arm)
)
def test_prop_local_state_query_server(
    k: int, size: int, rnd: random.Random, n: int, n_immutable: int
) -> None:
    """``prop_localStateQueryServer`` (Server.hs:97-124) over the real V2 LedgerDB and forker."""
    tree = _block_tree(_mk_tree(rnd, size))
    chain = _preferred_chain(tree)
    targets: list[lsq.Target] = [lsq.VOLATILE_TIP] * n + [lsq.IMMUTABLE_TIP] * n_immutable
    targets += [lsq.SpecificPoint(b.point()) for b in _flatten(tree)]
    rnd.shuffle(targets)  # permute p

    db = open_ledger_db(k, ops=_ExtTestBlockLedger(), genesis_fn=_ext_genesis)
    if chain:
        assert isinstance(db.validate(0, chain), ValidateSuccessful)
    cdb = FakeChainDB([], codec=None, ledger_db=db.ldb)
    cfg = ExtLedgerCfg(TopLevelConfig(None, None, None, None, None, {}))
    before = db.handle_balance()

    async def run() -> list[tuple[lsq.Target, Any]]:
        with with_registry() as rr:
            server = cs.local_state_query_server(cfg, cs.chain_db_get_view(cdb, rr), rr)
            inputs = [(t, q.GetChainPoint()) for t in targets]
            outcome, _ = await _connect(_top_level_codec(), server, inputs)
            # Only the last acquired forker can still be open; the release closed it.
            assert db.handle_balance() == before
            return outcome

    outcome = asyncio.run(run())
    assert len(outcome) == len(targets)
    _check_outcome(k, chain, outcome)
    assert db.handle_balance() == before


def test_acquire_failures_and_reacquire_release_close_the_forker() -> None:
    """``PointTooOld``/``PointNotOnChain`` map to ``[2,0]``/``[2,1]``; re-acquire and release close the forker."""
    chain: list[TestBlock] = []
    pt: Any = ORIGIN
    for _ in range(8):
        b = gen_block(pt)
        chain.append(b)
        pt = b.point()
    db = open_ledger_db(3, ops=_ExtTestBlockLedger(), genesis_fn=_ext_genesis)
    assert isinstance(db.validate(0, chain), ValidateSuccessful)
    cdb = FakeChainDB([], codec=None, ledger_db=db.ldb)
    cfg = ExtLedgerCfg(TopLevelConfig(None, None, None, None, None, {}))
    before = db.handle_balance()
    too_old = lsq.SpecificPoint(chain[1].point())
    off_chain = lsq.SpecificPoint(gen_block(chain[5].point(), 1).point())

    async def run() -> list[tuple[lsq.Target, Any]]:
        with with_registry() as rr:
            server = cs.local_state_query_server(cfg, cs.chain_db_get_view(cdb, rr), rr)
            inputs = [
                (lsq.VOLATILE_TIP, q.GetChainBlockNo()),
                (lsq.IMMUTABLE_TIP, q.GetChainPoint()),
                (too_old, q.GetChainPoint()),
                (off_chain, q.GetChainPoint()),
                (lsq.SpecificPoint(chain[6].point()), q.GetChainPoint()),
            ]
            return (await _connect(_top_level_codec(), server, inputs))[0]

    outcome = asyncio.run(run())
    assert outcome == [
        (lsq.VOLATILE_TIP, 8),
        (lsq.IMMUTABLE_TIP, chain[4].point()),  # anchor: 8 blocks, k = 3
        (too_old, lsq.AcquireFailure.AcquireFailurePointTooOld),
        (off_chain, lsq.AcquireFailure.AcquireFailurePointNotOnChain),
        (lsq.SpecificPoint(chain[6].point()), chain[6].point()),
    ]
    assert db.handle_balance() == before


def test_get_view_maps_every_target() -> None:
    """The protocol's ``Target`` and the LedgerDB's are one Haskell type (Type.hs:114-131)."""
    from vibe.cardano.storage.ledger_db import api as ldb

    pt = Point(3, b"\x01" * 32)
    assert cs.ledger_db_target(lsq.VOLATILE_TIP) == ldb.VolatileTip()
    assert cs.ledger_db_target(lsq.IMMUTABLE_TIP) == ldb.ImmutableTip()
    assert cs.ledger_db_target(lsq.SpecificPoint(pt)) == ldb.SpecificPoint(pt)
    with pytest.raises(TypeError):
        cs.ledger_db_target(pt)  # type: ignore[arg-type]


def test_an_unanswered_query_closes_the_connection() -> None:
    """``DebugLedgerConfig`` fails closed: ``UnsupportedQuery`` ends the server, no reply is sent."""
    chain = [gen_block(ORIGIN)]
    db = open_ledger_db(3, ops=_ExtTestBlockLedger(), genesis_fn=_ext_genesis)
    assert isinstance(db.validate(0, chain), ValidateSuccessful)
    cdb = FakeChainDB([], codec=None, ledger_db=db.ldb)
    cfg = ExtLedgerCfg(TopLevelConfig(None, None, None, None, None, {}))
    before = db.handle_balance()

    async def run() -> list[bytes]:
        client, server_end = _connected()
        with with_registry() as rr:
            server = cs.local_state_query_server(cfg, cs.chain_db_get_view(cdb, rr), rr)
            task = asyncio.create_task(
                ns.run_local_state_query_server_peer(server, _top_level_codec(), server_end)
            )
            await client.send(bytes.fromhex("8108"))  # MsgAcquire VolatileTip
            await client.send(bytes.fromhex("82038104"))  # MsgQuery DebugLedgerConfig
            with pytest.raises(q.UnsupportedQuery, match="DebugLedgerConfig"):
                await task
        replies = []
        while not client.inp.q.empty():
            replies.append(client.inp.q.get_nowait())
        return replies

    assert asyncio.run(run()) == [bytes.fromhex("8101")]
    assert db.handle_balance() == before  # the registry closed the acquired forker


# ---------------------------------------------------------------------------
# 3. The live 11.2.4 LocalStateQuery session (n2c_sessions.jsonl rows 0-10)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Blk:
    """A block of the capture fixture: only what the LedgerDB and the header state read."""

    slot: int
    block_no: int
    hash: bytes
    prev: bytes | None

    def point(self) -> Point:
        return Point(self.slot, self.hash)

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=self.hash)


class _FixtureLedger:
    """A ledger with no tables whose state is the header state of the last block."""

    ledger_error = TestBlockError

    def get_tip(self, state: ExtLedgerState) -> Any:
        return state.ledger_state

    def get_block_key_sets(self, blk: _Blk) -> Collection[Any]:
        return ()

    def tick_then_apply(
        self, evs: Any, blk: _Blk, state: ExtLedgerState, values: Mapping[Any, Any]
    ) -> tuple[ExtLedgerState, dict]:
        tip = state.ledger_state
        assert blk.prev == (None if isinstance(tip, Origin) else tip.hash)
        hs = HeaderState(AnnTip(blk.slot, blk.block_no, blk.hash), None)
        return ExtLedgerState(blk.point(), hs), {}

    tick_then_reapply = tick_then_apply


def _session_rows() -> list[dict]:
    rows = [json.loads(x) for x in SESSIONS.read_text().splitlines() if x]
    return [r for r in rows if r["session"] == "local-state-query"]


def _live_fixture() -> tuple[list[dict], Any, FakeChainDB, ExtLedgerCfg]:
    """The frozen session's rows, a LedgerDB at its tip, a ChainDB over it and the ``ExtLedgerCfg``.

    The volatile tip is the capture's tip (``n2c_sessions.meta.json``: slot
    1326, block 70, hash ``bc4ac93e…``) with the devnet's ``k = 5``, so the
    LedgerDB's anchor is five blocks back. Its Byron block config holds the
    capture devnet's start, which every Shelley era's config contradicts: the
    Cardano block answers ``GetSystemStart`` with the first era's value
    (``getSameConfigValue``, Node.hs:43-56, no check in a release build).
    """
    rows = _session_rows()
    assert [r["step"] for r in rows] == list(range(11))
    meta = json.loads(SESSIONS_META.read_text())["tip"]
    tip_hash = bytes.fromhex(meta["hash"])
    assert (meta["slot"], meta["block"]) == (1326, 70)

    blocks: list[_Blk] = []
    prev: bytes | None = None
    for n in range(1, meta["block"] + 1):
        h = tip_hash if n == meta["block"] else n.to_bytes(32, "big")
        slot = meta["slot"] if n == meta["block"] else n * 18
        blocks.append(_Blk(slot, n, h, prev))
        prev = h
    db = open_ledger_db(
        5,
        ops=_FixtureLedger(),
        genesis_fn=lambda: (ExtLedgerState(ORIGIN, HeaderState(ORIGIN, None)), {}),
    )
    assert isinstance(db.validate(0, blocks), ValidateSuccessful)
    cdb = FakeChainDB([], codec=None, ledger_db=db.ldb)

    start = SystemStart(datetime(2026, 12, 25, 22, 44, 45, tzinfo=UTC))
    wrong = SystemStart(datetime(2026, 12, 22, 1, 4, 47, tzinfo=UTC))
    block_cfgs = (
        ByronBlockConfig(start, 42),
        *(ShelleyBlockConfig(None, wrong, 42) for _ in range(6)),
    )
    cfg = ExtLedgerCfg(TopLevelConfig(None, None, block_cfgs, None, None, {}))
    return rows, db, cdb, cfg


@pytest.mark.golden  # the 11.2.4 node's frozen replies (m7.0.15: never skipped)
def test_live_session_replays_byte_for_byte() -> None:
    """Rows 0-10 sent to vibe's server give the 11.2.4 node's replies, byte for byte.

    The fixture is :func:`_live_fixture`.
    """
    rows, db, cdb, cfg = _live_fixture()
    before = db.handle_balance()

    async def run() -> None:
        client, server_end = _connected()
        with with_registry() as rr:
            server = cs.local_state_query_server(cfg, cs.chain_db_get_view(cdb, rr), rr)
            task = asyncio.create_task(
                ns.run_local_state_query_server_peer(server, _top_level_codec(), server_end)
            )
            for row in rows:
                await client.send(bytes.fromhex(row["sent_hex"]))
                if "received_hex" in row:
                    reply = await asyncio.wait_for(client.recv(), 5)
                    assert reply is not None
                    assert reply.hex() == row["received_hex"], row
            assert await asyncio.wait_for(task, 5) == (None, b"")
            assert client.inp.q.empty()
        assert db.handle_balance() == before

    asyncio.run(run())
    by_step = {r["step"]: r for r in rows}
    assert by_step[8]["received_hex"] == "820201"  # bogus point: PointNotOnChain
    assert by_step[9]["received_hex"] == "820200"  # Origin: PointTooOld


def test_default_codec_round_trips_the_live_session() -> None:
    """``default_codec_local_state_query`` reads and rewrites every message of rows 0-10.

    ``cStateQueryCodec`` (NodeToClient.hs:215-223) at ``CardanoNodeToClientVersion19``
    and ``NodeToClientV_23``: each client message decodes in its state and
    re-encodes to the bytes the client sent, and each of the 11.2.4 node's
    replies decodes in the state the query left and re-encodes to the node's bytes.
    """
    codec = default_codec_local_state_query(V19)
    state: tuple[Any, Any] = (lsq.StIdle, lsq.STATE_IDLE)
    checked = 0
    for row in _session_rows():
        sent = bytes.fromhex(row["sent_hex"])
        msg, rest = codec.decode(*state, sent)
        assert rest == b""
        assert codec.encode(state[1], msg) == sent, row
        checked += 1
        match msg:
            case lsq.MsgAcquire() | lsq.MsgReAcquire():
                state = (lsq.StAcquiring, lsq.STATE_ACQUIRING)
            case lsq.MsgQuery(query=query):
                state = (lsq.StQuerying, lsq.StateQuerying(query))
            case lsq.MsgRelease():
                state = (lsq.StIdle, lsq.STATE_IDLE)
                continue
            case lsq.MsgDone():
                break
        received = bytes.fromhex(row["received_hex"])
        got, rest = codec.decode(*state, received)
        assert rest == b""
        assert codec.encode(state[1], got) == received, row
        checked += 1
        idle = isinstance(got, lsq.MsgFailure)
        state = (lsq.StIdle, lsq.STATE_IDLE) if idle else (lsq.StAcquired, lsq.STATE_ACQUIRED)
    assert checked == 11 + 8  # every row sent, and the eight replies


# ---------------------------------------------------------------------------
# 4. The server on the running N2C listener (m7.8.12c)
# ---------------------------------------------------------------------------

LOCAL_STATE_QUERY = 7
_RESPONDER = 0x8000


@contextlib.asynccontextmanager
async def _listener(chain_db: Any, cfg: ExtLedgerCfg) -> AsyncIterator[str]:
    """``run_n2c_server`` with the node's ``TopLevelConfig`` and ChainDB, on a fresh socket.

    What the node passes at the ChainDB cutover (``mkHandlers NodeKernelArgs{cfg}
    NodeKernel{getChainDB}``, NodeToClient.hs:132-148; Node.hs:713-717).
    """
    from vibe.cardano.node.inbound_server import run_n2c_server

    from .test_n2c_server_cutover import MAGIC

    tmp = tempfile.mkdtemp(prefix="vn-lsq-")
    path = os.path.join(tmp, "node.socket")
    shutdown = asyncio.Event()
    task = asyncio.create_task(
        run_n2c_server(
            path, MAGIC, chain_db, None, shutdown, top_level_config=cfg.top_level_config
        )
    )
    for _ in range(500):
        if os.path.exists(path):
            break
        await asyncio.sleep(0.01)
    try:
        yield path
    finally:
        shutdown.set()
        await asyncio.wait_for(task, 10)
        shutil.rmtree(tmp, ignore_errors=True)


async def _lsq_reply(conn: Any, timeout: float = 5.0) -> bytes:
    """One LocalStateQuery message from the responder (every reply here fits one SDU)."""
    sdu = await conn.read_sdu(timeout)
    assert sdu is not None, "the listener closed the connection"
    mode_proto, payload = sdu
    assert mode_proto == _RESPONDER | LOCAL_STATE_QUERY, f"unexpected SDU {mode_proto:#06x}"
    return payload  # type: ignore[no-any-return]


async def _balanced(db: Any, before: Any, timeout: float = 2.0) -> bool:
    """True once the LedgerDB's handle balance is back to ``before`` (the server's side unwinds)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while db.handle_balance() != before:
        if asyncio.get_running_loop().time() > deadline:
            return False
        await asyncio.sleep(0.01)
    return True


@pytest.mark.golden  # the 11.2.4 node's frozen replies (m7.0.15: never skipped)
async def test_live_session_over_the_running_listener() -> None:
    """Rows 0-10 sent over the Unix socket get the 11.2.4 node's replies, then a restart.

    ``aStateQueryServer``: ``withRegistry $ \\rr -> Stateful.runPeer ...
    cStateQueryCodec channel StateIdle (localStateQueryServerPeer
    (hStateQueryServer rr))`` (NodeToClient.hs:467-479), registered as the
    responder of mini-protocol 7 (``responder``, NodeToClient.hs:513-515).
    Row 8 (an unknown point) is ``PointNotOnChain`` ``820201``, row 9
    (``Origin``, behind the anchor) ``PointTooOld`` ``820200``; rows 5 and 7
    (``MsgRelease``) and 10 (``MsgDone``) get no reply. ``MsgDone`` is a clean
    exit; the responder is started again with a fresh registry
    (network-mux Mux.hs:364-395, InboundGovernor.hs:458-470), so a new
    ``MsgAcquire`` in its own SDU is answered on the same connection.
    """
    from .test_n2c_server_cutover import _handshake_v23

    rows, db, cdb, cfg = _live_fixture()
    before = db.handle_balance()
    async with _listener(cdb, cfg) as path:
        conn = await _handshake_v23(path)
        try:
            for row in rows:
                await conn.send(LOCAL_STATE_QUERY, bytes.fromhex(row["sent_hex"]))
                if "received_hex" in row:
                    assert (await _lsq_reply(conn)).hex() == row["received_hex"], row
            assert await _balanced(db, before), "MsgDone left a forker open"
            await conn.send(LOCAL_STATE_QUERY, bytes.fromhex("8108"))  # the restarted run
            assert (await _lsq_reply(conn)).hex() == "8101"
            await conn.send(LOCAL_STATE_QUERY, bytes.fromhex("82038103"))  # GetChainPoint
            assert (await _lsq_reply(conn)).hex() == rows[2]["received_hex"]
        finally:
            conn.close()
        assert await _balanced(db, before), "the closed connection left a forker open"


async def test_unanswered_query_on_the_listener_closes_and_releases() -> None:
    """``DebugLedgerConfig`` (``82038104``, Ledger/Query.hs:443-447) fails closed on the socket.

    ``answer_query`` raises ``UnsupportedQuery`` (gap entry "LocalStateQuery
    fails closed"); the exception fails the mux (Mux.hs:614-621), so the
    client sees EOF with no ``MsgResult``, and ``withRegistry`` (NodeToClient.hs:473)
    closes the acquired forker.
    """
    from .test_n2c_server_cutover import _handshake_v23

    _rows, db, cdb, cfg = _live_fixture()
    before = db.handle_balance()
    async with _listener(cdb, cfg) as path:
        conn = await _handshake_v23(path)
        try:
            await conn.send(LOCAL_STATE_QUERY, bytes.fromhex("8108"))
            assert (await _lsq_reply(conn)).hex() == "8101"
            assert db.handle_balance() != before  # the forker is open
            await conn.send(LOCAL_STATE_QUERY, bytes.fromhex("82038104"))
            assert await conn.closes_within(1.0), "the listener answered or kept the connection"
        finally:
            conn.close()
        assert await _balanced(db, before), "the failed run left its forker open"


async def test_get_system_start_on_the_listener_reads_protocol_info_cardano() -> None:
    """``GetSystemStart`` answered from the config the node gives the listener (M7.8.12e).

    The node passes ``pInfoConfig`` of ``protocolInfoCardano`` to its N2C
    handlers (see :func:`_listener`). Before M7.8.12e that config had no block
    config, so the query raised and the connection closed.

    Now the listener answers as ``answerQuery`` does (Ledger/Query.hs:250-268),
    with the block config's system start, which is Byron's
    (``getSameConfigValue``, Node.hs:43-56).
    That is the devnet genesis start, 2026-12-22T01:04:47Z: ``UTCTime`` as
    ``[year, dayOfYear, picosecondsOfDay]``, here ``[2026, 356, 3887 * 10^12]``,
    the encoding of row 1 of the 11.2.4 capture.
    """
    import cbor2

    from vibe.cardano.consensus.hardfork.cardano.node import protocol_info_cardano
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import protocol_params_from_files
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.node.protocol.cardano import read_genesis_files
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs

    from .test_n2c_server_cutover import _handshake_v23

    env = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env"
    nc = build_node_configuration(["run", "--config", str(env / "configuration.yaml")])
    params = protocol_params_from_files(
        nc.protocol_config, read_genesis_files(nc.protocol_config, nc.protocol_files)
    )
    pinfo = protocol_info_cardano(io_has_fs(MountPoint(str(env))), params)
    _rows, db, cdb, _cfg = _live_fixture()
    cfg = ExtLedgerCfg(pinfo.pinfo_config)
    before = db.handle_balance()
    async with _listener(cdb, cfg) as path:
        conn = await _handshake_v23(path)
        try:
            await conn.send(LOCAL_STATE_QUERY, bytes.fromhex("8108"))  # MsgAcquire VolatileTip
            assert (await _lsq_reply(conn)).hex() == "8101"
            await conn.send(LOCAL_STATE_QUERY, bytes.fromhex("82038101"))  # GetSystemStart
            reply = await _lsq_reply(conn)
            assert reply == cbor2.dumps([4, [2026, 356, (3600 + 4 * 60 + 47) * 10**12]])
            await conn.send(LOCAL_STATE_QUERY, bytes.fromhex("8105"))  # MsgRelease
            assert await _balanced(db, before), "MsgRelease left the forker open"
        finally:
            conn.close()


async def test_client_closing_while_acquired_releases_the_forker() -> None:
    """A client that closes in ``StAcquired`` without ``MsgRelease`` leaves no forker behind.

    The mux ends, the responder is cancelled and its registry closes the
    forker (``withRegistry``, NodeToClient.hs:473); the listener then serves a
    new connection.
    """
    from .test_n2c_server_cutover import _handshake_v23

    _rows, db, cdb, cfg = _live_fixture()
    before = db.handle_balance()
    async with _listener(cdb, cfg) as path:
        conn = await _handshake_v23(path)
        await conn.send(LOCAL_STATE_QUERY, bytes.fromhex("8108"))
        assert (await _lsq_reply(conn)).hex() == "8101"
        conn.close()
        assert await _balanced(db, before), "the closed connection left its forker open"
        conn2 = await _handshake_v23(path)
        try:
            await conn2.send(LOCAL_STATE_QUERY, bytes.fromhex("8108"))
            assert (await _lsq_reply(conn2)).hex() == "8101"
            await conn2.send(LOCAL_STATE_QUERY, bytes.fromhex("8105"))  # MsgRelease
            assert await _balanced(db, before), "MsgRelease left the forker open"
        finally:
            conn2.close()
