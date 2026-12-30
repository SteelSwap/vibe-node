"""Devnet acceptance: vibe-node and a Haskell node pick the same tip between equal-length forks.

Plan module 3.5 (``m7.3.5-praos-chain-order``, Plane VNODE-554; closes CPH-3).
The chain order itself is checked case by case against Haskell's library by
``tests/conformance/consensus/test_chain_order_vectors.py``; these scenarios
check that the running nodes agree. The driver is the M7.3.8c prepared-chain
injector (``vibe.tools.devnet.injector``, ``infra/devnet/README.md``,
"Prepared-chain injector"): it serves the same two forks, in a fixed order,
to a fresh Haskell 11.2.4 node and to a fresh vibe-node, each on its own, and
records the tip each one ends on. The cases are frozen in
``tests/conformance/vectors/injector/cases.json``; the two-victim run is
frozen in ``infra/devnet/results/m7.3.8c-injector/summary.json``, which these
tests read, so they run with the default test paths (``run_devnet_tests.sh``
leaves the file out: inside the compose network there is nothing to drive, and
the devnet-tests image holds no ``infra/``).

Haskell's rule for two chains of equal length (Conway, so
``RestrictedVRFTiebreaker 5``, ouroboros-consensus-cardano
Shelley/Ledger/Config.hs:87-93): ``preferCandidate`` of ``SelectView``
(Protocol/Abstract.hs:376-385) hands the tie to ``comparePraos``
(ouroboros-consensus-protocol Praos/Common.hs:125-168), and ChainSel keeps
only candidates ``preferAnchoredCandidate`` prefers
(Util/AnchoredFragment.hs:186-203, Storage/ChainDB/Impl/ChainSel.hs:780-781),
so a tie the order does not break keeps the chain the node already has.

The scenario names come from the plan; the re-signing chain has no pair of
blocks exactly 2 or 10 slots apart, so the cases use the nearest pairs on the
same side of the 5-slot window (4 and 22 slots apart).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
SUMMARY = REPO / "infra/devnet/results/m7.3.8c-injector/summary.json"
CASES = REPO / "tests/conformance/vectors/injector/cases.json"

pytestmark = pytest.mark.conformance


def _summary() -> dict[str, Any]:
    if not SUMMARY.is_file():
        pytest.fail(f"no frozen injector run at {SUMMARY.relative_to(REPO)} (M7.3.8c)")
    return json.loads(SUMMARY.read_text())


def _case(name: str) -> dict[str, Any]:
    return next(c for c in json.loads(CASES.read_text())["cases"] if c["name"] == name)


def _agree(name: str, adopted: bool) -> None:
    """Both victims ran ``name``, Haskell ended on the case's expected tip, and vibe on Haskell's.

    ``adopted``: the expected tip is the last phase's (the node switched), else it
    kept the first phase's tip.
    """
    detail = _summary()["detail"][name]
    h, v = detail["haskell"], detail["vibe"]
    assert h["verdict"] == "pass", h["reason"]
    ho, vo = h["outcome"], v["outcome"]
    assert ho["verdict"] == ("adopted" if adopted else "rejected"), ho
    assert (vo["verdict"], vo["tip"]) == (ho["verdict"], ho["tip"]), (ho, vo)
    assert detail["status"] == "pass", detail["reason"]
    assert _case(name)["module"] in ("M7.3.5", "M7.3.8c")


def test_equal_height_forks_inside_the_vrf_window_lower_vrf_wins() -> None:
    """Tips 4 slots apart: the VRF compares, the lower one wins in either order.

    ``comparePraos`` (False, _, True, LT) switches (VRFTiebreak); (False, _, True, GT)
    does not.
    """
    _agree("tie_vrf_switch_lower", adopted=True)
    _agree("tie_vrf_keep_lower", adopted=False)


def test_equal_height_forks_outside_the_vrf_window_keep_first_seen_tip() -> None:
    """Tips 22 slots apart: no VRF comparison, so each node keeps the fork it saw first.

    ``comparePraos`` (False, _, False, _) is ``ShouldNotSwitch EQ``. In the first order
    the second fork has the lower VRF, so an unrestricted tiebreaker would switch.
    """
    _agree("tie_outside_window_keep_first", adopted=False)
    _agree("tie_outside_window_keep_first_rev", adopted=False)


def test_same_slot_same_issuer_higher_issue_no_wins() -> None:
    """Block 5 and block 5 with its opcert issue number + 1: the higher number wins.

    ``comparePraos`` (True, LT, _, _) switches (HigherOCert); (True, GT, _, _) does not.
    """
    _agree("tie_same_slot_higher_issue_no", adopted=True)
    _agree("tie_same_slot_lower_issue_no", adopted=False)


def test_longer_fork_wins_and_a_fork_past_k_is_refused() -> None:
    """The length half of the order, from the M7.3.8c fork cases.

    A longer fork within k switches and a shorter one does not (``SelectView``'s
    ``preferCandidate``: block numbers first); a fork deeper than k never reaches
    ChainSel: on its first header the ChainSync client finds no intersection
    within k and ends with ``NoMoreIntersection`` (MiniProtocol/ChainSync/Client.hs:1476-1515,
    1000-1081), and the node keeps its tip.
    """
    _agree("fork_switch_depth3", adopted=True)
    _agree("fork_shorter_depth3", adopted=False)
    detail = _summary()["detail"]["fork_beyond_k"]
    assert detail["status"] == "pass", detail["reason"]


def test_run_devnet_tests_leaves_this_file_out() -> None:
    """The devnet-tests image copies ``tests/`` but not ``infra/``: in it, the frozen run is absent."""
    text = (REPO / "infra/devnet/scripts/run_devnet_tests.sh").read_text()
    assert "--ignore=tests/integration/devnet/test_chain_order_devnet.py" in text
