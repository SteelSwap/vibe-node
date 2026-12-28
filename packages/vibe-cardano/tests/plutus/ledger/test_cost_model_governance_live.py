"""A cost-model change enacted through governance on the live devnet, against vibe (m7.5.8 PLU-9).

The live counterpart of 5.10's ``cost_model_change_before``/``_after`` (two derived
snapshots, :mod:`.test_phase2_haskell`). ``infra/devnet/scripts/cost_model_governance.sh``
drives the two Haskell 11.2.4 nodes of the devnet through a ``HardForkInitiation`` to PV
11 (DRep and SPO yes votes) and a ``ParameterChange`` of ``costModels`` (DRep yes votes
only: ``cppCostModels`` is ``NoStakePoolGroup``), each ratified with the empty committee
at threshold 0 (which counts as yes; no committee vote is cast) and enacted at the epoch
boundary, and sends the same minting transactions before and after the change. The
change re-prices an existing V3 value (``addInteger``'s CPU intercept, so ``WORK`` is
over budget before and exact after) and appends the batch-6 values (the genesis model
pads them with ``maxBound``). The Haskell nodes are the oracle;
``freeze_cost_model_governance.py`` freezes their answers in
``tests/conformance/vectors/plutus/cost-model-governance/records.jsonl``. Here vibe gets
the same inputs:

* the protocol parameters of every epoch, as ``query protocol-parameters`` printed them,
  through ``ConwayPParams.from_json`` and the cost-model JSON parser (module 5.8);
* the enactment: vibe's ``apply_pp_update`` of the proposal's ``PParamsUpdate``
  (``updateCostModels``) on the parameters before gives the parameters after;
* every script transaction: the script integrity hash from ``get_language_view`` and
  ``encode_lang_views`` under the parameters in effect (cardano-cli's ``build-raw``
  computed the transaction's), and vibe's ``collect_plutus_scripts_with_context`` and
  ``eval_plutus_scripts`` with its inputs resolved from the frozen fan-out transaction,
  against the node's verdict (``MsgAcceptTx``, or the ``UtxosFailure`` of
  ``MsgRejectTx``, part by part as in 5.10). After the change every script is also sent
  one step and one memory unit short of vibe's budget: Haskell evaluates in restricting
  mode, so accepted at the budget and rejected one unit short pins its cost to vibe's.

vibe's side is ``updateCostModels`` and evaluation only. Vibe's own governance path
(GOV's proposal checks, RATIFY, ENACT and the HARDFORK step) is not compared here; the
run only observes Haskell's (``test_hard_fork_enacted_pv11`` reads Haskell's parameters
on both sides of the fork). That comparison is a held row of milestones.md (M7.4.17).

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
import re
import sys
import time
from decimal import Decimal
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


def _exact(v: object) -> object:
    """``v`` with every float as the ``Decimal`` of its shortest text (``repr``)."""
    if isinstance(v, float):
        return Decimal(repr(v))
    if isinstance(v, dict):
        return {k: _exact(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_exact(x) for x in v]
    return v


def _pp(record: dict) -> ConwayPParams:
    """The record's ``query protocol-parameters`` JSON, read as aeson reads it.

    The runner and the freezer hold its numbers as Python floats; ``from_json`` takes
    a ``Scientific`` (``int`` or exact ``Decimal``, as ``_aeson.loads`` gives). Each
    float becomes the ``Decimal`` of its ``repr``. That is exact here: ``repr`` is the
    shortest text that reads back to the float, and every non-integral parameter
    ``cardano-cli`` prints has far fewer than 15 significant digits, so the two texts
    name one number.
    """
    return ConwayPParams.from_json(_exact(record["pparams"]))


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
    if label.endswith(("_short_steps", "_short_memory")):
        return False  # restricting mode: one unit under the exact cost
    if label.startswith("p3_before_"):
        # batch 6: priced out (the genesis model pads the new builtins with maxBound);
        # WORK: over budget (the genesis addInteger intercept is the higher one).
        return False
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


#: cardano-node 11.2.4's git rev; its release ships cardano-cli 11.7.0.0
#: (infra/haskell-oracle/README.md).
NODE_REV = "206291115de9cc2c6661827e60748468062f421b"


def test_run_finished(run: list[dict]) -> None:
    assert run[-1]["kind"] == "end" and run[-1]["ok"], run[-1]
    assert not [r for r in run if r["kind"] == "build_error"]
    assert _one(run, "start")["cli_version"] == f"cardano-cli 11.7.0.0\ngit rev {NODE_REV}"


def test_frozen_provenance() -> None:
    """The frozen run names the pinned toolbox image and the full commit it ran."""
    if not META.exists():
        pytest.skip("no frozen run yet (milestones.md, M7.5.8 PLU-9 / VNODE-571)")
    from vibe.tools.oracle.toolbox import PINNED_IMAGES

    meta = json.loads(META.read_text())
    dev = meta["devnet"]
    pinned = {d for p in PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)}
    assert dev["toolbox_image_id"] in pinned, dev
    assert dev["init_image_id"].startswith("sha256:"), dev
    assert set(dev["images"].values()) == {dev["toolbox_image_id"], dev["init_image_id"]}
    assert re.fullmatch(r"[0-9a-f]{40}", dev["commit"] or ""), dev
    assert meta["ok"] is True


def test_preflight_is_the_genesis_model(run: list[dict]) -> None:
    """PV 10 and the genesis cost models: V1 and V3 in full, and V2 at 175 parameters.

    The devnet's Alonzo genesis has ``PlutusV1`` in ``costModels`` and ``PlutusV2`` (175
    values) in ``extraConfig.costModels`` (``AlonzoExtraConfig``, which the genesis applies
    on top); measured on the first frozen run, where ``query protocol-parameters`` at PV 10
    shows all three languages.
    """
    pp = _pp(_one(run, "p0"))
    assert int(pp.cpp_protocol_version.major) == 10
    valid = pp.cpp_cost_models.valid
    assert {lang: len(cm.params) for lang, cm in valid.items()} == {
        Language.PlutusV1: 166,
        Language.PlutusV2: 175,
        Language.PlutusV3: 251,
    }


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
    """The ``PParamsUpdate`` of the run's one ``ParameterChange``, from its own bytes."""
    prop = _one(run, "submit", label="p4_cost_models_proposal")
    body, _ = _body_and_witnesses(bytes.fromhex(prop["cbor"]))
    procedures = _field(body, 0, 20)  # proposal_procedures, under the set tag 258
    assert procedures is not None
    (proc_at,) = F._children(procedures, 0)
    action_at = F._children(procedures, proc_at)[2]  # [deposit, reward_account, action, anchor]
    tag_at, _prev, ppu_at, _policy = F._children(procedures, action_at)
    assert cbor2.loads(procedures[tag_at:_prev]) == 0  # ParameterChange
    # Proposed (and enacted) at PV 11, after the run's hard fork.
    return PParamsUpdate.from_cbor(procedures[ppu_at : F._skip(procedures, ppu_at)], I.PV11)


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
    v3_before = before.cpp_cost_models.valid[Language.PlutusV3].params
    v3_after = after.cpp_cost_models.valid[Language.PlutusV3].params
    assert (len(v3_before), len(v3_after)) == (251, 369)
    # An existing on-chain value is re-priced, not only appended to.
    changed = [i for i in range(251) if v3_before[i] != v3_after[i]]
    assert changed == [0] and v3_after[0] == I.CHEAPER_ADD["addInteger-cpu-arguments-intercept"]


def test_script_integrity_hash_from_vibe_language_views(run: list[dict]) -> None:
    rows = _script_rows(run)
    assert len(rows) == 4 * len(I.cases())  # before, after, one step and one unit short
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
        epoch_info(), system_start, pp, F.conway_tx(tx), F.Snapshot(Path(), pp, utxo).state_utxo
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
    """The run's shape with vibe-built transactions: a fan-out, the ``ParameterChange``
    proposal (its ``PParamsUpdate`` written here from the CDDL, ``protocol_param_update``
    key 18, not by vibe's encoder), then the same mints under the genesis model and the
    new one at PV 11. The "before" parameters are the committed devnet snapshot's at PV
    11 without PlutusV2, so the change adds it (the live devnet has PlutusV2 at 175
    values from its Alonzo genesis's ``extraConfig``, which the change replaces; the
    frozen run checks that shape); the "after" ones are written here as the change should leave them, independently of
    ``apply_pp_update``. Pins vibe's side and exercises the helpers above.
    """
    from vibe.cardano.ledger.core.base_types import ProtVer
    from vibe.cardano.ledger.core.plutus.cost_models import CostModels, mk_cost_model_lazy

    from .phase2_cases import UNIT

    inputs = json.loads(I.INPUTS.read_text())
    cms = inputs["cost_models"]
    base = dataclasses.replace(F.original_pparams(), cpp_protocol_version=ProtVer(11, 0))
    valid = dict(base.cpp_cost_models.valid)
    del valid[Language.PlutusV2]
    before = dataclasses.replace(base, cpp_cost_models=CostModels(dict(valid), {}))
    valid[Language.PlutusV3] = mk_cost_model_lazy(Language.PlutusV3, cms["PlutusV3"])
    valid[Language.PlutusV2] = mk_cost_model_lazy(Language.PlutusV2, cms["PlutusV2"])
    after = dataclasses.replace(before, cpp_cost_models=CostModels(valid, {}))
    outs = [F.tx_out(F.KEY.address, 20 * F.ADA) for _ in range(80)]
    fan = F.build_tx(F.TxSpec(inputs=[F.tx_in(1)], outputs=outs, fee=F.ADA), before)
    fid = hashlib.blake2b(_body_and_witnesses(fan)[0], digest_size=32).digest()
    proposal = [
        int(before.cpp_gov_action_deposit.un_compact_coin),
        b"\xe0" + bytes(28),  # a testnet key reward account
        [0, None, {18: {1: cms["PlutusV2"], 2: cms["PlutusV3"]}}, None],
        ["https://example.invalid/cost-models", bytes(32)],
    ]
    ptx = F.build_tx(
        F.TxSpec(
            inputs=[F.decode_tx_in_bytes(fid, 1)],
            outputs=[F.tx_out(F.KEY.address, 10 * F.ADA)],
            fee=F.ADA,
            extra_body={20: cbor2.CBORTag(258, [proposal])},
        ),
        before,
    )
    run: list[dict] = [
        {"kind": "start", "devnet": {"system_start": "2026-12-22T01:04:47Z"}},
        {"kind": "submit", "label": "setup_fan_out", "txid": fid.hex(), "cbor": fan.hex()},
        {"kind": "battery_pparams", "phase": "p3_before", "pparams": before.to_json()},
        {"kind": "submit", "label": "p4_cost_models_proposal", "cbor": ptx.hex()},
        {"kind": "enacted", "phase": "p4_cost_models"},
        {"kind": "battery_pparams", "phase": "p5_after", "pparams": after.to_json()},
    ]
    plan = [("p3_before", n, 0, 0, "") for n in sorted(inputs["scripts"])]
    plan += [("p5_after", n, 0, 0, "") for n in sorted(inputs["scripts"])]
    plan += [("p5_after", n, -1, 0, "_short_steps") for n in inputs["one_unit_short"]]
    plan += [("p5_after", n, 0, -1, "_short_memory") for n in inputs["one_unit_short"]]
    for k, (phase, name, d_steps, d_mem, suffix) in enumerate(plan, start=2):
        script, ex = I.cases()[name], inputs["scripts"][name]["ex_units"]
        token = {script.hash: {b"t": 1}}
        spec = F.TxSpec(
            inputs=[F.decode_tx_in_bytes(fid, k)],
            outputs=[F.tx_out(F.KEY.address, 18 * F.ADA, multi_asset=token)],
            fee=2 * F.ADA,
            collateral=[F.decode_tx_in_bytes(fid, 0)],
            mint=token,
            scripts=[script],
            redeemers=[F.Redeemer(1, 0, UNIT, (ex["memory"] + d_mem, ex["steps"] + d_steps))],
        )
        tx = F.build_tx(spec, before if phase == "p3_before" else after)
        run.append(
            {
                "kind": "submit",
                "phase": phase,
                "label": f"{phase}_{name}{suffix}",
                "cbor": tx.hex(),
            }
        )
    return run


def test_vibe_applies_the_synthetic_proposal() -> None:
    """``_proposed_update`` and ``apply_pp_update`` on an offline ``ParameterChange``."""
    test_cost_model_change_enacted_as_vibe_applies_it(_synthetic_run())


def test_vibe_predicts_over_budget_before_and_exact_after() -> None:
    """Vibe's verdicts on the run's transactions built offline (``build_tx`` computes the
    script integrity hash with vibe's own language views, so that check is left to the
    recorded run, where cardano-cli computed it).
    """
    run = _synthetic_run()
    utxo, start = _utxo(run), _system_start(run)
    rows = _script_rows(run)
    assert len(rows) == 4 * len(I.cases())
    for r in rows:
        mine, result = vibe_verdict(
            utxo, start, _pparams_for(run, r["phase"]), bytes.fromhex(r["cbor"])
        )
        assert mine is _haskell_expected(r["label"]), (r["label"], result)
