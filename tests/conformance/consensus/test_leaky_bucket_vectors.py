"""vibe's leaky bucket gives Haskell's answer on frozen IOSim runs (M7.7.14a; evidence T1(b)).

The vectors are M7.0.16's (VNODE-801), frozen from the pinned
``genesis-traces`` image: ``leaky-bucket-run.jsonl`` (the hand cases of
``vibe.tools.oracle.genesis_traces.leaky_bucket_cases``) and
``leaky-bucket-gen.jsonl`` (200 draws of ``prop_random``'s generator, seed
801000000). Haskell ran ``evalAgainstBucket`` of ouroboros-consensus 88ae3dbc
(``Ouroboros/Consensus/Util/LeakyBucket.hs``, ``LB`` below) under IOSim with
the test's ``mkConfig`` and ``applyActions``
(``ouroboros-consensus/test/infra-test/Test/Ouroboros/Consensus/Util/LeakyBucket/Tests.hs``,
``T`` below, :131-141 and :383-390). The JSON forms are in
``tests/conformance/vectors/genesis/README.md`` ("leaky-bucket").

Every row is replayed through the production library
(:func:`vibe.cardano.consensus.util.leaky_bucket.run_against_bucket`) and every
field the library computes must be equal:

* ``steps``: for each ``k``, a fresh run of the first ``k`` actions ends in the
  same state (level, time, paused flag and configuration generation, exactly)
  or in ``EmptyBucket``;
* ``final``: the same for the whole list;
* ``on_empty``: in one more run whose ``onEmpty`` records the clock first, the
  leaker runs ``onEmpty`` at the same instants (picoseconds).

``model`` and ``model_agrees`` are Haskell's test model (``modelActions``,
T:394-420), not the library; vibe's port of that model is checked against
``model`` too (:func:`test_ported_model_matches_haskell_model`), so the model
port cannot drift from Haskell's either.

The clock. The replay runs under the picosecond manual clock of
``packages/vibe-cardano/tests/consensus/leaky_bucket_sim.py`` rather than
M7.2.14's :class:`vibe.core.sim_clock.SimClock`: the vectors' delays are
``DiffTime`` picoseconds (``prop_random`` draws them at picosecond scale,
T:379-380; ``leaky-bucket-run`` row 1 waits 999999999999 ps), and SimClock
counts nanoseconds, so it would round a delay and change the answer. Where an
action's wait ends at the very instant the leaker's timer fires, the manual
clock follows io-sim 1.8.0.1's order only in the cases
``ManualClock.thread_delay`` names; every replay asserts that it stayed
inside them.
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
VECTORS = ROOT / "tests/conformance/vectors/genesis"
RUN = VECTORS / "leaky-bucket-run.jsonl"
GEN = VECTORS / "leaky-bucket-gen.jsonl"
_SIM = ROOT / "packages/vibe-cardano/tests/consensus/leaky_bucket_sim.py"
_UNIT = ROOT / "packages/vibe-cardano/tests/consensus/test_leaky_bucket.py"

pytestmark = [pytest.mark.golden, pytest.mark.conformance]


def _load(path: Path, name: str) -> Any:
    import importlib.util
    import sys

    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _rat(x: list[int]) -> Fraction:
    """A ``Rational`` in the vectors' ``[numerator, denominator]`` form."""
    n, d = x
    return Fraction(n, d)


def _rows() -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """``(row id, case, Haskell's answer)`` for every row of both families."""
    out: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for line in RUN.read_text().splitlines():
        if line.strip():
            rec = json.loads(line)
            out.append((f"run-{rec['case']['id']}", rec["case"], rec["haskell"]))
    for line in GEN.read_text().splitlines():
        if line.strip():
            rec = json.loads(line)
            out.append((f"gen-{rec['id']}", rec, rec))
    return out


ROWS = _rows()


def _replay_one(sim: Any, case: dict[str, Any], actions: list[dict], record: bool) -> tuple:
    """One ``runAgainstBucket`` of ``actions`` as T's ``applyActions`` (T:383-390).

    Returns ``(outcome, on_empty times)``. With ``record``, every configuration's
    ``onEmpty`` first records the clock, then throws or not as ``mkConfig``'s does.
    """
    clock = sim.ManualClock()
    fired: list[int] = []

    def mk(c: dict[str, Any]) -> Any:
        cfg = sim.mk_config(clock, _rat(c["capacity"]), _rat(c["rate"]), bool(c["throw_on_empty"]))
        if not record:
            return cfg
        inner = cfg.on_empty

        def on_empty() -> None:
            fired.append(clock.now)
            inner()

        from dataclasses import replace

        return replace(cfg, on_empty=on_empty)

    # The runner waits for the leaker's reaction to the start when the rate is
    # positive (maybeStartThread, LB:248-251; a rate of 0 never starts it, as in
    # leaky-bucket-run row 7) and to every configuration change, which a
    # positive new rate after a positive one always gives (LB:284-285).
    # Rate's Arbitrary makes every rate positive (T:88-89); a zero rate in a
    # SetConfigWait would need the version-reset rule of
    # test_version_reset_after_a_zero_rate_does_not_wake_the_leaker, and no row has one.
    started = _rat(case["config"]["rate"]) > 0
    later = [_rat(a["config"]["rate"]) for a in actions if a["tag"] == "SetConfigWait"]
    assert not later or (started and all(r > 0 for r in later)), "a zero rate in a config change"

    def action(b: Any) -> None:
        for act in actions:
            tag = act["tag"]
            if tag == "Wait":
                b.wait(int(act["delay"]))
            elif tag == "Fill":
                b.fill(_rat(act["tokens"]))
            elif tag == "SetPaused":
                b.set_paused(bool(act["paused"]))
            elif tag == "SetConfigWait":
                c = act["config"]
                b.set_config(mk(c), bool(c["throw_on_empty"]))
                b.wait(int(act["delay"]))
            else:
                raise AssertionError(f"unknown action {act!r}")

    throws = bool(case["config"]["throw_on_empty"])
    kind, value = sim.run(mk(case["config"]), throws, action, clock, started=started)
    # The manual clock orders a tie (a wait ending as the leaker's timer
    # fires) as IOSim does only in the cases ManualClock.thread_delay names;
    # a run outside them would be compared against a different interleaving.
    assert not clock.unmodelled, (
        f"a tie the manual clock does not order as IOSim: {clock.unmodelled}"
    )
    if kind == "exc":
        assert value == sim.EmptyBucket(), f"unexpected exception {value!r}"
        return {"exception": "EmptyBucket"}, fired
    state = value[0]
    return (
        {
            "state": {
                "generation": state.config_generation,
                "level": [state.level.numerator, state.level.denominator],
                "paused": state.paused,
                "time": state.time,
            }
        },
        fired,
    )


def replay(case: dict[str, Any]) -> dict[str, Any]:
    """The answer vibe gives for one row, in the vectors' form (``steps``, ``final``, ``on_empty``)."""
    sim = _load(_SIM, "vibe_tests_leaky_bucket_sim")
    actions = case["actions"]
    steps = [
        _replay_one(sim, case, actions[: k + 1], record=False)[0] for k in range(len(actions))
    ]
    final, _ = _replay_one(sim, case, actions, record=False)
    _, on_empty = _replay_one(sim, case, actions, record=True)
    return {"steps": steps, "final": final, "on_empty": on_empty}


@pytest.mark.parametrize(("row_id", "case", "haskell"), ROWS, ids=[r[0] for r in ROWS])
def test_leaky_bucket_matches_haskell_iosim_runs(
    row_id: str, case: dict[str, Any], haskell: dict[str, Any]
) -> None:
    got = replay(case)
    for key in ("steps", "final", "on_empty"):
        assert got[key] == haskell[key], (
            f"{row_id} {key}: vibe {got[key]} != haskell {haskell[key]}"
        )


def test_every_row_is_compared() -> None:
    """The families hold the README table's counts (15 hand cases, 200 draws)."""
    assert sum(r[0].startswith("run-") for r in ROWS) == 15
    assert sum(r[0].startswith("gen-") for r in ROWS) == 200


def _to_model_input(case: dict[str, Any]) -> tuple[tuple, list[tuple]]:
    c = case["config"]
    config = (_rat(c["capacity"]), _rat(c["rate"]), bool(c["throw_on_empty"]))
    acts: list[tuple] = []
    for a in case["actions"]:
        if a["tag"] == "Wait":
            acts.append(("wait", int(a["delay"])))
        elif a["tag"] == "Fill":
            acts.append(("fill", _rat(a["tokens"])))
        elif a["tag"] == "SetPaused":
            acts.append(("pause", bool(a["paused"])))
        else:
            k = a["config"]
            acts.append(
                (
                    "config",
                    (_rat(k["capacity"]), _rat(k["rate"]), bool(k["throw_on_empty"])),
                    int(a["delay"]),
                )
            )
    return config, acts


def test_ported_model_matches_haskell_model() -> None:
    """The port of ``modelActions`` (T:394-420) gives Haskell's ``model`` on every row."""
    unit = _load(_UNIT, "vibe_tests_leaky_bucket_unit")
    for row_id, case, haskell in ROWS:
        kind, value = unit._model_actions(*_to_model_input(case))
        if kind == "empty":
            got: dict[str, Any] = {"exception": "EmptyBucket"}
        else:
            level, time, paused = value
            got = {
                "state": {
                    "level": [level.numerator, level.denominator],
                    "paused": paused,
                    "time": time,
                }
            }
        assert got == haskell["model"], f"{row_id} model: vibe {got} != haskell {haskell['model']}"
