"""The N2C codecs fail on the first wrong token, as Haskell's incremental decoders do.

The node runs every N2C server with ``runPeer`` (``Stateful.runPeer`` for
LocalStateQuery) and no limits (ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/.../Ouroboros/Consensus/Network/NodeToClient.hs:435-492``).
Its driver feeds each chunk to the codec's ``cborg`` decoder as it arrives
(``runDecoderWithChannel``, ouroboros-network f4bf3dd0
``framework/lib/Ouroboros/Network/Driver/Simple.hs:322-336`` and
``Driver/Stateful.hs:166-180``). The decoder reads ``decodeListLen`` and
``decodeWord``, then cases on ``(stok, len, key)`` (``(stok, f, len, key)``
for LocalStateQuery); anything else is ``fail``, thrown at once as
``DecoderFailure`` (``Simple.hs:158-170``, ``Stateful.hs:110-128``), even
though the message has not ended. N2C has no time limit, so a vibe peer that
waited for the item to end would wait forever.

Evidence:

* the case tables, read from the vendored Haskell
  (``LocalTxSubmission/Codec.hs:150-169``, ``LocalTxMonitor/Codec.hs:120-172``,
  ``LocalStateQuery/Codec.hs:148-206``): every ``(state, len, key)`` the Haskell
  ``case`` accepts must stay open, and every other one must fail on its key;
* the inner decoders, transcribed with their lines: ``decodePoint``
  (``api/lib/Ouroboros/Network/Block.hs:417-428``), ``decodeFailure``
  (``LocalStateQuery/Codec.hs:67-73``), ``decodeBool``, the sizes and the
  measure map (``LocalTxMonitor/Codec.hs:142-163, 191-215``);
* Haskell-produced bytes: every message of the frozen cardano-node 11.2.4 N2C
  sessions (``tests/conformance/vectors/network/n2c_sessions.jsonl``) and of
  the live ``MsgSubmitTx`` captures (``tests/conformance/vectors/ledger/n2c_submit.jsonl``),
  and messages built around every ``CardanoNodeToClientVersion19`` golden
  ``GenTx``, ``GenTxId``, ``ApplyTxErr``, ``SlotNo``, ``Query`` and ``Result``
  of the pinned ouroboros-consensus, pass the check whole and stay open at
  every proper prefix.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.miniprotocol.local_tx_submission.codec import (
    default_codec_local_tx_submission,
)
from vibe.cardano.network import chainsync_protocol as csp
from vibe.cardano.network.block import encode_point, read_point
from vibe.cardano.network.chainsync_protocol import ChainSyncStateToken
from vibe.cardano.network.node_to_client.local_state_query import codec as lsq_codec
from vibe.cardano.network.node_to_client.local_state_query import server as lsq_server
from vibe.cardano.network.node_to_client.local_state_query import type as lsq
from vibe.cardano.network.node_to_client.local_tx_monitor import codec as ltm_codec
from vibe.cardano.network.node_to_client.local_tx_monitor import type as ltm
from vibe.cardano.network.node_to_client.local_tx_submission import codec as lts_codec
from vibe.cardano.network.node_to_client.local_tx_submission import server as lts_server
from vibe.cardano.network.node_to_client.local_tx_submission import type as lts
from vibe.cardano.network.node_to_client.version import NodeToClientVersion
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.protocols.runner import ChannelReader

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[5]
PROTOCOLS = (
    ROOT / "vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol"
)
LTS_CODEC = PROTOCOLS / "LocalTxSubmission/Codec.hs"
LTM_CODEC = PROTOCOLS / "LocalTxMonitor/Codec.hs"
LSQ_CODEC = PROTOCOLS / "LocalStateQuery/Codec.hs"
GOLDEN_N2C = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "QueryVersion3/CardanoNodeToClientVersion19"
)
SESSIONS = ROOT / "tests/conformance/vectors/network/n2c_sessions.jsonl"
SUBMITS = ROOT / "tests/conformance/vectors/ledger/n2c_submit.jsonl"

needs_vendor = pytest.mark.skipif(not LTS_CODEC.exists(), reason="vendor not checked out")
needs_goldens = pytest.mark.skipif(
    not GOLDEN_N2C.is_dir(), reason="vendor/ouroboros-consensus not checked out"
)

LTS_CHECK = lts_codec.local_tx_submission_prefix_check
LTM_CHECK = ltm_codec.local_tx_monitor_prefix_check
LSQ_CHECK = lsq_codec.local_state_query_prefix_check

NEXT_TX = ltm.StBusy(ltm.StBusyKind.NextTx)
HAS_TX = ltm.StBusy(ltm.StBusyKind.HasTx)
GET_SIZES = ltm.StBusy(ltm.StBusyKind.GetSizes)
GET_MEASURES = ltm.StBusy(ltm.StBusyKind.GetMeasures)

LTS_TOKENS = {"SingIdle": lts.StIdle, "SingBusy": lts.StBusy}
LTM_TOKENS = {
    "SingIdle": ltm.StIdle,
    "SingAcquiring": ltm.StAcquiring,
    "SingAcquired": ltm.StAcquired,
    "SingBusy SingNextTx": NEXT_TX,
    "SingBusy SingHasTx": HAS_TX,
    "SingBusy SingGetSizes": GET_SIZES,
    "SingBusy SingGetMeasures": GET_MEASURES,
}
LSQ_TOKENS = {
    "SingIdle": lsq.StIdle,
    "SingAcquiring": lsq.StAcquiring,
    "SingAcquired": lsq.StAcquired,
    "SingQuerying": lsq.StQuerying,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _decode_body(path: Path) -> str:
    """The success cases of the codec's state-indexed ``decode``.

    From its ``len <- decodeListLen`` to the first ``(SingDone`` case (LTS and
    LTM end with it) or the "failures per protocol state" comment (LSQ), the
    first of the two that comes.
    """
    src = path.read_text()
    m = re.search(r"\blen\s*<-\s*(?:CBOR\.)?decodeListLen\b", src)
    assert m is not None, path
    body = src[m.start() :]
    ends = [i for i in (body.find("(SingDone"), body.find("failures per protocol state")) if i > 0]
    return body[: min(ends)]


def _accepted(path: Path, tokens: dict[str, object]) -> set[tuple[object, int, int]]:
    """``(token, len, key)`` for every success case of the Haskell ``case``.

    The case tuple is ``(stok, len, key)`` (LTS, LTM) or ``(stok, f, len, key)``
    (LSQ, whose ``f`` the check does not need: ``SingQuerying`` always comes
    with ``StateQuerying q`` at run time, Type.hs:266-280).
    """
    out: set[tuple[object, int, int]] = set()
    for inner in re.findall(r"^\s*\(([^()]*)\)\s*->", _decode_body(path), re.M):
        fields = [f.strip() for f in inner.split(",")]
        stok, ln, key = fields[0], fields[-2], fields[-1]
        assert ln.isdigit() and key.isdigit(), inner
        out.add((tokens[stok], int(ln), int(key)))
    return out


class Feed:
    """A channel that never ends: ``recv`` waits once the chunks are used up."""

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


class _Exhausted(Exception):
    """The reader asked for more bytes than the test gave it: the decoder is partial."""


class _Chunks:
    """The given chunks, then :class:`_Exhausted` (``DecodePartial`` with no more input)."""

    def __init__(self, *chunks: bytes) -> None:
        self.chunks = list(chunks)

    async def recv(self) -> bytes:
        if not self.chunks:
            raise _Exhausted
        return self.chunks.pop(0)


async def _frame(check, token, *chunks: bytes) -> tuple[str, bytes | None]:
    """``("fail" | "open" | "done", framed bytes)`` through ``ChannelReader(prefix_check=check)``."""
    reader = ChannelReader(_Chunks(*chunks), prefix_check=check)
    try:
        data = await reader.read(token)
    except DecoderFailure:
        return "fail", None
    except _Exhausted:
        return "open", None
    return "done", data


async def _read(check, token, *chunks: bytes) -> str:
    return (await _frame(check, token, *chunks))[0]


def raw(b: bytes) -> bytes:
    return b


def read_raw(d: Decoder) -> bytes:
    return d.with_slice(lambda d: d.skip_term())[1]  # type: ignore[attr-defined]


#: The 8.2a codecs with raw payloads, as test_n2c_protocol_codecs.py builds them.
LTS = lts_codec.codec_local_tx_submission(raw, read_raw, raw, read_raw)
LTM = ltm_codec.codec_local_tx_monitor(
    ltm.LocalTxMonitorVersion.LocalTxMonitor_V2, raw, read_raw, raw, read_raw, raw, read_raw
)
LSQ = lsq_codec.codec_local_state_query(
    lsq.LocalStateQueryVersion.LocalStateQuery_V2,
    encode_point,
    read_point,
    raw,
    read_raw,
    lambda _q, r: r,
    lambda _q, d: read_raw(d),
)


# ---------------------------------------------------------------------------
# 1. The Haskell case tables
# ---------------------------------------------------------------------------

GRID = [(ln, key) for key in range(13) for ln in range(5)]


@needs_vendor
@pytest.mark.parametrize(
    ("path", "tokens", "check", "count"),
    [
        (LTS_CODEC, LTS_TOKENS, LTS_CHECK, 4),
        (LTM_CODEC, LTM_TOKENS, LTM_CHECK, 14),
        (LSQ_CODEC, LSQ_TOKENS, LSQ_CHECK, 12),
    ],
    ids=["local-tx-submission", "local-tx-monitor", "local-state-query"],
)
async def test_key_and_length_follow_the_haskell_case_table(path, tokens, check, count) -> None:
    """``[len-head, key]`` and nothing more: open (or complete for a one-item
    message) exactly where the Haskell ``case`` has a branch; otherwise a
    DecoderFailure at once. A length-0 array fails on the key ``decodeWord``
    reads past the array's end.
    """
    accepted = _accepted(path, tokens)
    # The cases parsed are the ones the codec has (a guard against a parse
    # that silently finds fewer).
    assert len(accepted) == count
    for token in tokens.values():
        for ln, key in GRID:
            got = await _read(check, token, _head(4, ln) + _head(0, key))
            want = ("done" if ln == 1 else "open") if (token, ln, key) in accepted else "fail"
            assert got == want, (token, ln, key, got)


@pytest.mark.parametrize(
    ("check", "token"),
    [
        (LTS_CHECK, lts.StIdle),
        (LTM_CHECK, ltm.StIdle),
        (LTM_CHECK, ltm.StAcquired),
        (LSQ_CHECK, lsq.StIdle),
        (LSQ_CHECK, lsq.StAcquired),
    ],
)
async def test_a_message_is_a_definite_list(check, token) -> None:
    """``decodeListLen`` fails on anything but a definite-length array head:
    an indefinite array, a byte string, a map, a tag or an integer fail on
    their first byte (Codec.hs ``len <- CBOR.decodeListLen``).
    """
    for first in (b"\x9f", b"\x5a\x00\x98\x96\x80", b"\xa1", b"\xd8\x18", b"\x00", b"\x40"):
        assert await _read(check, token, first) == "fail", first.hex()


@pytest.mark.parametrize(
    ("check", "token"),
    [(LTS_CHECK, lts.StIdle), (LTM_CHECK, ltm.StIdle), (LSQ_CHECK, lsq.StIdle)],
)
async def test_an_empty_list_waits_for_the_key_then_fails(check, token) -> None:
    """``[]``: ``key <- decodeWord`` reads the next token, after the array
    (LocalTxSubmission/Codec.hs:149, LocalTxMonitor/Codec.hs:121,
    LocalStateQuery/Codec.hs:147); no message has length 0.
    """
    assert await _read(check, token, b"\x80") == "open"
    assert await _read(check, token, b"\x80", b"\x00") == "fail"
    assert await _read(check, token, b"\x80\x81\x00") == "fail"


@pytest.mark.parametrize(
    ("check", "codec", "token", "decode"),
    [
        (LTS_CHECK, LTS, lts.StIdle, lambda c, t, b: c.decode(t, b)),
        (LTM_CHECK, LTM, ltm.StAcquired, lambda c, t, b: c.decode(t, b)),
        (LSQ_CHECK, LSQ, lsq.StIdle, lambda c, t, b: c.decode(t, lsq.STATE_IDLE, b)),
    ],
)
async def test_the_failure_text_is_the_codecs(check, codec, token, decode) -> None:
    """The check fails with ``fmterr``'s text, the one the full decode gives
    (``codec (agency, state) unexpected key (key, len)``, e.g.
    LocalStateQuery/Codec.hs:209-213).
    """
    reader = ChannelReader(Feed(b"\x82\x05"), prefix_check=check)
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(reader.read(token), 0.05)
    with pytest.raises(CodecError) as full:
        decode(codec, token, b"\x82\x05\x00")
    assert str(info.value.failure) in str(full.value)
    assert "unexpected key (5, 2)" in str(info.value.failure)


# ---------------------------------------------------------------------------
# 2. The inner decoders
# ---------------------------------------------------------------------------

HASH = b"\x58\x20" + b"\x22" * 32
W32 = b"\x1a\xff\xff\xff\xff"


@pytest.mark.parametrize(
    ("check", "token", "data", "want"),
    [
        # MsgAcquire [0, point]: decodePoint (Block.hs:417-428), [] or [slot, hash].
        (LSQ_CHECK, lsq.StIdle, b"\x82\x00\x80", "done"),
        (LSQ_CHECK, lsq.StIdle, b"\x82\x00\x82\x05" + HASH, "done"),
        (LSQ_CHECK, lsq.StIdle, b"\x82\x00\x81", "fail"),  # decodePoint: invalid tag
        (LSQ_CHECK, lsq.StIdle, b"\x82\x00\x83", "fail"),
        (LSQ_CHECK, lsq.StIdle, b"\x82\x00\x82\x20", "fail"),  # slot is decodeWord64
        # MsgReAcquire [6, point] (Codec.hs:186-188).
        (LSQ_CHECK, lsq.StAcquired, b"\x82\x06\x80", "done"),
        (LSQ_CHECK, lsq.StAcquired, b"\x82\x06\x81", "fail"),
        # MsgFailure [2, decodeFailure]: decodeWord8, then 0 or 1 (Codec.hs:67-73).
        (LSQ_CHECK, lsq.StAcquiring, b"\x82\x02\x00", "done"),
        (LSQ_CHECK, lsq.StAcquiring, b"\x82\x02\x01", "done"),
        (LSQ_CHECK, lsq.StAcquiring, b"\x82\x02\x18\x01", "done"),  # non-canonical: cborg takes it
        (LSQ_CHECK, lsq.StAcquiring, b"\x82\x02\x02", "fail"),  # invalid tag 2
        (LSQ_CHECK, lsq.StAcquiring, b"\x82\x02\x19\x01\x00", "fail"),  # > word8
        (LSQ_CHECK, lsq.StAcquiring, b"\x82\x02\x20", "fail"),  # not a word
        # MsgQuery / MsgResult: the consensus decoders, passed over.
        (LSQ_CHECK, lsq.StAcquired, b"\x82\x03\x82\x00\x9f\xff", "done"),
        (LSQ_CHECK, lsq.StQuerying, b"\x82\x04\xa1\x01\x02", "done"),
        # MsgReplyHasTx [8, decodeBool] (Codec.hs:153-155).
        (LTM_CHECK, HAS_TX, b"\x82\x08\xf4", "done"),
        (LTM_CHECK, HAS_TX, b"\x82\x08\xf5", "done"),
        (LTM_CHECK, HAS_TX, b"\x82\x08\xf6", "fail"),  # null is not a bool
        (LTM_CHECK, HAS_TX, b"\x82\x08\x01", "fail"),
        # MsgReplyGetSizes [10, [w32, w32, w32]] (Codec.hs:157-163).
        (LTM_CHECK, GET_SIZES, b"\x82\x0a\x83\x00" + W32 + b"\x18\x05", "done"),
        (
            LTM_CHECK,
            GET_SIZES,
            b"\x82\x0a\x83\x00\x00\x1b\x00\x00\x00\x01\x00\x00\x00\x00",
            "fail",
        ),
        (LTM_CHECK, GET_SIZES, b"\x82\x0a\x9f", "fail"),  # decodeListLen: definite only
        (LTM_CHECK, GET_SIZES, b"\x82\x0a\x83\x00\x00\x20", "fail"),  # decodeWord32
        # ``_len`` is ignored: a longer inner array leaves its extra item to the
        # next decode, which the full decoder returns as trailing bytes.
        (LTM_CHECK, GET_SIZES, b"\x82\x0a\x84\x00\x00\x00\x00", "done"),
        # MsgReplyGetMeasures [12, w32, {* text => [integer, integer]}] (Codec.hs:165-169, 191-215).
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x00\xa0", "done"),
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x00\xa1\x61x\x82\x00\x20", "done"),  # major 0 and 1
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x00\xa1\x61x\x82\xc2\x41\x01\xc3\x40", "done"),
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x00\xa1\x61x\x82\x00\x41\x01", "fail"),  # bytes
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x00\xa1\x61x\x82\x00\xc2\x00", "fail"),  # tag 2 of 0
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x00\xa1\x61x\x82\x00\xc4\x41\x01", "fail"),  # tag 4
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x00\xbf", "fail"),  # decodeMapLen: definite only
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x00\xa1\x01", "fail"),  # decodeString: not text
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x00\xa1\x7f", "fail"),  # indefinite text
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x00\xa1\x61x\x9f", "fail"),  # pair: decodeListLen
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x1b" + b"\x00" * 3 + b"\x01" + b"\x00" * 4, "fail"),
        (LTM_CHECK, GET_MEASURES, b"\x83\x0c\x00\x80", "fail"),  # a list, not a map
        # The payloads that consensus decodes are passed over.
        (LTM_CHECK, ltm.StAcquiring, b"\x82\x02\x19\x05\x2f", "done"),
        (LTM_CHECK, ltm.StAcquired, b"\x82\x07\x58\x20" + b"\x00" * 32, "done"),
        (LTM_CHECK, NEXT_TX, b"\x82\x06\x82\x06\x80", "done"),
        (LTS_CHECK, lts.StIdle, b"\x82\x00\x82\x06\xd8\x18\x41\x00", "done"),
        (LTS_CHECK, lts.StBusy, b"\x82\x02\x81\x82\x06\x80", "done"),
    ],
)
async def test_inner_decoders(check, token, data, want) -> None:
    assert await _read(check, token, data) == want, data.hex()


async def test_a_shorter_inner_array_reads_past_the_item() -> None:
    """The framing boundary (gap entry "LocalTxMonitor ignores the inner list
    lengths"): with ``[10, [w32, w32]]`` Haskell's decoder reads its third
    ``Word32`` from the next item. ``ChannelReader`` frames one item, so the
    check waits for that head and then fails: the decoder read past the item.
    This is a server-to-client message; the node runs no LocalTxMonitor client.
    """
    short = b"\x82\x0a\x82\x00\x00"
    assert await _read(LTM_CHECK, GET_SIZES, short) == "open"
    assert await _read(LTM_CHECK, GET_SIZES, short, b"\x00") == "fail"
    assert await _read(LTM_CHECK, GET_SIZES, short, b"\x20") == "fail"


# ---------------------------------------------------------------------------
# 3. Haskell-produced bytes pass whole and stay open at every proper prefix
# ---------------------------------------------------------------------------


def _ltm_token(name: str) -> object:
    if name.startswith("StBusy "):
        return ltm.StBusy(ltm.StBusyKind[name.removeprefix("StBusy ")])
    return ltm.LocalTxMonitorState[name]


def _lsq_token(name: str) -> object:
    return lsq.StQuerying if name.startswith("StQuerying ") else lsq.LocalStateQueryState[name]


def _cs_token(name: str) -> object:
    return {
        "StIdle": ChainSyncStateToken.StIdle,
        "StIntersect": ChainSyncStateToken.StIntersect,
        "StNext StCanAwait": ChainSyncStateToken.StNextCanAwait,
    }[name]


def _session_messages() -> list[tuple[str, object, object, bytes]]:
    by_session = {
        "local-tx-monitor": (LTM_CHECK, _ltm_token),
        "local-state-query": (LSQ_CHECK, _lsq_token),
        "local-chain-sync": (csp.chain_sync_prefix_check, _cs_token),
        "local-chain-sync-await": (csp.chain_sync_prefix_check, _cs_token),
    }
    out = []
    for line in SESSIONS.read_text().splitlines():
        row = json.loads(line)
        check, token_of = by_session[row["session"]]
        name = f"{row['session']}#{row['step']}"
        out.append((name + " sent", check, token_of(row["state"]), bytes.fromhex(row["sent_hex"])))
        if row.get("received_hex"):
            out.append(
                (
                    name + " received",
                    check,
                    token_of(row["reply_state"]),
                    bytes.fromhex(row["received_hex"]),
                )
            )
    return out


async def _passes_whole_and_prefixes_stay_open(messages) -> None:
    for name, check, token, msg in messages:
        got, framed = await _frame(check, token, msg)
        assert (got, framed) == ("done", msg), name
        for cut in sorted(c for c in {1, 2, 3, len(msg) // 2, len(msg) - 1} if 0 < c < len(msg)):
            assert await _read(check, token, msg[:cut]) == "open", (name, cut)


async def test_the_live_11_2_4_session_messages_pass() -> None:
    """Every message cardano-node 11.2.4 accepted (``sent_hex`` in ``state``)
    and every message it sent (``received_hex`` in ``reply_state``), for
    LocalTxMonitor, LocalStateQuery and local chain-sync (the m7.8.14b runner's
    ``chain_sync_prefix_check``).
    """
    messages = _session_messages()
    assert len(messages) == 39 + 33  # 39 steps, 33 of them with a reply
    sessions = {name.split("#")[0] for name, *_ in messages}
    assert sessions == {
        "local-tx-monitor",
        "local-state-query",
        "local-chain-sync",
        "local-chain-sync-await",
    }
    await _passes_whole_and_prefixes_stay_open(messages)


async def test_the_live_submit_frames_pass() -> None:
    """The live ``MsgSubmitTx`` frames, and the node's answers. The 63-byte
    signature frames fail inside the ``GenTx`` (``DeserialiseFailure ...
    PinnedSizedBytes 64``), which the check passes over: only the full
    decode closes those connections, as the live node did.
    """
    rows = [json.loads(line) for line in SUBMITS.read_text().splitlines()]
    messages = [(r["label"], LTS_CHECK, lts.StIdle, bytes.fromhex(r["sent_hex"])) for r in rows]
    messages += [
        (r["label"] + " answer", LTS_CHECK, lts.StBusy, bytes.fromhex(r["node"]["answer_hex"]))
        for r in rows
        if r["node"]["answer_hex"]
    ]
    assert any(r["node"]["outcome"] == "connection_closed" for r in rows)
    assert len(messages) == len(rows) + 3  # the answers: MsgRejectTx and MsgAcceptTx
    await _passes_whole_and_prefixes_stay_open(messages)


def _goldens(kind: str) -> list[Path]:
    return sorted(p for p in GOLDEN_N2C.glob(f"{kind}_*") if p.is_file())


#: (golden kind, message prefix, check, token, the payload the 8.2a codec decodes)
GOLDEN_MESSAGES = [
    ("GenTx", b"\x82\x00", LTS_CHECK, lts.StIdle, lambda b: LTS.decode(lts.StIdle, b)[0].tx),
    (
        "ApplyTxErr",
        b"\x82\x02",
        LTS_CHECK,
        lts.StBusy,
        lambda b: LTS.decode(lts.StBusy, b)[0].reject,
    ),
    (
        "GenTxId",
        b"\x82\x07",
        LTM_CHECK,
        ltm.StAcquired,
        lambda b: LTM.decode(ltm.StAcquired, b)[0].txid,
    ),
    ("GenTx", b"\x82\x06", LTM_CHECK, NEXT_TX, lambda b: LTM.decode(NEXT_TX, b)[0].tx),
    (
        "SlotNo",
        b"\x82\x02",
        LTM_CHECK,
        ltm.StAcquiring,
        lambda b: LTM.decode(ltm.StAcquiring, b)[0].slot,
    ),
    (
        "Query",
        b"\x82\x03",
        LSQ_CHECK,
        lsq.StAcquired,
        lambda b: LSQ.decode(lsq.StAcquired, lsq.STATE_ACQUIRED, b)[0].query,
    ),
    (
        "Result",
        b"\x82\x04",
        LSQ_CHECK,
        lsq.StQuerying,
        lambda b: LSQ.decode(lsq.StQuerying, lsq.StateQuerying(None), b)[0].result,
    ),
]


@needs_goldens
@pytest.mark.parametrize(
    ("kind", "prefix", "check", "token", "payload_of"),
    GOLDEN_MESSAGES,
    ids=[f"{k}-{p.hex()}" for k, p, *_ in GOLDEN_MESSAGES],
)
async def test_messages_around_haskell_goldens_pass(
    kind, prefix, check, token, payload_of
) -> None:
    """Every ``CardanoNodeToClientVersion19`` golden payload, in its message,
    passes the check whole and stays open at every proper prefix, and the
    8.2a codec (raw payloads) decodes the message to exactly that payload.
    """
    goldens = _goldens(kind)
    assert goldens, kind
    messages = [(p.name, check, token, prefix + p.read_bytes()) for p in goldens]
    await _passes_whole_and_prefixes_stay_open(messages)
    for p in goldens:
        assert payload_of(prefix + p.read_bytes()) == p.read_bytes(), p.name


# ---------------------------------------------------------------------------
# 4. The peers fail at once
# ---------------------------------------------------------------------------

BAD_KEY = b"\x82\x05"  # [5, ...: no message of these states has key 5 and length 2


async def _lts_peer(feed: Feed) -> object:
    async def server() -> lts_server.LocalTxSubmissionServer:
        async def submit(_tx):  # pragma: no cover - never reached
            raise AssertionError

        return lts_server.LocalTxSubmissionServer(recv_msg_submit_tx=submit, recv_msg_done=None)

    return await lts_server.local_tx_submission_server_peer(LTS, feed, server())


def _lsq_server() -> lsq_server.LocalStateQueryServer:
    async def done() -> None:  # pragma: no cover - never reached
        raise AssertionError

    async def query(_q):  # pragma: no cover - never reached
        raise AssertionError

    async def release():  # pragma: no cover - never reached
        raise AssertionError

    acquired = lsq_server.ServerStAcquired(
        recv_msg_query=query, recv_msg_re_acquire=query, recv_msg_release=release
    )

    async def acquire(_target):
        return lsq_server.SendMsgAcquired(next=acquired)

    async def idle():
        return lsq_server.ServerStIdle(recv_msg_acquire=acquire, recv_msg_done=done)

    return lsq_server.LocalStateQueryServer(run_local_state_query_server=idle)


def _bad_query(d: Decoder) -> object:
    d.fail("a query the consensus decoder rejects")


LSQ_BAD_QUERY = lsq_codec.codec_local_state_query(
    lsq.LocalStateQueryVersion.LocalStateQuery_V2,
    encode_point,
    read_point,
    raw,
    _bad_query,
    lambda _q, r: r,
    lambda _q, d: read_raw(d),
)


async def test_lts_peer_bad_key_fails_at_once() -> None:
    """``runPeer`` with no limits (NodeToClient.hs:455-465): ``[5,`` then
    silence in ``StIdle`` is a ``DecoderFailure`` on the key, not a wait.
    """
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(_lts_peer(Feed(BAD_KEY)), 0.05)
    assert info.value.state is lts.StIdle


async def test_lsq_peer_bad_key_in_idle_fails_at_once() -> None:
    """``Stateful.runPeer`` (NodeToClient.hs:471-481; Stateful.hs:110-128)."""
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(
            lsq_server.run_local_state_query_server_peer(_lsq_server(), LSQ, Feed(BAD_KEY)), 0.05
        )
    assert info.value.state is lsq.StIdle


async def test_lsq_peer_bad_key_in_acquired_fails_at_once() -> None:
    feed = Feed(b"\x81\x08", BAD_KEY)  # MsgAcquire VolatileTip, then [5,
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(
            lsq_server.run_local_state_query_server_peer(_lsq_server(), LSQ, feed), 0.05
        )
    assert info.value.state is lsq.StAcquired
    assert feed.sent == [b"\x81\x01"]  # MsgAcquired, and nothing after the bad key


async def test_lsq_peer_bad_query_payload_is_a_decoder_failure() -> None:
    """``Stateful.recvMessage``: ``Left failure -> throwIO (DecoderFailure tok
    failure)`` for every decoder failure (Stateful.hs:127-128), including the
    query decoder's, so the peer raises ``DecoderFailure`` and not a bare codec
    error.
    """
    feed = Feed(b"\x81\x08", b"\x82\x03\x00")
    with pytest.raises(DecoderFailure, match="a query the consensus decoder rejects") as info:
        await asyncio.wait_for(
            lsq_server.run_local_state_query_server_peer(_lsq_server(), LSQ_BAD_QUERY, feed), 0.05
        )
    assert info.value.state is lsq.StAcquired


# ---------------------------------------------------------------------------
# 5. The codecs expose the check, for ProtocolRunner and the peers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("codec", "active", "done"),
    [
        (LTS, [lts.StIdle, lts.StBusy], lts.StDone),
        (
            default_codec_local_tx_submission(CARDANO_NODE_TO_CLIENT_VERSION_19),
            [lts.StIdle],
            lts.StDone,
        ),
        (
            ltm_codec.cardano_codec_local_tx_monitor(
                NodeToClientVersion.NodeToClientV_23, raw, read_raw, raw, read_raw, raw, read_raw
            ),
            list(LTM_TOKENS.values()),
            ltm.StDone,
        ),
        (
            lsq_codec.cardano_codec_local_state_query(
                NodeToClientVersion.NodeToClientV_23,
                encode_point,
                read_point,
                raw,
                read_raw,
                lambda _q, r: r,
                lambda _q, d: read_raw(d),
            ),
            list(LSQ_TOKENS.values()),
            lsq.StDone,
        ),
    ],
    ids=["lts", "lts-default", "ltm-cardano", "lsq-cardano"],
)
def test_the_codecs_expose_the_check(codec, active, done) -> None:
    """``ProtocolRunner`` picks it up as ``getattr(codec, "prefix_check")``;
    ``StDone`` is never awaited (``notActiveState``).
    """
    for token in active:
        assert inspect.isgenerator(codec.prefix_check(token)), token
    assert codec.prefix_check(done) is None
    assert codec.prefix_check(object()) is None
