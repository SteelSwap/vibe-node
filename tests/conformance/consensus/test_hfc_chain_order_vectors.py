"""The hard fork chain order gives Haskell's answer on every exported chain-order case.

Plan module 6.6b (``m7.6.6b-chainsel-cardano``). The vectors are the ones of
``test_chain_order_vectors.py`` (plan module 3.5): Haskell's own answers,
computed by ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4) through the
pinned ``consensus-traces`` exporter (``infra/ledger-oracle``, README.md
"Consensus traces"), for ``preferCandidate`` and ``compare`` on
``SelectView (Praos c)`` under a ``VRFTiebreakerFlavor``. No new image is
needed: this test lifts each case into the hard fork combinator and checks
that the Cardano chain order
(:mod:`vibe.cardano.consensus.hardfork.cardano.chain_sel`, over
:mod:`vibe.cardano.consensus.hardfork.combinator.protocol_chain_sel`)
answers as Haskell's ``HardForkTiebreakerView`` does:

* **Same era** (``acrossEraSelection``'s ``(Z a, Z b)`` case,
  HardFork/Combinator/Protocol/ChainSel.hs:183-186): a case whose flavor is an
  era's flavor (``Unrestricted`` for Shelley to Babbage, ``Restricted 5`` for
  Conway, the ``era_flavors`` vector; ``shelleyVRFTiebreakerFlavor``,
  Shelley/Ledger/Config.hs:86-93) is injected into that era. ``preferCandidate``
  on the hard fork ``SelectView`` with ``projectChainOrderConfig``
  (Protocol.hs:178-182) is Haskell's answer, its reason wrapped in that era
  (``liftHead``, ChainSel.hs:80-83). ``compare`` (the flavor-free ``Ord``,
  Protocol.hs:80-88) is Haskell's ``compare`` on every case.
* **Across Shelley-based eras** (``SameTiebreakerAcrossEras``,
  CanHardFork.hs:178-183): ours in era ``e1``, the candidate in ``e2``, and the
  reverse. The answer is Haskell's under the **later** era's flavor (``goOne``
  passes the later era's config, ChainSel.hs:41-44, 131-133, 203-213; the
  ``FlipArgs`` path restores the ``(ours, cand)`` order, ChainSel.hs:150,
  159-162), the reason tagged with the later era (``liftTail . liftHead``,
  ChainSel.hs:213).
* **Byron against a Shelley-based era** (``NoTiebreakerAcrossEras``,
  ChainSel.hs:144-149): ``EQ`` and ``ShouldNotSwitch EQ`` on equal block
  numbers in both orders; otherwise the ``SelectView`` rule (the longer wins,
  Abstract.hs:376-385).

Every case of every file runs and the counts are asserted, so a truncated
file fails.
"""

from __future__ import annotations

import json
from itertools import combinations
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano import chain_sel as cs
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator.protocol_chain_sel import (
    HardForkTiebreakerView,
    OneEraReasonForSwitch,
)
from vibe.cardano.consensus.protocol.abstract import (
    Longer,
    SelectView,
    SelectViewTiebreak,
    ShouldNotSwitch,
    ShouldSwitch,
    ShouldSwitchOutcome,
)
from vibe.cardano.consensus.protocol.pbft import PBftTiebreakerView
from vibe.cardano.consensus.protocol.praos_common import (
    HigherOCert,
    PraosTiebreakerView,
    VRFTiebreak,
)
from vibe.cardano.ledger.core.keys import VKey
from vibe.tools.oracle.consensus_traces import OUT_DIR, SPECS, load

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

PAIR_SPECS = [s for s in SPECS if s.name != "era_flavors"]
SHELLEY_BASED = [CardanoEra(e) for e in range(CardanoEra.SHELLEY, CardanoEra.CONWAY + 1)]
UNRESTRICTED = {"tag": "UnrestrictedVRFTiebreaker"}
RESTRICTED_5 = {"tag": "RestrictedVRFTiebreaker", "max_dist": 5}

#: Cases per flavor over all five pair files (named, any, equal block number,
#: equal issuer and slot, equal slot), counted from the pinned files.
UNRESTRICTED_CASES = 36 + 199 + 390 + 149 + 228
RESTRICTED_5_CASES = 36 + 20 + 39 + 10 + 19


def _all_cases() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for spec in PAIR_SPECS:
        cases = load((OUT_DIR / f"{spec.name}.jsonl").read_bytes())
        assert len(cases) == spec.count, spec.name
        out.extend(cases)
    return out


CASES = _all_cases()


def _flavor_of(era: CardanoEra) -> dict[str, Any]:
    """The ``era_flavors`` vector row of ``era`` (Haskell's ``shelleyVRFTiebreakerFlavor``)."""
    rows = load((OUT_DIR / "era_flavors.jsonl").read_bytes())
    row = next(r for r in rows if r["era"] == era.name.capitalize())
    return row["flavor"]  # type: ignore[no-any-return]


def _of_flavor(flavor: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in CASES if c["flavor"] == flavor]


def _tv(j: dict[str, Any]) -> PraosTiebreakerView:
    return PraosTiebreakerView(
        ptv_slot_no=j["slot"],
        ptv_issuer=VKey(bytes.fromhex(j["issuer"])),
        ptv_issue_no=j["issue_no"],
        ptv_tie_break_vrf=bytes.fromhex(j["vrf"]),
    )


def _hf_sv(era: int, j: dict[str, Any]) -> SelectView[HardForkTiebreakerView]:
    return SelectView(j["block_no"], HardForkTiebreakerView(era, _tv(j["tiebreaker"])))


def _praos_reason_j(r: object) -> dict[str, Any]:
    if isinstance(r, HigherOCert):
        c = r.comparing
        return {"tag": "HigherOCert", "ours": c.compare_to_that, "cand": c.compare_this}
    assert isinstance(r, VRFTiebreak), r
    c = r.comparing
    return {"tag": "VRFTiebreak", "ours": c.compare_to_that.hex(), "cand": c.compare_this.hex()}


def _hf_prefer_j(o: ShouldSwitchOutcome[Any], era: int) -> dict[str, Any]:
    """The vibe answer in the vectors' JSON form; a tiebreak reason must be tagged ``era``."""
    if isinstance(o, ShouldNotSwitch):
        return {"switch": False, "ordering": o.ordering}
    assert isinstance(o, ShouldSwitch), o
    r = o.reason
    if isinstance(r, Longer):
        c = r.comparing
        return {
            "switch": True,
            "reason": {"tag": "Longer", "ours": c.compare_to_that, "cand": c.compare_this},
        }
    assert isinstance(r, SelectViewTiebreak), r
    one = r.reason
    assert isinstance(one, OneEraReasonForSwitch), one
    assert one.era_index == era, (one.era_index, era)
    return {
        "switch": True,
        "reason": {"tag": "SelectViewTiebreak", "reason": _praos_reason_j(one.reason)},
    }


PER_ERA_CFG = cs.project_chain_order_config(None)


# --------------------------------------------------------------------------
# The vectors and the era flavors
# --------------------------------------------------------------------------


def test_case_counts_per_flavor() -> None:
    assert len(_of_flavor(UNRESTRICTED)) == UNRESTRICTED_CASES
    assert len(_of_flavor(RESTRICTED_5)) == RESTRICTED_5_CASES


def test_project_chain_order_config_is_the_era_flavors() -> None:
    """``projectChainOrderConfig`` (Protocol.hs:178-182): per era the Haskell flavor; Byron ``()``."""
    per_era = PER_ERA_CFG.per_era
    assert len(per_era) == CardanoEra.CONWAY + 1
    assert per_era[CardanoEra.BYRON] is None
    from vibe.cardano.consensus.shelley.block import shelley_vrf_tiebreaker_flavor

    for era in SHELLEY_BASED:
        want = _flavor_of(era)
        got = per_era[era]
        assert got == shelley_vrf_tiebreaker_flavor(era < CardanoEra.CONWAY)
        if want == UNRESTRICTED:
            assert type(got).__name__ == "UnrestrictedVRFTiebreaker"
        else:
            assert want == RESTRICTED_5 and got.max_dist == 5  # type: ignore[union-attr]


# --------------------------------------------------------------------------
# Same era: (Z a, Z b)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("era", SHELLEY_BASED, ids=[e.name for e in SHELLEY_BASED])
def test_same_era_prefer_candidate_equals_haskell(era: CardanoEra) -> None:
    cases = _of_flavor(_flavor_of(era))
    assert len(cases) in (UNRESTRICTED_CASES, RESTRICTED_5_CASES)
    bad = []
    for case in cases:
        ours, cand = _hf_sv(era, case["ours"]), _hf_sv(era, case["cand"])
        got = _hf_prefer_j(cs.prefer_candidate(PER_ERA_CFG, ours, cand), era)
        if got != case["prefer_candidate"]:
            bad.append((case.get("seed", case.get("name")), case["prefer_candidate"], got))
    assert not bad, f"{len(bad)} of {len(cases)} disagree; first: {bad[0]}"


@pytest.mark.parametrize("era", SHELLEY_BASED, ids=[e.name for e in SHELLEY_BASED])
def test_same_era_compare_equals_haskell(era: CardanoEra) -> None:
    """The ``Ord`` is flavor-free (``hpure Proxy``, Protocol.hs:80-88): every case."""
    bad = []
    for case in CASES:
        ours, cand = _hf_sv(era, case["ours"]), _hf_sv(era, case["cand"])
        got = cs.compare_select_views(ours, cand)
        if got != case["compare"]:
            bad.append((case.get("seed", case.get("name")), case["compare"], got))
    assert not bad, f"{len(bad)} of {len(CASES)} disagree; first: {bad[0]}"


# --------------------------------------------------------------------------
# Across Shelley-based eras: SameTiebreakerAcrossEras, the later era's config
# --------------------------------------------------------------------------

ERA_PAIRS = list(combinations(SHELLEY_BASED, 2))


@pytest.mark.parametrize("pair", ERA_PAIRS, ids=[f"{a.name}-{b.name}" for a, b in ERA_PAIRS])
def test_across_eras_uses_the_later_eras_config(pair: tuple[CardanoEra, CardanoEra]) -> None:
    """Ours in ``e1`` and the candidate in ``e2`` (``KeepArgs``), then the reverse
    (``FlipArgs``): Haskell's answer under ``e2``'s flavor, the reason tagged ``e2``.
    """
    e1, e2 = pair
    cases = _of_flavor(_flavor_of(e2))
    bad = []
    for case in cases:
        want = case["prefer_candidate"]
        keep = cs.prefer_candidate(PER_ERA_CFG, _hf_sv(e1, case["ours"]), _hf_sv(e2, case["cand"]))
        flip = cs.prefer_candidate(PER_ERA_CFG, _hf_sv(e2, case["ours"]), _hf_sv(e1, case["cand"]))
        for mode, got in (("keep", keep), ("flip", flip)):
            got_j = _hf_prefer_j(got, e2)
            if got_j != want:
                bad.append((mode, case.get("seed", case.get("name")), want, got_j))
        for a, b in ((e1, e2), (e2, e1)):
            c = cs.compare_select_views(_hf_sv(a, case["ours"]), _hf_sv(b, case["cand"]))
            if c != case["compare"]:
                bad.append(("compare", case.get("seed", case.get("name")), case["compare"], c))
    assert not bad, f"{len(bad)} disagree; first: {bad[0]}"


def test_babbage_conway_restricted_cases_differ_from_the_earlier_config() -> None:
    """The later-era rule is observable: some Restricted-5 cases switch under Babbage's
    unrestricted flavor but not under Conway's, so using the earlier era's config fails
    the test above.
    """
    unrestricted_cases = {
        json.dumps((c["ours"], c["cand"]), sort_keys=True): c for c in _of_flavor(UNRESTRICTED)
    }
    differ = 0
    for case in _of_flavor(RESTRICTED_5):
        other = unrestricted_cases.get(json.dumps((case["ours"], case["cand"]), sort_keys=True))
        if other is not None and other["prefer_candidate"] != case["prefer_candidate"]:
            differ += 1
    assert differ > 0


# --------------------------------------------------------------------------
# Byron against a Shelley-based era: NoTiebreakerAcrossEras
# --------------------------------------------------------------------------


def _byron_sv(bno: int, is_ebb: bool) -> SelectView[HardForkTiebreakerView]:
    return SelectView(bno, HardForkTiebreakerView(CardanoEra.BYRON, PBftTiebreakerView(is_ebb)))


@pytest.mark.parametrize("era", SHELLEY_BASED, ids=[e.name for e in SHELLEY_BASED])
@pytest.mark.parametrize("is_ebb", [False, True])
def test_byron_against_a_shelley_era(era: CardanoEra, is_ebb: bool) -> None:
    """``NoTiebreakerAcrossEras``: ``EQ`` / ``ShouldNotSwitch EQ`` (ChainSel.hs:144-149) on
    equal block numbers, in both orders; a different block number is decided by length.
    """
    for case in CASES[:50]:
        sh = case["ours"]
        bno = sh["block_no"]
        shelley = _hf_sv(era, sh)
        byron = _byron_sv(bno, is_ebb)
        assert cs.compare_select_views(byron, shelley) == 0
        assert cs.compare_select_views(shelley, byron) == 0
        assert cs.prefer_candidate(PER_ERA_CFG, byron, shelley) == ShouldNotSwitch(0)
        assert cs.prefer_candidate(PER_ERA_CFG, shelley, byron) == ShouldNotSwitch(0)
        longer = _byron_sv(bno + 1, is_ebb)
        assert cs.compare_select_views(longer, shelley) == 1
        assert cs.compare_select_views(shelley, longer) == -1
        got = cs.prefer_candidate(PER_ERA_CFG, shelley, longer)
        assert isinstance(got, ShouldSwitch) and isinstance(got.reason, Longer)
        assert got.reason.comparing.compare_to_that == bno
        assert got.reason.comparing.compare_this == bno + 1
        assert cs.prefer_candidate(PER_ERA_CFG, longer, shelley) == ShouldNotSwitch(1)


def test_byron_same_era_is_the_simple_chain_order() -> None:
    """Within Byron: ``SimpleChainOrder PBftTiebreakerView`` (PBFT.hs:149, Abstract.hs:296-307):
    the EBB is the longer chain at equal block numbers, with reason ``()`` tagged Byron.
    """
    ebb, regular = _byron_sv(7, True), _byron_sv(7, False)
    got = cs.prefer_candidate(PER_ERA_CFG, regular, ebb)
    assert got == ShouldSwitch(SelectViewTiebreak(OneEraReasonForSwitch(CardanoEra.BYRON, ())))
    assert cs.prefer_candidate(PER_ERA_CFG, ebb, regular) == ShouldNotSwitch(1)
    assert cs.prefer_candidate(PER_ERA_CFG, ebb, ebb) == ShouldNotSwitch(0)
    assert cs.compare_select_views(regular, ebb) == -1
    assert cs.compare_select_views(ebb, regular) == 1
