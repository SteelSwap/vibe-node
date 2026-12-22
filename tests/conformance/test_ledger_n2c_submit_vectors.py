"""The Dugite case over N2C: what a live cardano-node 11.2.4 does with a 63-byte signature.

``tests/conformance/vectors/ledger/n2c_submit.jsonl`` is a devnet run
(module m7.0.10b, ``infra/ledger-oracle/scripts/n2c_submit.py``) that sent
raw LocalTxSubmission ``MsgSubmitTx`` messages to a peerless 11.2.4 node over
its Unix socket, one fresh N2C connection per transaction, after a
``NodeToClientV_23`` handshake. ``cardano-cli`` could not do this: it decodes
the transaction file itself and refuses a 63-byte signature before it
connects, so in the m7.0.10 corpus run the node never saw these bytes.

Sent: the seven 63-byte-signature transactions of the m7.0.10 corpus
(``apply_tx.jsonl``, kind ``short_signature``), and controls built in the
same run: a valid transaction ``V``, ``V`` with one signature byte flipped,
``V`` with one signature byte dropped (before and after ``V`` was accepted),
and ``V`` again. Recorded for each: the node's answer, its trace lines, the
mempool (LocalTxMonitor) and the tip before and after. Then the ledger oracle
replayed every step offline (``python -m vibe.tools.oracle.n2c_vectors``):
``decodeNodeToClient`` of the GenTx at ``CardanoNodeToClientVersion19`` and the
mempool's ``apply_tx`` on the run's snapshot ticked to ``S + 1``. Nothing was
frozen unless node and oracle agreed on every step.

What Haskell does (paths under vendor/):

* a GenTx that does not decode is a codec failure of the mini-protocol, not a
  ledger rejection: the 64-byte ``SignedDSIGN`` read fails
  (cardano-ledger-core Cardano/Ledger/Keys/WitVKey.hs, cardano-binary
  FixedSizeCodec), the LocalTxSubmission codec
  (ouroboros-network Ouroboros/Network/Protocol/LocalTxSubmission/Codec.hs)
  raises ``DeserialiseFailure``, the mux ends the connection
  (``Net.Mux.Local.ExceptionExit``), and the client sees EOF: **no
  MsgRejectTx, nothing in the mempool, the node keeps running**;
* a GenTx that decodes goes to the mempool: ``MsgAcceptTx``, or
  ``MsgRejectTx`` carrying ``encodeNodeToClient`` of the ``ApplyTxErr``
  (byte-identical to the oracle's ``err_cbor``).

The first tests check the frozen file is what both Haskell sources said and
that every frame is the Haskell encoding. The last one runs vibe's N2C
LocalTxSubmission codec on the same frames; it is a strict-xfail entry in
``tests/conformance/divergences/n2c.toml`` owned by m7.8.10.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.tools.oracle.ledger import PINNED_IMAGES

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).parent / "vectors" / "ledger"
ROWS = [json.loads(x) for x in (VECTORS / "n2c_submit.jsonl").read_text().splitlines() if x]
META = json.loads((VECTORS / "n2c_submit.meta.json").read_text())
CORPUS = [json.loads(x) for x in (VECTORS / "apply_tx.jsonl").read_text().splitlines() if x]
SHORT = "PinnedSizedBytes 64: wrong length, expected 64 bytes but got 63"
#: Conway's index in ``CardanoEras`` (Ouroboros/Consensus/Cardano/Block.hs:245-258).
CONWAY_INDEX = 6


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * size):
            return bytes([major << 5 | ai]) + n.to_bytes(size, "big")
    raise ValueError(n)


def haskell_msg_submit_tx(tx: bytes) -> bytes:
    """``MsgSubmitTx`` of a Conway tx, as 11.2.4 encodes it at NodeToClientV_23.

    ``[0, gentx]`` (LocalTxSubmission/Codec.hs:112-115); ``gentx`` is the HFC
    ``encodeNS`` ``[era index, x]`` (HardFork/Combinator/AcrossEras.hs:128-138)
    around the Shelley-based ``wrapCBORinCBOR toCBOR tx``, tag 24 over the
    transaction bytes (Shelley/Ledger/Mempool.hs:280-283).
    """
    gentx = b"\x82" + _head(0, CONWAY_INDEX) + b"\xd8\x18" + _head(2, len(tx)) + tx
    return b"\x82\x00" + gentx


def _by_label(prefix: str) -> list[dict]:
    return [r for r in ROWS if r["label"].startswith(prefix)]


def test_frames_are_the_haskell_encoding() -> None:
    """Every frame sent is ``MsgSubmitTx`` of the row's transaction, Haskell-encoded."""
    for r in ROWS:
        assert r["sent_hex"] == haskell_msg_submit_tx(bytes.fromhex(r["cbor"])).hex(), r["label"]
        # Handshake: MsgAcceptVersion [1, 32791, [42, false]] (bit 15 | 23;
        # cardano-diffusion NodeToClient/Version.hs:84-111, 137-142).
        assert r["node"]["handshake_hex"] == "83011980178218" + "2af4", r["label"]


def test_the_seven_corpus_transactions_were_sent() -> None:
    """The m7.0.10 corpus's 63-byte-signature transactions, byte for byte."""
    corpus = {r["n"]: r["cbor"] for r in CORPUS if r["kind"] == "short_signature"}
    sent = {r["n"]: r["cbor"] for r in _by_label("frozen_short_")}
    assert len(corpus) == 7
    assert sent == corpus


def test_a_short_signature_ends_the_connection_and_nothing_else() -> None:
    """The node closes the connection: no MsgRejectTx, no mempool entry, still running."""
    short = _by_label("frozen_short_") + _by_label("control_short")
    assert len(short) == 9
    for r in short:
        node, oracle = r["node"], r["oracle"]
        assert node["outcome"] == "connection_closed", r["label"]
        assert node["closed_by"] == "EOF"
        assert node["answer_hex"] is None and node["reason_hex"] is None
        assert node["running_after"]
        assert node["before"]["mempool_txs"] == node["after"]["mempool_txs"]
        assert node["before"]["tip_hash"] == node["after"]["tip_hash"]
        if r["label"].startswith("frozen_short_"):
            assert node["after"]["tx_exists"] is False
        # The node's own words: the mux exception exit of LocalTxSubmission
        # (mini-protocol 6), a codec DeserialiseFailure.
        trace = node["codec_trace"]
        assert trace["ns"] == "Net.Mux.Local.ExceptionExit"
        assert trace["exception"].startswith("DecoderFailure (LocalTxSubmission")
        assert trace["exception"].endswith(f'"{SHORT}")')
        assert not any(t["ns"].startswith(("TxSubmission.", "Mempool.")) for t in node["traces"])
        # The oracle: the GenTx does not decode, at the same place (the
        # node's offset adds the two bytes of the MsgSubmitTx head).
        assert oracle["gentx_decodes"] is False and oracle["stage"] == "decode"
        offset = int(oracle["gentx_error"].split()[1])
        assert oracle["gentx_error"] == f'DeserialiseFailure {offset} "{SHORT}"'
        assert f'DeserialiseFailure {offset + 2} "{SHORT}"' in trace["exception"]


def test_controls_reach_the_mempool() -> None:
    """The valid, flipped and repeated controls decode and get ledger verdicts."""
    (flip,) = _by_label("control_flip")
    (valid,) = [r for r in ROWS if r["label"] == "control_valid"]
    (again,) = _by_label("control_valid_again")
    assert valid["node"]["outcome"] == "MsgAcceptTx" and valid["node"]["answer_hex"] == "8101"
    assert valid["oracle"]["accepted"] and valid["oracle"]["txid"] == valid["txid"]
    assert valid["node"]["after"]["tx_exists"] is True
    assert valid["node"]["after"]["mempool_txs"] == valid["node"]["before"]["mempool_txs"] + 1
    for r in (flip, again):
        node, oracle = r["node"], r["oracle"]
        assert node["outcome"] == "MsgRejectTx"
        assert node["answer_hex"] == "8202" + node["reason_hex"]
        assert node["reason_hex"] == oracle["err_cbor"]  # byte-identical ApplyTxErr
        assert oracle["node_reason_text"] == oracle["err_text"]
        assert node["before"]["mempool_txs"] == node["after"]["mempool_txs"]
        assert [t["ns"] for t in node["traces"]][-3:] == [
            "Mempool.RejectedTx",
            "TxSubmission.Local.Send.RejectTx",
            "TxSubmission.Local.Receive.Done",
        ]
    assert "InvalidWitnessesUTXOW" in flip["oracle"]["err_text"]
    assert "ConwayMempoolFailure" in again["oracle"]["err_text"]
    # The flipped and short copies share V's body, hence its tx id.
    assert flip["txid"] == valid["txid"] == _by_label("control_short")[0]["txid"]


def test_meta_records_the_run() -> None:
    assert META["comparison"]["disagreements"] == 0
    assert META["comparison"]["steps"] == len(ROWS) == 12
    assert META["node_tip"]["before"] == META["node_tip"]["after"]
    assert META["node_tip"]["after"]["slot"] == META["chain"]["tip_slot"]
    pins = {d for p in PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)}
    assert META["oracle"]["image_id"] in pins
    assert META["devnet"]["toolbox_image_id"].startswith("sha256:")


def test_vibe_n2c_codec_reads_the_frames_like_haskell() -> None:
    """The vibe LocalTxSubmission codec decodes exactly the frames the node decoded.

    A frame the node accepted or rejected must decode to ``MsgSubmitTx`` with
    the row's transaction bytes; a frame whose GenTx Haskell cannot decode
    must be a codec error (which ends the connection), never a message.
    """
    from vibe.cardano.network.local_txsubmission_protocol import (
        LocalTxSubmissionCodec,
        LtsMsgSubmitTx,
    )
    from vibe.core.protocols.codec import CodecError

    codec = LocalTxSubmissionCodec()
    for r in ROWS:
        frame = bytes.fromhex(r["sent_hex"])
        if r["node"]["outcome"] == "connection_closed":
            with pytest.raises(CodecError):
                codec.decode(frame)
        else:
            msg = codec.decode(frame)
            assert isinstance(msg, LtsMsgSubmitTx), r["label"]
            assert msg.tx_bytes == bytes.fromhex(r["cbor"]), r["label"]
