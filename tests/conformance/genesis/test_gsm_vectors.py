"""vibe's GSM against Haskell's ``realGsmEntryPoints`` runs (M7.3.19b; evidence from M7.0.16).

The evidence (T1(c) in the Genesis plan, ``docs/development/genesis-mode.md``):
the M7.0.16 genesis-traces image runs ``realGsmEntryPoints`` under IOSim with
``Test.Consensus.GSM``'s ``setupGsm`` (consensus 88ae3dbc,
``ouroboros-consensus-diffusion/test/consensus-test/Test/Consensus/GSM.hs:160-185``)
on seeded action sequences from its generator (:645-721), and records the
GSM state and the marker after every action. vibe replays each sequence
through the same rig (``vibe.cardano.testing.gsm_harness``) under the M7.2.14
simulated clock and must record the same states and markers.

The vector schema below is the one this consumer expects; M7.0.16 freezes the
file, and the PR that freezes it deletes the ``pending_evidence`` mark (and
adapts the reader if the frozen schema differs). One JSON object per line::

    {"name": "...",
     "upstream_peer_bound": null | "Amara" | ... ,          # pUpstreamPeerBound
     "initial_judgement": "TooOld" | "YoungEnough",          # pInitialJudgement
     "haa_satisfied": [["Amara"], ["Amara", "Bao"], ...],    # peer sets where pIsHaaSatisfied holds
     "steps": [{"action": ["NewCandidate", "Amara", 2],
                "gsm_state": "Syncing", "marker": "Absent"}, ...]}
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.network.blockfetch.consensus_interface import LedgerStateJudgement
from vibe.cardano.node.gsm import GsmState
from vibe.cardano.testing.gsm_harness import Rig
from vibe.core.sim_clock import SimClock

REPO = Path(__file__).resolve().parents[3]
VECTORS = "tests/conformance/vectors/genesis/gsm/real_gsm_entry_points.jsonl"

_JUDGEMENT = {
    "TooOld": LedgerStateJudgement.TOO_OLD,
    "YoungEnough": LedgerStateJudgement.YOUNG_ENOUGH,
}
_STATE = {
    "PreSyncing": GsmState.PRE_SYNCING,
    "Syncing": GsmState.SYNCING,
    "CaughtUp": GsmState.CAUGHT_UP,
}


@pytest.mark.conformance
@pytest.mark.pending_evidence(
    path=VECTORS,
    reason=(
        "VNODE-801 (M7.0.16): the genesis-traces image has not frozen the T1(c) "
        "realGsmEntryPoints runs yet"
    ),
)
def test_gsm_matches_haskell_real_gsm_entry_points() -> None:
    runs = [json.loads(line) for line in (REPO / VECTORS).read_text().splitlines() if line.strip()]
    assert runs, "no GSM runs in the vector file"
    for run in runs:
        haa_sets = {frozenset(s) for s in run["haa_satisfied"]}
        with SimClock() as sim:
            rig = Rig(
                sim, lambda peers, _tx: peers in haa_sets, _JUDGEMENT[run["initial_judgement"]]
            )
            rig.start()
            for i, step in enumerate(run["steps"]):
                rig.perform(tuple(step["action"]))
                got = (rig.state, rig.marker)
                want = (_STATE[step["gsm_state"]], step["marker"])
                assert got == want, f"{run['name']} step {i} {step['action']}: {got} != {want}"
