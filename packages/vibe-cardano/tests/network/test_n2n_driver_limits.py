"""N2N chain-sync, block-fetch and tx-submission run under Haskell's per-state limits.

Sources (pins: ouroboros-network f4bf3dd0, ouroboros-consensus 88ae3dbc):

* the tables, read from the vendored Haskell and compared entry by entry:
  ``byteLimitsChainSync`` (ChainSync/Codec.hs:39-51), ``byteLimitsBlockFetch``
  and ``timeLimitsBlockFetch`` (BlockFetch/Codec.hs:34-68),
  ``byteLimitsTxSubmission2`` and ``timeLimitsTxSubmission2``
  (TxSubmission2/Codec.hs:46-88), ``timeLimitsChainSync``
  (cardano-diffusion .../ChainSync/Codec/TimeLimits.hs:43-87),
  ``minChainSyncTimeout``/``maxChainSyncTimeout`` (ChainSync/Codec.hs:56-63) and
  ``defaultChainSyncIdleTimeout`` (cardano-diffusion Diffusion/Configuration.hs:80-81);
* the five properties of
  cardano-diffusion/protocols/tests-lib/Cardano/Network/Protocol/ChainSync/Codec/TimeLimits/Test.hs;
* which limits each run uses: ouroboros-consensus
  ``Ouroboros/Consensus/Network/NodeToNode.hs:835-971`` (chain-sync client
  ``chainSyncTimeouts peerTrustable``, server ``IsNotTrustable``; block-fetch
  and tx-submission with their tables, both sides).

The live check (an adversarial peer growing a message past each state's byte
limit, or going silent past its time limit, against Haskell 11.2.4 and
against vibe) is deferred to the devnet: see
``infra/ledger-oracle/scripts/n2n_limits_probe.py`` and
``tests/conformance/test_n2n_limits_differential.py``.
"""

from __future__ import annotations

import asyncio
import random
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import cbor2
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.core_types import TxId
from vibe.cardano.network import blockfetch_protocol as bfp
from vibe.cardano.network import chainsync_protocol as csp
from vibe.cardano.network.block import HeaderFields, encode_tip
from vibe.cardano.network.blockfetch.codec import (
    encode_batch_done,
    encode_block,
    encode_start_batch,
)
from vibe.cardano.network.blockfetch_protocol import BlockFetchState
from vibe.cardano.network.blockfetch_server import run_block_fetch_server
from vibe.cardano.network.chainsync import (
    ORIGIN,
    Point,
    Tip,
    encode_await_reply,
    encode_intersect_found,
)
from vibe.cardano.network.chainsync_client import continue_forever
from vibe.cardano.network.chainsync_protocol import (
    ChainSyncProtocol,
    ChainSyncState,
    ChainSyncStateToken,
    CsMsgAwaitReply,
    CsMsgRequestNext,
)
from vibe.cardano.network.chainsync_server import run_chain_sync_headers_server
from vibe.cardano.network.txsubmission import codec as tsc
from vibe.cardano.network.txsubmission import inbound_v1, outbound, simple_mempool
from vibe.cardano.network.txsubmission.cardano_codec import cardano_codec_tx_submission2
from vibe.cardano.network.txsubmission.codec import TxSubmissionStateToken
from vibe.cardano.network.txsubmission.null_mempool import (
    DiscardingMempoolWriter,
    EmptyMempoolReader,
)
from vibe.cardano.serialization.gentx import GenTxId
from vibe.cardano.testing.fakes.chainsync_header_checks import UnvalidatedHeaderChecks
from vibe.core.protocols.limits import (
    LARGE_BYTE_LIMIT,
    LONG_WAIT,
    SHORT_WAIT,
    SMALL_BYTE_LIMIT,
    DecoderFailure,
    ExceededSizeLimit,
    ExceededTimeLimit,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
ON = ROOT / "vendor/ouroboros-network"
PROTOCOLS = ON / "ouroboros-network/protocols/lib/Ouroboros/Network/Protocol"
CS_CODEC = PROTOCOLS / "ChainSync/Codec.hs"
BF_CODEC = PROTOCOLS / "BlockFetch/Codec.hs"
TX_CODEC = PROTOCOLS / "TxSubmission2/Codec.hs"
CS_TIME_LIMITS = (
    ON / "cardano-diffusion/protocols/lib/Cardano/Network/Protocol/ChainSync/Codec/TimeLimits.hs"
)
DIFFUSION_CONFIG = ON / "cardano-diffusion/lib/Cardano/Network/Diffusion/Configuration.hs"

needs_vendor = pytest.mark.skipif(not CS_CODEC.exists(), reason="vendor not checked out")

# Haskell limit names -> our values.
VALUES = {
    "smallByteLimit": SMALL_BYTE_LIMIT,
    "largeByteLimit": LARGE_BYTE_LIMIT,
    "shortWait": SHORT_WAIT,
    "longWait": LONG_WAIT,
    "waitForever": None,
}


def _state_to_limit(path: Path, function: str) -> dict[str, str]:
    """The ``stateToLimit <pattern> = <value>`` lines of ``function``'s where block."""
    src = path.read_text()
    start = src.index(f"{function} = ")
    body = src[start:]
    m = re.search(r"\n\S", body[1:])
    body = body[: m.start() + 1] if m else body
    table = {}
    for pattern, value in re.findall(r"stateToLimit\s+(\S.*?)\s*=\s*(\w+)\s*$", body, re.M):
        if "notActiveState" in value or pattern.startswith("a@"):
            continue
        table[" ".join(pattern.strip("()").split())] = value
    return table


@needs_vendor
def test_byte_limits_chain_sync_match_haskell() -> None:
    hs = _state_to_limit(CS_CODEC, "byteLimitsChainSync")
    names = {
        "SingIdle": ChainSyncStateToken.StIdle,
        "SingNext SingCanAwait": ChainSyncStateToken.StNextCanAwait,
        "SingNext SingMustReply": ChainSyncStateToken.StNextMustReply,
        "SingIntersect": ChainSyncStateToken.StIntersect,
    }
    assert set(hs) == set(names)
    limits = csp.byte_limits_chain_sync()
    for pattern, token in names.items():
        assert limits.size_limit_for_state(token) == VALUES[hs[pattern]], pattern


@needs_vendor
@pytest.mark.parametrize(
    ("function", "py"),
    [
        ("byteLimitsBlockFetch", lambda: bfp.byte_limits_block_fetch().size_limit_for_state),
        ("timeLimitsBlockFetch", lambda: bfp.time_limits_block_fetch().time_limit_for_state),
    ],
)
def test_block_fetch_limits_match_haskell(function: str, py) -> None:
    hs = _state_to_limit(BF_CODEC, function)
    names = {
        "SingBFIdle": BlockFetchState.BFIdle,
        "SingBFBusy": BlockFetchState.BFBusy,
        "SingBFStreaming": BlockFetchState.BFStreaming,
    }
    assert set(hs) == set(names)
    for pattern, state in names.items():
        assert py()(state) == VALUES[hs[pattern]], pattern


@needs_vendor
@pytest.mark.parametrize(
    ("function", "py"),
    [
        (
            "byteLimitsTxSubmission2",
            lambda: tsc.byte_limits_tx_submission2().size_limit_for_state,
        ),
        (
            "timeLimitsTxSubmission2",
            lambda: tsc.time_limits_tx_submission2().time_limit_for_state,
        ),
    ],
)
def test_tx_submission_limits_match_haskell(function: str, py) -> None:
    hs = _state_to_limit(TX_CODEC, function)
    names = {
        "SingInit": TxSubmissionStateToken.StInit,
        "SingTxIds SingBlocking": TxSubmissionStateToken.StTxIdsBlocking,
        "SingTxIds SingNonBlocking": TxSubmissionStateToken.StTxIdsNonBlocking,
        "SingTxs": TxSubmissionStateToken.StTxs,
        "SingIdle": TxSubmissionStateToken.StIdle,
    }
    assert set(hs) == set(names)
    for pattern, token in names.items():
        assert py()(token) == VALUES[hs[pattern]], pattern


@needs_vendor
def test_chain_sync_timeout_constants_match_haskell() -> None:
    src = CS_CODEC.read_text()
    assert re.search(r"^minChainSyncTimeout = 601$", src, re.M)
    assert re.search(r"^maxChainSyncTimeout = 911$", src, re.M)
    assert csp.MIN_CHAIN_SYNC_TIMEOUT == 601.0
    assert csp.MAX_CHAIN_SYNC_TIMEOUT == 911.0
    cfg = DIFFUSION_CONFIG.read_text()
    assert re.search(r"^defaultChainSyncIdleTimeout = ChainSyncIdleTimeout 3373$", cfg, re.M)
    assert csp.DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT == 3373.0
    tl = CS_TIME_LIMITS.read_text()
    assert "stateToLimit SingIntersect            rnd = (shortWait, rnd)" in tl
    assert "stateToLimit (SingNext SingCanAwait)  rnd = (shortWait, rnd)" in tl
    assert "IsTrustable    -> (Nothing, rnd)" in tl
    assert "randomR ( realToFrac minChainSyncTimeout :: Double" in tl


# ---------------------------------------------------------------------------
# Cardano.Network.Protocol.ChainSync.Codec.TimeLimits.Test (all five properties)
# ---------------------------------------------------------------------------

# instance Arbitrary ChainSyncIdleTimeout (Test.hs:100-104): NoIdleTimeout or
# any DiffTime (from an arbitrary Rational, Test.hs:106-107).
idle_timeouts = st.one_of(st.none(), st.fractions().map(float).filter(lambda x: abs(x) < 1e12))
seeds = st.integers()


def _draw(idle: float | None, trustable: bool, token: ChainSyncStateToken, seed: int):
    limits = csp.time_limits_chain_sync(idle, trustable)
    return limits.time_limit_for_state_with_rnd(token, random.Random(seed))[0]


@given(trustable=st.booleans(), idle=idle_timeouts, seed=seeds)
@settings(max_examples=200)
def test_prop_short_wait_timeout_in_intersect(trustable, idle, seed) -> None:
    """Test.hs:38-46."""
    assert _draw(idle, trustable, ChainSyncStateToken.StIntersect, seed) == SHORT_WAIT


@given(trustable=st.booleans(), idle=idle_timeouts, seed=seeds)
@settings(max_examples=200)
def test_prop_short_wait_timeout_in_canawait(trustable, idle, seed) -> None:
    """Test.hs:48-56."""
    assert _draw(idle, trustable, ChainSyncStateToken.StNextCanAwait, seed) == SHORT_WAIT


@given(trustable=st.booleans(), idle=idle_timeouts, seed=seeds)
@settings(max_examples=200)
def test_prop_timeout_in_idle(trustable, idle, seed) -> None:
    """Test.hs:58-68: ``ChainSyncNoIdleTimeout`` -> Nothing, ``ChainSyncIdleTimeout t`` -> t."""
    assert _draw(idle, trustable, ChainSyncStateToken.StIdle, seed) == idle


@given(idle=idle_timeouts, seed=seeds)
@settings(max_examples=500)
def test_prop_timeout_range_for_not_trustable_in_mustreply(idle, seed) -> None:
    """Test.hs:70-83."""
    t = _draw(idle, False, ChainSyncStateToken.StNextMustReply, seed)
    assert t is not None
    assert csp.MIN_CHAIN_SYNC_TIMEOUT <= t <= csp.MAX_CHAIN_SYNC_TIMEOUT


@given(idle=idle_timeouts, seed=seeds)
@settings(max_examples=200)
def test_prop_no_timeout_for_trustable_peers_in_mustreply(idle, seed) -> None:
    """Test.hs:85-94."""
    assert _draw(idle, True, ChainSyncStateToken.StNextMustReply, seed) is None


def test_must_reply_timeout_is_drawn_per_state() -> None:
    """The draw advances the generator (TimeLimits.hs:75-86): two MustReply
    waits on one connection get independent timeouts.
    """
    limits = csp.time_limits_chain_sync(None, False)
    rnd = random.Random(7)
    a, rnd = limits.time_limit_for_state_with_rnd(ChainSyncStateToken.StNextMustReply, rnd)
    b, rnd = limits.time_limit_for_state_with_rnd(ChainSyncStateToken.StNextMustReply, rnd)
    assert a != b


def test_chain_sync_state_tokens() -> None:
    """MsgRequestNext -> StNext StCanAwait; MsgAwaitReply -> StNext StMustReply
    (ChainSync/Type.hs:112-120).
    """
    proto = ChainSyncProtocol()
    assert (
        proto.state_token(ChainSyncState.StNext, CsMsgRequestNext())
        is ChainSyncStateToken.StNextCanAwait
    )
    assert (
        proto.state_token(ChainSyncState.StNext, CsMsgAwaitReply())
        is ChainSyncStateToken.StNextMustReply
    )
    assert proto.state_token(ChainSyncState.StIdle, None) is ChainSyncStateToken.StIdle
    assert proto.state_token(ChainSyncState.StIntersect, None) is ChainSyncStateToken.StIntersect


# ---------------------------------------------------------------------------
# The runs enforce the limits (NodeToNode.hs:835-971)
# ---------------------------------------------------------------------------


class Feed:
    """A channel fed by the test; records what the node sends."""

    def __init__(self, *chunks: bytes) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.sent: list[bytes] = []
        for c in chunks:
            self.queue.put_nowait(c)

    def push(self, chunk: bytes) -> None:
        self.queue.put_nowait(chunk)

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def recv(self) -> bytes:
        return await self.queue.get()


# Message prefixes that are valid for the Haskell decoder of the state but
# never complete, cut to ``n`` bytes. Haskell's decoder stays DecodePartial
# on them until ``sz > limit`` (Driver/Limits.hs:314-317). The shapes of the
# consensus parts come from the CardanoNodeToNodeVersion2 goldens of the
# pinned ouroboros-consensus: GenTxId_Conway is ``82 06 58 20 <32>``,
# GenTx_Conway and Header_Conway start ``82 06 d8 18``, Block_Conway starts
# ``d8 18``.
GEN_TX_ID = bytes.fromhex("82065820") + bytes(range(32))
POINT = bytes.fromhex("82015820") + b"\x11" * 32  # [1, hash(32)]


def repeat(prefix: bytes, unit: bytes, n: int) -> bytes:
    """``prefix`` then ``unit`` again and again, cut to ``n`` bytes."""
    body = unit * ((n - len(prefix)) // len(unit) + 1)
    return (prefix + body)[:n]


def huge_bytes(prefix: bytes, n: int) -> bytes:
    """``prefix`` then the start of a 10 MB byte string, cut to ``n`` bytes."""
    head = prefix + b"\x5a" + (10_000_000).to_bytes(4, "big")
    return head + b"\x00" * (n - len(head))


def cs_idle(n: int) -> bytes:
    """MsgFindIntersect ``[4, [_ point, point, ...``: decodeList takes an
    indefinite list (ChainSync/Codec.hs:209-214) and every point is valid.
    """
    return repeat(b"\x82\x04\x9f", POINT, n)


def cs_next(n: int) -> bytes:
    """MsgRollBackward ``[3, [0, <10 MB hash>`` (decodePoint, Block.hs:417-428)."""
    return huge_bytes(b"\x83\x03\x82\x00", n)


def bf_idle(n: int) -> bytes:
    """MsgRequestRange ``[0, [0, <10 MB hash>`` (BlockFetch/Codec.hs:115-118)."""
    return huge_bytes(b"\x83\x00\x82\x00", n)


def bf_streaming(n: int) -> bytes:
    """MsgBlock ``[4, #6.24(<10 MB>)`` (BlockFetch/Codec.hs:122-123)."""
    return huge_bytes(b"\x82\x04\xd8\x18", n)


def ts_idle(n: int) -> bytes:
    """MsgRequestTxs ``[2, [_ txid, txid, ...`` (TxSubmission2/Codec.hs:428-431)."""
    return repeat(b"\x82\x02\x9f", GEN_TX_ID, n)


def ts_txids(n: int) -> bytes:
    """MsgReplyTxIds ``[1, [_ [txid, 100], ...`` (TxSubmission2/Codec.hs:407-426)."""
    return repeat(b"\x82\x01\x9f", b"\x82" + GEN_TX_ID + b"\x18\x64", n)


def oversize(make, limit: int) -> bytes:
    """``limit + 1`` bytes of a valid prefix: past the limit, still DecodePartial."""
    return make(limit + 1)


TIP = Tip(point=Point(slot=10, hash=b"\x11" * 32), block_number=5)


TS_CODEC = cardano_codec_tx_submission2()


def encode_init() -> bytes:
    return TS_CODEC.encode(tsc.MsgInit())


def encode_reply_tx_ids(txids: list[tuple[bytes, int]]) -> bytes:
    """``MsgReplyTxIds`` of Conway ``GenTxId``s with these hashes."""
    return TS_CODEC.encode(tsc.MsgReplyTxIds(tuple((GenTxId(6, TxId(h)), n) for h, n in txids)))


def _tx_outbound(feed: Feed):
    """The node's tx-submission client (``aTxSubmission2Client``) over a mempool with no transactions."""
    client = outbound.tx_submission_outbound(
        lambda _ev: None,
        10,
        simple_mempool.get_reader(lambda tx: tx, lambda _tx: 0, simple_mempool.empty()),
        None,
        continue_forever,
        registry=None,
    )
    return outbound.run_tx_submission_outbound(feed, client, codec=TS_CODEC)


def _tx_inbound(feed: Feed):
    """The node's tx-submission server, with no init delay."""
    return inbound_v1.run_tx_submission_inbound(
        feed, TS_CODEC, EmptyMempoolReader(), DiscardingMempoolWriter(), init_delay=None
    )


class _NoChain:
    """The ChainDB of the node's servers, never read: the run fails or waits first.

    ``new_follower`` is what ``run_chain_sync_headers_server`` opens
    (``chainSyncHeaderServerFollower``); the follower is only closed.
    """

    class _Flr:
        async def follower_close(self) -> None:
            pass

    async def new_follower(self, registry, chain_type, component):
        return self._Flr()

    async def stream(self, registry, component, lo, hi):  # pragma: no cover - not reached
        raise AssertionError


async def test_chain_sync_server_byte_limit_in_idle() -> None:
    feed = Feed(oversize(cs_idle, SMALL_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(run_chain_sync_headers_server(_NoChain(), feed), 5)  # type: ignore[arg-type]
    assert info.value.state is ChainSyncStateToken.StIdle


async def test_chain_sync_server_idle_timeout() -> None:
    """The server waits ``ChainSyncIdleTimeout`` in StIdle (``timeLimitsChainSync
    idleTimeout IsNotTrustable``, ``aChainSyncServer``, NodeToNode.hs:858-883).
    """
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(
            run_chain_sync_headers_server(_NoChain(), Feed(), idle_timeout=0.1),  # type: ignore[arg-type]
            5,
        )
    assert info.value.state is ChainSyncStateToken.StIdle


@dataclass(frozen=True, slots=True)
class _CsHdr:
    """A chain-sync header ``[slot, block_no, hash]`` with its ``HasHeader`` fields."""

    slot: int
    block_no: int
    hash: bytes

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=self.hash)


def _read_cs_hdr(d) -> _CsHdr:
    d.decode_list_len_of(3)
    return _CsHdr(d.decode_word64(), d.decode_word64(), d.decode_bytes())


def _cs_client(feed: Feed, candidates: list | None = None, control=None):
    """The consensus ``chainSyncClient`` of a node at genesis, under
    ``timeLimitsChainSync`` for a peer that is not trustable (the default of
    :func:`~vibe.cardano.network.chainsync_client.chain_sync_client`, which
    reads :data:`~vibe.cardano.network.chainsync_protocol.SHORT_WAIT`).
    """
    from vibe.cardano.consensus.header_validation import (
        HeaderState,
        HeaderStateHistory,
        HeaderStateWithTime,
    )
    from vibe.cardano.network import chainsync_client as csc
    from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment

    view = csc.ChainDbView(
        get_current_chain=lambda: AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, []),
        get_header_state_history=lambda: HeaderStateHistory(
            HeaderStateWithTime(HeaderState(ORIGIN, None), 0), ()
        ),
    )
    cfg = csc.ConfigEnv(
        security_param=4,
        chain_db_view=view,
        header_checks=UnvalidatedHeaderChecks(),
        read_header=_read_cs_hdr,
    )
    dyn = csc.DynamicEnv(
        set_candidate=(candidates.append if candidates is not None else lambda _c: None),
        set_latest_slot=lambda _s: None,
        control_message=control or csc.continue_forever,
    )
    return csc.chain_sync_client(cfg, dyn, feed)


async def test_chain_sync_client_intersect_short_wait(monkeypatch) -> None:
    monkeypatch.setattr(csp, "SHORT_WAIT", 0.1)
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(_cs_client(Feed()), 5)
    assert info.value.state is ChainSyncStateToken.StIntersect


async def test_chain_sync_client_can_await_short_wait(monkeypatch) -> None:
    """Silence after MsgRequestNext: StNext StCanAwait times out at shortWait."""
    monkeypatch.setattr(csp, "SHORT_WAIT", 0.1)
    feed = Feed(encode_intersect_found(ORIGIN, TIP))
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(_cs_client(feed), 5)
    assert info.value.state is ChainSyncStateToken.StNextCanAwait


async def test_chain_sync_client_must_reply_outlasts_short_wait(monkeypatch) -> None:
    """After MsgAwaitReply the token is StMustReply (601-911 s for an untrusted
    peer), so silence past shortWait does not time out.
    """
    from vibe.cardano.network.chainsync_client import ControlMessage

    monkeypatch.setattr(csp, "SHORT_WAIT", 0.1)
    hdr = _CsHdr(slot=1, block_no=0, hash=b"\x42" * 32)
    at_tip = Tip(point=Point(slot=hdr.slot, hash=hdr.hash), block_number=hdr.block_no)
    feed = Feed(encode_intersect_found(ORIGIN, Tip(ORIGIN, 0)), encode_await_reply())
    candidates: list = []

    def control() -> ControlMessage:
        # Terminate once the header is on the candidate: MsgDone, a clean end.
        if candidates and len(candidates[-1]) == 1:
            return ControlMessage.TERMINATE
        return ControlMessage.CONTINUE

    task = asyncio.create_task(_cs_client(feed, candidates, control))
    await asyncio.sleep(0.4)
    assert not task.done()
    feed.push(b"\x83\x02" + cbor2.dumps([hdr.slot, hdr.block_no, hdr.hash]) + encode_tip(at_tip))
    await asyncio.wait_for(task, 5)
    assert [h.hwt_header for h in candidates[-1].to_newest_first()] == [hdr]
    assert feed.sent[-1] == b"\x81\x07"  # MsgDone


async def test_chain_sync_client_byte_limit() -> None:
    feed = Feed(encode_intersect_found(ORIGIN, TIP), oversize(cs_next, SMALL_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(_cs_client(feed), 5)
    assert info.value.state is ChainSyncStateToken.StNextCanAwait


async def test_block_fetch_server_byte_limit_in_idle() -> None:
    feed = Feed(oversize(bf_idle, SMALL_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(run_block_fetch_server(_NoChain(), feed), 5)  # type: ignore[arg-type]
    assert info.value.state is BlockFetchState.BFIdle


async def test_block_fetch_server_waits_forever_in_idle(monkeypatch) -> None:
    """BFIdle is waitForever: silence never disconnects (``aBlockFetchServer``,
    NodeToNode.hs:918-933, under ``timeLimitsBlockFetch``).
    """
    monkeypatch.setitem(bfp.BLOCK_FETCH_TIME_LIMITS, BlockFetchState.BFBusy, 0.05)
    monkeypatch.setitem(bfp.BLOCK_FETCH_TIME_LIMITS, BlockFetchState.BFStreaming, 0.05)
    task = asyncio.create_task(run_block_fetch_server(_NoChain(), Feed()))  # type: ignore[arg-type]
    await asyncio.sleep(0.3)
    assert not task.done()
    task.cancel()


RANGE = (Point(slot=1, hash=b"\xaa" * 32), Point(slot=2, hash=b"\xbb" * 32))


@dataclass(frozen=True, slots=True)
class _Hdr:
    """A header with just a point (``HasHeader``)."""

    slot: int
    hash: bytes

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.slot, hash=self.hash)


@dataclass(frozen=True, slots=True)
class _Blk:
    """A block: the bytes inside ``MsgBlock``'s tag 24, for the one header."""

    header: _Hdr
    data: bytes

    def get_header_fields(self) -> HeaderFields:
        return self.header.get_header_fields()


HDR = _Hdr(RANGE[0].slot, RANGE[0].hash)


async def _client(feed: Feed, got: list[bytes] | None = None) -> None:
    """``blockFetchClient`` asked for the one-block range of :data:`HDR`; it
    terminates once the request is taken (the control message turns to
    ``Terminate``), so a normal run sends ``MsgClientDone`` after the batch.
    """
    from vibe.cardano.network.anchored_fragment import AnchoredFragment, AnchorGenesis
    from vibe.cardano.network.blockfetch_client import block_fetch_client
    from vibe.cardano.network.blockfetch_client_state import (
        AcknowledgedFetchRequest,
        FetchClientContext,
        FetchClientPolicy,
        FetchRequest,
        add_new_fetch_request,
        new_fetch_client_state_vars,
    )
    from vibe.cardano.network.chainsync_client import ControlMessage
    from vibe.cardano.network.peer_gsv import GSV, PeerGSV
    from vibe.cardano.serialization.cardano_block import decode_serialised

    ctrl = [ControlMessage.CONTINUE]

    def tracer(e: object) -> None:
        if isinstance(e, AcknowledgedFetchRequest):
            ctrl[0] = ControlMessage.TERMINATE

    async def add(_p: Point, b: _Blk) -> None:
        if got is not None:
            got.append(b.data)

    vars_ = new_fetch_client_state_vars()
    policy = FetchClientPolicy(
        block_fetch_size=lambda _h: 1_000_000,
        block_matches_header=lambda _h, b: b,
        add_fetched_block=add,
        header_forge_utc_time=lambda _h: datetime(2026, 1, 1, tzinfo=UTC),
    )
    gsv = PeerGSV(0, GSV(10**10, 2 * 10**6, 0), GSV(10**10, 2 * 10**6, 0))
    req = FetchRequest((AnchoredFragment.from_oldest_first(AnchorGenesis(), [HDR]),))
    add_new_fetch_request(tracer, policy.block_fetch_size, req, gsv, vars_)
    await block_fetch_client(
        FetchClientContext(policy=policy, state_vars=vars_, tracer=tracer),
        feed,
        control_message=lambda: ctrl[0],
        read_block=lambda d: _Blk(HDR, decode_serialised(d)),
    )


async def test_block_fetch_client_busy_long_wait(monkeypatch) -> None:
    monkeypatch.setitem(bfp.BLOCK_FETCH_TIME_LIMITS, BlockFetchState.BFBusy, 0.1)
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(_client(Feed()), 5)
    assert info.value.state is BlockFetchState.BFBusy


async def test_block_fetch_client_streams_a_large_block() -> None:
    """BFStreaming allows largeByteLimit; a 1 MB block in 12,288-byte SDUs arrives."""
    block = b"\x00" * 1_000_000
    msg = encode_block(block)
    feed = Feed(encode_start_batch(), *[msg[i : i + 12288] for i in range(0, len(msg), 12288)])
    feed.push(encode_batch_done())
    got: list[bytes] = []
    await asyncio.wait_for(_client(feed, got), 10)
    assert got == [block]
    assert feed.sent[-1] == b"\x81\x01"  # MsgClientDone


async def test_block_fetch_client_busy_cannot_grow() -> None:
    """Every BFBusy message is a one-item list (BlockFetch/Codec.hs:120-121), so
    no prefix grows: the first head of a byte string fails the decode at once.
    """
    feed = Feed(huge_bytes(b"", SMALL_BYTE_LIMIT + 1))
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(_client(feed), 5)
    assert info.value.state is BlockFetchState.BFBusy


async def test_block_fetch_client_streaming_byte_limit() -> None:
    feed = Feed(encode_start_batch(), oversize(bf_streaming, LARGE_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(_client(feed), 10)
    assert info.value.state is BlockFetchState.BFStreaming


async def test_tx_submission_server_init_cannot_grow() -> None:
    """StInit's only message is ``[6]`` (TxSubmission2/Codec.hs:395-396): no
    prefix grows, and a byte string where the list should be fails at once.
    """
    feed = Feed(huge_bytes(b"", SMALL_BYTE_LIMIT + 1))
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(_tx_inbound(feed), 5)
    assert info.value.state is TxSubmissionStateToken.StInit


async def test_tx_submission_server_byte_limit_in_blocking_txids() -> None:
    feed = Feed(encode_init(), oversize(ts_txids, LARGE_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(_tx_inbound(feed), 10)
    assert info.value.state is TxSubmissionStateToken.StTxIdsBlocking


async def test_tx_submission_server_blocking_txids_waits_forever(monkeypatch) -> None:
    monkeypatch.setitem(tsc.TX_SUBMISSION_TIME_LIMITS, TxSubmissionStateToken.StTxs, 0.05)
    monkeypatch.setitem(
        tsc.TX_SUBMISSION_TIME_LIMITS, TxSubmissionStateToken.StTxIdsNonBlocking, 0.05
    )
    task = asyncio.create_task(_tx_inbound(Feed(encode_init())))
    await asyncio.sleep(0.3)
    assert not task.done()  # StTxIds StBlocking: waitForever
    task.cancel()


async def test_tx_submission_server_txs_short_wait(monkeypatch) -> None:
    monkeypatch.setitem(tsc.TX_SUBMISSION_TIME_LIMITS, TxSubmissionStateToken.StTxs, 0.1)
    feed = Feed(encode_init(), encode_reply_tx_ids([(b"\x01" * 32, 100)]))
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(_tx_inbound(feed), 5)
    assert info.value.state is TxSubmissionStateToken.StTxs


async def test_tx_submission_client_byte_limit_in_idle() -> None:
    feed = Feed(oversize(ts_idle, SMALL_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(_tx_outbound(feed), 5)
    assert info.value.state is TxSubmissionStateToken.StIdle


async def test_tx_submission_large_txids_reply_is_within_limit() -> None:
    """StTxIds is largeByteLimit, not 65535 (TxSubmission2/Codec.hs:55-56): a
    100 KB MsgReplyTxIds gets past the driver and the decoder, to the
    inbound's own check that it is more than was asked for
    (``ProtocolErrorTxIdsNotRequested``, Inbound/V1.hs:236-237).
    """
    txids = [(i.to_bytes(32, "big"), 1000) for i in range(2500)]
    reply = encode_reply_tx_ids(txids)
    assert len(reply) > SMALL_BYTE_LIMIT
    feed = Feed(encode_init(), reply)
    with pytest.raises(inbound_v1.ProtocolErrorTxIdsNotRequested):
        await asyncio.wait_for(_tx_inbound(feed), 5)
