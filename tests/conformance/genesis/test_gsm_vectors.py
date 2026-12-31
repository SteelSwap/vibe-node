"""vibe's GSM against Haskell's ``realGsmEntryPoints`` runs (M7.3.19b; evidence T1(c) from M7.0.16).

The vectors are M7.0.16's (VNODE-801), frozen from the pinned
``genesis-traces`` image: ``gsm-run.jsonl`` (the hand cases of
``vibe.tools.oracle.genesis_traces.gsm_cases``) and ``gsm-gen.jsonl`` (300
draws of the GSM test's generator, seed 801100000). Haskell ran
``realGsmEntryPoints`` of ouroboros-consensus 88ae3dbc under IOSim with
``Test.Consensus.GSM``'s rig (``ouroboros-consensus-diffusion/test/consensus-test/Test/Consensus/GSM.hs``,
``T`` below): ``setupGsm`` (T:160-185), ``perform`` with its
``yieldSeveralTimes`` (T:445-490) and the property's final ``ReadGsmState``
(T:226, :234-240). The JSON forms are in ``tests/conformance/vectors/genesis/README.md``
("gsm").

Each row is replayed through the production GSM
(:func:`vibe.cardano.node.gsm.real_gsm_entry_points`) in the same rig
(:class:`vibe.cardano.testing.gsm_harness.Rig`) under M7.2.14's
:class:`vibe.core.sim_clock.SimClock`, and every field the GSM decides must be
equal, on every step of every row:

* per step: ``result`` (what ``ReadGsmState``/``ReadMarker`` read), ``sut_gsm_state``,
  ``sut_marker`` and ``clock`` (picoseconds);
* ``final_sut_gsm_state`` and ``gsm_died`` (the GSM thread must not end);
* ``events``: the GSM's ``TraceGsmEvent``s, rendered as Haskell's ``show``,
  with their times, interleaved with the rig's ``EvBegin``/``EvEnd`` markers
  exactly as T's recorder has them (T:370-391, :449-455).

``initial_model``, ``final_model`` and each step's ``model`` are T's model
(``Model``, T:276-356), not the GSM, so they are not compared here.
``upstream_peer_bound`` only bounds the generator (``pUpstreamPeerBound``).
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.blockfetch.consensus_interface import LedgerStateJudgement
from vibe.cardano.node.gsm import (
    GsmEventEnterCaughtUp,
    GsmEventInitializedInCaughtUp,
    GsmEventInitializedInPreSyncing,
    GsmEventLeaveCaughtUp,
    GsmEventPreSyncingToSyncing,
    GsmEventSyncingToPreSyncing,
)
from vibe.cardano.testing.gsm_harness import Rig, Selection
from vibe.core.sim_clock import SimClock

REPO = Path(__file__).resolve().parents[3]
VECTORS = REPO / "tests/conformance/vectors/genesis"
RUN = VECTORS / "gsm-run.jsonl"
GEN = VECTORS / "gsm-gen.jsonl"

pytestmark = [pytest.mark.conformance]

_JUDGEMENT = {
    "TooOld": LedgerStateJudgement.TOO_OLD,
    "YoungEnough": LedgerStateJudgement.YOUNG_ENOUGH,
}
_PS_PER_S = 10**12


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
            # A drawn record carries its actions in its steps (README "gsm").
            case = {**rec, "actions": [step["action"] for step in rec["steps"]]}
            out.append((f"gen-{rec['id']}", case, rec))
    return out


ROWS = _rows()


# -- Haskell's ``show`` of the rig's values (all ``deriving Show``) ---------------------


def _int(n: int) -> str:
    """``showsPrec 11`` of an ``Int``: a negative one in parentheses."""
    return f"({n})" if n < 0 else str(n)


def _show_selection(sel: Selection) -> str:
    """``Selection !B !S`` (T:915-916), ``B``/``S`` newtypes over ``Int`` (T:897-906)."""
    return f"Selection (B {_int(sel.b)}) (S {_int(sel.s)})"


def _paren(text: str) -> str:
    return f"({text})" if " " in text else text


def _show_gsm_event(ev: Any) -> str:
    """``show`` of ``TraceGsmEvent Selection`` (``Ouroboros/Consensus/Node/GSM.hs:439-456``)."""
    if isinstance(ev, GsmEventInitializedInCaughtUp):
        return "GsmEventInitializedInCaughtUp"
    if isinstance(ev, GsmEventInitializedInPreSyncing):
        return "GsmEventInitializedInPreSyncing"
    if isinstance(ev, GsmEventPreSyncingToSyncing):
        return "GsmEventPreSyncingToSyncing"
    if isinstance(ev, GsmEventSyncingToPreSyncing):
        return "GsmEventSyncingToPreSyncing"
    if isinstance(ev, GsmEventEnterCaughtUp):
        return f"GsmEventEnterCaughtUp {_int(ev.peer_count)} ({_show_selection(ev.selection)})"
    if isinstance(ev, GsmEventLeaveCaughtUp):
        # ``show`` of ``DurationFromNow``: ``After 0.4s`` / ``Already`` (GSM.hs:86-92).
        return f"GsmEventLeaveCaughtUp ({_show_selection(ev.selection)}) {_paren(str(ev.age))}"
    raise AssertionError(f"not a TraceGsmEvent: {ev!r}")


def _show_action(a: dict[str, Any]) -> str:
    """``show`` of ``Action Model a`` (T:313-355)."""
    tag = a["tag"]
    if tag in ("ReadGsmState", "ReadMarker"):
        return tag
    if tag in ("Disconnect", "StartIdling"):
        return f"{tag} {a['peer']}"
    if tag in ("ModifyCandidate", "NewCandidate"):
        return f"{tag} {a['peer']} (B {_int(a['blocks'])})"
    if tag == "ExtendSelection":
        return f"ExtendSelection (S {_int(a['slots'])})"
    if tag == "TimePasses":
        return f"TimePasses {_int(a['tenths'])}"
    raise AssertionError(f"unknown action {a!r}")


def _action_tuple(a: dict[str, Any]) -> tuple[Any, ...]:
    """The rig's ``perform`` argument for a vector action."""
    tag = a["tag"]
    if tag in ("ReadGsmState", "ReadMarker"):
        return (tag,)
    if tag in ("Disconnect", "StartIdling"):
        return (tag, a["peer"])
    if tag in ("ModifyCandidate", "NewCandidate"):
        return (tag, a["peer"], int(a["blocks"]))
    if tag == "ExtendSelection":
        return (tag, int(a["slots"]))
    if tag == "TimePasses":
        return (tag, int(a["tenths"]))
    raise AssertionError(f"unknown action {a!r}")


def _ps(t: Fraction) -> int:
    ps = t * _PS_PER_S
    assert ps.denominator == 1, t
    return int(ps)


def replay(case: dict[str, Any], n_steps: int) -> dict[str, Any]:
    """The answer vibe gives for one row: steps, final state, death and the event log, in the vectors' form.

    ``n_steps`` is the number of actions Haskell ran (all of them unless a
    precondition failed, ``precondition_failed_at``).
    """
    haa_sets = {frozenset(s) for s in case["haa_satisfied"]}
    with SimClock() as sim:
        rig = Rig(sim, lambda peers, _tx: peers in haa_sets, _JUDGEMENT[case["initial_judgement"]])
        markers: list[tuple[int, Fraction, str]] = []  # (gsm events before it, time, text)

        def mark(text: str) -> None:
            markers.append((len(rig.timed_events), sim.now, text))

        rig.start()  # async gsmEntryPoint, then yieldSeveralTimes (T:209-211)
        steps = []
        for a in case["actions"][:n_steps]:
            mark(f"EvBegin {_paren(_show_action(a))}")
            result = rig.perform(_action_tuple(a))
            mark("EvEnd")
            steps.append(
                {
                    "result": result.value if hasattr(result, "value") else result,
                    "sut_gsm_state": rig.state.value,
                    "sut_marker": rig.marker,
                    "clock": _ps(sim.now),
                }
            )
        died = None
        if rig.thread.done:
            died = repr(rig.thread.exception)
        # The property cancels the GSM, then performs one more ReadGsmState (T:226-240).
        mark("EvBegin ReadGsmState")
        final = rig.state.value
        mark("EvEnd")
        gsm = [(_ps(t), f"EvGsm {_paren(_show_gsm_event(ev))}") for t, ev in rig.timed_events]
    events: list[list[Any]] = []
    taken = 0
    for before, t, text in markers:
        events.extend([list(e) for e in gsm[taken:before]])
        taken = before
        events.append([_ps(t), text])
    events.extend([list(e) for e in gsm[taken:]])
    return {"steps": steps, "final_sut_gsm_state": final, "gsm_died": died, "events": events}


@pytest.mark.parametrize(("row_id", "case", "haskell"), ROWS, ids=[r[0] for r in ROWS])
def test_gsm_matches_haskell_real_gsm_entry_points(
    row_id: str, case: dict[str, Any], haskell: dict[str, Any]
) -> None:
    pre = haskell["precondition_failed_at"]
    n_steps = len(case["actions"]) if pre is None else pre
    assert len(haskell["steps"]) == n_steps, f"{row_id}: steps vs precondition_failed_at"
    got = replay(case, n_steps)
    for i, (g, h) in enumerate(zip(got["steps"], haskell["steps"], strict=True)):
        want = {k: h[k] for k in ("result", "sut_gsm_state", "sut_marker", "clock")}
        assert g == want, f"{row_id} step {i} {h['action']}: vibe {g} != haskell {want}"
    for key in ("final_sut_gsm_state", "gsm_died", "events"):
        assert got[key] == haskell[key], (
            f"{row_id} {key}: vibe {got[key]} != haskell {haskell[key]}"
        )


def test_every_row_is_compared() -> None:
    """The families hold the README table's counts (300 draws) and every hand case."""
    assert sum(r[0].startswith("gen-") for r in ROWS) == 300
    lines = [x for x in RUN.read_text().splitlines() if x.strip()]
    assert sum(r[0].startswith("run-") for r in ROWS) == len(lines) == 7
