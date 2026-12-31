"""vibe's GDD pure functions give Haskell's answer on every frozen case (M7.3.20a; evidence T1(a)).

The vectors are the M7.0.16 ``genesis-traces`` families ``gdd-run`` and
``gdd-static`` (``tests/conformance/vectors/genesis/``, README "Fields per
family", **gdd**). The exporter (``infra/ledger-oracle/genesis-traces/app/
GenesisTraces/Gdd.hs``) runs ``sharedCandidatePrefix`` and
``densityDisconnect`` of ouroboros-consensus 5.5.0.0 (88ae3dbc,
``Ouroboros/Consensus/Genesis/Governor.hs:294-501``) on:

* ``gdd-static``: 150 cases drawn by ``prop_densityDisconnectStatic``'s
  generator (``Test/Consensus/Genesis/Tests/DensityDisconnect.hs:225-246``),
  each with the selection and candidates of ``staticCandidates`` (:178-215)
  and the property's ``mkState`` (:236-242: ``csLatestSlot = SJust
  (AF.headSlot suffix)``, ``csIdling = False``);
* ``gdd-run``: 15 hand-picked inputs with every peer's latest slot and idling
  flag given (idling peers, ``SNothing`` and ``Origin`` latest slots, a peer
  with no state, ties).

This test rebuilds each case's inputs as the exporter does, runs
:func:`~vibe.cardano.consensus.genesis.governor.shared_candidate_prefix` and
:func:`~vibe.cardano.consensus.genesis.governor.density_disconnect`, writes
their answers in the exporter's JSON form and compares the whole answer with
``==``: the LoE fragment, every suffix, the losing peers in order and every
peer's ``DensityBounds``, on every row. ``gdd-static``'s ``property_holds``
is compared too.

Representation. A ``TestBlock`` header (``Test/Util/TestBlock.hs``) is
:class:`TB`: its hash is the fork-number path (``TestHash``, a tuple here, so
equality is Haskell's), its block number the path's length, and its validity
is carried through. Headers in candidates are ``HeaderWithTime``;
``gdd-static`` records give each header's ``rel_time`` and ``gdd-run`` inputs
get it as the exporter's ``attachTimeUsingTestConfig`` does (slot times
``singleNodeTestConfig``'s 20 s slots, ``TestBlock.hs:767-768``). The GDD
reads no time; the times are compared because they pass through.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.blockchain_time import RelativeTime
from vibe.cardano.consensus.genesis.governor import (
    DensityBounds,
    density_disconnect,
    shared_candidate_prefix,
)
from vibe.cardano.consensus.header_validation import HeaderWithTime
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, Anchor, AnchoredFragment
from vibe.cardano.network.block import ORIGIN, HeaderFields, Origin
from vibe.cardano.network.chainsync_client_state import ChainSyncState

ROOT = Path(__file__).resolve().parents[3]
VECTORS = ROOT / "tests/conformance/vectors/genesis"
RUN = VECTORS / "gdd-run.jsonl"
STATIC = VECTORS / "gdd-static.jsonl"

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

PICO = 10**12
#: ``singleNodeTestConfig``'s slot length (``slotLengthFromSec 20``, TestBlock.hs:767-768).
TEST_SLOT_LENGTH_S = 20


@dataclass(frozen=True, slots=True)
class TB:
    """A ``Header TestBlock``: the hash path (oldest fork number first), the slot, the validity."""

    path: tuple[int, ...]
    slot: int
    valid: bool

    def get_header_fields(self) -> HeaderFields:
        # The block number is the path's length (TestBlock.hs:348).
        return HeaderFields(self.slot, len(self.path), self.path)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _anchor(a: Any) -> Any:
    if a == "genesis":
        return ANCHOR_GENESIS
    return Anchor(int(a["slot"]), tuple(a["hash"]), int(a["block_no"]))


def _tb(b: dict[str, Any]) -> TB:
    return TB(tuple(b["hash"]), int(b["slot"]), bool(b.get("valid", True)))


def _hwt_frag(f: dict[str, Any], rel_time: Callable[[dict[str, Any]], int]) -> AnchoredFragment:
    return AnchoredFragment(
        _anchor(f["anchor"]),
        [HeaderWithTime(_tb(b), RelativeTime(Fraction(rel_time(b), PICO))) for b in f["blocks"]],
    )


def _recorded_time(b: dict[str, Any]) -> int:
    return int(b["rel_time"])


def _test_config_time(b: dict[str, Any]) -> int:
    """``attachTimeUsingTestConfig``: the slot's start in ``singleNodeTestConfig``."""
    return int(b["slot"]) * TEST_SLOT_LENGTH_S * PICO


def _latest(x: Any) -> Any:
    """``csLatestSlot``: ``None`` is ``SNothing``, ``"origin"`` is ``SJust Origin``."""
    if x is None:
        return None
    return ORIGIN if x == "origin" else int(x)


# ---------------------------------------------------------------------------
# Answers, in the exporter's JSON form (Gdd.hs, Common.hs)
# ---------------------------------------------------------------------------


def _anchor_j(a: Any) -> Any:
    if a == ANCHOR_GENESIS:
        return "genesis"
    return {"slot": a.slot, "hash": list(a.hash), "block_no": a.block_no}


def _header_j(h: TB) -> dict[str, Any]:
    return {"hash": list(h.path), "slot": h.slot, "valid": h.valid}


def _hwt_j(h: HeaderWithTime) -> dict[str, Any]:
    t = h.hwt_slot_relative_time.seconds * PICO
    assert t.denominator == 1, f"relative time {t} is not whole picoseconds"
    return {**_header_j(h.hwt_header), "rel_time": int(t)}


def _frag_j(f: AnchoredFragment, block_j: Callable[[Any], Any]) -> dict[str, Any]:
    return {"anchor": _anchor_j(f.anchor), "blocks": [block_j(b) for b in f.to_oldest_first()]}


def _bounds_j(b: DensityBounds) -> dict[str, Any]:
    return {
        "clipped_fragment": _frag_j(b.clipped_fragment, _header_j),
        "offers_more_than_k": b.offers_more_than_k,
        "lower_bound": b.lower_bound,
        "upper_bound": b.upper_bound,
        "has_block_after": b.has_block_after,
        "latest_slot": "origin" if isinstance(b.latest_slot, Origin) else b.latest_slot,
        "idling": b.idling,
    }


def answer(
    k: int,
    sgen: int,
    cur_chain: AnchoredFragment,
    candidates: list[tuple[str, AnchoredFragment]],
    state_of: Callable[[str, AnchoredFragment], tuple[Any, bool] | None],
) -> dict[str, Any]:
    """The exporter's ``answer`` (Gdd.hs): both functions, states built from the suffixes."""
    loe_frag, suffixes = shared_candidate_prefix(cur_chain, candidates)
    states: dict[str, ChainSyncState] = {}
    for peer, frag in suffixes:
        st = state_of(peer, frag)
        if st is not None:
            states[peer] = ChainSyncState(cs_candidate=frag, cs_idling=st[1], cs_latest_slot=st[0])
    disconnect, bounds = density_disconnect(sgen, SecurityParam(k), states, suffixes, loe_frag)
    return {
        "loe_fragment": _frag_j(loe_frag, _hwt_j),
        "suffixes": [{"peer": p, "fragment": _frag_j(f, _hwt_j)} for p, f in suffixes],
        "disconnect": list(disconnect),
        "density_bounds": [{"peer": p, "bounds": _bounds_j(b)} for p, b in bounds],
    }


def _rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def run_gdd_run_case(case: dict[str, Any]) -> dict[str, Any]:
    """One ``gdd run`` input (Gdd.hs ``runCase``): a peer without a state is left out."""
    states = {s["peer"]: (_latest(s["latest_slot"]), bool(s["idling"])) for s in case["states"]}
    got = answer(
        int(case["k"]),
        int(case["genesis_window"]),
        _hwt_frag(case["cur_chain"], _test_config_time),
        [(c["peer"], _hwt_frag(c["fragment"], _test_config_time)) for c in case["candidates"]],
        lambda p, _f: states.get(p),
    )
    return {"id": case["id"], **got}


def run_gdd_static_record(rec: dict[str, Any]) -> dict[str, Any]:
    """One ``gdd static`` record with ``prop_densityDisconnectStatic``'s ``mkState``."""
    got = answer(
        int(rec["k"]),
        int(rec["genesis_window"]),
        _hwt_frag(rec["cur_chain"], _recorded_time),
        [(c["peer"], _hwt_frag(c["fragment"], _recorded_time)) for c in rec["candidates"]],
        lambda _p, f: (f.head_slot(), False),
    )
    # The property (DensityDisconnect.hs:229-234): someone loses, and no honest peer.
    got["property_holds"] = bool(got["disconnect"]) and not any(
        p.startswith("HonestPeer ") for p in got["disconnect"]
    )
    return got


def test_gdd_run_matches_haskell() -> None:
    """Every ``gdd-run`` row: the whole answer equals Haskell's."""
    rows = _rows(RUN)
    assert len(rows) == 15
    for row in rows:
        assert "error" not in row["haskell"], row["haskell"]
        assert run_gdd_run_case(row["case"]) == row["haskell"], f"gdd-run case {row['case']['id']}"


def test_gdd_static_matches_haskell() -> None:
    """Every ``gdd-static`` row: the whole answer and the property's verdict equal Haskell's."""
    rows = _rows(STATIC)
    assert len(rows) == 150
    keys = ("loe_fragment", "suffixes", "disconnect", "density_bounds", "property_holds")
    for rec in rows:
        want = {key: rec[key] for key in keys}
        assert run_gdd_static_record(rec) == want, f"gdd-static case {rec['id']}"
