"""vibe's leaky bucket gives Haskell's answer on frozen IOSim runs (M7.7.14a; evidence T1(b)).

The vectors will come from the M7.0.16 ``genesis-traces`` exporter (VNODE-801):
``execAgainstBucket``/``evalAgainstBucket`` of ouroboros-consensus 88ae3dbc
(``Ouroboros/Consensus/Util/LeakyBucket.hs``) run under IOSim on action lists
from the generator of ``prop_random``
(``ouroboros-consensus/test/infra-test/Test/Ouroboros/Consensus/Util/LeakyBucket/Tests.hs:357-430``),
seeded, with the outcome of each run recorded. Until they are frozen this test
is pending evidence; the freezing PR removes the mark and reads the file
directly.

The format this consumer expects (M7.0.16 may refine it; reconcile when it
freezes the file)::

    {"meta": {...provenance: image, pin, seed...},
     "cases": [
       {"config": {"capacity": "n/d", "rate": "n/d", "throw_on_empty": bool},
        "actions": [{"wait_ps": int}
                    | {"fill": "n/d"}
                    | {"set_paused": bool}
                    | {"set_config": {...config...}, "wait_ps": int}],
        "result": {"empty": true}
                  | {"level": "n/d", "time_ps": int, "paused": bool}}]}

Rationals are ``"numerator/denominator"`` strings, times picoseconds (IOSim
starts at ``Time 0``). Each case runs the real threaded bucket under the
test clock of ``packages/vibe-cardano/tests/consensus/leaky_bucket_sim.py``
(M7.2.14's clock replaces it) and must end the same way: ``EmptyBucket``, or
the same level, time and pause flag.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from fractions import Fraction
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
VECTORS = "tests/conformance/vectors/genesis/leaky_bucket.json"
_SIM = ROOT / "packages/vibe-cardano/tests/consensus/leaky_bucket_sim.py"

pytestmark = [pytest.mark.golden, pytest.mark.conformance]


def _sim():
    name = "vibe_tests_leaky_bucket_sim"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _SIM)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _config(sim, clock, c: dict):
    return sim.mk_config(
        clock, Fraction(c["capacity"]), Fraction(c["rate"]), bool(c["throw_on_empty"])
    )


@pytest.mark.pending_evidence(
    path=VECTORS,
    reason=(
        "VNODE-801 (M7.0.16): the genesis-traces image that runs LeakyBucket under IOSim "
        "is not built yet; M7.7.14a's hand traces and ported Haskell tests run meanwhile"
    ),
)
def test_leaky_bucket_matches_haskell_iosim_runs() -> None:
    sim = _sim()
    data = json.loads((ROOT / VECTORS).read_text())
    cases = data["cases"]
    assert cases, "no cases"
    for i, case in enumerate(cases):
        # The runner waits for the leaker's reaction to the start and to every
        # configuration change, which only a positive rate gives (LB:248-251).
        # prop_random's generator makes every rate positive (T:88-89); a
        # zero-rate case needs a runner that does not wait, so fail it fast.
        rates = [case["config"]["rate"]] + [
            a["set_config"]["rate"] for a in case["actions"] if "set_config" in a
        ]
        assert all(Fraction(r) > 0 for r in rates), f"case {i}: a non-positive rate"
        clock = sim.ManualClock()
        throws = bool(case["config"]["throw_on_empty"])

        def action(b, actions=case["actions"], clock=clock) -> None:
            for act in actions:
                if "set_config" in act:
                    c = act["set_config"]
                    b.set_config(_config(sim, clock, c), bool(c["throw_on_empty"]))
                    b.wait(int(act["wait_ps"]))
                elif "wait_ps" in act:
                    b.wait(int(act["wait_ps"]))
                elif "fill" in act:
                    b.fill(Fraction(act["fill"]))
                else:
                    b.set_paused(bool(act["set_paused"]))

        kind, value = sim.run(_config(sim, clock, case["config"]), throws, action, clock)
        want = case["result"]
        if want.get("empty"):
            assert (kind, value) == ("exc", sim.EmptyBucket()), f"case {i}"
        else:
            assert kind == "ok", f"case {i}: {value!r}"
            assert sim.state_tuple(value[0]) == (
                Fraction(want["level"]),
                int(want["time_ps"]),
                bool(want["paused"]),
            ), f"case {i}"
