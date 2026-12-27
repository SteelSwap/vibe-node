"""cek_timing_gate.py: the CEK (phase-2) share of module m7.5.6's timing gate.

Run by ``cek_timing_gate.sh`` inside the vibe-node image of the shipped commit
(the node's own uplc, from the ``vendor/uplc`` pin), with the devnet's own
generated environment mounted at ``--genesis-dir``. Two jobs:

``record STEP DIR``
    The Haskell side. A wrapper over the uplc fork's
    ``tests/oracle/record_max_budget.py`` (``probe``, ``fit``, ``record``),
    with the fork's ``TX_BUDGET`` replaced by the devnet's ``maxTxExUnits``
    and the fork's four workloads extended by :data:`GATE_EXTRA`. Between the
    steps ``cek_timing_gate.sh`` runs the plutus 1.71.0.0 ``uplc`` of the
    oracle sidecar image over ``DIR`` (``run_deep_terms.sh``), so every
    iteration count and budget in the golden comes from Haskell.

``time``
    The vibe side. For each workload, the program at the Haskell ``n`` is
    serialised as a script, decoded and evaluated through the node's own
    phase-2 path at the devnet's protocol version (and at 11, preview's), with
    the devnet's own ``plutusV3CostModel`` and the devnet's ``maxTxExUnits``
    as the budget:

    * ``decode_plutus_runnable`` (``decodePlutusRunnable``, Language.hs:474-478),
    * ``get_cost_model_evaluation_context`` of ``mk_cost_model``
      (``mkCostModel``, CostModels.hs:344-368),
    * ``evaluate_script_restricting`` with ``trans_ex_units``, the call of
      ``evaluate_plutus_with_context`` (Evaluate.hs:383-393,
      packages/vibe-cardano/src/vibe/cardano/ledger/core/plutus/evaluate.py).

    It prints a Markdown table and a verdict line, and exits non-zero unless
    every row passes (:func:`verdict`).

The budget (rework plan, "The timing gate", item 1: a transaction "with
maximum ex-units") is the devnet's ``maxTxExUnits``, the per-transaction limit
the mempool checks (``txMeasureAlonzo``, ouroboros-consensus 88ae3dbc,
Shelley/Ledger/Mempool.hs:635-656). It is not capped at ``maxBlockExUnits``:
the mempool's capacity is two blocks (``computeMempoolCapacity``,
Mempool/Capacity.hs:55-90), so a transaction above one block's ex-units is
still validated. The six workloads are step bound at this budget, so a lower
memory limit would not change their ``n``.

What the comparison assumes: Haskell's ``uplc evaluate`` has no cost-model or
protocol-version option (plutus-executables/executables/uplc/Main.hs at
261766ad), so the golden is Haskell's budget under its default cost model
(variant G, cost model E). The ledger path here uses the devnet cost model at
PV10 (variant C) and PV11 (variant E) (V3/EvaluationContext.hs:49-57). The
gate requires the two to agree exactly; if they did not, it fails closed and
the difference needs explaining before any verdict.

Scope: the CEK share only. The rework plan's whole gate (phase 1 and phase 2
of a worst-case ``applyTx`` at 250 ms p99, a typical-load mean, max-size
blocks) is held separately (docs/development/milestones.md).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import shutil
import statistics
import sys
import time
from pathlib import Path

#: The uplc pin: the image's copy, else this checkout's (offline tests).
_IMAGE_UPLC = Path("/app/vendor/uplc")
UPLC_ROOT = Path(
    os.environ.get("UPLC_ROOT")
    or (
        _IMAGE_UPLC
        if _IMAGE_UPLC.is_dir()
        else Path(__file__).resolve().parents[3] / "vendor" / "uplc"
    )
)
sys.path.insert(0, str(UPLC_ROOT / "tests" / "oracle"))
import max_budget_cases as cases  # noqa: E402

#: The gate's workloads beyond the fork's four: one cheap builtin per
#: iteration, which costs more wall time per budget unit than ``loop``
#: (measured, review of m7.5.6c).
GATE_EXTRA = {
    "add-integer": cases._discard("[[(builtin addInteger) (con integer 1)] (con integer 2)]"),
    "unconstr-data": cases._discard("[(builtin unConstrData) (con data (Constr 0 []))]"),
}
GATE_WORKLOADS = tuple(cases.WORKLOADS) + tuple(GATE_EXTRA)
# ``cases.program`` and the recorder read the fork's WORKLOADS.
cases.WORKLOADS.update(GATE_EXTRA)
P99_LIMIT_MS = 250.0
#: Preview's protocol version (van Rossem), timed as well as the devnet's.
PREVIEW_PV = 11
#: The uplc modules whose installed copy must be the pin's.
TIMED_MODULES = ("machine.py", "builtin_semantics.py", "ledger_api/eval.py")

# Exit codes, most serious first.
EXIT_PROVENANCE = 4  # the installed uplc is not the pin's
EXIT_NO_GOLDEN = 3  # the golden is not at the devnet budget or misses a workload
EXIT_BUDGET = 2  # a budget differs from Haskell's, or an evaluation failed
EXIT_TIMING = 1  # a p99 over the limit


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def devnet_limits(genesis_dir: Path) -> dict:
    """The devnet's budget, cost model and protocol version, from its own genesis."""
    alonzo = json.loads((genesis_dir / "alonzo-genesis.json").read_text())
    conway = json.loads((genesis_dir / "conway-genesis.json").read_text())
    shelley = json.loads((genesis_dir / "shelley-genesis.json").read_text())
    tx = alonzo["maxTxExUnits"]
    return {
        "budget": (int(tx["steps"]), int(tx["memory"])),
        "cost_model": [int(x) for x in conway["plutusV3CostModel"]],
        "pv": int(shelley["protocolParams"]["protocolVersion"]["major"]),
    }


def _use_gate_cases(budget: tuple, golden: Path):
    """The fork's recorder, at the devnet budget and with the gate's workloads."""
    import record_max_budget as recorder

    cases.TX_BUDGET = tuple(budget)
    recorder.GOLDEN = golden
    return recorder


def cmd_record(args) -> int:
    limits = devnet_limits(args.genesis_dir)
    recorder = _use_gate_cases(limits["budget"], args.golden)
    if args.step == "probe":
        args.dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(UPLC_ROOT / "tests" / "oracle" / "run_deep_terms.sh", args.dir)
    getattr(recorder, args.step)(args.dir)
    if args.step == "record":
        golden = json.loads(args.golden.read_text())
        golden["devnet"] = {
            "maxTxExUnits": {"steps": limits["budget"][0], "memory": limits["budget"][1]},
            "alonzo_genesis_sha256": _sha256(args.genesis_dir / "alonzo-genesis.json"),
        }
        if args.oracle_image:
            golden["oracle_image"] = args.oracle_image
        args.golden.write_text(json.dumps(golden, indent=2, sort_keys=True) + "\n")
    return 0


def golden_problems(golden: dict, budget: tuple) -> list:
    """Why ``golden`` cannot judge the gate at ``budget`` (empty: it can)."""
    problems = []
    if tuple(golden.get("tx_budget", ())) != tuple(budget):
        problems.append(
            f"golden budget {golden.get('tx_budget')} is not the devnet's maxTxExUnits "
            f"{list(budget)}: re-record it (cek_timing_gate.sh records one)"
        )
    missing = [w for w in GATE_WORKLOADS if w not in golden.get("workloads", {})]
    if missing:
        problems.append(f"golden has no Haskell record of {missing}")
    return problems


def verdict(rows: list, expected: tuple = GATE_WORKLOADS, pvs: tuple = ()) -> int:
    """The exit code of a timing run: 0 only if every (workload, pv) row passes.

    A row passes when its budget equals Haskell's (``matches``), the program
    one iteration longer runs out of budget as Haskell's does (``over_fails``)
    and its p99 (nearest rank) is at most :data:`P99_LIMIT_MS`. The maximum is
    reported, not judged: one latency spike can exceed it (Haskell's own note,
    Mempool/API.hs:268-270).
    """
    seen = {(r["workload"], r["pv"]) for r in rows}
    if any((w, pv) not in seen for w in expected for pv in pvs) or not rows:
        return EXIT_NO_GOLDEN
    if any(not (r["matches"] and r["over_fails"]) for r in rows):
        return EXIT_BUDGET
    if any(r["p99_ms"] > P99_LIMIT_MS for r in rows):
        return EXIT_TIMING
    return 0


def _p99(times: list) -> float:
    ordered = sorted(times)
    return ordered[max(0, math.ceil(0.99 * len(ordered)) - 1)]


def provenance() -> tuple:
    """Lines naming the timed code, and whether the installed uplc is the pin's."""
    import uplc

    installed = Path(uplc.__file__).resolve().parent
    lines, same = [], True
    for rel in TIMED_MODULES:
        a, b = _sha256(installed / rel), _sha256(UPLC_ROOT / "uplc" / rel)
        same &= a == b
        lines.append(
            f"cek_timing_gate: sha256 {a} uplc/{rel} (pin copy {'same' if a == b else b})"
        )
    return lines, same


def cmd_time(args) -> int:
    # uplc.tools.flatten is the body of the fork's serialise_uplc (serialiseUPLC: the
    # flat program in one CBOR bytestring); uplc.ledger_api is the facade's to import.
    from uplc.tools import flatten

    from vibe.cardano.core_types import (
        EvaluationError,
        PlutusInteger,
        VerboseMode,
        evaluate_script_restricting,
    )
    from vibe.cardano.ledger.core.plutus.cost_models import (
        get_cost_model_evaluation_context,
        mk_cost_model,
    )
    from vibe.cardano.ledger.core.plutus.evaluate import _ledger_language, trans_ex_units
    from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
    from vibe.cardano.ledger.core.plutus.language import (
        Language,
        Plutus,
        PlutusBinary,
        decode_plutus_runnable,
        to_major_protocol_version,
    )

    limits = devnet_limits(args.genesis_dir)
    cpu, mem = limits["budget"]
    pvs = tuple(args.pv) if args.pv else tuple(sorted({limits["pv"], PREVIEW_PV}))
    golden = json.loads(args.golden.read_text())
    lines, same = provenance()
    for line in lines:
        print(line)
    for path in (args.golden, Path(cases.__file__), Path(__file__)):
        print(f"cek_timing_gate: sha256 {_sha256(path)} {path.name}")
    for name in ("alonzo-genesis.json", "conway-genesis.json", "shelley-genesis.json"):
        print(f"cek_timing_gate: sha256 {_sha256(args.genesis_dir / name)} {name}")
    print(
        f"cek_timing_gate: python {platform.python_version()} "
        f"({platform.python_implementation()}); {args.reps} reps after 1 warm-up; "
        f"budget cpu={cpu:,} mem={mem:,} (devnet maxTxExUnits); PV {list(pvs)}"
    )
    if not same:
        print("cek_timing_gate: verdict FAIL (the installed uplc is not the pin's)")
        return EXIT_PROVENANCE
    problems = golden_problems(golden, limits["budget"])
    if problems:
        for p in problems:
            print(f"cek_timing_gate: verdict FAIL ({p})")
        return EXIT_NO_GOLDEN

    ectx = get_cost_model_evaluation_context(
        mk_cost_model(Language.PlutusV3, limits["cost_model"])
    )
    budget = trans_ex_units(ExUnits(mem=mem, steps=cpu))
    ll = _ledger_language(Language.PlutusV3)
    ctx_arg = (PlutusInteger(0),)

    def run(pv: int, binary: bytes):
        runnable = decode_plutus_runnable(pv, Plutus(Language.PlutusV3, PlutusBinary(binary)))
        _, result = evaluate_script_restricting(
            ll,
            to_major_protocol_version(pv),
            VerboseMode.Quiet,
            ectx,
            budget,
            runnable.decoded,
            ctx_arg,
        )
        return result

    def script(workload: str, n: int) -> bytes:
        # The script without its context argument: the ledger applies that
        # (mkTermToEvaluate, PlutusLedgerApi/Common/Eval.hs).
        program = cases.program(workload, n)
        return flatten(type(program)(program.version, program.term.f))

    print(
        "\n| workload | PV | iterations (Haskell) | cpu spent | mem spent | budget matches Haskell "
        "| n + 1 runs out | median ms | p99 ms | max ms | CEK share p99 ≤ 250 ms |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    rows = []
    for name in GATE_WORKLOADS:
        entry = golden["workloads"][name]
        n = entry["n"]
        want = entry["fit"]["counting"]
        fit, over = script(name, n), script(name, n + 1)
        for pv in pvs:
            spent = run(pv, fit)  # the warm-up rep
            times = []
            for _ in range(args.reps):
                t0 = time.perf_counter()
                spent = run(pv, fit)
                times.append((time.perf_counter() - t0) * 1000)
            ok = not isinstance(spent, EvaluationError)
            matches = ok and (spent.cpu, spent.memory) == (want["cpu"], want["mem"])
            over_fails = isinstance(run(pv, over), EvaluationError)
            row = {
                "workload": name,
                "pv": pv,
                "matches": matches,
                "over_fails": over_fails,
                "median_ms": statistics.median(times),
                "p99_ms": _p99(times),
                "max_ms": max(times),
            }
            rows.append(row)
            used = f"{spent.cpu:,} | {spent.memory:,}" if ok else "failed | failed"
            print(
                f"| {name} | {pv} | {n:,} | {used} "
                f"| {'yes' if matches else 'NO'} | {'yes' if over_fails else 'NO'} "
                f"| {row['median_ms']:,.0f} | {row['p99_ms']:,.0f} | {row['max_ms']:,.0f} "
                f"| {'pass' if row['p99_ms'] <= P99_LIMIT_MS else 'FAIL'} |",
                flush=True,
            )
    code = verdict(rows, pvs=pvs)
    reason = {
        0: "pass",
        EXIT_BUDGET: "FAIL (a budget differs from Haskell's)",
        EXIT_TIMING: "FAIL (a p99 over 250 ms)",
        EXIT_NO_GOLDEN: "FAIL (rows missing)",
    }
    print(f"\ncek_timing_gate: verdict {reason[code]}")
    return code


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--genesis-dir", type=Path, default=Path("/env"))
    ap.add_argument("--golden", type=Path, required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("step", choices=("probe", "fit", "record"))
    rec.add_argument("dir", type=Path)
    rec.add_argument("--oracle-image", default="")
    tim = sub.add_parser("time")
    tim.add_argument("--reps", type=int, default=100)
    tim.add_argument("--pv", type=int, action="append")
    args = ap.parse_args(argv)
    return cmd_record(args) if args.cmd == "record" else cmd_time(args)


if __name__ == "__main__":
    sys.exit(main())
