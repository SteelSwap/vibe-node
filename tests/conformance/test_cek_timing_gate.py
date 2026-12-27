"""The m7.5.6 CEK timing gate's harness, offline (infra/devnet/scripts/cek_timing_gate.py).

The timing itself runs only on the devnet host (``cek_timing_gate.sh``). These
tests check the parts a run's verdict rests on:

* the budget, cost model and protocol version come from the devnet's own
  genesis (here the frozen cardano-testnet output of the vectors), and the
  budget is ``maxTxExUnits``, not the fork's 14,000,000-memory golden budget;
* the harness refuses a golden that is not at that budget or lacks a
  workload, instead of timing against it;
* the verdict fails closed: a budget that differs from Haskell's, a program
  one iteration longer that does not run out, a missing row or a p99 over
  250 ms is a non-zero exit;
* the provenance check notices an installed uplc that is not the pin's.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "infra" / "devnet" / "scripts" / "cek_timing_gate.py"
VECTORS = ROOT / "tests" / "conformance" / "vectors"
DEVNET_ENV = VECTORS / "ledger" / "devnet-conway" / "env"
FORK_GOLDEN = ROOT / "vendor" / "uplc" / "tests" / "golden" / "max_budget.golden.json"

pytestmark = pytest.mark.skipif(not FORK_GOLDEN.is_file(), reason="vendor/uplc is not checked out")


@pytest.fixture(scope="module")
def gate():
    spec = importlib.util.spec_from_file_location("cek_timing_gate", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_devnet_limits_from_genesis(gate):
    limits = gate.devnet_limits(DEVNET_ENV)
    # cardano-testnet's Alonzo genesis maxTxExUnits (steps, memory).
    assert limits["budget"] == (10_000_000_000, 140_000_000)
    assert limits["pv"] == 10  # the conway profile (init_env.py)
    assert len(limits["cost_model"]) == 251


def test_every_frozen_devnet_env_has_the_same_budget(gate):
    envs = sorted(p.parent for p in VECTORS.rglob("env/alonzo-genesis.json"))
    assert len(envs) >= 2
    budgets = {gate.devnet_limits(e)["budget"] for e in envs}
    assert budgets == {(10_000_000_000, 140_000_000)}


def test_fork_golden_is_refused(gate):
    golden = json.loads(FORK_GOLDEN.read_text())
    problems = gate.golden_problems(golden, gate.devnet_limits(DEVNET_ENV)["budget"])
    assert len(problems) == 2
    assert "not the devnet's maxTxExUnits" in problems[0]
    assert "add-integer" in problems[1] and "unconstr-data" in problems[1]


def test_gate_workloads(gate):
    assert gate.GATE_WORKLOADS == (
        "loop",
        "sha2-10KiB",
        "ed25519",
        "bls-miller-loop",
        "add-integer",
        "unconstr-data",
    )
    for w in gate.GATE_WORKLOADS:
        gate.cases.program(w, 2)  # parses


def _rows(gate, pvs=(10, 11), **override):
    rows = [
        {
            "workload": w,
            "pv": pv,
            "matches": True,
            "over_fails": True,
            "median_ms": 100.0,
            "p99_ms": 200.0,
            "max_ms": 400.0,
        }
        for w in gate.GATE_WORKLOADS
        for pv in pvs
    ]
    rows[-1].update(override)
    return rows


def test_verdict_pass_judges_p99_not_max(gate):
    assert gate.verdict(_rows(gate), pvs=(10, 11)) == 0
    assert gate.verdict(_rows(gate, p99_ms=250.0), pvs=(10, 11)) == 0


@pytest.mark.parametrize(
    "override,code",
    [
        ({"matches": False}, 2),
        ({"over_fails": False}, 2),
        ({"p99_ms": 250.5}, 1),
        ({"matches": False, "p99_ms": 900.0}, 2),
    ],
)
def test_verdict_fails_closed(gate, override, code):
    assert gate.verdict(_rows(gate, **override), pvs=(10, 11)) == code


def test_verdict_missing_rows(gate):
    assert gate.verdict(_rows(gate)[:-1], pvs=(10, 11)) == gate.EXIT_NO_GOLDEN
    assert gate.verdict(_rows(gate, pvs=(10,)), pvs=(10, 11)) == gate.EXIT_NO_GOLDEN
    assert gate.verdict([], pvs=(10, 11)) == gate.EXIT_NO_GOLDEN


def test_provenance_notices_another_uplc(gate, tmp_path, monkeypatch):
    _, same = gate.provenance()
    copy = tmp_path / "uplc-pin"
    for rel in gate.TIMED_MODULES:
        dst = copy / "uplc" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(gate.UPLC_ROOT / "uplc" / rel, dst)
    monkeypatch.setattr(gate, "UPLC_ROOT", copy)
    assert gate.provenance()[1] == same
    (copy / "uplc" / "machine.py").write_text("# not the pin\n")
    assert gate.provenance()[1] is False
