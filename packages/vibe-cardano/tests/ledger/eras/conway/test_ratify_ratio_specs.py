"""Transcription of the conway testlib's ratification property specs (M7.4.17).

Sources (cardano-ledger 8af7a3a9, ``eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/``):

* ``CommitteeRatifySpec.hs``: ``acceptedRatioProp`` :53-77, ``acceptedProp`` :79-91,
  ``allYesProp`` :93-100, ``allNoProp`` :102-109, ``allAbstainProp`` :111-118,
  ``expiredAndResignedMembersProp`` :120-180, generators :182-376;
* ``DRepRatifySpec.hs``: ``correctThresholdsProp`` :59-77, ``acceptedRatioProp`` :79-157,
  ``allAbstainProp`` :159-167, ``noConfidenceProp`` :169-177, ``noVotesProp`` :179-185,
  ``allYesProp`` :187-197, ``noStakeProp`` :199-211, generators :213-311;
* ``SPORatifySpec.hs``: ``acceptedRatioProp`` :58-97, ``noStakeProp`` :99-107,
  ``allAbstainProp`` :109-127, ``noVotesProp`` :129-143, ``allYesProp`` :145-162,
  ``noConfidenceProp`` :164-179, generators :196-307.

QuickCheck's ``forAll`` is Hypothesis' ``@given``, derandomized with no database; the
``Arbitrary`` instances are the strategies in ``_gov``.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.ledger.core.base_types import UnitInterval, unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.state.cert_state import (
    CommitteeHotCredential,
    CommitteeMemberResigned,
    CommitteeState,
)
from vibe.cardano.ledger.eras.conway.governance.enact import VotingStakePoolDistr
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    HardForkInitiation,
    InfoAction,
    NoConfidence,
    UpdateCommittee,
    Vote,
)
from vibe.cardano.ledger.eras.conway.governance.thresholds import (
    pparams_update_threshold,
    voting_drep_threshold,
    voting_stake_pool_threshold,
)
from vibe.cardano.ledger.eras.conway.pparams import DRepVotingThresholds, PParamsUpdate
from vibe.cardano.ledger.eras.conway.rules.ratify import (
    committee_accepted,
    committee_accepted_ratio,
    drep_accepted,
    drep_accepted_ratio,
    spo_accepted,
    spo_accepted_ratio,
)
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.tx_cert import DRepAlwaysAbstain, DRepAlwaysNoConfidence

from ..shelley._boundary import params, pool_state, vrf
from . import _ratify as g

pytestmark = pytest.mark.unit

PROPS = settings(max_examples=100, deadline=None, derandomize=True, database=None)


#: ``genPctsOf100``: ``n`` integers in [0, 100] normalised by their sum (a zero sum is
#: ``0 % 0`` in Haskell, an error; QuickCheck never hits it in practice, Hypothesis
#: might, so at least one is positive).
def pcts(n: int) -> st.SearchStrategy[tuple[Fraction, ...]]:
    return (
        st.lists(st.integers(0, 100), min_size=n, max_size=n)
        .filter(lambda xs: sum(xs) > 0)
        .map(lambda xs: tuple(Fraction(x, sum(xs)) for x in xs))
    )


def _ratio_or_zero(a: int, b: int) -> Fraction:
    return Fraction(0) if b == 0 else Fraction(a, b)


# ---------------------------------------------------------------------------
# CommitteeRatifySpec
# ---------------------------------------------------------------------------


def _split_round(ratios: tuple[Fraction, ...], items: list[Any]) -> list[list[Any]]:
    """``splitByPct`` of CommitteeRatifySpec (``round``, banker's like Haskell's)."""
    out = []
    rest = list(items)
    for r in ratios:
        k = round(r * len(items))  # Python's round is round-half-even, as Haskell's
        out.append(rest[:k])
        rest = rest[k:]
    out.append(rest)
    return out


@st.composite
def committee_test_data(draw: Any, ratios: tuple[Fraction, Fraction, Fraction]) -> dict[str, Any]:
    """``genTestData`` (CommitteeRatifySpec.hs:225-233)."""
    colds = draw(st.lists(g.credentials(2), min_size=1, max_size=12, unique=True))
    # ``arbitrary`` 28-byte hashes never collide; Hypothesis' small integers would, so
    # the hot keys are drawn distinct and only ``overwriteWithDuplicate`` repeats one.
    hot_keys = draw(
        st.lists(g.credentials(3), min_size=len(colds), max_size=len(colds), unique=True)
    )
    hots = dict(zip(colds, hot_keys, strict=True))
    # ``overwriteWithDuplicate`` one time in ten (:296-314)
    if len(colds) >= 2 and draw(st.integers(0, 9)) == 0:
        src = draw(st.sampled_from(colds))
        dst = draw(st.sampled_from(colds))
        hots[dst] = hots[src]
    cs = CommitteeState({c: CommitteeHotCredential(h) for c, h in hots.items()})
    members = {c: draw(st.integers(1_000, 2**63)) for c in colds}
    # ``distributeVotes`` (:316-356): split the distinct hot keys, then add the
    # duplicates back to every category holding all of them
    hot_list = [hots[c] for c in sorted(colds, key=g.cred_key)]
    distinct = sorted(set(hot_list), key=g.cred_key)
    # ``Set.fromList (hotCreds \\ Set.toList hotCredsSet)``: each duplicated key once
    dups = [h for h in distinct if hot_list.count(h) > 1]
    dup_list = list(dups)
    cats = _split_round(ratios, distinct)

    def add_dups(s: list[Any]) -> list[Any]:
        return s + dup_list if set(dups) <= set(s) else s

    yes, no, abstain, not_voted = (add_dups(c) for c in cats)
    return {
        "members": members,
        "cs": cs,
        "yes": yes,
        "no": no,
        "abstain": abstain,
        "not_voted": not_voted,
    }


def _total_votes(td: dict[str, Any]) -> dict[Any, Vote]:
    # ``Map.unions [yes, no, abstain]``: left-biased
    out: dict[Any, Vote] = {}
    for k, v in (("abstain", Vote.ABSTAIN), ("no", Vote.VOTE_NO), ("yes", Vote.VOTE_YES)):
        out.update(dict.fromkeys(td[k], v))
    return out


@PROPS
@given(st.data())
def test_committee_accepted_ratio_for_arbitrary_ratios(data: Any) -> None:
    """``acceptedRatioProp`` (CommitteeRatifySpec.hs:53-77)."""
    ratios = data.draw(pcts(4))[:3]
    td = data.draw(committee_test_data(ratios))
    ratio = committee_accepted_ratio(td["members"], _total_votes(td), td["cs"], 0)
    y, n, a, nv = (len(td[k]) for k in ("yes", "no", "abstain", "not_voted"))
    assert ratio == _ratio_or_zero(y, y + n + nv)
    assert ratio == _ratio_or_zero(y, len(td["members"]) - a)


@pytest.mark.parametrize(
    ("ratios", "expected"),
    [
        ((Fraction(1), Fraction(0), Fraction(0)), Fraction(1)),  # allYesProp :93-100
        ((Fraction(0), Fraction(1), Fraction(0)), Fraction(0)),  # allNoProp :102-109
        ((Fraction(0), Fraction(0), Fraction(1)), Fraction(0)),  # allAbstainProp :111-118
    ],
    ids=["all-yes", "all-no", "all-abstain"],
)
@PROPS
@given(data=st.data())
def test_committee_unanimous_ratios(ratios: Any, expected: Fraction, data: Any) -> None:
    td = data.draw(committee_test_data(ratios))
    assert committee_accepted_ratio(td["members"], _total_votes(td), td["cs"], 0) == expected


def _update_pct(
    td: dict[str, Any], pct: Fraction, creds: list[Any], action: Any
) -> tuple[dict[str, Any], int]:
    """``updatePctOfCommittee`` (CommitteeRatifySpec.hs:182-201)."""
    cset = sorted(set(creds), key=g.cred_key)
    affected = set(cset[: max(0, math.floor(pct * len(creds)))])
    remaining = sum(1 for c in creds if c not in affected)
    return action(affected, td), remaining


def _resign(hots: set[Any], td: dict[str, Any]) -> dict[str, Any]:
    """``resignMembers`` (:235-251)."""
    creds = {
        k: (
            CommitteeMemberResigned(None)
            if isinstance(v, CommitteeHotCredential) and v.hot_credential in hots
            else v
        )
        for k, v in td["cs"].cs_committee_creds.items()
    }
    return {**td, "cs": CommitteeState(creds)}


def _expire(epoch: int) -> Any:
    """``expireMembers`` (:253-266)."""

    def go(hots: set[Any], td: dict[str, Any]) -> dict[str, Any]:
        creds = td["cs"].cs_committee_creds

        def expire(ck: Any) -> bool:
            a = creds.get(ck)
            return isinstance(a, CommitteeHotCredential) and a.hot_credential in hots

        members = {ck: (epoch if expire(ck) else e) for ck, e in td["members"].items()}
        return {**td, "members": members}

    return go


@PROPS
@given(st.data())
def test_committee_expired_and_resigned_members_are_not_counted(data: Any) -> None:
    """``expiredAndResignedMembersProp`` (CommitteeRatifySpec.hs:120-180)."""
    ratios = data.draw(pcts(4))[:3]
    td = data.draw(committee_test_data(ratios))
    epoch = data.draw(st.integers(100, 1_000))
    expired = data.draw(st.integers(0, 99))

    def gen(td: dict[str, Any], creds: list[Any]) -> tuple[dict[str, Any], int]:
        pct = Fraction(data.draw(st.integers(-50, 150)), 100)  # ``arbitrary @Rational``
        kind = data.draw(st.sampled_from(["expire"] * 4 + ["resign"] * 4 + ["both"] * 2))
        if kind == "expire":
            return _update_pct(td, pct, creds, _expire(expired))
        if kind == "resign":
            return _update_pct(td, pct, creds, _resign)
        return _update_pct(td, pct, creds, lambda h, t: _resign(h, _expire(expired)(h, t)))

    td1, rem_yes = gen(td, td["yes"])
    td2, rem_no = gen(td1, td["no"])
    td3, _ = gen(td2, td["abstain"])
    td4, rem_nv = gen(td3, td["not_voted"])
    ratio = committee_accepted_ratio(td4["members"], _total_votes(td), td4["cs"], epoch)
    assert ratio == _ratio_or_zero(rem_yes, rem_yes + rem_no + rem_nv)


@PROPS
@given(g.ratify_envs, g.ratify_states, g.gov_action_states)
def test_only_no_confidence_or_update_committee_pass_without_a_committee(
    env: Any, rs: Any, gas: Any
) -> None:
    """``acceptedProp`` (CommitteeRatifySpec.hs:79-91)."""
    import dataclasses

    rs0 = dataclasses.replace(
        rs, rs_enact_state=dataclasses.replace(rs.rs_enact_state, ens_committee=None)
    )
    action = gas.gas_proposal_procedure.gov_action
    assert committee_accepted(env, rs0, gas) == isinstance(action, (NoConfidence, UpdateCommittee))


# ---------------------------------------------------------------------------
# DRepRatifySpec
# ---------------------------------------------------------------------------


@PROPS
@given(st.builds(DRepVotingThresholds, *[g.unit_intervals] * 10), g.pparams_updates)
def test_pparams_update_threshold_always_selects_a_threshold(
    t: DRepVotingThresholds, ppu: PParamsUpdate
) -> None:
    """``correctThresholdsProp`` (DRepRatifySpec.hs:59-77)."""
    groups = {
        t.dvt_p_p_network_group,
        t.dvt_p_p_economic_group,
        t.dvt_p_p_technical_group,
        t.dvt_p_p_gov_group,
    }
    if ppu != PParamsUpdate():
        assert pparams_update_threshold(t, ppu) in groups
    assert pparams_update_threshold(t, PParamsUpdate()) == UnitInterval.min_bound()


def _split_ceil(ratios: tuple[Fraction, ...], items: list[Any]) -> list[list[Any]]:
    """``splitByPct`` of the DRep and SPO specs (``ceiling``)."""
    out = []
    rest = list(items)
    for r in ratios:
        k = math.ceil(r * len(items))
        out.append(rest[:k])
        rest = rest[k:]
    out.append(rest)
    return out


@st.composite
def drep_test_data(draw: Any, ratios: tuple[Fraction, ...]) -> dict[str, Any]:
    """``genTestData`` (DRepRatifySpec.hs:245-297): one lovelace per credential DRep."""
    yes, no, abstain, always_abstain, no_confidence = ratios
    creds = draw(st.lists(g.credentials(4), max_size=20, unique=True))
    size = len(creds)
    aa = math.ceil(always_abstain * size)
    nc = math.ceil(no_confidence * size)
    distr: dict[Any, int] = {g.drep_of(c): 1 for c in creds}
    distr[DRepAlwaysAbstain()] = aa
    distr[DRepAlwaysNoConfidence()] = nc
    dy, dn, da, rest = _split_ceil((yes, no, abstain), creds)
    # ``Map.union`` of yes, no, abstain: left-biased
    votes: dict[Any, Vote] = {}
    for group, v in ((da, Vote.ABSTAIN), (dn, Vote.VOTE_NO), (dy, Vote.VOTE_YES)):
        votes.update(dict.fromkeys(group, v))
    return {
        "creds": list(dict.fromkeys(creds)),
        "distr": distr,
        "votes": votes,
        "total": sum(distr.values()),
        "yes": len(dy),
        "no": len(dn),
        "abstain": len(da),
        "always_abstain": aa,
        "no_confidence": nc,
        "not_voted": len(rest),
    }


def _active(creds: list[Any], expiry: int) -> dict[Any, DRepState]:
    return {c: DRepState(expiry, None, CompactCoin(0), frozenset()) for c in creds}


def _drep_env(distr: dict[Any, int], dstate: dict[Any, Any], epoch: int = 0) -> Any:
    return g.ratify_env(epoch=epoch, drep_distr=distr, drep_state=dstate)


@PROPS
@given(st.data())
def test_drep_accepted_ratio_for_arbitrary_ratios(data: Any) -> None:
    """``acceptedRatioProp`` (DRepRatifySpec.hs:79-157).

    The credentials are drawn distinct (Haskell's ``listOf arbitrary`` repeats one with
    negligible probability; the spec's own counts assume it does not).
    """
    ratios = data.draw(pcts(6))[:5]
    td = data.draw(drep_test_data(ratios))
    env = _drep_env(td["distr"], _active(td["creds"], 100))
    actual = drep_accepted_ratio(env, td["votes"], InfoAction())
    denom = td["total"] - td["abstain"] - td["always_abstain"]
    expected = Fraction(0) if denom == 0 else Fraction(td["yes"], denom)
    assert actual == expected
    rephrased = td["yes"] + td["no"] + td["not_voted"] + td["no_confidence"]
    assert actual == (Fraction(0) if rephrased == 0 else Fraction(td["yes"], rephrased))
    nc = drep_accepted_ratio(env, td["votes"], NoConfidence(None))
    assert nc == (Fraction(0) if denom == 0 else Fraction(td["yes"] + td["no_confidence"], denom))
    # every DRep expired (9 < 10)
    all_expired = _drep_env(td["distr"], _active(td["creds"], 9), epoch=10)
    assert drep_accepted_ratio(all_expired, td["votes"], InfoAction()) == 0
    # expire half: the same as if only the active ones existed. ``Map.keys distr`` puts
    # the credential DReps first (constructor order), then the two predefined ones,
    # which ``DRepCredential cred <- ...`` drops.
    keys = sorted(td["creds"], key=g.cred_key)
    half = len(td["distr"]) // 2
    active, expired = keys[:half], keys[half:]
    some = _drep_env(td["distr"], {**_active(active, 10), **_active(expired, 3)}, epoch=5)
    more_votes = {**dict.fromkeys(expired, Vote.VOTE_YES), **td["votes"]}
    only_active = _drep_env(td["distr"], _active(active, 10), epoch=5)
    assert drep_accepted_ratio(some, more_votes, InfoAction()) == drep_accepted_ratio(
        only_active, td["votes"], InfoAction()
    )


@pytest.mark.parametrize(
    ("ratios", "kind"),
    [
        ((Fraction(0), Fraction(0), Fraction(1, 2), Fraction(1, 2), Fraction(0)), "zero"),
        ((Fraction(0), Fraction(0), Fraction(0), Fraction(0), Fraction(1)), "zero"),
        ((Fraction(0),) * 5, "zero"),
        ((Fraction(1), Fraction(0), Fraction(0), Fraction(0), Fraction(0)), "one"),
    ],
    ids=["all-abstain", "all-no-confidence", "no-votes", "all-yes"],
)
@PROPS
@given(data=st.data())
def test_drep_unanimous_ratios(ratios: Any, kind: str, data: Any) -> None:
    """``allAbstainProp`` :159-167, ``noConfidenceProp`` :169-177, ``noVotesProp``
    :179-185, ``allYesProp`` :187-197 (``activeDRepAcceptedRatio`` :213-220).
    """
    td = data.draw(drep_test_data(ratios))
    env = _drep_env(td["distr"], _active(td["creds"], 100))
    ratio = drep_accepted_ratio(env, td["votes"], InfoAction())
    if kind == "one" and td["total"] != 0:
        assert ratio == 1
    else:
        assert ratio == 0


@PROPS
@given(g.ratify_envs, g.ratify_states, g.gov_action_states)
def test_drep_no_stake_accepts_iff_threshold_is_zero(env: Any, rs: Any, gas: Any) -> None:
    """``noStakeProp`` (DRepRatifySpec.hs:199-211)."""
    import dataclasses

    env0 = dataclasses.replace(env, re_drep_distr={})
    action = gas.gas_proposal_procedure.gov_action
    assert drep_accepted(env0, rs, gas) == (
        voting_drep_threshold(rs, action) == UnitInterval.min_bound()
    )


# ---------------------------------------------------------------------------
# SPORatifySpec
# ---------------------------------------------------------------------------


@st.composite
def spo_test_data(draw: Any, ratios: tuple[Fraction, ...]) -> dict[str, Any]:
    """``genTestData`` (SPORatifySpec.hs:206-286): one lovelace of stake per pool."""
    n = draw(st.integers(1, 20))
    pools = [
        g.pool_id(i)
        for i in draw(st.lists(st.integers(0, 10_000), min_size=n, max_size=n, unique=True))
    ]
    py, pn, pa, paa, pnc, rest = _split_ceil(ratios, pools)
    voting = py + pn + pa + paa + pnc
    distr = VotingStakePoolDistr({p: CompactCoin(1) for p in voting}, unsafe_non_zero(Coin(n)))
    stake_pools = {}
    accounts = {}
    for i, p in enumerate(voting):
        acct = g.kcred(i, tag=8)
        stake_pools[p] = pool_state(params(p, vrf(i % 250), acct), 0, ())
        if p in paa:
            accounts[acct] = ConwayAccountState(
                CompactCoin(0), CompactCoin(0), None, DRepAlwaysAbstain()
            )
        elif p in pnc:
            accounts[acct] = ConwayAccountState(
                CompactCoin(0), CompactCoin(0), None, DRepAlwaysNoConfidence()
            )
    votes = {
        **dict.fromkeys(pa, Vote.ABSTAIN),
        **dict.fromkeys(pn, Vote.VOTE_NO),
        **dict.fromkeys(py, Vote.VOTE_YES),
    }
    return {
        "distr": distr,
        "votes": votes,
        "total": n,
        "yes": len(py),
        "abstain": len(pa),
        "always_abstain": len(paa),
        "no_confidence": len(pnc),
        "stake_pools": stake_pools,
        "accounts": accounts,
    }


def _with(env: Any, **kw: Any) -> Any:
    import dataclasses

    return dataclasses.replace(env, **kw)


def _gas_votes(gas: Any, votes: dict[Any, Vote]) -> Any:
    import dataclasses

    return dataclasses.replace(gas, gas_stake_pool_votes=votes)


@PROPS
@given(g.ratify_envs, g.ratify_states, g.gov_action_states, st.data())
def test_spo_accepted_ratio_for_arbitrary_ratios(env: Any, rs: Any, gas: Any, data: Any) -> None:
    """``acceptedRatioProp`` (SPORatifySpec.hs:58-97)."""
    from vibe.cardano.ledger.eras.conway.era import hardfork_conway_bootstrap_phase

    ratios = data.draw(pcts(6))[:5]
    td = data.draw(spo_test_data(ratios))
    pv = rs.rs_enact_state.ens_cur_pparams.cpp_protocol_version
    env1 = _with(
        env,
        re_voting_stake_pool_distr=td["distr"],
        re_accounts=td["accounts"],
        re_stake_pools=td["stake_pools"],
    )
    actual = spo_accepted_ratio(env1, _gas_votes(gas, td["votes"]), pv)
    total, y, a, aa, nc = (
        td[k] for k in ("total", "yes", "abstain", "always_abstain", "no_confidence")
    )
    action = gas.gas_proposal_procedure.gov_action
    if total == a + aa:
        expected = Fraction(0)
    elif isinstance(action, HardForkInitiation):
        expected = Fraction(y, total - a)
    elif hardfork_conway_bootstrap_phase(pv):
        expected = Fraction(y, total - a - aa - nc) if total - a - aa - nc else Fraction(0)
    elif isinstance(action, NoConfidence):
        expected = Fraction(y + nc, total - a - aa)
    else:
        expected = Fraction(y, total - a - aa)
    assert actual == expected


@PROPS
@given(g.ratify_envs, g.ratify_states, g.gov_action_states)
def test_spo_no_stake_accepts_iff_threshold_is_zero(env: Any, rs: Any, gas: Any) -> None:
    """``noStakeProp`` (SPORatifySpec.hs:99-107)."""
    env0 = _with(
        env, re_voting_stake_pool_distr=VotingStakePoolDistr({}, unsafe_non_zero(Coin(100)))
    )
    action = gas.gas_proposal_procedure.gov_action
    assert spo_accepted(env0, rs, gas) == (
        voting_stake_pool_threshold(rs, action) == UnitInterval.min_bound()
    )


@pytest.mark.parametrize(
    ("ratios", "with_defaults", "expected"),
    [
        ((Fraction(0), Fraction(0), Fraction(1, 2), Fraction(1, 2), Fraction(0)), True, 0),
        ((Fraction(0),) * 5, False, 0),
        ((Fraction(1), Fraction(0), Fraction(0), Fraction(0), Fraction(0)), False, 1),
        ((Fraction(0), Fraction(0), Fraction(0), Fraction(0), Fraction(1)), False, 0),
    ],
    ids=["all-abstain", "no-votes", "all-yes", "all-no-confidence"],
)
@PROPS
@given(env=g.ratify_envs, rs=g.ratify_states, gas=g.gov_action_states, data=st.data())
def test_spo_unanimous_ratios(
    ratios: Any, with_defaults: bool, expected: int, env: Any, rs: Any, gas: Any, data: Any
) -> None:
    """``allAbstainProp`` :109-127, ``noVotesProp`` :129-143, ``allYesProp`` :145-162,
    ``noConfidenceProp`` :164-179. Only ``allAbstainProp`` installs the generated
    accounts and pools; the others keep the arbitrary environment's.
    """
    td = data.draw(spo_test_data(ratios))
    pv = rs.rs_enact_state.ens_cur_pparams.cpp_protocol_version
    kw: dict[str, Any] = {"re_voting_stake_pool_distr": td["distr"]}
    if with_defaults:
        kw |= {"re_accounts": td["accounts"], "re_stake_pools": td["stake_pools"]}
    ratio = spo_accepted_ratio(_with(env, **kw), _gas_votes(gas, td["votes"]), pv)
    assert ratio == expected
