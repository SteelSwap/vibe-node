"""A cost-model change enacted through governance on the live devnet, against vibe (m7.5.8 PLU-9).

The live counterpart of 5.10's ``cost_model_change_before``/``_after`` (two derived
snapshots, :mod:`.test_phase2_haskell`). ``infra/devnet/scripts/cost_model_governance.sh``
drives the two Haskell 11.2.4 nodes of the devnet through a ``HardForkInitiation`` to PV
11 and a ``ParameterChange`` of ``costModels`` (proposal, DRep and SPO votes, an empty
committee with threshold 0, ratification and enactment at the epoch boundary), and sends
the same minting transactions before and after the change. The Haskell nodes are the
oracle; ``freeze_cost_model_governance.py`` freezes their answers in
``tests/conformance/vectors/plutus/cost-model-governance/records.jsonl``. Here vibe gets
the same inputs:

* the protocol parameters of every epoch, as ``query protocol-parameters`` printed them,
  through ``ConwayPParams.from_json`` and the cost-model JSON parser (module 5.8);
* the enactment: vibe's ``apply_pp_update`` of the proposal's ``PParamsUpdate``
  (``updateCostModels``) on the parameters before gives the parameters after;
* every script transaction: the script integrity hash from ``get_language_view`` and
  ``encode_lang_views`` under the parameters in effect, and vibe's
  ``collect_plutus_scripts_with_context`` and ``eval_plutus_scripts`` with its inputs
  resolved from the frozen fan-out transaction, against the node's verdict
  (``MsgAcceptTx``, or the ``UtxosFailure`` of ``MsgRejectTx``, part by part as in 5.10).

``VIBE_COST_MODEL_GOV_LOG`` names the console of a fresh run: the same checks then run
on it as well (the live, env-gated form). Without frozen records the record tests skip:
the run is the held row of milestones.md (M7.5.8 PLU-9).
"""

from __future__ import annotations

import base64
import calendar
import dataclasses
import hashlib
import json
import os
import sys
import time
from fractions import Fraction
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.core_types import TxIn, TxOut
from vibe.cardano.ledger.core.plutus.cost_models import encode_lang_views, get_language_view
from vibe.cardano.ledger.core.plutus.evaluate import (
    CollectErrors,
    Fails,
    Passes,
    encode_plutus_with_context,
    script_failure_header_lines,
)
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.eras.alonzo.plutus.collect import (
    collect_plutus_scripts_with_context,
    eval_plutus_scripts,
)
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams, PParamsUpdate

from . import cost_model_governance_inputs as I
from . import phase2_fixture as F
from .phase2_cases import epoch_info

RECORDS = I.VECTORS / "records.jsonl"
META = I.VECTORS / "cost_model_governance.meta.json"


# --- the runs -----------------------------------------------------------------------


def _load_log(path: Path) -> list[dict]:
    sys.path.insert(0, str(F.ROOT / "infra/devnet/scripts"))
    try:
        import freeze_cost_model_governance as freeze
    finally:
        sys.path.pop(0)
    records, _, _ = freeze.parse(path.read_text(errors="replace"))
    return records


def _runs() -> list[pytest.param]:
    runs = []
    if RECORDS.exists():
        runs.append(
            pytest.param([json.loads(x) for x in RECORDS.read_text().splitlines()], id="frozen")
        )
    live = os.environ.get("VIBE_COST_MODEL_GOV_LOG")
    if live:
        runs.append(pytest.param(_load_log(Path(live)), id="live", marks=pytest.mark.devnet))
    if not runs:
        runs.append(
            pytest.param(
                None,
                id="frozen",
                marks=pytest.mark.skip(
                    reason="no frozen run yet: the live governance run is held "
                    "(milestones.md, M7.5.8 PLU-9 / VNODE-571)"
                ),
            )
        )
    return runs


@pytest.fixture(params=_runs())
def run(request: pytest.FixtureRequest) -> list[dict]:
    return request.param


def _one(records: list[dict], kind: str, **match: object) -> dict:
    found = [
        r for r in records if r["kind"] == kind and all(r.get(k) == v for k, v in match.items())
    ]
    assert len(found) == 1, (kind, match, len(found))
    return found[0]


def _pp(record: dict) -> ConwayPParams:
    return ConwayPParams.from_json(record["pparams"])


# --- CBOR spans (the bytes as the node saw them) --------------------------------------


def _field(raw: bytes, start: int, key: int) -> bytes | None:
    """The raw bytes of ``key``'s value in the CBOR map at ``start``."""
    kids = F._children(raw, start)
    for k, v in zip(kids[::2], kids[1::2], strict=True):
        if cbor2.loads(raw[k:v]) == key:
            return raw[v : F._skip(raw, v)]
    return None


def _body_and_witnesses(tx: bytes) -> tuple[bytes, bytes]:
    body_at, wits_at = F._children(tx, 0)[:2]
    return tx[body_at:wits_at], tx[wits_at : F._skip(tx, wits_at)]


def _outputs(tx: bytes) -> list[bytes]:
    body, _ = _body_and_witnesses(tx)
    outs = _field(body, 0, 1)
    assert outs is not None
    return [outs[i : F._skip(outs, i)] for i in F._children(outs, 0)]


def _utxo(records: list[dict]) -> dict[TxIn, TxOut]:
    """Every output of the frozen fan-out transaction, which funds every script transaction."""
    fan = _one(records, "submit", label="setup_fan_out")
    tid = bytes.fromhex(fan["txid"])
    return {
        F.decode_tx_in_bytes(tid, i): F._wire(raw)
        for i, raw in enumerate(_outputs(bytes.fromhex(fan["cbor"])))
    }


# --- the expectations -----------------------------------------------------------------


def _haskell_expected(label: str) -> bool:
    """Haskell's verdict, written down so that an agreeing but wrong pair still fails."""
    if label.endswith("_one_step_short"):
        return False
    if label.startswith("p3_before_batch6_"):
        return False  # priced out: the genesis model pads the new builtins with maxBound
    return True


def _script_rows(records: list[dict]) -> list[dict]:
    return [
        r for r in records if r["kind"] == "submit" and r.get("phase") in ("p3_before", "p5_after")
    ]


def _pparams_for(records: list[dict], phase: str) -> ConwayPParams:
    return _pp(_one(records, "battery_pparams", phase=phase))


# --- the tests ----------------------------------------------------------------------------


def test_inputs_are_the_phase2_definitions() -> None:
    """``inputs.json`` (what the run sends) is :mod:`.cost_model_governance_inputs`' output."""
    assert I.INPUTS.read_text() == I.render()


def test_run_finished(run: list[dict]) -> None:
    assert run[-1]["kind"] == "end" and run[-1]["ok"], run[-1]
    if RECORDS.exists():
        meta = json.loads(META.read_text())
        ids = meta["devnet"]["images"].values()
        assert all(i.startswith("sha256:") for i in ids) and len(ids) == 2, meta


def test_preflight_is_the_genesis_model(run: list[dict]) -> None:
    pp = _pp(_one(run, "p0"))
    assert int(pp.cpp_protocol_version.major) == 10
    valid = pp.cpp_cost_models.valid
    assert Language.PlutusV2 not in valid
    assert len(valid[Language.PlutusV3].params) == 251


def test_hard_fork_enacted_pv11(run: list[dict]) -> None:
    epochs = [r for r in run if r["kind"] == "epoch_pparams" and r["phase"] == "p2_hard_fork"]
    assert _one(run, "enacted", phase="p2_hard_fork")
    before = _pp(_one(run, "p0"))
    after = _pp(epochs[-1])
    assert int(after.cpp_protocol_version.major) == 11
    # The hard fork changes the protocol version only.
    assert after.to_json() | {"protocolVersion": None} == before.to_json() | {
        "protocolVersion": None
    }


def _proposed_update(run: list[dict]) -> PParamsUpdate:
    prop = _one(run, "submit", label="p4_cost_models_proposal")
    body, _ = _body_and_witnesses(bytes.fromhex(prop["cbor"]))
    procedures = cbor2.loads(_field(body, 0, 20))  # type: ignore[arg-type]
    procedures = getattr(procedures, "value", procedures)  # the set tag 258
    ((_deposit, _ret, action, _anchor),) = procedures
    assert action[0] == 0, action  # ParameterChange
    return PParamsUpdate.from_cbor(cbor2.dumps(action[2]), 10)


def test_cost_model_change_enacted_as_vibe_applies_it(run: list[dict]) -> None:
    """PLU-9: the on-chain change, applied by vibe (``updateCostModels``), is Haskell's result."""
    ppu = _proposed_update(run)
    inputs = json.loads(I.INPUTS.read_text())
    cms = ppu.cpp_cost_models
    assert cms is not None
    assert list(cms.valid[Language.PlutusV3].params) == inputs["cost_models"]["PlutusV3"]
    assert list(cms.valid[Language.PlutusV2].params) == inputs["cost_models"]["PlutusV2"]
    _one(run, "enacted", phase="p4_cost_models")
    before = _pparams_for(run, "p3_before")
    after = _pparams_for(run, "p5_after")
    assert before.apply_pp_update(ppu) == after
    assert len(after.cpp_cost_models.valid[Language.PlutusV3].params) == 369


def test_script_integrity_hash_from_vibe_language_views(run: list[dict]) -> None:
    rows = _script_rows(run)
    assert len(rows) == 2 * len(I.cases()) + 2
    for r in rows:
        pp = _pparams_for(run, r["phase"])
        tx = bytes.fromhex(r["cbor"])
        body, wits = _body_and_witnesses(tx)
        rdmrs = _field(wits, 0, 5)
        assert rdmrs is not None
        view = get_language_view(
            int(pp.cpp_protocol_version.major), pp.cpp_cost_models, Language.PlutusV3
        )
        mine = hashlib.blake2b(rdmrs + encode_lang_views([view]), digest_size=32).digest()
        assert cbor2.loads(_field(body, 0, 11)) == mine, r["label"]  # type: ignore[arg-type]


def _utxos_failure(reason: bytes) -> list:
    """The one ``UtxosFailure`` of the ``ApplyTxErr`` (the shape of 5.10's oracle answers)."""
    era, failures = cbor2.loads(reason)[0]
    assert era == 6, era
    assert len(failures) == 1, failures
    ((tag1, (tag2, (tag3, utxos))),) = failures
    assert (tag1, tag2, tag3) == (1, 0, 0), failures
    return utxos


def _system_start(run: list[dict]) -> Fraction:
    start = _one(run, "start")["devnet"]["system_start"]
    return Fraction(calendar.timegm(time.strptime(start[:19], "%Y-%m-%dT%H:%M:%S")))


def vibe_verdict(
    utxo: dict[TxIn, TxOut], system_start: Fraction, pp: ConwayPParams, tx: bytes
) -> tuple[bool, object]:
    """Vibe's phase 2 on ``tx``: accepted, and the collect errors or the script result."""
    collected = collect_plutus_scripts_with_context(
        epoch_info(), system_start, pp, F.facade_tx(tx), utxo
    )
    if isinstance(collected, CollectErrors):
        return False, collected
    result = eval_plutus_scripts(collected)
    return isinstance(result, Passes), result


def test_script_verdicts_match_haskell(run: list[dict]) -> None:
    utxo, system_start = _utxo(run), _system_start(run)
    disagreements = []
    for r in _script_rows(run):
        pp = _pparams_for(run, r["phase"])
        accepted = r["outcome"] == "MsgAcceptTx"
        assert r["outcome"] in ("MsgAcceptTx", "MsgRejectTx"), r
        assert accepted is _haskell_expected(r["label"]), (r["label"], r.get("reason_hex"))
        mine, result = vibe_verdict(utxo, system_start, pp, bytes.fromhex(r["cbor"]))
        if mine is not accepted or isinstance(result, CollectErrors):
            disagreements.append((r["label"], accepted, result))
            continue
        if accepted:
            assert len(result.pwcs) == 1  # type: ignore[union-attr]
            continue
        utxos = _utxos_failure(bytes.fromhex(r["reason_hex"]))
        assert utxos[0] == 0, utxos  # ValidationTagMismatch
        _, is_valid, description = utxos
        assert is_valid is True
        tag, descriptions = description
        assert tag == 1  # FailedUnexpectedly
        assert isinstance(result, Fails)
        assert len(descriptions) == len(result.failures)
        for (ftag, text, b64), failure in zip(descriptions, result.failures, strict=True):
            assert ftag == 1  # PlutusFailure
            assert base64.b64decode(b64) == encode_plutus_with_context(failure.plutus), r["label"]
            header = "\n".join(script_failure_header_lines(failure)) + "\n"
            assert text.startswith(header), (r["label"], text[: len(header) + 200])
    assert not disagreements, disagreements


def test_accepted_transactions_reached_the_chain(run: list[dict]) -> None:
    for r in _script_rows(run):
        if r["outcome"] == "MsgAcceptTx":
            assert _one(run, "included", label=r["label"])["on_chain"], r["label"]


# --- vibe's own prediction, on transactions built here -----------------------------------


def _synthetic_run() -> list[dict]:
    """The run's shape with vibe-built transactions: a fan-out, then the same mints under
    the genesis model and the new one at PV 11 (the committed devnet snapshot's
    parameters otherwise). Pins vibe's side and exercises the helpers above.
    """
    from vibe.cardano.ledger.core.base_types import ProtVer
    from vibe.cardano.ledger.core.plutus.cost_models import CostModels, mk_cost_model_lazy

    from .phase2_cases import UNIT, v3_params

    before = dataclasses.replace(F.original_pparams(), cpp_protocol_version=ProtVer(11, 0))
    valid = dict(before.cpp_cost_models.valid)
    valid[Language.PlutusV3] = mk_cost_model_lazy(Language.PlutusV3, v3_params())
    valid[Language.PlutusV2] = mk_cost_model_lazy(Language.PlutusV2, I.v2_params())
    after = dataclasses.replace(before, cpp_cost_models=CostModels(valid, {}))
    outs = [F.tx_out(F.KEY.address, 20 * F.ADA) for _ in range(40)]
    fan = F.build_tx(F.TxSpec(inputs=[F.tx_in(1)], outputs=outs, fee=F.ADA), before)
    fid = hashlib.blake2b(_body_and_witnesses(fan)[0], digest_size=32).digest()
    run: list[dict] = [
        {"kind": "start", "devnet": {"system_start": "2026-12-22T01:04:47Z"}},
        {"kind": "submit", "label": "setup_fan_out", "txid": fid.hex(), "cbor": fan.hex()},
        {"kind": "battery_pparams", "phase": "p3_before", "pparams": before.to_json()},
        {"kind": "battery_pparams", "phase": "p5_after", "pparams": after.to_json()},
    ]
    inputs = json.loads(I.INPUTS.read_text())
    plan = [("p3_before", n, 0) for n in sorted(inputs["scripts"])]
    plan += [("p5_after", n, 0) for n in sorted(inputs["scripts"])]
    plan += [("p5_after", n, -1) for n in inputs["one_step_short"]]
    for k, (phase, name, delta) in enumerate(plan, start=1):
        script, ex = I.cases()[name], inputs["scripts"][name]["ex_units"]
        token = {script.hash: {b"t": 1}}
        spec = F.TxSpec(
            inputs=[F.decode_tx_in_bytes(fid, k)],
            outputs=[F.tx_out(F.KEY.address, 18 * F.ADA, multi_asset=token)],
            fee=2 * F.ADA,
            collateral=[F.decode_tx_in_bytes(fid, 0)],
            mint=token,
            scripts=[script],
            redeemers=[F.Redeemer(1, 0, UNIT, (ex["memory"], ex["steps"] + delta))],
        )
        tx = F.build_tx(spec, before if phase == "p3_before" else after)
        label = f"{phase}_{name}" + ("_one_step_short" if delta else "")
        run.append({"kind": "submit", "phase": phase, "label": label, "cbor": tx.hex()})
    return run


def test_vibe_predicts_priced_out_before_and_accepted_after() -> None:
    run = _synthetic_run()
    test_script_integrity_hash_from_vibe_language_views(run)
    utxo, start = _utxo(run), _system_start(run)
    for r in _script_rows(run):
        mine, result = vibe_verdict(
            utxo, start, _pparams_for(run, r["phase"]), bytes.fromhex(r["cbor"])
        )
        assert mine is _haskell_expected(r["label"]), (r["label"], result)
