"""Plutus timing feasibility: today's evaluator on max-budget scripts (m7.5.0).

The rework plan (docs/development/rework-plan.md, "The timing gate") requires
a worst-case Conway tx to validate in at most 250 ms p99, because Haskell
11.2.4 drops a tx whose validation exceeds the 1 s mempool soft timeout. This
benchmark sizes the Plutus share of that budget early, before module 5.6
replaces the CEK machine: it times the evaluator vibe uses today
(``vibe.cardano.plutus.evaluate.evaluate_script``) on scripts that consume a
whole tx's ex-units budget.

Budget consumption is measured by the Haskell evaluator, not by ours: the
plutus 1.71 oracle sidecar (``infra/plutus-oracle``, ``uplc evaluate -S G``)
counts the budget of each workload with variant G's default costs, which are
cost model E (``ExBudgetingDefaults.cekCostModelForVariant``). At PV 11 the
ledger runs PlutusV3 under variant E with the *on-chain* cost-model
parameters, so the budgets here are those of the default parameters. The
iteration count is chosen so the script spends as much of ``--cpu``/``--mem``
as fits.

Workloads (UPLC programs, one argument which is ignored):

``loop``
    A countdown through the Z combinator: CEK machine steps plus cheap
    integer builtins. Machine-step bound.
``sha2-10KiB``, ``ed25519``, ``bls-miller-loop``
    The same loop calling an expensive builtin on every iteration (hashing
    10 KiB, an Ed25519 verification, uncompressing two BLS12-381 points and
    a Miller loop). Builtin bound: these show whether a builtin is much
    slower in vibe than its cost-model charge assumes.

Usage (sidecar running, see infra/plutus-oracle/compose.yml)::

    VIBE_PLUTUS_ORACLE_URL=http://127.0.0.1:8090 \\
        uv run python benchmarks/plutus_feasibility.py --reps 5

Not run in CI. Results are recorded in docs/development/subsystems/plutus.md.
"""

from __future__ import annotations

import argparse
import os
import platform
import statistics
import sys
import time

from vibe.cardano.plutus.cost_model import ExUnits, PlutusVersion
from vibe.cardano.plutus.evaluate import evaluate_script, pycardano_to_uplc_data
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.testing.plutus_oracle import PlutusOracle

GATE_MS = 250.0

# Z combinator for strict call-by-value recursion.
_FIX = "(lam f [(lam x [f (lam v [[x x] v])]) (lam x [f (lam v [[x x] v])])])"


def _loop_program(n: int, body: str, *, applied: bool = False) -> str:
    """``\\ctx -> go n`` where ``go k = if k <= 0 then () else <body> (go (k-1))``.

    ``applied`` applies the script to its context argument ``I 0``, the term
    the ledger evaluates (``mkTermToEvaluate``, Eval.hs:122,
    vendor/plutus/plutus-ledger-api/src/PlutusLedgerApi/Common/Eval.hs).
    """
    step = "[rec [[(builtin subtractInteger) k] (con integer 1)]]"
    script = (
        "(lam ctx [[" + _FIX + " (lam rec (lam k "
        "(force [[[(force (builtin ifThenElse)) "
        "[[(builtin lessThanEqualsInteger) k] (con integer 0)]] "
        "(delay (con unit ()))] "
        "(delay " + body.format(step=step) + ")])))] "
        f"(con integer {n})])"
    )
    if applied:
        script = f"[{script} (con data (I 0))]"
    return f"(program 1.1.0 {script})"


# Compressed generators of BLS12-381 G1 and G2 (zcash serialisation).
_G1 = "97f1d3a73197d7942695638c4fa9ac0fc3688c4f9774b905a14e3a3f171bac586c55e83ff97a1aeffb3af00adb22c6bb"
_G2 = (
    "93e02b6052719f607dacd3a088274f65596bd0d09920b61ab5da61bbdc7f5049334cf11213945d57e5ac7d055d042b7e"
    "024aa2b2f08f0a91260805272dc51051c6e47ad4fa403b02b4510b647ae3d1770bac0326a805bbefd48056c8c121bdb8"
)


def _discard(expr: str) -> str:
    """Evaluate ``expr`` for its cost, then continue the loop."""
    return "[(lam _ {step}) " + expr + "]"


WORKLOADS = {
    "loop": "{step}",
    "sha2-10KiB": _discard("[(builtin sha2_256) (con bytestring #" + "ab" * 10240 + ")]"),
    "ed25519": _discard(
        "[[[(builtin verifyEd25519Signature) (con bytestring #" + "11" * 32 + ")] "
        "(con bytestring #" + "22" * 32 + ")] (con bytestring #" + "33" * 64 + ")]"
    ),
    "bls-miller-loop": _discard(
        "[[(builtin bls12_381_millerLoop) "
        f"[(builtin bls12_381_G1_uncompress) (con bytestring #{_G1})]] "
        f"[(builtin bls12_381_G2_uncompress) (con bytestring #{_G2})]]"
    ),
}


def _fit_iterations(oracle: PlutusOracle, body: str, cpu: int, mem: int) -> tuple[int, int, int]:
    """Largest n whose program fits (cpu, mem) by the Haskell evaluator's count."""

    def cost(n: int) -> tuple[int, int]:
        r = oracle.evaluate(text=_loop_program(n, body, applied=True))
        if r.error_class is not None:
            raise RuntimeError(f"workload failed on the oracle: {r.stderr}")
        return r.cpu, r.mem

    c1, m1 = cost(100)
    c2, m2 = cost(200)
    dc, dm = (c2 - c1) / 100, (m2 - m1) / 100
    n = int(min((cpu - c1) / dc, (mem - m1) / dm)) + 100
    while True:
        c, m = cost(n)
        if c <= cpu and m <= mem:
            return n, c, m
        n -= max(1, n // 1000)


def main() -> int:
    """Run the benchmark and print a Markdown table."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cpu", type=int, default=10_000_000_000, help="tx cpu budget (steps)")
    ap.add_argument("--mem", type=int, default=14_000_000, help="tx memory budget")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--workloads", nargs="*", default=list(WORKLOADS))
    args = ap.parse_args()

    url = os.environ.get("VIBE_PLUTUS_ORACLE_URL")
    if not url:
        print("set VIBE_PLUTUS_ORACLE_URL (start infra/plutus-oracle)", file=sys.stderr)
        return 2

    ctx = pycardano_to_uplc_data(0)
    budget = ExUnits(mem=args.mem, steps=args.cpu)
    print(f"# Plutus feasibility: budget cpu={args.cpu:,} mem={args.mem:,}")
    print(f"python {platform.python_version()} on {platform.machine()}; {args.reps} reps\n")
    print(
        "| workload | iterations | oracle cpu | oracle mem | vibe cpu | vibe mem "
        "| vibe ok | median ms | max ms | gate |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|")
    with PlutusOracle(url) as oracle:
        for name in args.workloads:
            body = WORKLOADS[name]
            n, ocpu, omem = _fit_iterations(oracle, body, args.cpu, args.mem)
            flat = oracle.convert(text=_loop_program(n, body))
            # Witness-set form: a CBOR bytestring holding the CBOR bytestring
            # of the flat program (PlutusBinary is the inner one), which is
            # what evaluate_script/deserialize_script take today.
            script = legacy_cbor.dumps(legacy_cbor.dumps(flat))
            times, res = [], None
            for _ in range(args.reps):
                t0 = time.perf_counter()
                res = evaluate_script(script, None, ctx, ctx, budget, version=PlutusVersion.V3)
                times.append((time.perf_counter() - t0) * 1000)
            worst = max(times)
            print(
                f"| {name} | {n:,} | {ocpu:,} | {omem:,} "
                f"| {res.ex_units_consumed.steps:,} | {res.ex_units_consumed.mem:,} "
                f"| {res.success} | {statistics.median(times):,.0f} | {worst:,.0f} "
                f"| {'PASS' if worst <= GATE_MS else 'FAIL'} |",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
