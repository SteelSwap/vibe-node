"""The N2N codecs fail on the first wrong token, as Haskell's incremental decoders do.

Haskell's driver runs the codec's ``cborg`` decoder on each chunk as it
arrives (``runDecoderWithLimit``, ouroboros-network f4bf3dd0
``framework/lib/Ouroboros/Network/Driver/Limits.hs:281-331``). The decoder
reads ``decodeListLen`` and ``decodeWord`` and then cases on
``(key, len, state)``; anything else is ``fail``, a ``DecoderFailure`` at
once, even though the message has not ended. A wrong prefix followed by
silence therefore disconnects at once in Haskell, also in ``waitForever``
states. vibe must do the same.

Evidence:

* the case tables, read from the vendored Haskell (``ChainSync/Codec.hs:145-193``,
  ``BlockFetch/Codec.hs:111-137``, ``TxSubmission2/Codec.hs:388-458``): every
  ``(state, key, len)`` the Haskell ``case`` accepts must stay open, and every
  other one must fail on its key;
* the inner decoders, transcribed with their lines: ``decodePoint`` and
  ``decodeTip`` (``api/lib/Ouroboros/Network/Block.hs:316-327, 417-428``),
  ``decodeList`` (``ChainSync/Codec.hs:209-214``), and tx-submission's
  ``decodeBool``/``decodeWord16``/``decodeListLenIndef``/``decodeListLenOf 2``
  and the empty blocking reply (``TxSubmission2/Codec.hs:398-438``);
* Haskell-produced bytes: messages built around every
  ``CardanoNodeToNodeVersion2`` golden header, block, transaction and
  transaction id of the pinned ouroboros-consensus pass the check whole, and
  stay open at every proper prefix.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from vibe.cardano.network import blockfetch_protocol as bfp
from vibe.cardano.network import chainsync_protocol as csp
from vibe.cardano.network.blockfetch_protocol import BlockFetchState
from vibe.cardano.network.blockfetch_server import run_block_fetch_server
from vibe.cardano.network.chainsync_client import continue_forever
from vibe.cardano.network.chainsync_protocol import ChainSyncStateToken
from vibe.cardano.network.chainsync_server import run_chain_sync_headers_server
from vibe.cardano.network.txsubmission import codec as tsc
from vibe.cardano.network.txsubmission import inbound_v1, outbound, simple_mempool
from vibe.cardano.network.txsubmission.cardano_codec import cardano_codec_tx_submission2
from vibe.cardano.network.txsubmission.codec import TxSubmissionStateToken
from vibe.cardano.network.txsubmission.null_mempool import (
    DiscardingMempoolWriter,
    EmptyMempoolReader,
)
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.protocols.runner import ChannelReader

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
PROTOCOLS = (
    ROOT / "vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol"
)
CS_CODEC = PROTOCOLS / "ChainSync/Codec.hs"
BF_CODEC = PROTOCOLS / "BlockFetch/Codec.hs"
TX_CODEC = PROTOCOLS / "TxSubmission2/Codec.hs"
GOLDEN_N2N = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "CardanoNodeToNodeVersion2"
)

needs_vendor = pytest.mark.skipif(not CS_CODEC.exists(), reason="vendor not checked out")
needs_goldens = pytest.mark.skipif(
    not GOLDEN_N2N.is_dir(), reason="vendor/ouroboros-consensus not checked out"
)

CS_TOKENS = {
    "SingIdle": [ChainSyncStateToken.StIdle],
    "SingNext SingCanAwait": [ChainSyncStateToken.StNextCanAwait],
    "SingNext tok": [ChainSyncStateToken.StNextCanAwait, ChainSyncStateToken.StNextMustReply],
    "SingIntersect": [ChainSyncStateToken.StIntersect],
}
BF_TOKENS = {
    "SingBFIdle": [BlockFetchState.BFIdle],
    "SingBFBusy": [BlockFetchState.BFBusy],
    "SingBFStreaming": [BlockFetchState.BFStreaming],
}
TX_TOKENS = {
    "SingInit": [TxSubmissionStateToken.StInit],
    "SingIdle": [TxSubmissionStateToken.StIdle],
    "SingTxIds b": [
        TxSubmissionStateToken.StTxIdsBlocking,
        TxSubmissionStateToken.StTxIdsNonBlocking,
    ],
    "SingTxIds SingBlocking": [TxSubmissionStateToken.StTxIdsBlocking],
    "SingTxs": [TxSubmissionStateToken.StTxs],
}


def _decode_body(path: Path) -> str:
    """The success cases of the codec's state-indexed ``decode``.

    From its ``len <- decodeListLen`` to the "failures per protocol state"
    comment that starts its ``fail`` cases.
    """
    src = path.read_text()
    m = re.search(r"len\s*<-\s*(?:CBOR\.)?decodeListLen\b", src)
    assert m is not None, path
    body = src[m.start() :]
    return body[: body.index("failures per protocol state")]


def _accepted(path: Path, order: str, tokens: dict[str, list]) -> set[tuple[object, int, int]]:
    """``(token, key, len)`` for every success case of the Haskell ``case``.

    ``order`` is the tuple order of the Haskell ``case`` expression.
    """
    out: set[tuple[object, int, int]] = set()
    case = r"^\s*\((\w[\w ]*), (\w[\w ]*), (\w[\w ]*)\) ->"
    for a, b, c in re.findall(case, _decode_body(path), re.M):
        fields = dict(zip(order.split(), (a, b, c), strict=True))
        if not (fields["key"].isdigit() and fields["len"].isdigit()):
            continue  # (SingDone, _, _) -> notActiveState
        for token in tokens[fields["stok"]]:
            out.add((token, int(fields["key"]), int(fields["len"])))
    return out


class Feed:
    def __init__(self, *chunks: bytes) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.sent: list[bytes] = []
        for c in chunks:
            self.queue.put_nowait(c)

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def recv(self) -> bytes:
        return await self.queue.get()


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    return bytes([major << 5 | 24, n])


async def _read(check, token, *chunks: bytes) -> str:
    """``"fail"``, ``"open"`` (partial: waiting for more) or ``"done"``."""
    reader = ChannelReader(Feed(*chunks), prefix_check=check)
    try:
        await asyncio.wait_for(reader.read(token), 0.05)
    except DecoderFailure:
        return "fail"
    except TimeoutError:
        return "open"
    return "done"


GRID = [(key, ln) for key in range(9) for ln in range(5)]


@needs_vendor
@pytest.mark.parametrize(
    ("path", "order", "tokens", "check"),
    [
        (CS_CODEC, "key len stok", CS_TOKENS, csp.chain_sync_prefix_check),
        (BF_CODEC, "stok key len", BF_TOKENS, bfp.block_fetch_prefix_check),
        (TX_CODEC, "stok len key", TX_TOKENS, tsc.tx_submission_prefix_check),
    ],
    ids=["chain-sync", "block-fetch", "tx-submission"],
)
async def test_key_and_length_follow_the_haskell_case_table(path, order, tokens, check) -> None:
    """``[len-head, key]`` and nothing more: open (or complete for a one-item
    message) exactly where the Haskell ``case`` has a branch; otherwise a
    DecoderFailure at once. A length-0 array is the exception: the decoder
    reads the key past the array's end, so it fails only on the next token.
    """
    accepted = _accepted(path, order, tokens)
    assert accepted, "no cases parsed"
    all_tokens = {t for ts in tokens.values() for t in ts}
    for token in all_tokens:
        for key, ln in GRID:
            prefix = _head(4, ln)
            got = await _read(check, token, prefix + _head(0, key))
            want = ("done" if ln == 1 else "open") if (token, key, ln) in accepted else "fail"
            assert got == want, (token, key, ln, got)
    # The cases parsed are the ones the codec has (a guard against a parse
    # that silently finds fewer).
    assert (
        len(accepted) == {"ChainSync": 10, "BlockFetch": 6, "TxSubmission2": 7}[path.parent.name]
    )


@pytest.mark.parametrize(
    ("check", "token"),
    [
        (csp.chain_sync_prefix_check, ChainSyncStateToken.StIdle),
        (bfp.block_fetch_prefix_check, BlockFetchState.BFIdle),
        (tsc.tx_submission_prefix_check, TxSubmissionStateToken.StInit),
    ],
)
async def test_a_message_is_a_definite_list(check, token) -> None:
    """``decodeListLen`` fails on anything but a definite-length array head:
    an indefinite array, a byte string (the old oversize vector), a map, a
    tag or an integer fail on their first byte.
    """
    for first in (b"\x9f", b"\x5a\x00\x98\x96\x80", b"\xa1", b"\xd8\x18", b"\x00", b"\x40"):
        assert await _read(check, token, first) == "fail", first.hex()


async def test_an_empty_list_waits_for_the_key_then_fails() -> None:
    """``[]``: ``decodeWord`` reads the next token, after the array (Codec.hs:146-147)."""
    check, token = csp.chain_sync_prefix_check, ChainSyncStateToken.StIdle
    assert await _read(check, token, b"\x80") == "open"
    assert await _read(check, token, b"\x80", b"\x00") == "fail"
    assert await _read(check, token, b"\x80\x81\x00") == "fail"


CS = csp.chain_sync_prefix_check
TS = tsc.tx_submission_prefix_check
BF = bfp.block_fetch_prefix_check
T = ChainSyncStateToken
X = TxSubmissionStateToken
HASH = b"\x58\x20" + b"\x22" * 32


@pytest.mark.parametrize(
    ("check", "token", "data", "want"),
    [
        # decodePoint (Block.hs:417-428): [] or [slot, hash]; other lengths fail.
        (CS, T.StIdle, b"\x82\x04\x81\x80", "done"),
        (CS, T.StIdle, b"\x82\x04\x81\x82\x05" + HASH, "done"),
        (CS, T.StIdle, b"\x82\x04\x81\x81", "fail"),
        (CS, T.StIdle, b"\x82\x04\x81\x83", "fail"),
        (CS, T.StIdle, b"\x82\x04\x81\x82\x20", "fail"),  # slot is decodeWord64
        # decodeList (ChainSync/Codec.hs:209-214): definite or indefinite.
        (CS, T.StIdle, b"\x82\x04\x9f\x80\x80\xff", "done"),
        (CS, T.StIdle, b"\x82\x04\x80", "done"),
        (CS, T.StIdle, b"\x82\x04\x05", "fail"),
        # decodeTip (Block.hs:316-327): decodeListLenOf 2, point, block number.
        (CS, T.StIntersect, b"\x82\x06\x82\x80\x00", "done"),
        (CS, T.StIntersect, b"\x82\x06\x83", "fail"),
        (CS, T.StIntersect, b"\x82\x06\x82\x80\x40", "fail"),
        (CS, T.StNextMustReply, b"\x83\x03\x80\x82\x80\x07", "done"),
        # MsgRequestTxIds (TxSubmission2/Codec.hs:398-405): bool, word16, word16.
        (TS, X.StIdle, b"\x84\x00\xf5\x03\x19\xff\xff", "done"),
        (TS, X.StIdle, b"\x84\x00\xf4\x1a\x00\x00\x00\x03\x0a", "done"),  # wide but fits
        (TS, X.StIdle, b"\x84\x00\x01", "fail"),
        (TS, X.StIdle, b"\x84\x00\xf6", "fail"),  # null is not a bool
        (TS, X.StIdle, b"\x84\x00\xf5\x1a\x00\x01\x00\x00", "fail"),  # > 0xffff
        # MsgReplyTxIds (Codec.hs:407-426): an indefinite list of [txid, word32].
        (TS, X.StTxIdsBlocking, b"\x82\x01\x80", "fail"),  # definite: decodeListLenIndef fails
        (TS, X.StTxIdsBlocking, b"\x82\x01\x9f\xff", "fail"),  # empty blocking reply
        (TS, X.StTxIdsNonBlocking, b"\x82\x01\x9f\xff", "done"),
        (TS, X.StTxIdsNonBlocking, b"\x82\x01\x9f\x83", "fail"),  # decodeListLenOf 2
        (
            TS,
            X.StTxIdsNonBlocking,
            b"\x82\x01\x9f\x82\x40\x1b" + b"\x00" * 3 + b"\x01" + b"\x00" * 4,
            "fail",
        ),
        (TS, X.StTxIdsNonBlocking, b"\x82\x01\x9f\x82\x40\x1a\xff\xff\xff\xff\xff", "done"),
        # MsgRequestTxs / MsgReplyTxs (Codec.hs:428-438): indefinite lists.
        (TS, X.StIdle, b"\x82\x02\x81\x40", "fail"),
        (TS, X.StTxs, b"\x82\x03\x81\x40", "fail"),
        (TS, X.StTxs, b"\x82\x03\x9f\x40\x40\xff", "done"),
        # MsgRequestRange (BlockFetch/Codec.hs:115-118): two points.
        (BF, BlockFetchState.BFIdle, b"\x83\x00\x80\x80", "done"),
        (BF, BlockFetchState.BFIdle, b"\x83\x00\x80\x05", "fail"),
    ],
)
async def test_inner_decoders(check, token, data, want) -> None:
    assert await _read(check, token, data) == want


def _golden(name: str) -> bytes:
    return (GOLDEN_N2N / name).read_bytes()


def _goldens(kind: str) -> list[Path]:
    return sorted(p for p in GOLDEN_N2N.glob(f"{kind}_*") if p.is_file())


def _haskell_messages() -> list[tuple[str, object, object, bytes]]:
    tip = b"\x82\x82\x01" + HASH + b"\x05"
    out = []
    for p in _goldens("Header"):
        msg = b"\x83\x02" + p.read_bytes() + tip  # MsgRollForward
        out += [(p.name, CS, T.StNextCanAwait, msg), (p.name, CS, T.StNextMustReply, msg)]
    for p in _goldens("Block"):
        out.append((p.name, BF, BlockFetchState.BFStreaming, b"\x82\x04" + p.read_bytes()))
    for p in _goldens("GenTxId"):
        entry = b"\x82" + p.read_bytes() + b"\x19\x01\x00"
        out.append((p.name, TS, X.StTxIdsBlocking, b"\x82\x01\x9f" + entry + entry + b"\xff"))
        out.append((p.name, TS, X.StIdle, b"\x82\x02\x9f" + p.read_bytes() + b"\xff"))
    for p in _goldens("GenTx"):
        out.append((p.name, TS, X.StTxs, b"\x82\x03\x9f" + p.read_bytes() + b"\xff"))
    return out


@needs_goldens
async def test_messages_around_haskell_goldens_pass() -> None:
    """Every Haskell-encoded header, block, transaction and id, in its message,
    passes the check whole, and every proper prefix of it stays open.
    """
    messages = _haskell_messages()
    assert len(messages) > 40
    for name, check, token, msg in messages:
        assert await _read(check, token, msg) == "done", name
        cuts = sorted({1, 2, 3, len(msg) // 2, len(msg) - 1})
        for cut in cuts:
            assert await _read(check, token, msg[:cut]) == "open", (name, cut)


# ---------------------------------------------------------------------------
# The runs: a wrong key followed by silence disconnects at once
# ---------------------------------------------------------------------------

BAD_KEY = b"\x82\x05"  # [5, ...: key 5 is no message of these states


class _ClosedFollower:
    """A follower the server opens and closes but never asks (the decode fails first)."""

    closed = 0

    async def follower_close(self) -> None:
        self.closed += 1


class NoChain:
    """The ChainDB of the node's servers, never read: the first message fails to decode.

    ``new_follower`` is what ``run_chain_sync_headers_server`` opens
    (``chainSyncHeaderServerFollower``); ``stream`` is what
    ``run_block_fetch_server`` would call on a ``MsgRequestRange``.
    """

    def __init__(self) -> None:
        self.flr = _ClosedFollower()

    async def new_follower(self, registry, chain_type, component):
        return self.flr

    async def stream(self, registry, component, lo, hi):  # pragma: no cover - never reached
        raise AssertionError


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
    return outbound.run_tx_submission_outbound(feed, client, codec=cardano_codec_tx_submission2())


def _tx_inbound(feed: Feed):
    """The node's tx-submission server, with no init delay."""
    return inbound_v1.run_tx_submission_inbound(
        feed,
        cardano_codec_tx_submission2(),
        EmptyMempoolReader(),
        DiscardingMempoolWriter(),
        init_delay=None,
    )


ENCODED_INIT = cardano_codec_tx_submission2().encode(tsc.MsgInit())


async def test_chain_sync_server_bad_key_in_idle_fails_at_once() -> None:
    """StIdle waits 3373 s; a wrong key does not wait for it.

    The node's chain-sync responder, ``aChainSyncServer`` (ouroboros-consensus
    ``Network/NodeToNode.hs:858-883``), with ``cChainSyncCodecSerialised``.
    """
    db = NoChain()
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(run_chain_sync_headers_server(db, Feed(BAD_KEY)), 2)  # type: ignore[arg-type]
    assert info.value.state is ChainSyncStateToken.StIdle
    assert db.flr.closed == 1


async def test_block_fetch_server_bad_key_in_idle_fails_at_once() -> None:
    """BFIdle is waitForever in ``timeLimitsBlockFetch`` (BlockFetch/Codec.hs:59-68).

    The node's block-fetch responder, ``aBlockFetchServer`` (ouroboros-consensus
    ``Network/NodeToNode.hs:918-933``), with ``cBlockFetchCodecSerialised``.
    """
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(run_block_fetch_server(NoChain(), Feed(BAD_KEY)), 2)  # type: ignore[arg-type]
    assert info.value.state is BlockFetchState.BFIdle


async def test_tx_submission_server_bad_key_in_init_fails_at_once() -> None:
    """StInit is waitForever (TxSubmission2/Codec.hs:83)."""
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(_tx_inbound(Feed(BAD_KEY)), 2)
    assert info.value.state is TxSubmissionStateToken.StInit


async def test_tx_submission_server_bad_key_in_blocking_txids_fails_at_once() -> None:
    """StTxIds StBlocking is waitForever (TxSubmission2/Codec.hs:84)."""
    feed = Feed(ENCODED_INIT, BAD_KEY)
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(_tx_inbound(feed), 2)
    assert info.value.state is TxSubmissionStateToken.StTxIdsBlocking


async def test_tx_submission_client_bad_key_in_idle_fails_at_once() -> None:
    """StIdle is waitForever (TxSubmission2/Codec.hs:87)."""
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(_tx_outbound(Feed(BAD_KEY)), 2)
    assert info.value.state is TxSubmissionStateToken.StIdle


# ---------------------------------------------------------------------------
# The devnet probe's vectors are what they claim to be
# ---------------------------------------------------------------------------

PROBE = ROOT / "infra/ledger-oracle/scripts/n2n_limits_probe.py"


def _probe():
    import importlib.util

    spec = importlib.util.spec_from_file_location("n2n_limits_probe", PROBE)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    ("make", "check", "token"),
    [
        ("find_intersect_prefix", CS, T.StIdle),
        ("request_range_prefix", BF, BlockFetchState.BFIdle),
    ],
)
async def test_probe_oversize_vectors_are_valid_prefixes(make, check, token) -> None:
    """The probe's ``*-oversize-*`` payloads stay DecodePartial under the
    Haskell decoder of the state, so only the size limit can close them (the
    first probe used a byte-string head, which Haskell rejects at once).
    """
    payload = getattr(_probe(), make)(0x10000)
    chunks = [payload[i : i + 12288] for i in range(0, len(payload), 12288)]
    assert await _read(check, token, *chunks) == "open"


@pytest.mark.parametrize(
    ("payload", "check", "token"),
    [
        ("BAD_KEY", CS, T.StIdle),
        ("BYTES_HEAD", CS, T.StIdle),
        ("BAD_KEY", BF, BlockFetchState.BFIdle),
        ("BAD_KEY", TS, X.StInit),
        ("BYTES_HEAD", TS, X.StInit),
        ("BAD_KEY", TS, X.StTxIdsBlocking),
    ],
)
async def test_probe_decode_fail_vectors_fail_at_once(payload, check, token) -> None:
    assert await _read(check, token, getattr(_probe(), payload)) == "fail"
