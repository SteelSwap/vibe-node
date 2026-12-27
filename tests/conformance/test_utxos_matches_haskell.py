"""Conway UTXOS and ``updateUTxOState`` against the 11.2.4 ledger (m7.4.9a).

Three kinds of Haskell evidence:

* tests/conformance/vectors/ledger/utxos/ (frozen by ``python -m
  vibe.tools.oracle.utxos_vectors --run``): ten transactions applied by the ledger
  oracle to an edited devnet state at PV 10. vibe runs Conway's whole UTXO rule
  (:class:`~vibe.cardano.ledger.eras.conway.rules.utxo.UTXO`: ``babbageUtxoValidation``,
  UTXOS and ``updateUTxOState``) on the same ticked state; for each accepted transaction
  the resulting ``UTxOState`` must hold Haskell's bytes field by field: UTxO, deposit
  pot, fee pot, instant stake and donation (the governance state is GOV's, M7.4.12).
  ``IsValid True`` cases cover the deposits and refunds (key, pool, DRep, proposal;
  stored and same-transaction), and the donation; ``IsValid False`` cases cover the
  collateral path (return output at ``TxIn txId (length outputs)``, fees, nothing
  else touched). Their failing Plutus V3 script runs through Conway's real phase 2
  (M7.4.9b: ``collectPlutusScriptsWithContext`` over the in-state UTxO, then module
  M7.5.10's evaluator), and the one rejected case's ``FailedUnexpectedly`` must be
  Haskell's bytes, the base64 ``PlutusWithContext`` reconstruction included.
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
import functools
import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import Version, decode_full_decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.eras.alonzo.rules import utxos as alonzo_utxos
from vibe.cardano.ledger.eras.alonzo.tx import mk_alonzo_st_ann_tx
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.rules import utxos as conway_utxos
from vibe.cardano.ledger.eras.conway.rules.utxo import UTXO, UtxosFailure
from vibe.cardano.ledger.eras.conway.tx import ConwayTx, decode_conway_tx
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
from vibe.cardano.ledger.eras.shelley.rules.utxo import UtxoEnv
from vibe.cardano.ledger.small_steps import TRC, STSFailures, apply_sts, reapply_sts
from vibe.tools.conformance.txdiff import devnet_globals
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


#: ``mkShelleyGlobals`` of the devnet genesis: the network id and epoch info Conway's UTXO
#: reads in ``babbageUtxoValidation`` (Babbage/Rules/Utxo.hs:340-427). UTXO here is the
#: whole rule (M7.4.6): every frozen transaction passes that validation in Haskell too (the
#: accepted ones pass every rule; each rejection's only failure is UTXOS's).
GLOBALS = devnet_globals()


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


def _run(nes: Any, tx: ConwayTx) -> Any:
    ls = nes.nes_es.es_l_state
    pp = cur_pparams_epoch_state(nes.nes_es)
    st_ann_tx = _st_ann_tx(pp, ls.ls_utxo_state.utxos_utxo, tx)
    env = UtxoEnv(SLOT, pp, ls.ls_cert_state)
    return apply_sts(UTXO, TRC(env, ls.ls_utxo_state, st_ann_tx), GLOBALS)


def _st_ann_tx(pp: Any, utxo: Any, tx: ConwayTx) -> Any:
    return mk_alonzo_st_ann_tx(GLOBALS.epoch_info, GLOBALS.system_start, pp, utxo, {}, tx)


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
def test_utxo_state_after_the_transaction_is_haskells(name: str) -> None:
    row = _row(name)
    nes = _pre()
    tx = _decode_tx(bytes.fromhex(row["tx"]))
    assert tx.is_valid == row["case"].get("is_valid", True)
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
def test_the_stake_set_utxo_state_is_haskells(name: str) -> None:
    row = next(r for r in STAKE_ROWS if r["name"] == name)
    pre_cbor = _stake_file("pre.nes.cbor")
    nes = nes_codec.decode_new_epoch_state(pre_cbor, nes_codec.CONWAY)
    pp = cur_pparams_epoch_state(nes.nes_es)
    built = vectors.build_tx(row["case"], nes.nes_es.es_l_state.ls_cert_state, pp)
    assert built.hex() == row["tx"]
    tx = _decode_tx(built)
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


def _r01() -> tuple[bytes, str, bytes, Any]:
    row = _row("r01-failing-script-flagged-valid")
    err = bytes.fromhex(row["err_cbor"])
    message, reconstruction = _haskell_failed_unexpectedly(err)
    got = _run(_pre(), _decode_tx(bytes.fromhex(row["tx"])))
    return err, message, reconstruction, got


def test_failed_unexpectedly_is_haskells_failure() -> None:
    """``IsValid True`` with a failing script: vibe's UTXOS builds Haskell's failure, all real.

    ``collectPlutusScriptsWithContext`` over the in-state UTxO, the V3 evaluation and the
    base64 of ``serialize' pwc`` (module M7.5.10's ``encode_plutus_with_context``) are
    Haskell's bytes: the reconstruction equals Haskell's, so the whole ``ScriptContext``
    the script saw is Haskell's. The message's header lines are Haskell's; the rest of
    the text (``pretty pwcArgs``) is M7.8.10's, see the next test.
    """
    from vibe.cardano.ledger.core.plutus.evaluate import script_failure_header_lines

    _err, message, reconstruction, got = _r01()
    assert isinstance(got, STSFailures)
    assert len(got.failures) == 1
    (f,) = got.failures
    assert isinstance(f, UtxosFailure)
    vtm = f.failure
    assert isinstance(vtm, conway_utxos.ValidationTagMismatch) and vtm.is_valid is True
    assert isinstance(vtm.description, alonzo_utxos.FailedUnexpectedly)
    (pf,) = vtm.description.failures
    assert pf.reconstruction == reconstruction
    assert len(base64.b64decode(reconstruction, validate=True)) > 1000  # the real context
    from vibe.cardano.ledger.eras.alonzo.plutus.evaluate import eval_plutus_scripts

    result = eval_plutus_scripts((vibe_pwc_of_r01(),))
    (failure,) = result.failures  # type: ignore[union-attr]
    header = "\n".join(script_failure_header_lines(failure)) + "\n"
    assert message.startswith(header), (message[: len(header) + 200], header)


def vibe_pwc_of_r01() -> Any:
    """Vibe's one ``PlutusWithContext`` of r01, from the transaction's annotation."""
    row = _row("r01-failing-script-flagged-valid")
    nes = _pre()
    ls = nes.nes_es.es_l_state
    pp = cur_pparams_epoch_state(nes.nes_es)
    tx = _decode_tx(bytes.fromhex(row["tx"]))
    (pwc,) = mk_alonzo_st_ann_tx(
        None, None, pp, ls.ls_utxo_state.utxos_utxo, {}, tx
    ).plutus_scripts_with_context
    return pwc


def test_failed_unexpectedly_is_haskells_bytes() -> None:
    """The ``ApplyTxErr`` bytes: the text needs ``show (pretty pwcArgs)`` (M7.8.10)."""
    err, _message, _reconstruction, got = _r01()
    assert isinstance(got, STSFailures)
    assert _envelope_bytes(got.failures[0].failure) == err


@pytest.mark.parametrize(
    "name", [r["name"] for r in ROWS if r["case"].get("script") and r["accepted"]]
)
def test_the_failing_script_really_fails_on_the_invalid_branch(name: str) -> None:
    """``IsValid False``: the real evaluator fails the script, so UTXOS emits
    ``FailedPlutusScriptsEvent`` (Babbage/Rules/Utxos.hs:216-221) and no failure.
    """
    from vibe.cardano.ledger.eras.alonzo.rules.utxo import UtxosEvent
    from vibe.cardano.ledger.small_steps import (
        GLOBAL_ASSERTION_POLICY,
        ApplySTSOpts,
        EventPolicy,
        ValidateAll,
        apply_sts_opts_either,
    )

    row = _row(name)
    nes = _pre()
    tx = _decode_tx(bytes.fromhex(row["tx"]))
    assert tx.is_valid is False
    ls = nes.nes_es.es_l_state
    pp = cur_pparams_epoch_state(nes.nes_es)
    sat = _st_ann_tx(pp, ls.ls_utxo_state.utxos_utxo, tx)
    opts = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, ValidateAll(), EventPolicy.EVENT_POLICY_RETURN)
    env = UtxoEnv(SLOT, pp, ls.ls_cert_state)
    got = apply_sts_opts_either(UTXO, opts, TRC(env, ls.ls_utxo_state, sat), GLOBALS)
    assert not isinstance(got, STSFailures), got
    _state, events = got
    failed = [
        e.event
        for e in events
        if isinstance(e, UtxosEvent) and isinstance(e.event, conway_utxos.FailedPlutusScriptsEvent)
    ]
    assert len(failed) == 1 and len(failed[0].pwcs) == 1
    assert bytes(failed[0].pwcs[0].script_hash) == bytes(vectors.script_hash(vectors.FAILING_V3))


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


@functools.cache
def _mempool_states() -> dict[int, Any]:
    """The mempool's ``NewEpochState`` before each apply_tx corpus row: the start state,
    with every accepted row before it applied through UTXO (Mempool/Update.hs:342-347).
    """
    meta = json.loads((LEDGER / "apply_tx.meta.json").read_text())
    rows = [json.loads(x) for x in (LEDGER / "apply_tx.jsonl").read_text().splitlines() if x]
    nes = nes_codec.decode_new_epoch_state(
        bytes.fromhex(meta["mempool_start"]["nes_cbor"]), nes_codec.CONWAY
    )
    ls = nes.nes_es.es_l_state
    pp = cur_pparams_epoch_state(nes.nes_es)
    us = ls.ls_utxo_state
    out: dict[int, Any] = {}
    for r in rows:
        es = nes.nes_es
        out[r["n"]] = dc.replace(
            nes, nes_es=dc.replace(es, es_l_state=dc.replace(ls, ls_utxo_state=us))
        )
        if r["accepted"]:
            tx = _decode_tx(bytes.fromhex(r["cbor"]))
            sat = _st_ann_tx(pp, us.utxos_utxo, tx)
            us = apply_sts(UTXO, TRC(UtxoEnv(SLOT, pp, ls.ls_cert_state), us, sat), GLOBALS)
            assert not isinstance(us, STSFailures), (r["n"], us)
    return out


def _mempool_state_before(base_n: int) -> Any:
    return _mempool_states()[base_n]


@pytest.mark.parametrize("n", [r["n"] for r in MUTATION_ROWS])
def test_is_valid_false_without_scripts_is_haskells_failure(n: int) -> None:
    row = next(r for r in MUTATION_ROWS if r["n"] == n)
    tx = _decode_tx(bytes.fromhex(row["cbor"]))
    assert tx.is_valid is False
    # Haskell judged the mutation on the mempool state threaded up to its base.
    nes = _mempool_state_before(row["base_n"])
    got = _run(nes, tx)
    assert isinstance(got, STSFailures)
    assert got.failures == (
        UtxosFailure(conway_utxos.ValidationTagMismatch(False, alonzo_utxos.PassedUnexpectedly())),
    )
    assert _envelope_bytes(got.failures[0].failure).hex() == row["haskell"]["err_cbor"]
    # Reapplication (``ValidateNone``) skips the check and spends the (absent) collateral.
    ls = nes.nes_es.es_l_state
    pp = cur_pparams_epoch_state(nes.nes_es)
    sat = _st_ann_tx(pp, ls.ls_utxo_state.utxos_utxo, tx)
    st = reapply_sts(
        UTXO, TRC(UtxoEnv(SLOT, pp, ls.ls_cert_state), ls.ls_utxo_state, sat), GLOBALS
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
        sat = _st_ann_tx(pp, us.utxos_utxo, tx)
        us = apply_sts(UTXO, TRC(UtxoEnv(SLOT, pp, ls.ls_cert_state), us, sat), GLOBALS)
        assert not isinstance(us, STSFailures), (r["n"], us)
    entries = sorted(
        us.utxos_utxo.un_utxo.items(), key=lambda kv: (bytes(kv[0].transaction_id), kv[0].index)
    )
    want = meta["mempool_digests"]
    assert len(entries) == want["utxo_size"]
    assert hashlib.sha256(_enc_ada_only_utxo(entries)).hexdigest() == want["utxo_sha256"]
