"""Conway UTXOS and ``updateUTxOState`` against the 11.2.4 ledger (m7.4.9a).

Three kinds of Haskell evidence:

* tests/conformance/vectors/ledger/utxos/ (frozen by ``python -m
  vibe.tools.oracle.utxos_vectors --run``): ten transactions applied by the ledger
  oracle to an edited devnet state at PV 10. vibe runs UTXOS and ``updateUTxOState``
  (:class:`~vibe.cardano.ledger.eras.conway.rules.utxo.UTXO` after
  ``babbageUtxoValidation``) on the same ticked state; for each accepted transaction
  the resulting ``UTxOState`` must hold Haskell's bytes field by field: UTxO, deposit
  pot, fee pot, instant stake and donation (the governance state is GOV's, M7.4.12).
  ``IsValid True`` cases cover the deposits and refunds (key, pool, DRep, proposal;
  stored and same-transaction), and the donation; ``IsValid False`` cases cover the
  collateral path (return output at ``TxIn txId (length outputs)``, fees, nothing
  else touched). Their failing Plutus script runs behind the phase-2 seam through
  ``FakePlutusEvaluator``: the script verdict is recorded, not evaluated (module 4.9b's).
* the 12 ``is_valid_false`` mutations of tests/conformance/differential/tx/: Haskell's
  ``ValidationTagMismatch Phase2Invalid PassedUnexpectedly`` bytes, from vibe's UTXOS.
* tests/conformance/vectors/ledger/utxos-stake/ (``--run --set stake``, added by the
  adversarial review): three more accepted transactions whose inputs, outputs, collateral
  and collateral return carry stake credentials (the first set's addresses are all
  enterprise, so its instant stake never moves), and whose certificates re-register a
  pool, register a new pool twice and use ``RegDepositDelegTxCert``;
* the 218 accepted apply_tx transactions (tests/conformance/vectors/ledger/apply_tx.jsonl):
  applied in order from the mempool's start state, the UTxO is Haskell's mempool UTxO
  (SHA-256 and size).
"""

from __future__ import annotations

import base64
import dataclasses as dc
import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import Version, decode_full_decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.eras.alonzo.plutus import evaluate as seam
from vibe.cardano.ledger.eras.alonzo.rules import utxos as alonzo_utxos
from vibe.cardano.ledger.eras.alonzo.tx import mk_alonzo_st_ann_tx
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.rules import utxos as conway_utxos
from vibe.cardano.ledger.eras.conway.rules.utxo import (
    UTXO,
    UtxosFailure,
    conway_utxo_transition_after_validation,
)
from vibe.cardano.ledger.eras.conway.tx import ConwayTx, decode_conway_tx
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
from vibe.cardano.ledger.eras.shelley.rules.utxo import UtxoEnv
from vibe.cardano.ledger.small_steps import TRC, STSFailures, apply_sts, reapply_sts
from vibe.cardano.testing.fakes.plutus import (
    FakePlutusEvaluator,
    GoldenScriptVerdict,
    GoldenTxVerdict,
)
from vibe.tools.oracle import utxos_vectors as vectors

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

HERE = Path(__file__).resolve().parent
UTXOS = HERE / "vectors/ledger/utxos"
META = json.loads((UTXOS / "meta.json").read_text())
LEDGER = HERE / "vectors/ledger"
MUTATIONS = HERE / "differential/tx/vectors/mutations.jsonl.gz"
CONWAY = Version(9)  # eraProtVerLow: GenTx decoding, ApplyTxErr encoding
SLOT = 1350
FIELDS = ("utxo", "deposited", "fees", "gov_state", "instant_stake", "donation")


class UtxoAfterValidation(UTXO):
    """Conway's UTXO without ``babbageUtxoValidation`` (module 4.6's, still held off).

    Every transaction run through it passed that validation in Haskell: the accepted
    ones passed every rule, and each mutation's only failure is UTXOS's.
    """

    @classmethod
    def transition_rules(cls) -> Any:
        return (conway_utxo_transition_after_validation,)


def _file(rel: str) -> bytes:
    data = (UTXOS / rel).read_bytes()
    assert hashlib.sha256(data).hexdigest() == META["sha256"][rel], rel
    return data


ROWS: list[dict[str, Any]] = [json.loads(x) for x in _file("cases.jsonl").decode().splitlines()]


def _row(name: str) -> dict[str, Any]:
    return next(r for r in ROWS if r["name"] == name)


def _decode_tx(cbor: bytes) -> ConwayTx:
    return decode_full_decoder(CONWAY, "Tx", decode_conway_tx, cbor)


def _pre() -> Any:
    return nes_codec.decode_new_epoch_state(_file("pre.nes.cbor"), nes_codec.CONWAY)


def _failing_script_evaluator(tx: ConwayTx, message: str) -> FakePlutusEvaluator:
    """The recorded verdict: the case's one Plutus V3 minting script fails with ``message``."""
    verdict = GoldenScriptVerdict(
        vectors.script_hash(vectors.FAILING_V3),
        Language.PlutusV3,
        ExUnits(*vectors.SCRIPT_EX_UNITS),
        passes=False,
        failure_message=message,
    )
    return FakePlutusEvaluator(
        {bytes(tx.tx_id()): GoldenTxVerdict(scripts=(verdict,))},
        tx_id=lambda t: bytes(t.tx_id()),  # type: ignore[attr-defined]
    )


def _run(nes: Any, tx: ConwayTx) -> Any:
    ls = nes.nes_es.es_l_state
    pp = cur_pparams_epoch_state(nes.nes_es)
    st_ann_tx = mk_alonzo_st_ann_tx(None, None, pp, ls.ls_utxo_state.utxos_utxo, {}, tx)
    env = UtxoEnv(SLOT, pp, ls.ls_cert_state)
    return apply_sts(UtxoAfterValidation, TRC(env, ls.ls_utxo_state, st_ann_tx))


def _fields(nes: Any, utxo_state: Any) -> list[bytes]:
    es = nes.nes_es
    ls2 = dc.replace(es.es_l_state, ls_utxo_state=utxo_state)
    nes2 = dc.replace(nes, nes_es=dc.replace(es, es_l_state=ls2))
    return vectors.utxo_state_fields(nes_codec.encode_new_epoch_state(nes2, nes_codec.CONWAY))


def test_the_vectors_were_frozen_by_a_pinned_11_2_4_oracle() -> None:
    from vibe.tools.oracle.ledger import is_pinned

    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert is_pinned(META["oracle"]["image_id"])
    assert [r["name"] for r in ROWS] == META["cases"] == [n for n, _ in vectors.CASES]


@pytest.mark.parametrize("name", [n for n, _ in vectors.CASES])
def test_the_frozen_transaction_is_the_case(name: str) -> None:
    """The keys and signatures are deterministic: vibe judges the bytes Haskell judged."""
    row = _row(name)
    nes = _pre()
    pp = cur_pparams_epoch_state(nes.nes_es)
    assert (
        vectors.build_tx(row["case"], nes.nes_es.es_l_state.ls_cert_state, pp).hex() == row["tx"]
    )


@pytest.mark.parametrize("name", [r["name"] for r in ROWS if r["accepted"]])
def test_utxo_state_after_the_transaction_is_haskells(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row(name)
    nes = _pre()
    tx = _decode_tx(bytes.fromhex(row["tx"]))
    assert tx.is_valid == row["case"].get("is_valid", True)
    if row["case"].get("script"):
        monkeypatch.setattr(seam, "PHASE2", _failing_script_evaluator(tx, "recorded"))
    got = _run(nes, tx)
    assert not isinstance(got, STSFailures), got
    want = [bytes.fromhex(x) for x in row["post_utxo_state"]]
    have = _fields(nes, got)
    pre_fields = vectors.utxo_state_fields(_file("pre.nes.cbor"))
    for i, field in enumerate(FIELDS):
        if field == "gov_state" and row["case"].get("proposals"):
            continue  # the proposal enters the governance state: GOV's (M7.4.12)
        assert have[i] == want[i], field
    if not tx.is_valid:
        # Phase2Invalid: deposits, donation and the governance state untouched.
        assert want[1] == pre_fields[1] and want[5] == pre_fields[5] and want[3] == pre_fields[3]


def test_the_vectors_are_not_vacuous() -> None:
    """Deposit pot and donation move on ``IsValid True``; the collateral path moves fees only."""
    pre = vectors.utxo_state_fields(_file("pre.nes.cbor"))
    post = {
        r["name"]: [bytes.fromhex(x) for x in r["post_utxo_state"]] for r in ROWS if r["accepted"]
    }
    assert post["v02-donation"][5] != pre[5]
    for name in ("v03-deposits", "v04-refunds-only"):
        assert post[name][1] != pre[1], name
    for name in ("i01-collateral-return", "i02-collateral-no-return", "i04-two-collateral-inputs"):
        assert post[name][0] != pre[0] and post[name][2] != pre[2], name
    rejected = [r for r in ROWS if not r["accepted"]]
    assert [r["name"] for r in rejected] == ["r01-failing-script-flagged-valid"]
    assert "ValidationTagMismatch Phase2Valid (FailedUnexpectedly" in rejected[0]["era_err_text"]


# -- the utxos-stake set: instant stake and the deposit folds' other branches -------------

STAKE = HERE / "vectors/ledger/utxos-stake"
STAKE_META = json.loads((STAKE / "meta.json").read_text())


def _stake_file(rel: str) -> bytes:
    data = (STAKE / rel).read_bytes()
    assert hashlib.sha256(data).hexdigest() == STAKE_META["sha256"][rel], rel
    return data


STAKE_ROWS: list[dict[str, Any]] = [
    json.loads(x) for x in _stake_file("cases.jsonl").decode().splitlines()
]


def test_the_stake_vectors_were_frozen_by_a_pinned_11_2_4_oracle() -> None:
    from vibe.tools.oracle.ledger import is_pinned

    assert STAKE_META["oracle"]["target"] == "cardano-node 11.2.4"
    assert is_pinned(STAKE_META["oracle"]["image_id"])
    assert [r["name"] for r in STAKE_ROWS] == STAKE_META["cases"]
    assert STAKE_META["cases"] == [n for n, _ in vectors.STAKE_CASES]
    assert all(r["accepted"] for r in STAKE_ROWS)


def test_the_stake_vectors_move_what_the_first_set_leaves_still() -> None:
    """Instant stake moves in both branches; the deposit pot moves on the certificates."""
    pre = vectors.utxo_state_fields(_stake_file("pre.nes.cbor"))
    post = {r["name"]: [bytes.fromhex(x) for x in r["post_utxo_state"]] for r in STAKE_ROWS}
    assert post["k01-stake-in-out"][4] != pre[4]
    assert post["k03-invalid-staked-collateral"][4] != pre[4]
    assert post["k03-invalid-staked-collateral"][1] == pre[1]
    assert post["k02-pool-rereg-dup-regdeleg"][1] != pre[1]


@pytest.mark.parametrize("name", [n for n, _ in vectors.STAKE_CASES])
def test_the_stake_set_utxo_state_is_haskells(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    row = next(r for r in STAKE_ROWS if r["name"] == name)
    pre_cbor = _stake_file("pre.nes.cbor")
    nes = nes_codec.decode_new_epoch_state(pre_cbor, nes_codec.CONWAY)
    pp = cur_pparams_epoch_state(nes.nes_es)
    built = vectors.build_tx(row["case"], nes.nes_es.es_l_state.ls_cert_state, pp)
    assert built.hex() == row["tx"]
    tx = _decode_tx(built)
    if row["case"].get("script"):
        monkeypatch.setattr(seam, "PHASE2", _failing_script_evaluator(tx, "recorded"))
    got = _run(nes, tx)
    assert not isinstance(got, STSFailures), got
    want = [bytes.fromhex(x) for x in row["post_utxo_state"]]
    have = _fields(nes, got)
    for i, field in enumerate(FIELDS):
        assert have[i] == want[i], field


def _envelope_bytes(utxos_failure: Any) -> bytes:
    """``[[6, [[1, [0, [0, failure]]]]]]``: ApplyTxErr > ConwayUtxowFailure > UtxoFailure >
    UtxosFailure (see packages/vibe-cardano/tests/ledger/eras/conway/_apply_tx_rows.py).
    """
    e = Encoder(CONWAY)
    e.encode_list_len(1), e.encode_list_len(2), e.encode_word(6), e.encode_list_len(1)
    e.encode_list_len(2), e.encode_word(1), e.encode_list_len(2), e.encode_word(0)
    UtxosFailure(utxos_failure).enc_cbor(e)
    return e.result()


def _haskell_failed_unexpectedly(err_cbor: bytes) -> tuple[str, bytes]:
    """The ``PlutusFailure`` message and reconstruction bytes under the r01 envelope."""
    d = VersionedDecoder(err_cbor, 9)
    for want in ((1, None), (2, 6), (1, None), (2, 1), (2, 0), (2, 0)):
        assert d.decode_list_len() == want[0]
        if want[1] is not None:
            assert d.decode_word() == want[1]
    assert d.decode_list_len() == 3 and d.decode_word() == 0 and d.decode_bool() is True
    assert d.decode_list_len() == 2 and d.decode_word() == 1
    assert d.decode_list_len() == 1
    assert d.decode_list_len() == 3 and d.decode_word() == 1
    return d.decode_string(), d.decode_bytes()


def test_failed_unexpectedly_is_haskells_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    """``IsValid True`` with a failing script: vibe's UTXOS builds Haskell's failure.

    The script verdict and its message are Haskell's (recorded), and
    ``encode_plutus_with_context`` (module 5.10's) is replaced by the decoding of
    Haskell's base64 reconstruction, because the evaluator here is the fake one, whose
    ``PlutusWithContext`` has placeholder script arguments: what is checked is UTXOS's
    structure, the ``scriptFailureToFailureDescription`` base64 step and every
    constructor's CBOR.
    """
    import vibe.cardano.ledger.core.plutus.evaluate as contract

    row = _row("r01-failing-script-flagged-valid")
    err = bytes.fromhex(row["err_cbor"])
    message, reconstruction = _haskell_failed_unexpectedly(err)
    pwc_cbor = base64.b64decode(reconstruction, validate=True)
    tx = _decode_tx(bytes.fromhex(row["tx"]))
    monkeypatch.setattr(seam, "PHASE2", _failing_script_evaluator(tx, message))
    monkeypatch.setattr(contract, "encode_plutus_with_context", lambda _pwc: pwc_cbor)
    got = _run(_pre(), tx)
    assert isinstance(got, STSFailures)
    assert len(got.failures) == 1
    (f,) = got.failures
    assert isinstance(f, UtxosFailure)
    assert f.failure == conway_utxos.ValidationTagMismatch(
        True,
        alonzo_utxos.FailedUnexpectedly((alonzo_utxos.PlutusFailure(message, reconstruction),)),
    )
    assert _envelope_bytes(f.failure) == err


def _failed_unexpectedly_unsubstituted(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, bytes, str]:
    row = _row("r01-failing-script-flagged-valid")
    err = bytes.fromhex(row["err_cbor"])
    message, _reconstruction = _haskell_failed_unexpectedly(err)
    tx = _decode_tx(bytes.fromhex(row["tx"]))
    monkeypatch.setattr(seam, "PHASE2", _failing_script_evaluator(tx, message))
    got = _run(_pre(), tx)
    assert isinstance(got, STSFailures)
    (f,) = got.failures
    assert isinstance(f, UtxosFailure)
    return f.failure, err, message


def test_failed_unexpectedly_unsubstituted_gives_haskells_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the substitution, ``encode_plutus_with_context`` (module 5.10) encodes the
    evaluator's ``PlutusWithContext``, and the failure is Haskell's constructor and message.
    """
    failure, _err, message = _failed_unexpectedly_unsubstituted(monkeypatch)
    assert isinstance(failure, conway_utxos.ValidationTagMismatch)
    assert failure.is_valid is True
    assert isinstance(failure.description, alonzo_utxos.FailedUnexpectedly)
    (pf,) = failure.description.failures
    assert pf.message == message


def test_failed_unexpectedly_unsubstituted_is_haskells_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole envelope, the reconstruction blob included, equals Haskell's bytes.

    A registered divergence until module 4.9b: the fake evaluator's ``PlutusWithContext``
    carries placeholder script arguments, where Haskell's carries the transaction's
    ``ScriptContext``; only the base64 reconstruction inside the failure text differs.
    """
    failure, err, _message = _failed_unexpectedly_unsubstituted(monkeypatch)
    assert _envelope_bytes(failure) == err


def test_a_plutus_transaction_reaches_the_seam() -> None:
    """Until module 4.9b, building the annotation of a script transaction raises."""
    tx = _decode_tx(bytes.fromhex(_row("i01-collateral-return")["tx"]))
    with pytest.raises(NotImplementedError, match="m7.4.9b"):
        _run(_pre(), tx)


# -- the is_valid_false mutations ---------------------------------------------------------


def _mutations() -> list[dict[str, Any]]:
    with gzip.open(MUTATIONS, "rt") as f:
        rows = [json.loads(line) for line in f]
    return [r for r in rows if r["kind"] == "is_valid_false"]


MUTATION_ROWS = _mutations()


def test_there_are_is_valid_false_mutations() -> None:
    assert len(MUTATION_ROWS) == 12
    assert all(
        r["haskell"]["err_text"].endswith(
            "(ValidationTagMismatch Phase2Invalid PassedUnexpectedly))) :| [])"
        )
        for r in MUTATION_ROWS
    )


@pytest.mark.parametrize("n", [r["n"] for r in MUTATION_ROWS])
def test_is_valid_false_without_scripts_is_haskells_failure(n: int) -> None:
    row = next(r for r in MUTATION_ROWS if r["n"] == n)
    tx = _decode_tx(bytes.fromhex(row["cbor"]))
    assert tx.is_valid is False
    nes = nes_codec.decode_new_epoch_state(
        bytes.fromhex(
            json.loads((LEDGER / "apply_tx.meta.json").read_text())["mempool_start"]["nes_cbor"]
        ),
        nes_codec.CONWAY,
    )
    got = _run(nes, tx)
    assert isinstance(got, STSFailures)
    assert got.failures == (
        UtxosFailure(conway_utxos.ValidationTagMismatch(False, alonzo_utxos.PassedUnexpectedly())),
    )
    assert _envelope_bytes(got.failures[0].failure).hex() == row["haskell"]["err_cbor"]
    # Reapplication (``ValidateNone``) skips the check and spends the (absent) collateral.
    ls = nes.nes_es.es_l_state
    pp = cur_pparams_epoch_state(nes.nes_es)
    sat = mk_alonzo_st_ann_tx(None, None, pp, ls.ls_utxo_state.utxos_utxo, {}, tx)
    st = reapply_sts(
        UtxoAfterValidation, TRC(UtxoEnv(SLOT, pp, ls.ls_cert_state), ls.ls_utxo_state, sat)
    )
    assert (
        st.utxos_utxo == ls.ls_utxo_state.utxos_utxo
        and st.utxos_fees == ls.ls_utxo_state.utxos_fees
    )


# -- the apply_tx replay -----------------------------------------------------------------


def _enc_ada_only_utxo(entries: list[tuple[Any, Any]]) -> bytes:
    """``serialize' eraProtVerLow (UTxO m)`` for ada-only outputs (see
    tests/conformance/storage/test_ledger_db_v2_utxo_whole.py for the derivation).
    """
    e = Encoder(CONWAY)
    if len(entries) <= 23:
        e.encode_map_len(len(entries))
    else:
        e.encode_map_len_indef()
    for k, v in entries:
        if v.tag == 0:
            assert v.packed[1] < 0x80 and v.packed[2 + v.packed[1]] == 0, "ada-only"
        else:
            assert v.tag == 2
        e.encode_list_len(2)
        e.encode_bytes(bytes(k.transaction_id))
        e.encode_word16(k.index)
        e.encode_list_len(2)
        e.encode_bytes(v.compact_addr())
        e.encode_word64(v.coin())
    if len(entries) > 23:
        e.encode_break()
    return e.result()


def test_the_accepted_apply_tx_transactions_give_haskells_mempool_utxo() -> None:
    meta = json.loads((LEDGER / "apply_tx.meta.json").read_text())
    rows = [json.loads(x) for x in (LEDGER / "apply_tx.jsonl").read_text().splitlines() if x]
    nes = nes_codec.decode_new_epoch_state(
        bytes.fromhex(meta["mempool_start"]["nes_cbor"]), nes_codec.CONWAY
    )
    assert meta["mempool_start"]["slot"] == SLOT
    pp = ConwayPParams.from_cbor(bytes.fromhex(meta["mempool_digests"]["pparams_cbor"]), 9)
    ls = nes.nes_es.es_l_state
    us = ls.ls_utxo_state
    accepted = [r for r in rows if r["accepted"]]
    assert len(accepted) == meta["mempool_digests"]["txs_applied"] == 218
    for r in accepted:
        tx = _decode_tx(bytes.fromhex(r["cbor"]))
        sat = mk_alonzo_st_ann_tx(None, None, pp, us.utxos_utxo, {}, tx)
        us = apply_sts(UtxoAfterValidation, TRC(UtxoEnv(SLOT, pp, ls.ls_cert_state), us, sat))
        assert not isinstance(us, STSFailures), (r["n"], us)
    entries = sorted(
        us.utxos_utxo.un_utxo.items(), key=lambda kv: (bytes(kv[0].transaction_id), kv[0].index)
    )
    want = meta["mempool_digests"]
    assert len(entries) == want["utxo_size"]
    assert hashlib.sha256(_enc_ada_only_utxo(entries)).hexdigest() == want["utxo_sha256"]
