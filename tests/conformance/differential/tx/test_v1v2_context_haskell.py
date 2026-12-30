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
manifest ``inputs.meta.json``). Haskell's answers (``answers.jsonl``, the pinned e7
image's ``applyTx`` at PV 10 and 11) are frozen by ``--freeze`` on the devnet host;
until then :func:`test_vibe_gives_haskells_answer` is pending evidence.

vibe's ``ConwayContextError`` encoder is held for M7.8.10 (PLU-1, VNODE-531), so the
comparison replaces it with a sentinel, as ``test_tx_corpus.py``'s
``test_plutus_extra_redeemer_is_haskells_but_the_payload`` does: every byte of vibe's
``ApplyTxError`` around the sentinels must be Haskell's, and each gap in Haskell's bytes
must be the ``EncCBOR`` (Conway/TxInfo.hs:250-268, Babbage/TxInfo.hs:294-316) of the
error vibe built, written here for the constructors these cases can reach.
"""

from __future__ import annotations

import functools
import io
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


@functools.cache
def _sink(pv: int) -> tx_corpus.CorpusLibrarySink:
    s = tx_corpus.CorpusLibrarySink(pv)
    s.prepare((), ())
    return s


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


def _txin(t: Any) -> list[Any]:
    return [bytes(t.transaction_id), int(t.index)]


def _source(s: Any) -> list[Any]:
    """``TxOutSource`` (Plutus/TxInfo.hs:98-102): 0 ``TxOutFromInput``, 1 ``TxOutFromOutput``."""
    from vibe.cardano.ledger.core.plutus.tx_info import TxOutFromInput, TxOutFromOutput

    if isinstance(s, TxOutFromInput):
        return [0, _txin(s.tx_in)]
    assert isinstance(s, TxOutFromOutput), s
    return [1, s.tx_ix]


def _lists(x: Any) -> Any:
    if isinstance(x, (list, tuple)):
        return [_lists(y) for y in x]
    if isinstance(x, dict):
        return {k: _lists(y) for k, y in x.items()}
    if isinstance(x, cbor2.CBORTag) and x.tag == 258:
        return [_lists(y) for y in x.value]
    return x


def _enc_babbage(err: Any) -> list[Any]:
    """``EncCBOR (BabbageContextError era)`` below PV 12 (Babbage/TxInfo.hs:294-316)."""
    from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
    from vibe.cardano.ledger.eras.babbage import tx_info as babbage

    if isinstance(err, babbage.ByronTxOutInContext):
        return [0, _source(err.source)]
    if isinstance(err, babbage.InlineDatumsNotSupported):
        return [4, _source(err.source)]
    if isinstance(err, babbage.AlonzoContextError) and isinstance(
        err.error, alonzo.TranslationLogicMissingInput
    ):
        return [1, _txin(err.error.tx_in)]
    raise AssertionError(f"no test-side EncCBOR for {err!r}: add it with its Haskell site")


def _enc_context_error(err: Any, tx_cbor: bytes) -> Any:
    """``EncCBOR (ConwayContextError era)`` (Conway/TxInfo.hs:250-268) of vibe's error.

    The body-field payloads (voting procedures, proposals, a certificate) are taken from
    the transaction's own bytes, after checking that vibe's payload is vibe's decoding
    of that same field: Haskell re-encodes the decoded field, and these cases write
    every field in its canonical form.
    """
    from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
    from vibe.cardano.ledger.eras.conway import tx_info as conway
    from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import CONWAY_ERA

    raw = cbor2.loads(tx_cbor)[0]
    body = txdiff._decode_conway_tx(tx_cbor).tx.transaction_body  # the view TxInfo reads
    if isinstance(err, conway.BabbageContextError):
        return [8, _enc_babbage(err.error)]
    if isinstance(err, conway.CertificateNotSupported):
        certs = alonzo.certs_tx_body(body, CONWAY_ERA)
        (ix,) = [i for i, c in enumerate(certs) if c == err.tx_cert][:1] or [None]
        assert ix is not None, err
        # The certificate as written, in wire order: cbor2 reads tag 258 into a Python
        # set, whose iteration order is not the body's, so ``ix`` (vibe's position in
        # the body's certificate list) must index the encoded items instead.
        certs_item = mutations.map_get(mutations.parse(tx_cbor).children[0], 4)
        assert certs_item is not None
        if certs_item.major == 6:  # the set tag 258
            certs_item = certs_item.children[0]
        return [9, cbor2.loads(mutations.encode(certs_item.children[ix]))]
    if isinstance(err, conway.CurrentTreasuryFieldNotSupported):
        return [11, err.coin]
    if isinstance(err, conway.VotingProceduresFieldNotSupported):
        assert err.voting_procedures == alonzo.voting_procedures_tx_body(body, CONWAY_ERA)
        return [12, raw[19]]
    if isinstance(err, conway.ProposalProceduresFieldNotSupported):
        assert list(err.proposal_procedures) == list(
            alonzo.proposal_procedures_tx_body(body, CONWAY_ERA)
        )
        return [13, raw[20]]
    if isinstance(err, conway.TreasuryDonationFieldNotSupported):
        return [14, err.coin]
    raise AssertionError(f"no test-side EncCBOR for {err!r}: add it with its Haskell site")


@functools.cache
def _answers() -> dict[str, dict[str, Any]]:
    return {r["name"]: r for r in v.load_answers()}


@pytest.mark.parametrize("pv", PVS, ids=[f"pv{pv}" for pv in PVS])
@pytest.mark.parametrize("name", v.names())
def test_vibe_gives_haskells_answer(name: str, pv: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """The vibe ``applyTx`` gives Haskell's stage and TxId, every ``ApplyTxError`` byte
    around the held ``ContextError`` payloads, and each payload's ``EncCBOR``.
    """
    from vibe.cardano.ledger.eras.conway import tx_info

    sentinel = cbor2.dumps("m7.8.10: held ConwayContextError payload")
    seen: list[object] = []

    def held(err: object) -> bytes:
        seen.append(err)
        return sentinel

    monkeypatch.setattr(tx_info, "encode_conway_context_error", held)
    r = {x["name"]: x for x in _inputs()}[name]
    h = tx_corpus.frozen_verdict(_answers()[name][f"pv{pv}"])
    got = _sink(pv).judge({"cbor": r["cbor"], "base_n": None})
    assert got.stage == h.stage, (got.stage, h.err_text)
    assert got.txid == h.txid
    if h.stage is not txdiff.Stage.LEDGER_REJECT:
        return
    assert h.mempool_stage == "applyTx", h.mempool_stage
    assert got.err_cbor is not None and h.err_cbor is not None
    pieces = got.err_cbor.split(sentinel)
    assert len(pieces) == len(seen) + 1, (len(pieces), seen)
    at = 0
    for i, err in enumerate(seen):
        assert h.err_cbor.startswith(pieces[i], at), (i, h.err_text)
        at += len(pieces[i])
        stream = io.BytesIO(h.err_cbor[at:])
        payload = cbor2.CBORDecoder(stream).decode()
        at += stream.tell()
        assert _lists(payload) == _lists(_enc_context_error(err, bytes.fromhex(r["cbor"]))), (
            i,
            h.err_text,
        )
    assert h.err_cbor[at:] == pieces[-1], h.err_text
