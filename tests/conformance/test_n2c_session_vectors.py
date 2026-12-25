"""Raw LocalTxMonitor and LocalStateQuery sessions with a live cardano-node 11.2.4.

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
from vibe.cardano.network.block import encode_point, read_point
from vibe.cardano.network.node_to_client.local_state_query import codec as lsq_codec
from vibe.cardano.network.node_to_client.local_state_query import type as lsq
from vibe.cardano.network.node_to_client.local_tx_monitor import codec as ltm_codec
from vibe.cardano.network.node_to_client.local_tx_monitor import type as ltm
from vibe.cardano.network.node_to_client.version import NodeToClientVersion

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
