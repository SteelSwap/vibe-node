"""vibe's GDD pure functions give Haskell's answer on frozen cases (M7.3.20a; evidence T1(a)).

The vectors will come from the M7.0.16 ``genesis-traces`` exporter (VNODE-801):
``sharedCandidatePrefix`` and ``densityDisconnect`` of ouroboros-consensus
88ae3dbc (``Ouroboros/Consensus/Genesis/Governor.hs:294-501``) run on the
cases of ``staticCandidates`` and ``evolveBranches``
(``ouroboros-consensus-diffusion/test/consensus-test/Test/Consensus/Genesis/Tests/DensityDisconnect.hs:178-513``)
with fixed seeds, plus hand-picked inputs (idling peers, ``SNothing`` latest
slots, ties, a candidate that misses the immutable tip, a window across an era
boundary). Until they are frozen this test is pending evidence; the freezing
PR removes the mark and reads the file directly.

The format this consumer expects (M7.0.16 may refine it; reconcile when it
freezes the file)::

    {"meta": {...provenance...},
     "cases": [
       {"k": int, "sgen": int,
        "cur_chain": FRAG,
        "candidates": [{"peer": str, "fragment": FRAG}],
        "states": {peer: {"latest_slot": null | "origin" | int, "idling": bool}},
        "expected": {
          "loe_frag": FRAG,
          "suffixes": [{"peer": str, "fragment": FRAG}],
          "losing_peers": [str],
          "bounds": [{"peer": str, "clipped_fragment": FRAG,
                      "offers_more_than_k": bool, "lower_bound": int,
                      "upper_bound": int, "has_block_after": bool,
                      "latest_slot": "origin" | int, "idling": bool}]}}]}

    FRAG = {"anchor": "genesis" | {"slot": int, "hash": hex, "block_no": int},
            "headers": [{"slot": int, "block_no": int, "hash": hex}]}

The candidates' states carry their own fragment (``csCandidate``), as in
Haskell. Every field must be equal, the order of ``suffixes``, ``bounds`` and
``losing_peers`` included.
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.blockchain_time import RelativeTime
from vibe.cardano.consensus.genesis.governor import density_disconnect, shared_candidate_prefix
from vibe.cardano.consensus.header_validation import HeaderWithTime
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, Anchor, AnchoredFragment
from vibe.cardano.network.block import ORIGIN, HeaderFields, Origin
from vibe.cardano.network.chainsync_client_state import ChainSyncState

ROOT = Path(__file__).resolve().parents[3]
VECTORS = "tests/conformance/vectors/genesis/gdd_pure.json"

pytestmark = [pytest.mark.golden, pytest.mark.conformance]


def _anchor(a: Any):
    if a == "genesis":
        return ANCHOR_GENESIS
    return Anchor(int(a["slot"]), bytes.fromhex(a["hash"]), int(a["block_no"]))


def _header(h: dict) -> HeaderFields:
    return HeaderFields(int(h["slot"]), int(h["block_no"]), bytes.fromhex(h["hash"]))


def _frag(f: dict) -> AnchoredFragment:
    """A fragment of ``HeaderWithTime``; the time is not read by the GDD, so it is the slot."""
    return AnchoredFragment(
        _anchor(f["anchor"]),
        [HeaderWithTime(_header(h), RelativeTime(Fraction(int(h["slot"])))) for h in f["headers"]],
    )


def _headers_frag(f: dict) -> AnchoredFragment:
    """A fragment of bare headers (``DensityBounds.clippedFragment`` drops the times)."""
    return AnchoredFragment(_anchor(f["anchor"]), [_header(h) for h in f["headers"]])


def _slot(x: Any):
    return ORIGIN if x == "origin" else int(x)


def _frag_key(f: AnchoredFragment) -> tuple:
    """A comparable view: the anchor and every header's fields."""
    return (
        f.anchor,
        [
            h.get_header_fields() if not isinstance(h, HeaderWithTime) else h.hwt_header
            for h in f.to_oldest_first()
        ],
    )


@pytest.mark.pending_evidence(
    path=VECTORS,
    reason=(
        "VNODE-801 (M7.0.16): the genesis-traces image that runs sharedCandidatePrefix and "
        "densityDisconnect is not built yet; M7.3.20a's hand traces run meanwhile"
    ),
)
def test_gdd_pure_matches_haskell() -> None:
    data = json.loads((ROOT / VECTORS).read_text())
    cases = data["cases"]
    assert cases, "no cases"
    for i, case in enumerate(cases):
        candidates = [(c["peer"], _frag(c["fragment"])) for c in case["candidates"]]
        by_peer = dict(candidates)
        # ``densityDisconnect`` reads only the latest slot and the idling flag;
        # a state whose peer has no candidate keeps an empty one.
        states = {
            p: ChainSyncState(
                cs_candidate=by_peer.get(p, AnchoredFragment.empty(ANCHOR_GENESIS)),
                cs_idling=bool(st["idling"]),
                cs_latest_slot=None if st["latest_slot"] is None else _slot(st["latest_slot"]),
            )
            for p, st in case["states"].items()
        }
        loe, suffixes = shared_candidate_prefix(_frag(case["cur_chain"]), candidates)
        losing, bounds = density_disconnect(
            int(case["sgen"]), SecurityParam(int(case["k"])), states, suffixes, loe
        )
        want = case["expected"]
        assert _frag_key(loe) == _frag_key(_frag(want["loe_frag"])), f"case {i}: LoE"
        assert [(p, _frag_key(f)) for p, f in suffixes] == [
            (s["peer"], _frag_key(_frag(s["fragment"]))) for s in want["suffixes"]
        ], f"case {i}: suffixes"
        assert losing == want["losing_peers"], f"case {i}: losing peers"
        got = [
            (
                p,
                _frag_key(b.clipped_fragment),
                b.offers_more_than_k,
                b.lower_bound,
                b.upper_bound,
                b.has_block_after,
                "origin" if isinstance(b.latest_slot, Origin) else b.latest_slot,
                b.idling,
            )
            for p, b in bounds
        ]
        exp = [
            (
                b["peer"],
                _frag_key(_headers_frag(b["clipped_fragment"])),
                b["offers_more_than_k"],
                b["lower_bound"],
                b["upper_bound"],
                b["has_block_after"],
                b["latest_slot"],
                b["idling"],
            )
            for b in want["bounds"]
        ]
        assert got == exp, f"case {i}: bounds"
