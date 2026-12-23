"""vibe's Praos chain order gives Haskell's answer on every exported case.

Plan module 3.5 (``m7.3.5-praos-chain-order``, Plane VNODE-554; closes CPH-3).
The vectors under ``tests/conformance/vectors/consensus/chain-order/`` were
computed by the Haskell library itself (ouroboros-consensus 5.5.0.0,
cardano-node 11.2.4) through the ``consensus-traces`` exporter
(``infra/ledger-oracle``, README.md "Consensus traces";
``vibe.tools.oracle.consensus_traces``). Its cases come from Haskell's own
generator, protocol-test's ``Test.Consensus.Protocol.Praos.SelectView``,
compiled unchanged, plus fixed named cases. For each (flavor, ours, cand)
Haskell recorded:

* ``prefer_candidate``: ``preferCandidate`` on ``SelectView (Praos c)``
  (Abstract.hs:376-385) against
  :func:`vibe.cardano.consensus.protocol.abstract.prefer_candidate_select_view`;
* ``compare_praos``: ``preferCandidate`` on ``PraosTiebreakerView`` =
  ``comparePraos`` (Praos/Common.hs:125-168, 267-270) against
  :func:`vibe.cardano.consensus.protocol.praos_common.compare_praos`;
* ``compare`` / ``compare_tiebreaker``: the total ``Ord`` instances
  (Abstract.hs:358-363, Common.hs:181-185) against
  :func:`~vibe.cardano.consensus.protocol.abstract.compare_select_view` and
  :func:`~vibe.cardano.consensus.protocol.praos_common.compare_tiebreaker_views`;
* ``era_flavors``: ``shelleyVRFTiebreakerFlavor (mkShelleyBlockConfig …)``
  per era (Shelley/Ledger/Config.hs:86-93) against
  :func:`vibe.cardano.consensus.shelley.block.shelley_vrf_tiebreaker_flavor`.

Every case of every file runs; the counts are asserted so a truncated file
fails. vibe's answer is converted to the same JSON form and must equal
Haskell's exactly (including the ``Comparing`` values of the reason).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.protocol.abstract import (
    Longer,
    SelectView,
    SelectViewTiebreak,
    ShouldNotSwitch,
    ShouldSwitch,
    ShouldSwitchOutcome,
    compare_select_view,
    prefer_candidate_select_view,
)
from vibe.cardano.consensus.protocol.praos_common import (
    PRAOS_CHAIN_ORDER,
    UNRESTRICTED_VRF_TIEBREAKER,
    HigherOCert,
    PraosTiebreakerView,
    RestrictedVRFTiebreaker,
    UnrestrictedVRFTiebreaker,
    VRFTiebreak,
    VRFTiebreakerFlavor,
    compare_praos,
    compare_tiebreaker_views,
)
from vibe.cardano.consensus.shelley.block import shelley_vrf_tiebreaker_flavor
from vibe.cardano.ledger.core.keys import VKey
from vibe.tools.oracle.consensus_traces import (
    OUT_DIR,
    SELECT_VIEW_TEST,
    SELECT_VIEW_TEST_SHA256,
    SPECS,
    Spec,
    coverage,
    is_pinned,
    load,
)

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROOT = Path(__file__).resolve().parents[3]
CONSENSUS = ROOT / "vendor" / "ouroboros-consensus"
PAIR_SPECS = [s for s in SPECS if s.name != "era_flavors"]


def _files(spec: Spec) -> tuple[bytes, dict[str, Any]]:
    data = (OUT_DIR / f"{spec.name}.jsonl").read_bytes()
    meta = json.loads((OUT_DIR / f"{spec.name}.meta.json").read_text())
    return data, meta


def _cases(name: str) -> list[dict[str, Any]]:
    spec = next(s for s in SPECS if s.name == name)
    return load(_files(spec)[0])


# --------------------------------------------------------------------------
# JSON form <-> vibe values
# --------------------------------------------------------------------------


def _flavor(j: dict[str, Any]) -> VRFTiebreakerFlavor:
    if j["tag"] == "UnrestrictedVRFTiebreaker":
        assert set(j) == {"tag"}
        return UNRESTRICTED_VRF_TIEBREAKER
    assert j["tag"] == "RestrictedVRFTiebreaker" and set(j) == {"tag", "max_dist"}
    return RestrictedVRFTiebreaker(max_dist=j["max_dist"])


def _flavor_j(f: VRFTiebreakerFlavor) -> dict[str, Any]:
    if isinstance(f, UnrestrictedVRFTiebreaker):
        return {"tag": "UnrestrictedVRFTiebreaker"}
    return {"tag": "RestrictedVRFTiebreaker", "max_dist": f.max_dist}


def _tv(j: dict[str, Any]) -> PraosTiebreakerView:
    assert set(j) == {"slot", "issuer", "issue_no", "vrf"}
    issuer, vrf = bytes.fromhex(j["issuer"]), bytes.fromhex(j["vrf"])
    assert len(issuer) == 32 and len(vrf) == 64
    return PraosTiebreakerView(
        ptv_slot_no=j["slot"],
        ptv_issuer=VKey(issuer),
        ptv_issue_no=j["issue_no"],
        ptv_tie_break_vrf=vrf,
    )


def _sv(j: dict[str, Any]) -> SelectView[PraosTiebreakerView]:
    assert set(j) == {"block_no", "tiebreaker"}
    return SelectView(sv_block_no=j["block_no"], sv_tiebreaker_view=_tv(j["tiebreaker"]))


def _praos_reason_j(r: object) -> dict[str, Any]:
    if isinstance(r, HigherOCert):
        c = r.comparing
        return {"tag": "HigherOCert", "ours": c.compare_to_that, "cand": c.compare_this}
    assert isinstance(r, VRFTiebreak), r
    c = r.comparing
    return {"tag": "VRFTiebreak", "ours": c.compare_to_that.hex(), "cand": c.compare_this.hex()}


def _sv_reason_j(r: object) -> dict[str, Any]:
    if isinstance(r, Longer):
        c = r.comparing
        return {"tag": "Longer", "ours": c.compare_to_that, "cand": c.compare_this}
    assert isinstance(r, SelectViewTiebreak), r
    return {"tag": "SelectViewTiebreak", "reason": _praos_reason_j(r.reason)}


def _switch_j(o: ShouldSwitchOutcome[Any], reason_j) -> dict[str, Any]:
    if isinstance(o, ShouldNotSwitch):
        return {"switch": False, "ordering": o.ordering}
    assert isinstance(o, ShouldSwitch), o
    return {"switch": True, "reason": reason_j(o.reason)}


def _vibe_answers(case: dict[str, Any]) -> dict[str, Any]:
    cfg = _flavor(case["flavor"])
    ours, cand = _sv(case["ours"]), _sv(case["cand"])
    tv_o, tv_c = ours.sv_tiebreaker_view, cand.sv_tiebreaker_view
    return {
        "flavor": _flavor_j(cfg),
        "prefer_candidate": _switch_j(
            prefer_candidate_select_view(PRAOS_CHAIN_ORDER, cfg, ours, cand), _sv_reason_j
        ),
        "compare_praos": _switch_j(compare_praos(cfg, tv_o, tv_c), _praos_reason_j),
        "compare": compare_select_view(compare_tiebreaker_views, ours, cand),
        "compare_tiebreaker": compare_tiebreaker_views(tv_o, tv_c),
    }


_ANSWERS = ("flavor", "prefer_candidate", "compare_praos", "compare", "compare_tiebreaker")


# --------------------------------------------------------------------------
# The files are what their meta says
# --------------------------------------------------------------------------


@pytest.mark.parametrize("spec", SPECS, ids=[s.name for s in SPECS])
def test_vector_file_matches_its_meta(spec: Spec) -> None:
    data, meta = _files(spec)
    assert meta["cases"] == spec.count == len(data.splitlines())
    assert meta["sha256"] == hashlib.sha256(data).hexdigest()
    assert is_pinned(meta["exporter"]["image_id"]), meta["exporter"]["image_id"]
    assert meta["exporter"]["command"] == list(spec.command)
    assert meta["haskell"]["test_module_sha256"] == SELECT_VIEW_TEST_SHA256
    assert meta["coverage"] == coverage(spec.name, load(data))
    if spec.seed0 is not None:
        cases = load(data)
        assert [c["seed"] for c in cases] == [spec.seed0 + i for i in range(spec.count)]
        assert [c["size"] for c in cases] == [1 + i % spec.sizes for i in range(spec.count)]


def test_exporter_compiles_the_vendored_select_view_test() -> None:
    """The SelectView.hs the exporter compiled is the one at the 5.5.0.0 pin."""
    path = CONSENSUS / SELECT_VIEW_TEST
    if not path.exists():
        pytest.skip("vendor/ouroboros-consensus is not checked out")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == SELECT_VIEW_TEST_SHA256


# --------------------------------------------------------------------------
# vibe agrees with Haskell on every case
# --------------------------------------------------------------------------


@pytest.mark.parametrize("spec", PAIR_SPECS, ids=[s.name for s in PAIR_SPECS])
def test_vibe_chain_order_equals_haskell(spec: Spec) -> None:
    cases = load(_files(spec)[0])
    assert len(cases) == spec.count
    bad = []
    for i, case in enumerate(cases):
        got = _vibe_answers(case)
        want = {k: case[k] for k in _ANSWERS}
        if got != want:
            bad.append((i, case.get("seed", case.get("name")), want, got))
    assert not bad, f"{len(bad)} of {len(cases)} disagree; first: {bad[0]}"


def test_vibe_flavor_per_era_equals_haskell() -> None:
    rows = _cases("era_flavors")
    assert [r["era"] for r in rows] == [
        "Shelley",
        "Allegra",
        "Mary",
        "Alonzo",
        "Babbage",
        "Conway",
        "Dijkstra",
    ]
    for row in rows:
        # Dijkstra is not a CardanoEra vibe supports (plan module 3.2); it is
        # after Conway, so isBeforeConway is False.
        before = row["era"] != "Dijkstra" and CardanoEra[row["era"].upper()] < CardanoEra.CONWAY
        assert _flavor_j(shelley_vrf_tiebreaker_flavor(before)) == row["flavor"], row


def test_haskell_chain_order_is_not_transitive_and_vibe_keeps_it() -> None:
    """The example of Praos/Common.hs:213-228, as Haskell answered it.

    a = slot 0 VRF 3, b = slot 3 VRF 2, c = slot 6 VRF 1, maxDist 5:
    preferCandidate a b and b c, but not a c, although a < c in the Ord.
    """
    named = {(c["name"], json.dumps(c["flavor"], sort_keys=True)): c for c in _cases("named")}
    restricted5 = json.dumps({"max_dist": 5, "tag": "RestrictedVRFTiebreaker"}, sort_keys=True)
    ab = named[("transitivity-a-b", restricted5)]
    bc = named[("transitivity-b-c", restricted5)]
    ac = named[("transitivity-a-c", restricted5)]
    assert ab["prefer_candidate"]["switch"] and bc["prefer_candidate"]["switch"]
    assert ac["prefer_candidate"] == {"switch": False, "ordering": 0}
    assert ac["compare"] == -1
    for case in (ab, bc, ac):
        assert _vibe_answers(case)["prefer_candidate"] == case["prefer_candidate"]
