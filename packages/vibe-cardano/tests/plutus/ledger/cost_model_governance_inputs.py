"""Inputs of the live cost-model governance run (m7.5.8 PLU-9, VNODE-571), no test here.

``infra/devnet/scripts/cost_model_governance.py`` runs on the devnet host in the
devnet-init image, which has cardano-cli 11.2.4 and python3 but no vibe and no uplc.
It reads one JSON file, ``infra/devnet/scripts/cost_model_governance_inputs.json``
(vibe's input to the run, not Haskell evidence, so it is kept out of ``vectors/``),
written by :func:`inputs` from the same definitions the 5.10 tests use
(:mod:`.phase2_cases`):

* ``cost_models``: the ``ParameterChange`` the run proposes, ``costModels`` with
  ``PlutusV3`` set to plutus 1.71's full 369-parameter list for semantics variant E
  (:func:`.phase2_cases.v3_params`, the ``pv11`` variant of 5.10) with
  ``addInteger-cpu-arguments-intercept`` lowered to 1000 (:data:`CHEAPER_ADD`, 5.10's
  ``cheaper_add`` change), and ``PlutusV2`` to the 351-parameter list for variant D (V2
  at PV 11, plutus-ledger-api ``PlutusLedgerApi/V2/EvaluationContext.hs:58-63``),
  replacing the 175 values the devnet's Alonzo genesis sets in ``extraConfig`` (its
  ``costModels`` has ``PlutusV1`` only; measured on the frozen run). The first 251 V3 values of
  plutus 1.71 equal the devnet genesis model, so the lowered intercept is the change
  that re-prices an existing on-chain value (``WORK`` is over budget before the change
  and exact after it); the 118 appended values price batch 6, which the genesis model
  pads with ``maxBound``;
* ``scripts``: ``WORK`` and the 14 batch-6 scripts of :data:`.phase2_cases.BATCH6_SCRIPTS`
  as cardano-cli text envelopes (``cborHex`` is the CBOR bytestring around the flat
  program, ``PlutusBinary``), each with vibe's counting-mode budget under the new
  model at PV 11 (``ex_units``: memory, steps). The scripts ignore their argument, so
  the budget does not depend on the script context;
* ``one_unit_short``: every script again after the change, once one step and once one
  memory unit short of that budget. Haskell evaluates in restricting mode with the
  declared units (cardano-ledger ``Plutus/Evaluate.hs:383-393``,
  ``evaluateScriptRestricting``), so acceptance at the budget and rejection one unit
  short in each dimension pins Haskell's cost to vibe's exactly.

Regenerate with ``python -m tests.plutus.ledger.cost_model_governance_inputs`` from
``packages/vibe-cardano``; ``test_cost_model_governance_live.py`` checks the committed
file against this module.
"""

from __future__ import annotations

import json
from pathlib import Path

from vibe.cardano.core_types import (
    Budget,
    PlutusInteger,
    PlutusLedgerLanguage,
    VerboseMode,
    evaluate_script_counting,
    param_names,
)
from vibe.cardano.ledger.core.plutus.cost_models import (
    get_cost_model_evaluation_context,
    mk_cost_model_lazy,
)
from vibe.cardano.ledger.core.plutus.language import (
    Language,
    Plutus,
    PlutusBinary,
    decode_plutus_runnable,
)

from . import phase2_cases as C
from . import phase2_fixture as F

VECTORS = F.ROOT / "tests/conformance/vectors/plutus/cost-model-governance"
INPUTS = F.ROOT / "infra/devnet/scripts/cost_model_governance_inputs.json"
#: The protocol version the scripts run at, after the run's hard fork.
PV11 = 11
#: The one existing V3 value the change re-prices (as 5.10's ``devnet_v3_cheaper_add``).
CHEAPER_ADD = {"addInteger-cpu-arguments-intercept": 1_000}


def v3_new() -> list[int]:
    """The proposed PlutusV3 list: plutus 1.71's variant E with :data:`CHEAPER_ADD`."""
    return C.v3_params(**CHEAPER_ADD)


def v2_params() -> list[int]:
    """Plutus 1.71's PlutusV2 list for semantics variant D (V2 from PV 11 to Dijkstra)."""
    from uplc.cost_model import default_cost_model_params_for_variant
    from uplc.semantics import BuiltinSemanticsVariant

    defaults = default_cost_model_params_for_variant(BuiltinSemanticsVariant.D)
    return [defaults[n] for n in param_names(PlutusLedgerLanguage.PlutusV2)]


def cases() -> dict[str, F.Script]:
    """``WORK`` and the batch-6 scripts, by case name."""
    return {"work": C.WORK, **{f"batch6_{n}": s for n, s in C.BATCH6_SCRIPTS.items()}}


def budget(script: F.Script, v3: list[int], pv: int = PV11) -> tuple[int, int]:
    """Vibe's counting-mode budget ``(memory, steps)`` of ``script`` under the V3 list ``v3``."""
    cm = mk_cost_model_lazy(Language.PlutusV3, v3)
    runnable = decode_plutus_runnable(pv, Plutus(Language.PlutusV3, PlutusBinary(script.binary)))
    _, spent = evaluate_script_counting(
        PlutusLedgerLanguage.PlutusV3,
        pv,
        VerboseMode.Quiet,
        get_cost_model_evaluation_context(cm),
        runnable.decoded,
        [PlutusInteger(0)],
    )
    assert isinstance(spent, Budget), spent
    return spent.memory, spent.cpu


def _envelope(script: F.Script) -> dict[str, str]:
    # cborHex: the CBOR bytestring head and the flat bytes (PlutusBinary as cardano-api
    # writes a PlutusScriptV3 text envelope).
    head = F._uint_head(2, len(script.binary))
    return {"type": "PlutusScriptV3", "description": "", "cborHex": (head + script.binary).hex()}


def inputs() -> dict[str, object]:
    v3 = v3_new()
    scripts = {}
    for name, script in cases().items():
        mem, steps = budget(script, v3)
        scripts[name] = {
            "policy_id": script.hash.hex(),
            "envelope": _envelope(script),
            "ex_units": {"memory": mem, "steps": steps},
        }
    return {
        "comment": (
            "Generated by packages/vibe-cardano/tests/plutus/ledger/cost_model_governance_inputs.py; "
            "read by infra/devnet/scripts/cost_model_governance.py"
        ),
        "cost_models": {"PlutusV2": v2_params(), "PlutusV3": v3},
        "scripts": scripts,
        #: Rejected after the change too: one step, then one memory unit, short of
        #: vibe's exact budget, for every script.
        "one_unit_short": sorted(scripts),
    }


def render() -> str:
    return json.dumps(inputs(), indent=1, sort_keys=True) + "\n"


def main() -> None:
    INPUTS.parent.mkdir(parents=True, exist_ok=True)
    INPUTS.write_text(render())
    print(f"wrote {Path(INPUTS).relative_to(F.ROOT)}")


if __name__ == "__main__":
    main()
