"""Raw LocalTxMonitor, LocalStateQuery and local chain-sync sessions with a live cardano-node 11.2.4.

``tests/conformance/vectors/network/n2c_sessions.jsonl`` is a devnet run
(module m7.8.2a, ``infra/ledger-oracle/scripts/n2c_session_capture.py``
through ``n2c_session_capture_devnet.sh``): a peerless 11.2.4 node on a
freshly forged Conway chain, one N2C connection per protocol after a
``NodeToClientV_23`` handshake, every message sent as raw bytes and every reply
recorded as the node wrote it.

Replayed here offline: every message the client sent decodes with vibe's codec
in the state it was sent in, every reply the node sent decodes in its state,
and both re-encode to exactly the recorded bytes. Payloads vibe's codecs carry
opaquely (tx ids, query results) are kept as raw terms; the sizes, measures,
slot and acquire failure are decoded structurally, so their re-encoding is a
real check of Haskell's shapes (LocalTxMonitor/Codec.hs:87-113,
LocalStateQuery/Codec.hs:63-73).

Local chain-sync (module m7.8.14a, sessions ``local-chain-sync`` and
``local-chain-sync-await``): every reply decodes with the N2C chain-sync codec
arguments (:data:`~vibe.cardano.network.node_to_client.local_chain_sync.server.N2C_CHAIN_SYNC_CODEC_ARGS`:
the ``tag 24`` block, points and tips) and re-encodes exactly, and the answers
are the ones Haskell's server gives over a ChainDB follower (the initial
rollback to Origin, a follower that does not move on ``MsgIntersectNotFound``,
the first offered point on the chain, the rollback to it, ``MsgAwaitReply`` at
the tip). The message framing here is transcribed from
``ChainSync/Codec.hs:106-178``. vibe's own server answering the same rows byte
for byte is ``tests/conformance/network/test_local_chain_sync_session_differential.py``
(m7.8.14b).

Until the vectors are captured the replay tests skip; the capture plan's
bytes are checked against vibe's encoder now.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import MIN_VERSION, Decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.network.block import (
    GENESIS_HASH,
    ORIGIN,
    BlockHash,
    Point,
    Tip,
    encode_point,
    read_point,
)
from vibe.cardano.network.node_to_client._cbor_codec import run_decoder
from vibe.cardano.network.node_to_client.local_chain_sync import server as lcs
from vibe.cardano.network.node_to_client.local_state_query import codec as lsq_codec
from vibe.cardano.network.node_to_client.local_state_query import type as lsq
from vibe.cardano.network.node_to_client.local_tx_monitor import codec as ltm_codec
from vibe.cardano.network.node_to_client.local_tx_monitor import type as ltm
from vibe.cardano.network.node_to_client.version import NodeToClientVersion
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

REPO = Path(__file__).resolve().parents[2]
VECTORS = Path(__file__).parent / "vectors" / "network" / "n2c_sessions.jsonl"
CAPTURE = REPO / "infra/ledger-oracle/scripts/n2c_session_capture.py"


def _raw(b: bytes) -> bytes:
    return b


def _read_raw(d: Decoder) -> bytes:
    return d.with_slice(lambda d: d.skip_term())[1]  # type: ignore[attr-defined]


def _word64(n: int) -> bytes:
    e = Encoder(MIN_VERSION)
    e.encode_word64(n)
    return e.result()


#: The node's codecs at NodeToClientV_23 with opaque tx ids, txs, queries and
#: results and the ``SlotNo`` codec (``Serialise SlotNo``: ``encodeWord64``).
LTM = ltm_codec.cardano_codec_local_tx_monitor(
    NodeToClientVersion.NodeToClientV_23,
    _raw,
    _read_raw,
    _raw,
    _read_raw,
    _word64,
    lambda d: d.decode_word64(),
)
LSQ = lsq_codec.cardano_codec_local_state_query(
    NodeToClientVersion.NodeToClientV_23,
    encode_point,
    read_point,
    _raw,
    _read_raw,
    lambda _q, r: r,
    lambda _q, d: _read_raw(d),
)

_LTM_STATES = {
    "StIdle": ltm.StIdle,
    "StAcquiring": ltm.StAcquiring,
    "StAcquired": ltm.StAcquired,
    **{f"StBusy {k.name}": ltm.StBusy(k) for k in ltm.StBusyKind},
}
_LSQ_STATES = {
    "StIdle": (lsq.StIdle, lsq.STATE_IDLE),
    "StAcquiring": (lsq.StAcquiring, lsq.STATE_ACQUIRING),
    "StAcquired": (lsq.StAcquired, lsq.STATE_ACQUIRED),
}


def _rows() -> list[dict]:
    if not VECTORS.is_file():
        pytest.skip(
            "n2c_sessions.jsonl not captured yet: run "
            "infra/ledger-oracle/scripts/n2c_session_capture_devnet.sh through "
            "infra/devnet/devnet-run and copy the results to tests/conformance/vectors/network/"
        )
    return [json.loads(x) for x in VECTORS.read_text().splitlines() if x]


def _ltm_roundtrip(state_name: str, wire: bytes) -> object:
    state = _LTM_STATES[state_name]
    msg, rest = LTM.decode(state, wire)
    assert rest == b""
    assert msg.from_state == state
    assert LTM.encode(msg) == wire
    return msg


def _lsq_roundtrip(state_name: str, wire: bytes, query: bytes | None) -> object:
    if state_name.startswith("StQuerying"):
        stok, f = lsq.StQuerying, lsq.StateQuerying(query)
    else:
        stok, f = _LSQ_STATES[state_name]
    msg, rest = LSQ.decode(stok, f, wire)
    assert rest == b""
    assert msg.from_state is stok
    assert LSQ.encode(f, msg) == wire
    return msg


def test_local_tx_monitor_session_replays() -> None:
    rows = [r for r in _rows() if r["session"] == "local-tx-monitor"]
    assert rows, "no LocalTxMonitor rows"
    seen = set()
    for r in rows:
        _ltm_roundtrip(r["state"], bytes.fromhex(r["sent_hex"]))
        if "received_hex" in r:
            reply = _ltm_roundtrip(r["reply_state"], bytes.fromhex(r["received_hex"]))
            seen.add(type(reply).__name__)
    assert {
        "MsgAcquired",
        "MsgReplyGetSizes",
        "MsgReplyGetMeasures",
        "MsgReplyNextTx",
        "MsgReplyHasTx",
    } <= seen


def test_local_state_query_session_replays() -> None:
    rows = [r for r in _rows() if r["session"] == "local-state-query"]
    assert rows, "no LocalStateQuery rows"
    seen = set()
    for r in rows:
        sent = _lsq_roundtrip(r["state"], bytes.fromhex(r["sent_hex"]), None)
        query = sent.query if isinstance(sent, lsq.MsgQuery) else None
        if "received_hex" in r:
            reply = _lsq_roundtrip(r["reply_state"], bytes.fromhex(r["received_hex"]), query)
            seen.add(type(reply).__name__)
    assert {"MsgAcquired", "MsgResult"} <= seen


def test_the_bogus_point_is_refused_with_a_failure() -> None:
    """A point not on the chain is ``MsgFailure`` (LocalStateQuery/Type.hs:156-158)."""
    rows = [r for r in _rows() if r["session"] == "local-state-query"]
    bogus = [r for r in rows if r["sent_hex"].endswith("ff" * 32)]
    assert len(bogus) == 1
    msg, _ = LSQ.decode(
        lsq.StAcquiring, lsq.STATE_ACQUIRING, bytes.fromhex(bogus[0]["received_hex"])
    )
    assert isinstance(msg, lsq.MsgFailure)


def _capture_script():
    spec = importlib.util.spec_from_file_location("n2c_session_capture", CAPTURE)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_capture_plan_is_vibes_encoding() -> None:
    """Every message the capture script sends is what vibe's codec writes for it in that state."""
    mod = _capture_script()
    for plan, check in ((mod._ltm, "ltm"), (mod._lsq, "lsq")):
        sent: list[tuple[str, bytes]] = []

        def send(state: str, msg: bytes, _reply: str | None, sent=sent) -> bytes | None:
            sent.append((state, msg))
            return b"\x82\x02\x01" if msg.startswith(b"\x82\x00") else b"\x81\x01"

        plan(send)
        assert sent
        for state, msg in sent:
            if check == "ltm":
                _ltm_roundtrip(state, msg)
            else:
                _lsq_roundtrip(state, msg, None)


# ---------------------------------------------------------------------------
# Local chain-sync (m7.8.14a)
# ---------------------------------------------------------------------------

LCS = lcs.N2C_CHAIN_SYNC_CODEC_ARGS
META = VECTORS.with_name("n2c_sessions.meta.json")

#: Each message's key (ChainSync/Codec.hs:106-139).
_CS_KEY = {
    "RequestNext": 0,
    "AwaitReply": 1,
    "RollForward": 2,
    "RollBackward": 3,
    "FindIntersect": 4,
    "IntersectFound": 5,
    "IntersectNotFound": 6,
    "Done": 7,
}
#: The keys each state's decoder accepts (ChainSync/Codec.hs:241-259).
_CS_KEYS = {"StIdle": {0, 4, 7}, "StNext StCanAwait": {1, 2, 3}, "StIntersect": {5, 6}}


def _read_cs(d: Decoder) -> tuple:
    """One chain-sync message: ``decodeListLen``, ``decodeWord``, then the fields
    (ChainSync/Codec.hs:142-178) with the N2C arguments; ``decodeList`` for the points.
    """
    n = d.decode_list_len()
    key = d.decode_word()
    match key, n:
        case 0, 1:
            return ("RequestNext",)
        case 1, 1:
            return ("AwaitReply",)
        case 2, 3:
            return ("RollForward", LCS.decode_header(d), LCS.decode_tip(d))
        case 3, 3:
            return ("RollBackward", LCS.decode_point(d), LCS.decode_tip(d))
        case 4, 2:
            m = d.decode_list_len_or_indef()
            points = []
            if m is None:
                while not d.decode_break_or():
                    points.append(LCS.decode_point(d))
            else:
                points = [LCS.decode_point(d) for _ in range(m)]
            return ("FindIntersect", points)
        case 5, 3:
            return ("IntersectFound", LCS.decode_point(d), LCS.decode_tip(d))
        case 6, 2:
            return ("IntersectNotFound", LCS.decode_tip(d))
        case 7, 1:
            return ("Done",)
    raise AssertionError(f"unexpected key ({key}, {n})")


def _write_cs(msg: tuple) -> bytes:
    """``encode`` of ChainSync/Codec.hs:106-139 with the N2C arguments (``encodeList`` :204-207)."""
    name, *fields = msg
    e = Encoder(MIN_VERSION)
    e.encode_list_len(1 + len(fields))
    e.encode_word(_CS_KEY[name])
    if name == "RollForward":
        e.encode_pre_encoded(LCS.encode_header(fields[0]))
        e.encode_pre_encoded(LCS.encode_tip(fields[1]))
    elif name == "FindIntersect":
        if not fields[0]:
            e.encode_list_len(0)
        else:
            e.encode_list_len_indef()
            for p in fields[0]:
                e.encode_pre_encoded(LCS.encode_point(p))
            e.encode_break()
    elif name == "IntersectNotFound":
        e.encode_pre_encoded(LCS.encode_tip(fields[0]))
    elif fields:
        e.encode_pre_encoded(LCS.encode_point(fields[0]))
        e.encode_pre_encoded(LCS.encode_tip(fields[1]))
    return e.result()


def _cs_roundtrip(state: str, wire: bytes) -> tuple:
    msg, rest = run_decoder(_read_cs, wire)
    assert rest == b""
    assert _CS_KEY[msg[0]] in _CS_KEYS[state]
    assert _write_cs(msg) == wire
    return msg


def _lcs_rows(session: str) -> list[tuple[tuple, tuple | None]]:
    rows = [r for r in _rows() if r["session"] == session]
    if not rows:
        pytest.skip(
            f"no {session} rows yet: re-run infra/ledger-oracle/scripts/n2c_session_capture_devnet.sh "
            "(m7.8.14a added the local chain-sync sessions) and copy the results back"
        )
    out = []
    for r in rows:
        sent = _cs_roundtrip(r["state"], bytes.fromhex(r["sent_hex"]))
        reply = None
        if "received_hex" in r:
            reply = _cs_roundtrip(r["reply_state"], bytes.fromhex(r["received_hex"]))
        out.append((sent, reply))
    return out


def _block(payload: bytes):
    """The block of a ``MsgRollForward``: vibe's disk-block decoder over the bytes inside tag 24."""
    return decode_cardano_disk_block(payload).get_header()


def _pt(hdr) -> Point:
    return Point(slot=hdr.slot, hash=hdr.hash)


def test_local_chain_sync_session_replays() -> None:
    """The ``local-chain-sync`` session: each answer is Haskell's server over a ChainDB follower
    (Server.hs:99-166, Impl/Follower.hs), and every block is a Shelley-based block vibe decodes.
    """
    steps = _lcs_rows("local-chain-sync")
    replies = [reply for _sent, reply in steps]
    tip = replies[0][1]
    assert isinstance(tip, Tip)
    # Every reply carries the same tip: the peerless node's chain never changes.
    assert all(r[-1] == tip for r in replies if r is not None)
    # FindIntersect [] is Nothing (findM over no points, Follower.hs:444-458).
    assert replies[0] == ("IntersectNotFound", tip)
    # The first RequestNext is the FollowerInit rollback (Follower.hs:105, :245-246).
    assert replies[1] == ("RollBackward", ORIGIN, tip)
    first = [_block(r[1]) for r in replies[2:5]]
    assert [r[0] for r in replies[2:5]] == ["RollForward"] * 3
    assert first[0].prev_hash == GENESIS_HASH
    assert [h.prev_hash for h in first[1:]] == [BlockHash(h.hash) for h in first[:-1]]
    # An unknown point: NotFound, and the follower stays where it was.
    assert replies[5] == ("IntersectNotFound", tip)
    assert _block(replies[6][1]).prev_hash == BlockHash(first[-1].hash)
    # [tip-5, deep, bogus, Origin]: the first point on the chain, then the rollback to it.
    offered = steps[7][0][1]
    assert replies[7] == ("IntersectFound", offered[0], tip)
    assert replies[8] == ("RollBackward", offered[0], tip)
    five = [_block(r[1]) for r in replies[9:14]]
    assert five[0].prev_hash == BlockHash(offered[0].hash)
    assert _pt(five[-1]) == tip.point
    # [bogus, middle, Origin]: a rollback behind the follower.
    middle = steps[14][0][1][1]
    assert replies[14] == ("IntersectFound", middle, tip)
    assert replies[15] == ("RollBackward", middle, tip)
    assert _block(replies[16][1]).prev_hash == BlockHash(middle.hash)
    assert steps[17] == (("Done",), None)


def test_local_chain_sync_await_session_replays() -> None:
    """At the tip a RequestNext is answered MsgAwaitReply (Server.hs:134-142)."""
    steps = _lcs_rows("local-chain-sync-await")
    (sent, found), (_, back), (_, wait) = steps
    tip_point = sent[1][0]
    assert found[0] == "IntersectFound" and found[1] == tip_point
    assert found[2].point == tip_point
    assert back == ("RollBackward", tip_point, found[2])
    assert wait == ("AwaitReply",)


def test_local_chain_sync_blocks_are_the_meta_chain() -> None:
    """The points the capture indexed are the blocks the session streamed."""
    steps = _lcs_rows("local-chain-sync")
    meta = json.loads(META.read_text())
    chain = [Point(slot=s, hash=bytes.fromhex(h)) for s, h in meta["chain_points"]]
    streamed = [_pt(_block(r[1])) for _, r in steps if r is not None and r[0] == "RollForward"]
    assert streamed[:4] == chain[:4]
    assert streamed[4:9] == chain[-5:]


def test_the_local_chain_sync_capture_plan_is_haskells_encoding() -> None:
    """Every message the chain-sync plans send is what a Haskell client writes in that state."""
    mod = _capture_script()
    points = [(100 + 7 * i, bytes([i]) * 32) for i in range(20)]
    for plan in (mod._lcs(points), mod._lcs_await(points)):
        sent: list[tuple[str, bytes]] = []

        def send(state: str, msg: bytes, _reply: str | None, sent=sent) -> bytes | None:
            sent.append((state, msg))
            return None

        plan(send)
        assert sent
        for state, msg in sent:
            _cs_roundtrip(state, msg)
    # The point encoding is ``encodePoint`` (Ouroboros/Network/Block.hs:408-415).
    assert mod.point_bytes(*points[3]) == encode_point(Point(slot=points[3][0], hash=points[3][1]))
    assert mod.msg_find_intersect([]) == _write_cs(("FindIntersect", []))
    assert mod.ORIGIN_POINT == encode_point(ORIGIN)


def test_the_capture_reads_a_blocks_point() -> None:
    """The capture's own block reader agrees with vibe's on Haskell's N2C ``Block_Conway`` golden."""
    mod = _capture_script()
    golden = (
        REPO
        / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
        / "QueryVersion3/CardanoNodeToClientVersion19/Block_Conway"
    ).read_bytes()
    slot, h = mod.block_point(golden)
    hdr = _block(run_decoder(LCS.decode_header, golden)[0])
    assert (slot, h) == (hdr.slot, hdr.hash)
