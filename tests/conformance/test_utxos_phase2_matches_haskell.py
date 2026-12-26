"""Plutus phase 2 (UTXOS) against the 11.2.4 ledger, at PV 10 and PV 11 (m7.4.9b).

The evidence is tests/conformance/vectors/ledger/utxos-phase2/, frozen by ``python -m
vibe.tools.oracle.utxos_phase2_vectors --run``: 21 transactions applied by the ledger
oracle (``applyTx``) to an edited devnet state at each protocol version, 42 rows. They
mint under Plutus V1, V2 and V3 policies that pass or fail, under both ``IsValid``
flags, with every collateral shape; and three reach ``CollectErrors``. The module doc of
:mod:`vibe.tools.oracle.utxos_phase2_vectors` lists them.

vibe runs its Conway UTXOW (Babbage's ``babbageUtxowTransition``, Babbage/Rules/
Utxow.hs:343-406), then UTXO without ``babbageUtxoValidation`` (module 4.6's, held off;
every transaction here passes it in Haskell: each rejection's failures are UTXOS's or
UTXOW's), then UTXOS with the real phase-2 evaluator: no fake, the scripts are
evaluated. For an accepted transaction the resulting ``UTxOState`` must hold Haskell's
bytes field by field; for a rejected one the failures, wrapped as the ``ApplyTxErr``
(``[[6, [[1, utxow failure], ...]]]``), must be Haskell's bytes.

Since M7.4.9b wired the evaluator, every row agrees except the ``FailedUnexpectedly``
rows' bytes: ``PlutusFailure``'s message ends with ``show (pretty pwcArgs)``, held for
M7.8.10 (strict xfails in tests/conformance/divergences/ledger-tx.toml, finding PLU-1).
For those rows :func:`test_vibe_failed_unexpectedly_is_haskells_but_the_text` checks
every other byte: the tag, the number and order of the failures, each message's header
lines and each base64 ``PlutusWithContext`` reconstruction.

A second set, tests/conformance/vectors/ledger/utxos-phase2-review/ (``--set review``,
added by the M7.4.9b review), holds what the first cannot see: two failing scripts (the
order of ``FailedUnexpectedly``), an earlier UTXOW failure, under which UTXOS's collect
check still reports but ``whenFailureFree`` skips the evaluation, and two
``CollectErrors`` orders of ``merge``.
"""

from __future__ import annotations

import dataclasses as dc
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoding import Version, decode_full_decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.eras.alonzo.tx import mk_alonzo_st_ann_tx
from vibe.cardano.ledger.eras.conway.rules import utxow as W
from vibe.cardano.ledger.eras.conway.rules.utxo import (
    UTXO,
    conway_utxo_transition_after_validation,
)
from vibe.cardano.ledger.eras.conway.tx import ConwayTx, decode_conway_tx
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
from vibe.cardano.ledger.eras.shelley.rules.utxo import UtxoEnv
from vibe.cardano.ledger.small_steps import TRC, STSFailures, apply_sts
from vibe.tools.oracle import utxos_phase2_vectors as vectors
from vibe.tools.oracle import utxos_vectors as uv

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

HERE = Path(__file__).resolve().parent
VECTORS = HERE / "vectors/ledger/utxos-phase2"
META = json.loads((VECTORS / "meta.json").read_text())
CONWAY = Version(9)  # eraProtVerLow: GenTx decoding, ApplyTxErr encoding
FIELDS = ("utxo", "deposited", "fees", "gov_state", "instant_stake", "donation")


def _file(rel: str) -> bytes:
    data = (VECTORS / rel).read_bytes()
    assert hashlib.sha256(data).hexdigest() == META["sha256"][rel], rel
    return data


ROWS: list[dict[str, Any]] = [json.loads(x) for x in _file("cases.jsonl").decode().splitlines()]
IDS = [f"pv{r['pv']}-{r['name']}" for r in ROWS]
ACCEPTED = [i for i, r in zip(IDS, ROWS, strict=True) if r["accepted"]]
REJECTED = [i for i, r in zip(IDS, ROWS, strict=True) if not r["accepted"]]

REVIEW = HERE / "vectors/ledger/utxos-phase2-review"
REVIEW_META = json.loads((REVIEW / "meta.json").read_text())


def _review_file(rel: str) -> bytes:
    data = (REVIEW / rel).read_bytes()
    assert hashlib.sha256(data).hexdigest() == REVIEW_META["sha256"][rel], rel
    return data


REVIEW_ROWS: list[dict[str, Any]] = [
    json.loads(x) for x in _review_file("cases.jsonl").decode().splitlines()
]
REVIEW_IDS = [f"review-pv{r['pv']}-{r['name']}" for r in REVIEW_ROWS]


def _row(rid: str) -> dict[str, Any]:
    if rid.startswith("review-"):
        return REVIEW_ROWS[REVIEW_IDS.index(rid)]
    return ROWS[IDS.index(rid)]


#: Every row whose Haskell failure is ``FailedUnexpectedly``, in both sets.
FAILED_UNEXPECTEDLY = [
    i
    for i, r in zip([*IDS, *REVIEW_IDS], [*ROWS, *REVIEW_ROWS], strict=True)
    if not r["accepted"] and "FailedUnexpectedly" in r["era_err_text"]
]


_PRE: dict[str, Any] = {}


def _pre(row: dict[str, Any]) -> Any:
    name = vectors.pre_name(row["pv"], row["setup"])
    if name not in _PRE:
        _PRE[name] = nes_codec.decode_new_epoch_state(_file(name), nes_codec.CONWAY)
    return _PRE[name]


def _decode_tx(cbor: bytes) -> ConwayTx:
    return decode_full_decoder(CONWAY, "Tx", decode_conway_tx, cbor)


class UtxoAfterValidation(UTXO):
    """Conway's UTXO without ``babbageUtxoValidation`` (module 4.6's, still held off)."""

    @classmethod
    def transition_rules(cls) -> Any:
        return (conway_utxo_transition_after_validation,)


def _run(nes: Any, tx: ConwayTx, monkeypatch: pytest.MonkeyPatch) -> Any:
    """UTXOW, then UTXO (after validation), then UTXOS, on the ticked state.

    No validity interval in any case: the TxInfo's time range is ``always``, so the
    epoch info and system start (``None``) are never read.
    """
    monkeypatch.setattr(W.UTXOW, "sub_rule", UtxoAfterValidation)
    ls = nes.nes_es.es_l_state
    pp = cur_pparams_epoch_state(nes.nes_es)
    utxo = ls.ls_utxo_state.utxos_utxo
    needed, provided, langs = W.st_ann_tx_fields(utxo, tx)
    st_ann_tx = mk_alonzo_st_ann_tx(
        None,
        None,
        pp,
        utxo,
        {},
        tx,
        scripts_needed=needed,
        scripts_provided=provided,
        plutus_languages_used=langs,
    )
    env = UtxoEnv(vectors.SLOT, pp, ls.ls_cert_state)
    return apply_sts(W.UTXOW, TRC(env, ls.ls_utxo_state, st_ann_tx))


def _fields(nes: Any, utxo_state: Any) -> list[bytes]:
    es = nes.nes_es
    ls2 = dc.replace(es.es_l_state, ls_utxo_state=utxo_state)
    nes2 = dc.replace(nes, nes_es=dc.replace(es, es_l_state=ls2))
    return uv.utxo_state_fields(nes_codec.encode_new_epoch_state(nes2, nes_codec.CONWAY))


def _apply_tx_err(failures: tuple[Any, ...]) -> bytes:
    """``[[6, [[1, f] | f <- failures]]]``: the hard-fork ``ApplyTxErr`` at Conway (era
    index 6) around ``ConwayApplyTxError`` of ``ConwayUtxowFailure`` (LEDGER tag 1).
    """
    e = Encoder(CONWAY)
    e.encode_list_len(1), e.encode_list_len(2), e.encode_word(6)
    e.encode_list_len(len(failures))
    for f in failures:
        e.encode_list_len(2), e.encode_word(1)
        W.enc_conway_utxow_pred_failure(e, f)
    return e.result()


# -- the evidence itself ---------------------------------------------------------------


def test_the_vectors_were_frozen_by_a_pinned_11_2_4_oracle() -> None:
    from vibe.tools.oracle.ledger import is_pinned

    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert is_pinned(META["oracle"]["image_id"])
    assert META["cases"] == [n for n, _, _ in vectors.CASES]
    assert [(r["pv"], r["name"]) for r in ROWS] == [
        (pv, n)
        for pv in vectors.PVS
        for s in vectors.SETUPS
        for n, cs, _ in vectors.CASES
        if cs == s
    ]


@pytest.mark.parametrize("rid", IDS)
def test_the_frozen_transaction_is_the_case(rid: str) -> None:
    """The keys and signatures are deterministic: vibe judges the bytes Haskell judged."""
    row = _row(rid)
    pp = cur_pparams_epoch_state(_pre(row).nes_es)
    assert vectors.build_tx(row["case"], pp).hex() == row["tx"]
    assert _decode_tx(bytes.fromhex(row["tx"])).is_valid == row["case"]["is_valid"]


#: Haskell's verdict per case (the same at PV 10 and PV 11): ``None`` is accepted, else
#: what the ``ApplyTxError`` text holds.
VERDICTS: dict[str, tuple[str, ...] | None] = {
    **{f"{la}-pass-valid": None for la in ("v1", "v2", "v3")},
    **{f"{la}-fail-invalid": None for la in ("v1", "v2", "v3")},
    **{
        f"{la}-pass-invalid": ("ValidationTagMismatch Phase2Invalid PassedUnexpectedly",)
        for la in ("v1", "v2", "v3")
    },
    **{
        f"v{n}-fail-valid": (
            "ValidationTagMismatch Phase2Valid (FailedUnexpectedly",
            f"The PlutusV{n} script failed",
        )
        for n in (1, 2, 3)
    },
    "v3-fail-invalid-no-return": None,
    "v3-fail-invalid-total-only": None,
    "v3-fail-invalid-return-no-total": None,
    "v3-pass-valid-return": None,
    "v3-mixed-valid": ("ValidationTagMismatch Phase2Valid (FailedUnexpectedly",),
    "c-no-redeemer": ("CollectErrors (NoRedeemer (ConwayMinting", "MissingRedeemers"),
    "c-unattached-script": ("ExtraRedeemers", "MissingScriptWitnessesUTXOW"),
    "c-no-cost-model-valid": ("CollectErrors (NoCostModel PlutusV1 :| [])",),
    "c-no-cost-model-invalid": ("CollectErrors (NoCostModel PlutusV1 :| [])",),
}


@pytest.mark.parametrize("rid", IDS)
def test_haskells_verdict_is_the_designed_one(rid: str) -> None:
    row = _row(rid)
    want = VERDICTS[row["name"]]
    assert row["accepted"] == (want is None), row["era_err_text"]
    if want is not None:
        assert row["stage"] == "applyTx"
        for text in want:
            assert text in row["era_err_text"], text
    if row["name"] == "v3-mixed-valid":  # only the failing script is reported
        assert row["era_err_text"].count("script failed") == 1
    if row["name"] == "c-unattached-script":  # no CollectError: NoWitness is never built
        assert "CollectErrors" not in row["era_err_text"]


@pytest.mark.parametrize("rid", ACCEPTED)
def test_haskells_utxo_diff_is_the_branch_of_update_utxo_state(rid: str) -> None:
    """The UTxO keys are MemPack'ed ``TxIn``: the transaction id, then the index as a
    little-endian ``Word16``.

    ``IsValid True``: ``#0`` spent, two outputs at ``txId#0``/``#1``, the fee to the pot.
    ``IsValid False``: the collateral spent, the return (if any) at ``txId#2`` (``length
    outputs``), the collateral balance to the pot; deposits and donation untouched.
    """
    row = _row(rid)
    case, diff = row["case"], row["diff"]
    pre = uv.utxo_state_fields(_file(vectors.pre_name(row["pv"], row["setup"])))
    txid = bytes(_decode_tx(bytes.fromhex(row["tx"])).tx_id()).hex()
    pre_fees = vectors._coin(pre[2])
    fund = uv.dp.FUND_TXID.hex()
    if case["is_valid"]:
        assert diff["consumed"] == [f"{fund}0000"]
        assert sorted(diff["produced"]) == [f"{txid}0000", f"{txid}0100"]
        assert diff["fees"] == pre_fees + uv.SCRIPT_FEE
    else:
        coll = [(uv.COLL1, uv.COLL2)[ix - 1] for ix in case["collateral"]]
        ret = case.get("collateral_return")
        assert diff["consumed"] == [f"{fund}{ix:02x}00" for ix in case["collateral"]]
        assert sorted(diff["produced"]) == ([] if ret is None else [f"{txid}0200"])
        assert diff["fees"] == pre_fees + sum(coll) - (ret or 0)
    assert diff["deposited"] == vectors._coin(pre[1])
    assert diff["donation"] == vectors._coin(pre[5])


# -- vibe against the evidence -----------------------------------------------------------


@pytest.mark.parametrize("rid", ACCEPTED)
def test_vibe_utxo_state_is_haskells(rid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    row = _row(rid)
    nes = _pre(row)
    tx = _decode_tx(bytes.fromhex(row["tx"]))
    got = _run(nes, tx, monkeypatch)
    assert not isinstance(got, STSFailures), got
    want = [bytes.fromhex(x) for x in row["post_utxo_state"]]
    have = _fields(nes, got)
    for i, field in enumerate(FIELDS):
        assert have[i] == want[i], field


@pytest.mark.parametrize("rid", REJECTED)
def test_vibe_failures_are_haskells_bytes(rid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    row = _row(rid)
    tx = _decode_tx(bytes.fromhex(row["tx"]))
    got = _run(_pre(row), tx, monkeypatch)
    assert isinstance(got, STSFailures), "vibe accepts what Haskell rejects"
    assert _apply_tx_err(got.failures).hex() == row["err_cbor"]


def _haskell_plutus_failure_messages(err_cbor: bytes) -> list[str]:
    """Every ``PlutusFailure`` message in Haskell's ``ApplyTxErr``, in order.

    ``PlutusFailure`` is ``[1, text, bytes]`` (Sum tag 1, Alonzo/Rules/Utxos.hs:265-270);
    the reconstruction is the base64 of ``serialize' pwc``, whose text starts ``2Q``/``hQ``
    and is never a message, so the walk keys on the message's first line.
    """
    import cbor2

    out: list[str] = []

    def walk(x: Any) -> None:
        if isinstance(x, list):
            if (
                len(x) == 3
                and x[0] == 1
                and isinstance(x[1], str)
                and isinstance(x[2], bytes)
                and x[1].startswith("\nThe PlutusV")
            ):
                out.append(x[1])
                return
            for y in x:
                walk(y)

    walk(cbor2.loads(err_cbor))
    return out


@pytest.mark.parametrize("rid", FAILED_UNEXPECTEDLY)
def test_vibe_failed_unexpectedly_is_haskells_but_the_text(
    rid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every byte of the ``ApplyTxErr`` but ``show (pretty pwcArgs)`` (M7.8.10's) is Haskell's.

    Each vibe script failure's message is replaced by the one Haskell message whose
    header lines (``script_failure_header_lines``: the language, the script bytes and
    hash, the evaluation error, the protocol version) vibe computes; then the whole
    ``ApplyTxErr`` must be Haskell's bytes. So the ``ValidationTagMismatch`` tag, the
    number and order of the failures and each base64 reconstruction (the whole
    ``ScriptContext``) are checked against Haskell, not only the verdict.
    """
    from vibe.cardano.ledger.core.plutus import evaluate as contract

    row = _row(rid)
    err = bytes.fromhex(row["err_cbor"])
    messages = _haskell_plutus_failure_messages(err)
    assert len(messages) == row["era_err_text"].count("script failed:")
    used: list[str] = []

    def haskells_message(failure: Any) -> str:
        header = "\n".join(contract.script_failure_header_lines(failure)) + "\n"
        (m,) = [m for m in messages if m.startswith(header)]
        used.append(m)
        return m

    monkeypatch.setattr(contract, "script_failure_message", haskells_message)
    tx = _decode_tx(bytes.fromhex(row["tx"]))
    got = _run(_pre(row), tx, monkeypatch)
    assert isinstance(got, STSFailures), "vibe accepts what Haskell rejects"
    assert _apply_tx_err(got.failures).hex() == row["err_cbor"]
    assert used == messages


# -- the review set (--set review) ------------------------------------------------------


def test_the_review_vectors_share_the_first_sets_states() -> None:
    from vibe.tools.oracle.ledger import is_pinned

    assert REVIEW_META["oracle"]["target"] == "cardano-node 11.2.4"
    assert is_pinned(REVIEW_META["oracle"]["image_id"])
    assert REVIEW_META["cases"] == [n for n, _, _ in vectors.REVIEW_CASES]
    assert REVIEW_META["setup_states"] == {
        f: h for f, h in META["sha256"].items() if f.endswith(".nes.cbor")
    }
    assert [(r["pv"], r["name"]) for r in REVIEW_ROWS] == [
        (pv, n)
        for pv in vectors.PVS
        for s in vectors.SETUPS
        for n, cs, _ in vectors.REVIEW_CASES
        if cs == s
    ]


@pytest.mark.parametrize("rid", REVIEW_IDS)
def test_the_frozen_review_transaction_is_the_case(rid: str) -> None:
    row = _row(rid)
    pp = cur_pparams_epoch_state(_pre(row).nes_es)
    assert vectors.build_tx(row["case"], pp).hex() == row["tx"]


_MISSING_VKEY = "ConwayUtxowFailure (MissingVKeyWitnessesUTXOW"


@pytest.mark.parametrize("rid", REVIEW_IDS)
def test_haskells_review_verdict_is_the_designed_one(rid: str) -> None:
    row = _row(rid)
    text = row["era_err_text"]
    assert not row["accepted"] and row["stage"] == "applyTx"
    if row["name"] == "v13-two-fail-valid":  # both failures, V1's policy first
        assert "ValidationTagMismatch Phase2Valid (FailedUnexpectedly" in text
        assert text.count("script failed:") == 2
        assert text.index("The PlutusV1 script failed") < text.index("The PlutusV3 script failed")
    elif row["name"] == "c-no-redeemer-then-no-cost-model":  # nothing after the NoRedeemer
        assert "(CollectErrors (NoRedeemer (ConwayMinting" in text
        assert "NoCostModel" not in text and "MissingRedeemers" in text
    elif row["name"] == "c-no-cost-model-then-no-redeemer":  # consed in front
        assert "(CollectErrors (NoRedeemer (ConwayMinting" in text
        assert ":| [NoCostModel PlutusV1])" in text and "MissingRedeemers" in text
    elif row["name"] == "w-unsigned-no-cost-model":  # the collect check still runs
        assert text.startswith(
            "ConwayApplyTxError (ConwayUtxowFailure (UtxoFailure (UtxosFailure "
            "(CollectErrors (NoCostModel PlutusV1 :| [])))) :| [" + _MISSING_VKEY
        ), text
    else:  # whenFailureFree: no evaluation, so no ValidationTagMismatch
        assert text.startswith("ConwayApplyTxError (" + _MISSING_VKEY), text
        assert text.endswith(" :| [])") and "ValidationTagMismatch" not in text


@pytest.mark.parametrize("rid", REVIEW_IDS)
def test_vibe_review_failures_are_haskells_bytes(
    rid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row(rid)
    tx = _decode_tx(bytes.fromhex(row["tx"]))
    got = _run(_pre(row), tx, monkeypatch)
    assert isinstance(got, STSFailures), "vibe accepts what Haskell rejects"
    assert _apply_tx_err(got.failures).hex() == row["err_cbor"]
