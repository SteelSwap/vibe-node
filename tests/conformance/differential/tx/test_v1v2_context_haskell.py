"""PlutusV1/V2 transaction-context errors, judged by Haskell (M7.5.9d, VNODE-571).

The conformance audit's gap G6: the V1/V2 ``ContextError`` rows tx-utxo-31b
(``TranslationLogicMissingInput``), 31c (``ByronTxOutInContext``), 31h
(``CertificateNotSupported``), 31i (``PlutusPurposeNotSupported``), 31k-31m (the
proposal, donation and treasury guards) had no Haskell answer, and the order of 31i
against 31j/31k was open. By the source (cardano-ledger 8af7a3a9) the guard
(Conway/TxInfo.hs:375-404) runs first in both V1/V2 ``toPlutusTxInfo`` (:420-494), the
inputs, reference inputs, outputs and certificates follow, and the script's own purpose
is translated only after the ``TxInfo`` (``mkPlutusWithContext``,
Alonzo/Plutus/TxInfo.hs:115-130, then ``transPlutusPurpose`` :478). The cases put that
to Haskell.

Inputs: ``tests/conformance/vectors/ledger/v1v2-context/cases.jsonl`` (built by
:mod:`vibe.tools.conformance.v1v2_context_cases` on the gate corpus's derived states,
manifest ``inputs.meta.json``). Haskell's answers: ``answers.jsonl``, the pinned e7
image's ``applyTx`` (``Intervene``) at PV 10 and 11 and its N2C ``GenTx`` decode, frozen
once on the devnet host (``meta.json`` names the image ID and the inputs' SHA-256).

Every case goes through vibe's production paths, each judged on the gate corpus's
ticked pre-state (:data:`PATHS`):

* ``library``: the ledger's ``applyTxWithFullValidation``
  (:class:`~vibe.tools.conformance.tx_corpus.CorpusLibrarySink`);
* ``instance``: the Conway ``LedgerSupportsMempool`` instance in ``pureTryAddTx``'s step
  order (:class:`~vibe.tools.conformance.tx_corpus_consensus.ConsensusSink`), which also
  gives the mempool step Haskell names;
* ``mempool``: the node's ``MempoolImpl`` over the hard fork instances, ``addTx`` for a
  local client (:class:`~vibe.tools.conformance.cardano_mempool.GateCorpusMempoolSink`),
  and for a rejection the ``MsgRejectTx`` frame of the codec the node runs
  (``node_codec_local_tx_submission``, ``CardanoNodeToClientVersion19``), which must be
  a live 11.2.4 node's Conway ``MsgRejectTx`` envelope (``n2c_submit.jsonl``) around
  the era-local error;

and the N2C ``MsgSubmitTx`` frame of every case through the codec the node runs
(``node_codec_local_tx_submission``, the production ``GenTx`` decoder).

Since M7.8.10c vibe's ``ConwayContextError`` encoder (Conway/TxInfo.hs:244-268,
Babbage/TxInfo.hs:288-317) writes the ``BadTranslation`` payload, so the 38 rejections are
compared whole on every path (:func:`test_vibe_gives_haskells_answer`), and over N2C the
node replies ``MsgRejectTx`` where it used to end the connection
(``docs/specs/gaps/plutus.md``, "the ``ConwayContextError`` CBOR encoder is not ported").
"""

from __future__ import annotations

import functools
import json
from typing import Any

import cbor2
import pytest

from vibe.tools.conformance import mutations, tx_corpus, txdiff
from vibe.tools.conformance import v1v2_context_cases as v

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

PVS = tx_corpus.PVS


@functools.cache
def _inputs() -> tuple[dict[str, Any], ...]:
    return tuple(v.load_inputs())


#: vibe's production paths a case is judged by (module docstring).
PATHS = ("library", "instance", "mempool")


@functools.cache
def _sink(path: str, pv: int) -> Any:
    """The path's sink on the gate corpus's ``pv`` pre-state; every case is judged on the
    ticked state itself (``base_n`` is ``None``), so nothing is threaded.
    """
    if path == "library":
        s = tx_corpus.CorpusLibrarySink(pv)
        s.prepare((), ())
        return s
    if path == "instance":
        from vibe.tools.conformance import tx_corpus_consensus

        return tx_corpus_consensus.ConsensusSink(pv)
    assert path == "mempool", path
    from vibe.tools.conformance import cardano_mempool

    return cardano_mempool.GateCorpusMempoolSink(pv)


def _judge(path: str, pv: int, cbor_hex: str) -> dict[str, Any]:
    """The path's answer as the frozen row's fields: ``stage``, ``txid`` (hex), ``err``
    (the era-local ``ApplyTxError`` bytes, hex), and the mempool step (``mempool_stage``)
    where the path names one. The ``mempool`` path also gives ``n2c``: the ``MsgRejectTx``
    frame the node's N2C codec (``CardanoNodeToClientVersion19``) writes for a rejection.
    """
    row = {"cbor": cbor_hex, "base_n": None}
    sink = _sink(path, pv)
    if path == "library":
        g = sink.judge(row)
        return {
            "stage": g.stage.value,
            "txid": g.txid.hex() if g.txid is not None else None,
            "err": g.err_cbor.hex() if g.err_cbor is not None else None,
        }
    if path == "instance":
        c = sink.judge(row)
        return {"stage": c.stage, "mempool_stage": c.mempool_stage, "txid": c.txid, "err": c.err}
    from vibe.cardano.mempool.api import MempoolTxRejected
    from vibe.cardano.mempool.node_ledger import node_codec_local_tx_submission
    from vibe.cardano.network.node_to_client.local_tx_submission.type import MsgRejectTx
    from vibe.tools.conformance import cardano_mempool

    stage, txid, err = sink.judge(row)
    out: dict[str, Any] = {"stage": stage, "txid": txid, "err": err}
    if stage == "ledger_reject":
        sink.harness.restore(sink.start)
        try:
            res = sink.harness.add(cardano_mempool.conway_gentx(bytes.fromhex(cbor_hex)))
        finally:
            sink.harness.restore(sink.start)
        assert isinstance(res, MempoolTxRejected), res
        # The frame the node's LocalTxSubmission server sends (server.py's
        # ``channel.send(codec.encode(reply))``): ``MsgRejectTx`` around the HFC envelope.
        out["n2c"] = node_codec_local_tx_submission().encode(MsgRejectTx(res.err)).hex()
    return out


def test_inputs_are_the_builders_bytes() -> None:
    """The committed inputs and manifest are what the builders give, on the gate corpus's
    pre-states (their ``pre_nes_sha256`` per version), with no verdict in them.
    """
    rows = v.input_rows()
    data = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()
    assert v.CASES.read_bytes() == data, "re-run --write-inputs"
    meta = json.loads(v.INPUTS_META.read_text())
    assert meta == v.inputs_meta(data, len(rows)), "re-run --write-inputs"
    corpus = json.loads(tx_corpus.META.read_text())["states"]
    for pv in PVS:
        assert meta["states"][f"pv{pv}"]["pre_nes_sha256"] == corpus[f"pv{pv}"]["pre_nes_sha256"]
    for r in _inputs():
        assert set(r) == {"n", "name", "lang", "rows", "haskell", "what", "cbor"}, r["name"]
    assert [r["name"] for r in _inputs()] == v.names()
    assert len(set(v.names())) == len(v.names())


def _body(r: dict[str, Any]) -> dict[int, Any]:
    return cbor2.loads(bytes.fromhex(r["cbor"]))[0]


def _wits(r: dict[str, Any]) -> dict[int, Any]:
    return cbor2.loads(bytes.fromhex(r["cbor"]))[1]


def _set(x: Any) -> list[Any]:
    return list(x.value) if isinstance(x, cbor2.CBORTag) and x.tag == 258 else list(x)


#: Each feature a case's name claims, and the body/witness test that it is there.
_FEATURES: dict[str, Any] = {
    "drep_vote": lambda b, w: 19 in b and len(b[19]) == 1,
    "proposal": lambda b, w: 20 in b and len(_set(b[20])) == 1,
    "donation": lambda b, w: b.get(22, 0) > 0,
    "current_treasury": lambda b, w: 21 in b,
    "unknown_input": lambda b, w: any(i[0] == v.UNKNOWN_TXID for i in _set(b[0])),
    "unknown_reference_input": lambda b, w: any(i[0] == v.UNKNOWN_TXID for i in _set(b[18])),
    # o[0]: the address of either output form (``[addr, value]`` or ``{0: addr, ...}``).
    "byron_output": lambda b, w: any(o[0] == v.byron_address("pay") for o in b[1]),
    "cert": lambda b, w: 4 in b,
}


@pytest.mark.parametrize("name", v.names())
def test_case_bytes_hold_what_the_name_says(name: str) -> None:
    """Names say what the bytes do: the script in its language's witness key, one redeemer
    per claimed purpose, the integrity hash, collateral, and each claimed body field.
    The verdict is not checked here: it is Haskell's (``answers.jsonl``).
    """
    r = {x["name"]: x for x in _inputs()}[name]
    b, w = _body(r), _wits(r)
    lang = v.case(name).lang
    if lang == "none":
        assert not ({3, 5, 6, 7} & set(w)) and 11 not in b and 13 not in b
        return
    assert _set(w[v.WITNESS_KEY[lang]]) == [v.SCRIPTS[lang]]
    assert not ({3, 6, 7} - {v.WITNESS_KEY[lang]}) & set(w), "one language per case"
    tags = sorted(k[0] for k in w[5])
    want = []
    if "_mint" in name:
        want.append(v.MINT)
        assert b[9] == {v.script_hash(lang): {v.TOKEN: 1}}
    if "script_drep_reg" in name or "registers" in name or "script_stake_reg" in name:
        want.append(v.CERT)
    if "script_drep_vote" in name or "registers_and_votes" in name:
        want.append(v.VOTE)
        assert [tuple(k) for k in b[19]] == [(3, v.script_hash(lang))]
    if "script_proposal" in name:
        want.append(v.PROPOSE)
        (prop,) = _set(b[20])
        assert prop[2][2] == v.script_hash(lang)
    assert tags == sorted(want), (tags, want)
    assert 11 in b and len(_set(b[13])) == 1
    for feature, present in _FEATURES.items():
        token = feature if feature != "cert" else "_cert"
        if token in name and not (feature == "drep_vote" and "script_drep" in name):
            assert present(b, w), feature
    if "unknown_reference_input" not in name and "unknown_input" in name:
        assert 18 not in b


#: The live 11.2.4 node's N2C submit run (module m7.0.10b, NodeToClientV_23, the version
#: of the codec ``_judge`` uses): its ``MsgRejectTx`` frames are Haskell's bytes.
N2C_SUBMIT = v.REPO / "tests/conformance/vectors/ledger/n2c_submit.jsonl"


@functools.cache
def _haskell_conway_reject_prefix() -> bytes:
    """The bytes a live 11.2.4 node writes before the era-local ``ApplyTxError`` of a
    Conway rejection: ``MsgRejectTx`` is ``[2, reason]`` (LocalTxSubmission/Codec.hs:121-124),
    the reason ``encodeEitherMismatch``'s ``[x]`` for a current-era error
    (HardFork/Combinator/Serialisation/Common.hs:540-548, via ``dispatchEncoderErr``,
    SerialiseNodeToClient.hs:304-306) around ``encodeNS``'s ``[era index, err]``. Taken
    from every ``MsgRejectTx`` frame that node sent, which must all agree.
    """
    prefixes = set()
    for line in N2C_SUBMIT.read_text().splitlines():
        node = json.loads(line)["node"]
        if node["outcome"] != "MsgRejectTx":
            continue
        frame = bytes.fromhex(node["answer_hex"])
        top = mutations.parse(frame)
        assert top.major == 4 and len(top.children) == 2, node["answer_hex"]
        (ns,) = top.children[1].children
        assert ns.major == 4 and len(ns.children) == 2, node["answer_hex"]
        err = mutations.encode(ns.children[1])
        assert frame.endswith(err)
        prefixes.add(frame[: len(frame) - len(err)])
    assert len(prefixes) == 1, prefixes
    return prefixes.pop()


@functools.cache
def _answers() -> dict[str, dict[str, Any]]:
    return {r["name"]: r for r in v.load_answers()}


def _cbor(name: str) -> str:
    return {x["name"]: x for x in _inputs()}[name]["cbor"]


def test_answers_are_what_the_meta_says() -> None:
    """``answers.jsonl`` is the freeze ``meta.json`` records: its SHA-256, the inputs'
    SHA-256, one row per committed case in order, both versions per row, the gate
    corpus's pre-states, and a pinned 11.2.4 ledger-oracle image.
    """
    import hashlib

    from vibe.tools.oracle.ledger import is_pinned

    meta = json.loads(v.META.read_text())
    assert meta["answers_sha256"] == hashlib.sha256(v.ANSWERS.read_bytes()).hexdigest()
    assert meta["inputs_sha256"] == hashlib.sha256(v.CASES.read_bytes()).hexdigest()
    assert is_pinned(meta["oracle"]["image_id"]), meta["oracle"]
    assert meta["oracle"]["target"] == "cardano-node 11.2.4"
    assert meta["oracle"]["op"] == "apply_tx"
    assert meta["cases"] == len(v.names())
    assert [r["name"] for r in v.load_answers()] == v.names()
    corpus = json.loads(tx_corpus.META.read_text())["states"]
    for pv in PVS:
        assert meta["states"][f"pv{pv}"]["pre_nes_sha256"] == corpus[f"pv{pv}"]["pre_nes_sha256"]
    for r in v.load_answers():
        assert set(r) == {"name", "gentx_decodes", *(f"pv{pv}" for pv in PVS)}, r["name"]


@pytest.mark.parametrize("name", v.names())
def test_the_node_decodes_the_n2c_frame_as_haskell(name: str) -> None:
    """``MsgSubmitTx`` of the case's ``GenTx`` (``[0, [6, #6.24(tx)]]``, Codec.hs:107-128)
    through the codec the node runs on mini-protocol 6 (``cTxSubmissionCodec``,
    NodeToClient.hs:209-213, with the production ``GenTx`` decoder): decoded exactly
    when Haskell's ``decodeNodeToClient`` decodes it (the freeze's ``n2c-gentx`` decode),
    re-encoded to the bytes sent, under Haskell's TxId.
    """
    from vibe.cardano.mempool.node_ledger import node_codec_local_tx_submission
    from vibe.cardano.network.node_to_client.local_tx_submission import type as lts
    from vibe.cardano.serialization import gentx
    from vibe.core.protocols.codec import CodecError

    a = _answers()[name]
    payload = txdiff.gentx(bytes.fromhex(_cbor(name)))
    frame = b"\x82\x00" + payload
    codec = node_codec_local_tx_submission()
    if not a["gentx_decodes"]:
        with pytest.raises(CodecError):
            codec.decode(lts.StIdle, frame)
        return
    msg, rest = codec.decode(lts.StIdle, frame)
    assert rest == b""
    assert isinstance(msg, lts.MsgSubmitTx)
    assert gentx.encode_gentx(msg.tx) == payload
    txids = {a[f"pv{pv}"]["txid"] for pv in PVS}
    assert len(txids) == 1, txids
    assert gentx.encode_gentxid(gentx.gentx_id(msg.tx)) == b"\x82\x06\x58\x20" + bytes.fromhex(
        txids.pop()
    )


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("pv", PVS, ids=[f"pv{pv}" for pv in PVS])
@pytest.mark.parametrize("name", v.names())
def test_vibe_gives_haskells_answer(name: str, pv: int, path: str) -> None:
    """Each production path gives Haskell's stage and TxId (and the instance Haskell's
    mempool step) and, for a rejection, Haskell's whole era-local ``ApplyTxError``, the
    ``BadTranslation`` payload included (M7.8.10c's ``encode_conway_context_error``). On
    the ``mempool`` path the node's N2C ``MsgRejectTx`` frame is a live 11.2.4 node's
    Conway envelope (:func:`_haskell_conway_reject_prefix`) around those bytes.
    """
    want = _answers()[name][f"pv{pv}"]
    h = tx_corpus.frozen_verdict(want)
    got = _judge(path, pv, _cbor(name))
    assert got["stage"] == want["stage"], (got["stage"], want["text"])
    assert got["txid"] == want["txid"]
    if "mempool_stage" in got:
        assert got["mempool_stage"] == want["mempool_stage"]
    if h.stage is not txdiff.Stage.LEDGER_REJECT:
        assert got["err"] is None
        return
    assert h.mempool_stage == "applyTx", h.mempool_stage
    assert got["err"] == want["err"], want["text"]
    if path == "mempool":
        assert bytes.fromhex(got["n2c"]) == _haskell_conway_reject_prefix() + bytes.fromhex(
            want["err"]
        )


def _rejected() -> list[str]:
    return [n for n in v.names() if _answers()[n]["pv10"]["stage"] == "ledger_reject"]


def test_the_rejected_cases_are_collect_errors() -> None:
    """38 of the 49 cases are rejected at both versions, each through ``CollectErrors``
    (a ``BadTranslation``); the 11 others are accepted at both.
    """
    rejected = _rejected()
    assert len(rejected) == 38
    for n, a in _answers().items():
        stages = {a[f"pv{pv}"]["stage"] for pv in PVS}
        assert stages == ({"ledger_reject"} if n in rejected else {"accepted"}), n
        if n in rejected:
            for pv in PVS:
                assert any(c.endswith(".CollectErrors") for c in a[f"pv{pv}"]["classes"]), n
