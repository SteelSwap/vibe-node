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
import logging
import random
import re
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.network import blockfetch_protocol as bfp
from vibe.cardano.network import chainsync_protocol as csp
from vibe.cardano.network import txsubmission_protocol as tsp
from vibe.cardano.network.blockfetch.codec import (
    encode_batch_done,
    encode_block,
    encode_start_batch,
)
from vibe.cardano.network.blockfetch_protocol import BlockFetchState
from vibe.cardano.network.chainsync import (
    ORIGIN,
    Point,
    Tip,
    encode_await_reply,
    encode_intersect_found,
    encode_roll_forward,
)
from vibe.cardano.network.chainsync_protocol import (
    ChainSyncProtocol,
    ChainSyncState,
    ChainSyncStateToken,
    CsMsgAwaitReply,
    CsMsgRequestNext,
)
from vibe.cardano.network.txsubmission.codec import encode_init, encode_reply_tx_ids
from vibe.cardano.network.txsubmission_protocol import TxSubmissionStateToken
from vibe.core.protocols.limits import (
    LARGE_BYTE_LIMIT,
    LONG_WAIT,
    SHORT_WAIT,
    SMALL_BYTE_LIMIT,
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
            lambda: tsp.byte_limits_tx_submission2().size_limit_for_state,
        ),
        (
            "timeLimitsTxSubmission2",
            lambda: tsp.time_limits_tx_submission2().time_limit_for_state,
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


def oversize(limit: int) -> bytes:
    """The first ``limit + 1`` bytes of a byte string that never ends in time."""
    head = bytes([0x5A]) + (limit * 4).to_bytes(4, "big")
    return head + b"\x00" * (limit + 1 - len(head))


TIP = Tip(point=Point(slot=10, hash=b"\x11" * 32), block_number=5)


class NoFollower:
    async def get_tip(self) -> Tip:  # pragma: no cover - never reached
        return TIP


async def test_chain_sync_server_byte_limit_in_idle() -> None:
    feed = Feed(oversize(SMALL_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(csp.run_chain_sync_server(feed, chain_provider=NoFollower()), 5)
    assert info.value.state is ChainSyncStateToken.StIdle


async def test_chain_sync_server_idle_timeout() -> None:
    """The server waits ``ChainSyncIdleTimeout`` in StIdle (IsNotTrustable)."""
    feed = Feed()
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(
            csp.run_chain_sync_server(feed, chain_provider=NoFollower(), idle_timeout=0.1), 5
        )
    assert info.value.state is ChainSyncStateToken.StIdle


async def _noop(*_a) -> None:
    pass


async def test_chain_sync_client_intersect_short_wait(monkeypatch) -> None:
    monkeypatch.setattr(csp, "SHORT_WAIT", 0.1)
    feed = Feed()
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(csp.run_chain_sync(feed, [ORIGIN], _noop, _noop), 5)
    assert info.value.state is ChainSyncStateToken.StIntersect


async def test_chain_sync_client_can_await_short_wait(monkeypatch) -> None:
    """Silence after MsgRequestNext: StNext StCanAwait times out at shortWait."""
    monkeypatch.setattr(csp, "SHORT_WAIT", 0.1)
    feed = Feed(encode_intersect_found(ORIGIN, TIP))
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(csp.run_chain_sync(feed, [ORIGIN], _noop, _noop), 5)
    assert info.value.state is ChainSyncStateToken.StNextCanAwait


async def test_chain_sync_client_must_reply_outlasts_short_wait(monkeypatch) -> None:
    """After MsgAwaitReply the token is StMustReply (601-911 s for an untrusted
    peer), so silence past shortWait does not time out.
    """
    monkeypatch.setattr(csp, "SHORT_WAIT", 0.1)
    feed = Feed(encode_intersect_found(ORIGIN, TIP), encode_await_reply())
    stop = asyncio.Event()
    got: list[bytes] = []

    async def on_fwd(header: bytes, tip: Tip) -> None:
        got.append(header)
        stop.set()

    task = asyncio.create_task(csp.run_chain_sync(feed, [ORIGIN], on_fwd, _noop, stop_event=stop))
    await asyncio.sleep(0.4)
    assert not task.done()
    feed.push(encode_roll_forward(b"\x42", TIP))
    await asyncio.wait_for(task, 5)
    assert got == [b"\x42"]


async def test_chain_sync_client_byte_limit() -> None:
    feed = Feed(encode_intersect_found(ORIGIN, TIP), oversize(SMALL_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(csp.run_chain_sync(feed, [ORIGIN], _noop, _noop), 5)
    assert info.value.state is ChainSyncStateToken.StNextCanAwait


class Blocks(bfp.BlockProvider):
    async def get_blocks(self, a, b):  # pragma: no cover - not reached
        return None


async def test_block_fetch_server_byte_limit_in_idle() -> None:
    feed = Feed(oversize(SMALL_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(bfp.run_block_fetch_server(feed, Blocks()), 5)
    assert info.value.state is BlockFetchState.BFIdle


async def test_block_fetch_server_waits_forever_in_idle(monkeypatch) -> None:
    """BFIdle is waitForever: silence never disconnects."""
    monkeypatch.setitem(bfp.BLOCK_FETCH_TIME_LIMITS, BlockFetchState.BFBusy, 0.05)
    monkeypatch.setitem(bfp.BLOCK_FETCH_TIME_LIMITS, BlockFetchState.BFStreaming, 0.05)
    task = asyncio.create_task(bfp.run_block_fetch_server(Feed(), Blocks()))
    await asyncio.sleep(0.3)
    assert not task.done()
    task.cancel()


RANGE = (Point(slot=1, hash=b"\xaa" * 32), Point(slot=2, hash=b"\xbb" * 32))


async def test_block_fetch_client_busy_long_wait(monkeypatch) -> None:
    monkeypatch.setitem(bfp.BLOCK_FETCH_TIME_LIMITS, BlockFetchState.BFBusy, 0.1)
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(bfp.run_block_fetch(Feed(), [RANGE], _noop), 5)
    assert info.value.state is BlockFetchState.BFBusy


async def test_block_fetch_client_streams_a_large_block() -> None:
    """BFStreaming allows largeByteLimit; a 1 MB block in 12,288-byte SDUs arrives."""
    block = b"\x00" * 1_000_000
    msg = encode_block(block)
    feed = Feed(encode_start_batch(), *[msg[i : i + 12288] for i in range(0, len(msg), 12288)])
    feed.push(encode_batch_done())
    got: list[bytes] = []

    async def on_block(b: bytes) -> None:
        got.append(b)

    await asyncio.wait_for(bfp.run_block_fetch(feed, [RANGE], on_block), 10)
    assert len(got) == 1


async def test_block_fetch_client_busy_byte_limit() -> None:
    feed = Feed(oversize(SMALL_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(bfp.run_block_fetch(feed, [RANGE], _noop), 5)
    assert info.value.state is BlockFetchState.BFBusy


async def _pipelined(feed: Feed, caplog) -> str:
    ranges: asyncio.Queue = asyncio.Queue()
    ranges.put_nowait(RANGE)
    stop = asyncio.Event()
    with caplog.at_level(logging.WARNING, logger="vibe.cardano.network.blockfetch_protocol"):
        await asyncio.wait_for(
            bfp.run_block_fetch_pipelined(
                feed, range_queue=ranges, on_block_received=_noop, stop_event=stop
            ),
            5,
        )
    return caplog.text


async def test_pipelined_block_fetch_malformed_cbor_ends_the_run(caplog) -> None:
    """NET-12: malformed CBOR used to be buffered forever ("incomplete, read
    more"). Haskell's decoder fails it: DecoderFailure, and the run ends.
    """
    text = await _pipelined(Feed(b"\x1c"), caplog)
    assert "DecoderFailure" in text


async def test_pipelined_block_fetch_busy_byte_limit(caplog) -> None:
    text = await _pipelined(Feed(oversize(SMALL_BYTE_LIMIT)), caplog)
    assert "ExceededSizeLimit" in text


async def test_pipelined_block_fetch_streaming_byte_limit(caplog) -> None:
    text = await _pipelined(Feed(encode_start_batch(), oversize(LARGE_BYTE_LIMIT)), caplog)
    assert "ExceededSizeLimit" in text


async def test_pipelined_block_fetch_busy_time_limit(monkeypatch, caplog) -> None:
    monkeypatch.setitem(bfp.BLOCK_FETCH_TIME_LIMITS, BlockFetchState.BFBusy, 0.1)
    text = await _pipelined(Feed(), caplog)
    assert "ExceededTimeLimit" in text


async def test_tx_submission_server_byte_limit_in_init() -> None:
    feed = Feed(oversize(SMALL_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(tsp.run_tx_submission_server(feed, _noop, _noop), 5)
    assert info.value.state is TxSubmissionStateToken.StInit


async def test_tx_submission_server_blocking_txids_waits_forever(monkeypatch) -> None:
    monkeypatch.setitem(tsp.TX_SUBMISSION_TIME_LIMITS, TxSubmissionStateToken.StTxs, 0.05)
    monkeypatch.setitem(
        tsp.TX_SUBMISSION_TIME_LIMITS, TxSubmissionStateToken.StTxIdsNonBlocking, 0.05
    )
    task = asyncio.create_task(tsp.run_tx_submission_server(Feed(encode_init()), _noop, _noop))
    await asyncio.sleep(0.3)
    assert not task.done()  # StTxIds StBlocking: waitForever
    task.cancel()


async def test_tx_submission_server_txs_short_wait(monkeypatch) -> None:
    monkeypatch.setitem(tsp.TX_SUBMISSION_TIME_LIMITS, TxSubmissionStateToken.StTxs, 0.1)
    feed = Feed(encode_init(), encode_reply_tx_ids([(b"\x01" * 32, 100)]))
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(tsp.run_tx_submission_server(feed, _noop, _noop), 5)
    assert info.value.state is TxSubmissionStateToken.StTxs


async def test_tx_submission_client_byte_limit_in_idle() -> None:
    feed = Feed(oversize(SMALL_BYTE_LIMIT))
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(tsp.run_tx_submission_client(feed, _noop, _noop), 5)
    assert info.value.state is TxSubmissionStateToken.StIdle


async def test_tx_submission_large_txids_reply_is_within_limit() -> None:
    """StTxIds is largeByteLimit, not 65535 (TxSubmission2/Codec.hs:55-56): a
    100 KB MsgReplyTxIds is accepted by the server.
    """
    txids = [(i.to_bytes(32, "big"), 1000) for i in range(2500)]
    reply = encode_reply_tx_ids(txids)
    assert len(reply) > SMALL_BYTE_LIMIT
    feed = Feed(encode_init(), reply)
    seen: list[int] = []

    async def on_ids(ids) -> None:
        seen.append(len(ids))
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(tsp.run_tx_submission_server(feed, on_ids, _noop), 5)
    assert seen == [2500]
