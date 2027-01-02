"""The live V3 reject battery (M7.5.9b, VNODE-564): vibe against a cardano-node 11.2.4.

``infra/devnet/scripts/v3_reject_battery.sh`` ran on the devnet (two Haskell nodes,
``conway`` profile), sent each case as raw N2C ``MsgSubmitTx`` and recorded the node's
answer; ``vibe.tools.oracle.v3_reject_vectors`` froze it in
``tests/conformance/vectors/ledger/v3_reject/``. Here vibe gets the same transaction,
the UTxO it spends (every input and reference input is an output of the frozen setup
transaction) and the node's cost models and protocol version at that point
(``query protocol-parameters`` before and after the hard fork to 11.0, and the
protocol version measured right before each case), and runs UTXO's
:func:`~vibe.cardano.ledger.eras.conway.rules.utxo.disjoint_ref_inputs` (the one UTXO
check whose outcome differs between these cases), then
:func:`~vibe.cardano.ledger.eras.alonzo.plutus.collect.collect_plutus_scripts_with_context`
and :func:`~vibe.cardano.ledger.eras.alonzo.plutus.collect.eval_plutus_scripts`.

So vibe's verdict here is UTXO's reference-input disjointness plus phase 2, not the
whole ``LEDGER`` rule: the other UTXO/UTXOW checks (fees, balance, witnesses, ...)
pass alike for every case and are covered elsewhere. The comparison, per case:

* the verdict (``MsgAcceptTx`` or ``MsgRejectTx``), and Haskell's written down;
* a rejection is the one ``UtxosFailure`` of the hard-fork ``ApplyTxErr``; for
  ``CollectErrors [BadTranslation e]`` the ``ConwayContextError`` constructor (its
  sum tag, the Babbage tag inside tag 8) and its payload decoded from Haskell's bytes
  equal vibe's, and since M7.8.10c the whole reason is the fixed header and vibe's
  ``encode_conway_context_error`` of the error, byte for byte;
* the debug blob: the ``PlutusFailure`` base64 is vibe's
  :func:`~vibe.cardano.ledger.core.plutus.evaluate.encode_plutus_with_context` byte for
  byte, its ``ScriptContext`` ``Data`` is vibe's byte for byte, and its text starts
  with vibe's header lines.
"""

from __future__ import annotations

import ast
import base64
import dataclasses
import json
import os
from fractions import Fraction
from functools import cache
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.core_types import TxIn, TxOut, encode_data
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.plutus.cost_models import CostModels, mk_cost_model_lazy
from vibe.cardano.ledger.core.plutus.evaluate import (
    BadTranslation,
    CollectErrors,
    Fails,
    Passes,
    decode_plutus_with_context,
    encode_plutus_with_context,
    script_failure_header_lines,
)
from vibe.cardano.ledger.core.plutus.language import Language, legacy_plutus_args_to_data
from vibe.cardano.ledger.eras.alonzo.plutus.collect import (
    collect_plutus_scripts_with_context,
    eval_plutus_scripts,
)
from vibe.cardano.ledger.eras.babbage import tx_info as babbage
from vibe.cardano.ledger.eras.conway import tx_info as conway
from vibe.cardano.ledger.eras.conway.governance._wire import enc_voting_procedures
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.rules.utxo import (
    BabbageNonDisjointRefInputs,
    disjoint_ref_inputs,
)
from vibe.tools.oracle.toolbox import PINNED_IMAGES

from . import phase2_cases as C
from . import phase2_fixture as F

pytestmark = pytest.mark.golden


ROOT = F.ROOT
VEC = ROOT / "tests/conformance/vectors/ledger/v3_reject"
RUNNER = ROOT / "infra/devnet/scripts/v3_reject_battery.py"
LANGS = {
    "PlutusV1": Language.PlutusV1,
    "PlutusV2": Language.PlutusV2,
    "PlutusV3": Language.PlutusV3,
}
#: Haskell's verdicts, written down so that an agreeing but wrong pair still fails.
EXPECTED = {
    "v2_mint_with_drep_vote": "MsgRejectTx",
    "v1_mint_with_plain_reference_input": "MsgAcceptTx",
    "v1_mint_with_inline_datum_reference_input": "MsgRejectTx",
    "v3_spend_input_also_referenced": "MsgRejectTx",
    "v2_spend_input_also_referenced": "MsgAcceptTx",
    "v3_always_fails_is_valid_true": "MsgRejectTx",
}


@cache
def _run() -> dict:
    return json.loads((VEC / "run.json").read_text())


@cache
def _cases() -> dict[str, dict]:
    rows = [json.loads(x) for x in (VEC / "cases.jsonl").read_text().splitlines()]
    return {r["case"]: r for r in rows}


# --- the inputs vibe needs, from the frozen run ---------------------------------------


def _array_items(raw: bytes, at: int) -> list[bytes]:
    kids = F._children(raw, at)
    return [raw[k : F._skip(raw, k)] for k in kids]


def _body_field(tx: bytes, key: int) -> int:
    """Offset of body field ``key``'s value in ``tx`` (``[body, wits, valid, aux]``)."""
    body = F._children(tx, 0)[0]
    kv = F._children(tx, body)
    for i in range(0, len(kv), 2):
        if cbor2.loads(tx[kv[i] : kv[i + 1]]) == key:
            return kv[i + 1]
    raise KeyError(key)


@cache
def _utxo() -> dict[TxIn, TxOut]:
    """Every output of the setup transaction, by ``TxIn``, decoded from its own bytes."""
    setup = _run()["setup"]
    tx = bytes.fromhex(setup["tx"])
    tid = bytes.fromhex(setup["txid"])
    outs = _array_items(tx, _body_field(tx, 1))
    assert len(outs) == len(setup["outputs"])
    return {F.decode_tx_in_bytes(tid, i): F._wire(o) for i, o in enumerate(outs)}


def _pparams(label: str) -> ConwayPParams:
    """The committed devnet ``PParams`` with the live node's protocol version and cost models.

    Phase 2 reads only these two fields (``collectPlutusScriptsWithContext``:
    ``ppProtocolVersionL``, ``ppCostModelsL``).
    """
    live = _run()[label]
    pv = live["protocolVersion"]
    cms = {LANGS[k]: mk_cost_model_lazy(LANGS[k], v) for k, v in live["costModels"].items()}
    return dataclasses.replace(
        F.original_pparams(),
        cpp_protocol_version=ProtVer(pv["major"], pv["minor"]),
        cpp_cost_models=CostModels(cms, {}),
    )


def _time() -> tuple[object, Fraction]:
    from datetime import datetime

    from vibe.cardano.consensus.blockchain_time import slot_length_from_sec
    from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info

    env = _run()["environment"]
    start = Fraction(int(datetime.fromisoformat(env["system_start"]).timestamp()))
    slot = Fraction(str(env["slot_length"]))
    return fixed_epoch_info(int(env["epoch_length"]), slot_length_from_sec(slot)), start  # type: ignore[arg-type]


def _ins_and_refs(tx: bytes) -> tuple[list[TxIn], list[TxIn]]:
    """The body's spending inputs (field 0) and reference inputs (field 18)."""
    body = cbor2.loads(tx)[0]

    def txins(v: object) -> list[TxIn]:
        items = v.value if isinstance(v, cbor2.CBORTag) else (v or [])
        return [F.decode_tx_in_bytes(bytes(t), int(i)) for t, i in items]  # type: ignore[union-attr]

    return txins(body[0]), txins(body.get(18))


def _case_pparams(name: str) -> ConwayPParams:
    pv = _cases()[name]["protocol_version"]
    assert pv in (10, 11), (name, pv)
    return _pparams("pparams_pv10" if pv == 10 else "pparams_pv11")


def _vibe(name: str) -> tuple[bool, object]:
    """The verdict of vibe: UTXO's ``disjointRefInputs``, then phase 2 (see the module doc)."""
    row = _cases()[name]
    tx = bytes.fromhex(row["tx"])
    pp = _case_pparams(name)
    utxo_failures = disjoint_ref_inputs(pp, *_ins_and_refs(tx))
    if utxo_failures:
        return False, utxo_failures
    epoch_info, start = _time()
    collected = collect_plutus_scripts_with_context(
        epoch_info, start, pp, F.conway_tx(tx), F.Snapshot(Path(), pp, _utxo()).state_utxo
    )
    if isinstance(collected, CollectErrors):
        return False, collected
    result = eval_plutus_scripts(collected)
    return isinstance(result, Passes) == cbor2.loads(tx)[2], result


def _utxos_failure(reason_hex: str) -> list:
    """``[[6 (Conway), [ConwayUtxowFailure 1 [UtxoFailure 0 [UtxosFailure 0 x]]]]]``, alone.

    The ``MsgRejectTx`` reason is the HFC's ``ApplyTxErr``, ``[[era, failures]]``, as 5.10's
    :func:`.plutus_devnet.reason_failures` reads it (measured: the frozen run's reasons start
    ``81 82 06``).
    """
    ((era, failures),) = cbor2.loads(bytes.fromhex(reason_hex))
    assert era == 6, era
    assert len(failures) == 1, failures
    ((tag1, (tag2, (tag3, utxos))),) = failures
    assert (tag1, tag2, tag3) == (1, 0, 0), failures
    return utxos


def _bad_translation(name: str) -> tuple[list, object]:
    """Haskell's ``ContextError`` (``[tag, payload]``) and vibe's, for a one-script case."""
    accepted, vibe = _vibe(name)
    assert not accepted
    utxos = _utxos_failure(_cases()[name]["reason_hex"])
    assert utxos[0] == 1, utxos  # CollectErrors
    assert len(utxos[1]) == 1, utxos
    ((ctag, ctx_err),) = utxos[1]
    assert ctag == 3, utxos  # BadTranslation
    assert isinstance(vibe, CollectErrors), vibe
    assert len(vibe.errors) == 1, vibe
    (err,) = vibe.errors
    assert isinstance(err, BadTranslation), err
    return ctx_err, err.error


def _txins(items: list) -> tuple[TxIn, ...]:
    return tuple(F.decode_tx_in_bytes(bytes(t), int(i)) for t, i in items)


# --- the frozen run --------------------------------------------------------------------


def test_the_run_is_complete_and_haskell_answered_as_written_down() -> None:
    meta = json.loads((VEC / "meta.json").read_text())
    assert meta["outcomes"] == EXPECTED
    assert all(v.startswith("sha256:") for v in meta["images"].values())
    pinned = {p.config_digest for p in PINNED_IMAGES} | {p.manifest_digest for p in PINNED_IMAGES}
    (haskell,) = (i for n, i in meta["images"].items() if "haskell-oracle" in n)
    assert haskell in pinned, meta["images"]
    assert meta["init_image_built_from"] == haskell
    run = _run()
    assert run["pparams_pv10"]["protocolVersion"] == {"major": 10, "minor": 0}
    assert run["pparams_pv11"]["protocolVersion"] == {"major": 11, "minor": 0}
    assert all(run["preflight_checks"]["checks"].values())
    for r in _cases().values():
        assert r["outcome"] == EXPECTED[r["case"]], r["case"]
        if r["outcome"] == "MsgRejectTx":
            assert r["cli"]["rc"] != 0, r["case"]  # cardano-cli submit refused it too


def test_runner_scripts_are_the_phase2_cases_scripts() -> None:
    """The runner (stdlib, in the devnet image) carries the scripts as hex constants."""
    tree = ast.parse(RUNNER.read_text())
    (scripts,) = (
        n.value
        for n in tree.body
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) == "SCRIPTS"
    )
    consts = {k: v[1] for k, v in ast.literal_eval(scripts).items()}
    assert consts == {
        "v1_mint": C.MINT_ALWAYS[C.V1].binary.hex(),
        "v2_mint": C.MINT_ALWAYS[C.V2].binary.hex(),
        "v2_spend": C.ALWAYS[C.V2].binary.hex(),
        "v3_always": C.ALWAYS[C.V3].binary.hex(),
        "v3_fail": C.V3_FAIL.binary.hex(),
    }


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_vibe_ref_input_and_phase2_verdict_matches_haskell(name: str) -> None:
    """UTXO ``disjointRefInputs`` plus phase 2 (not the whole LEDGER rule; module doc)."""
    accepted, _ = _vibe(name)
    assert accepted is (_cases()[name]["outcome"] == "MsgAcceptTx")


#: ``[[6, [[1, [0, [0, [1, [[3, ...`` : the HFC's Conway ``ApplyTxErr`` of one
#: ``ConwayUtxowFailure (UtxoFailure (UtxosFailure (CollectErrors [BadTranslation e])))``,
#: so the reason is this header and ``e``'s bytes.
_BAD_TRANSLATION_HEAD = bytes.fromhex("818206818201820082008201818203")


@pytest.mark.parametrize(
    "name",
    [
        "v1_mint_with_inline_datum_reference_input",  # [8, [4, [0, txIn]]]
        "v2_mint_with_drep_vote",  # [12, VotingProcedures]
        "v3_spend_input_also_referenced",  # [15, NonEmpty TxIn]
    ],
)
def test_vibe_encodes_haskells_bad_translation_bytes(name: str) -> None:
    """The ``BadTranslation`` rejections: Haskell's reason is the header and vibe's
    ``encode_conway_context_error`` of vibe's error (Conway/TxInfo.hs:244-268), exactly.
    """
    from vibe.cardano.ledger.eras.conway.tx_info import encode_conway_context_error

    reason = bytes.fromhex(_cases()[name]["reason_hex"])
    assert reason.startswith(_BAD_TRANSLATION_HEAD), reason[:16].hex()
    _haskell, err = _bad_translation(name)
    assert reason == _BAD_TRANSLATION_HEAD + encode_conway_context_error(err)


def test_v2_with_votes_is_voting_procedures_field_not_supported() -> None:
    """TxInfo.hs:375-404: a V2 script's context refuses the transaction's votes (tag 12)."""
    haskell, vibe = _bad_translation("v2_mint_with_drep_vote")
    tag, payload = haskell
    assert tag == conway.CONWAY_CONTEXT_ERROR_TAGS[conway.VotingProceduresFieldNotSupported]
    assert isinstance(vibe, conway.VotingProceduresFieldNotSupported)
    tx = bytes.fromhex(_cases()["v2_mint_with_drep_vote"]["tx"])
    # The payload is the transaction's VotingProcedures, as Haskell re-encodes them,
    # and vibe's error carries the same ones (the whole reason's bytes are checked by
    # test_vibe_encodes_haskells_bad_translation_bytes).
    assert payload == cbor2.loads(tx)[0][19]
    assert enc_voting_procedures(vibe.voting_procedures) == cbor2.dumps(payload)


def test_v1_with_a_plain_reference_input_is_accepted_in_conway() -> None:
    """The card expected ``ReferenceInputsNotSupported``; that is Babbage's V1 rule only.

    Babbage/TxInfo.hs:369 refuses any reference input for PlutusV1; Conway's V1
    ``toPlutusTxInfo`` (Conway/TxInfo.hs:421-454) runs ``transTxInInfoV1`` on them and
    leaves them out of the ``TxInfo``, so a key output as reference input passes. The
    split into this case and the inline-datum one replaces the card's wording (decided
    by the coordinator, 2026-12-27).
    """
    accepted, result = _vibe("v1_mint_with_plain_reference_input")
    assert accepted and isinstance(result, Passes)
    assert len(result.pwcs) == 1


def test_v1_with_an_inline_datum_reference_input_is_inline_datums_not_supported() -> None:
    """``transTxInInfoV1`` refuses the reference input's inline datum.

    Babbage ``InlineDatumsNotSupported`` (tag 4) of ``TxOutFromInput`` (tag 0), inside
    Conway's tag 8.
    """
    name = "v1_mint_with_inline_datum_reference_input"
    haskell, vibe = _bad_translation(name)
    tag, inner = haskell
    assert tag == conway.CONWAY_CONTEXT_ERROR_TAGS[conway.BabbageContextError]
    itag, (stag, txin) = inner
    assert itag == babbage.BABBAGE_CONTEXT_ERROR_TAGS[babbage.InlineDatumsNotSupported]
    assert stag == 0  # TxOutFromInput (Plutus/TxInfo.hs TxOutSource)
    if isinstance(vibe, conway.BabbageContextError):
        vibe = vibe.error
    assert isinstance(vibe, babbage.InlineDatumsNotSupported)
    assert type(vibe.source).__name__ == "TxOutFromInput"
    assert _txins([txin]) == (vibe.source.tx_in,)
    tx = cbor2.loads(bytes.fromhex(_cases()[name]["tx"]))
    (ref,) = tx[0][18].value if isinstance(tx[0][18], cbor2.CBORTag) else tx[0][18]
    assert list(txin) == list(ref)


def _same_shape_utxo_rule(name: str) -> tuple[TxIn, ...]:
    """UTXO ``disjointRefInputs`` (Babbage/Rules/Utxo.hs:215-228) on the spend case.

    At the case's PV 11 it is off, so the overlap reaches phase 2; at PV 10 the same
    body would already fail UTXO with ``BabbageNonDisjointRefInputs`` (tag 22).
    """
    tx = bytes.fromhex(_cases()[name]["tx"])
    inputs, refs = _ins_and_refs(tx)
    common = tuple(sorted(set(inputs) & set(refs)))
    assert len(common) == 1, common
    assert _cases()[name]["protocol_version"] == 11
    assert disjoint_ref_inputs(_pparams("pparams_pv11"), inputs, refs) == []
    assert disjoint_ref_inputs(_pparams("pparams_pv10"), inputs, refs) == [
        BabbageNonDisjointRefInputs(common)
    ]
    return common


def test_v3_spend_input_also_referenced_is_not_disjoint() -> None:
    """PV 11 (TxInfo.hs:512, :825-836): ``ReferenceInputsNotDisjointFromInputs`` (tag 15)."""
    common_utxo = _same_shape_utxo_rule("v3_spend_input_also_referenced")
    haskell, vibe = _bad_translation("v3_spend_input_also_referenced")
    tag, common = haskell
    assert tag == conway.CONWAY_CONTEXT_ERROR_TAGS[conway.ReferenceInputsNotDisjointFromInputs]
    assert isinstance(vibe, conway.ReferenceInputsNotDisjointFromInputs)
    assert _txins(common) == tuple(vibe.common) == common_utxo


def test_v2_control_of_the_same_shape_is_accepted() -> None:
    """UTXO's disjointness stops at PV 10 and V2's TxInfo has no PV 11 check: accepted."""
    _same_shape_utxo_rule("v2_spend_input_also_referenced")
    accepted, result = _vibe("v2_spend_input_also_referenced")
    assert accepted and isinstance(result, Passes)
    assert len(result.pwcs) == 1


def test_debug_blob_is_vibes_plutus_with_context_byte_for_byte() -> None:
    """Alonzo/Rules/Utxos.hs:259-288: ``FailedUnexpectedly [PlutusFailure text b64]``."""
    name = "v3_always_fails_is_valid_true"
    accepted, result = _vibe(name)
    assert not accepted and isinstance(result, Fails)
    utxos = _utxos_failure(_cases()[name]["reason_hex"])
    assert utxos[0] == 0, utxos  # ValidationTagMismatch
    _, is_valid, (dtag, descriptions) = utxos
    assert is_valid is True and dtag == 1  # FailedUnexpectedly
    assert len(descriptions) == len(result.failures) == 1
    ((ftag, text, b64),) = descriptions
    (failure,) = result.failures
    assert ftag == 1  # PlutusFailure
    blob = base64.b64decode(b64)
    ours = encode_plutus_with_context(failure.plutus)
    assert blob == ours
    # The ScriptContext Data: element 2 of [pv, script, args, ex units, cost model].
    args_at = F._children(blob, 0)[2]
    haskell_ctx = blob[args_at : F._skip(blob, args_at)]
    (vibe_ctx,) = legacy_plutus_args_to_data(failure.plutus.args)
    assert haskell_ctx == encode_data(vibe_ctx)
    # Haskell's blob decodes with vibe's codec (M7.5.10) and re-encodes to itself.
    assert encode_plutus_with_context(decode_plutus_with_context(blob)) == blob
    # The transaction reads one reference input, so that byte compare covers
    # txInfoReferenceInputs too.
    assert len(_ins_and_refs(bytes.fromhex(_cases()[name]["tx"]))[1]) == 1
    header = "\n".join(script_failure_header_lines(failure)) + "\n"
    assert text.startswith(header), (text[: len(header) + 200], header)


@pytest.mark.devnet
@pytest.mark.skipif(
    not os.environ.get("VIBE_V3REJ_CONSOLE"),
    reason="set VIBE_V3REJ_CONSOLE to the saved console of a new devnet-run of "
    "infra/devnet/scripts/v3_reject_battery.sh",
)
def test_a_new_live_run_gives_the_frozen_answers(tmp_path: Path) -> None:
    """A fresh run: same outcomes and, transaction bytes aside, the same reject shapes."""
    from vibe.tools.oracle.v3_reject_vectors import freeze

    console = Path(os.environ["VIBE_V3REJ_CONSOLE"]).read_text()
    meta = freeze(console, None, tmp_path)
    assert meta["outcomes"] == EXPECTED
    fresh = {
        json.loads(x)["case"]: json.loads(x)
        for x in (tmp_path / "cases.jsonl").read_text().splitlines()
    }
    for name, row in _cases().items():
        if row["reason_hex"] is None:
            continue
        old = _utxos_failure(row["reason_hex"])
        new = _utxos_failure(fresh[name]["reason_hex"])
        assert old[0] == new[0], name
        if old[0] == 1:
            assert [e[1][0] for e in old[1]] == [e[1][0] for e in new[1]], name
