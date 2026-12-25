"""Transcription of the Conway Imp ``GovSpec`` (M7.4.12): the GOV rule's verdicts.

Source: cardano-ledger 8af7a3a9
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/GovSpec.hs (``GovSpec.hs``),
with the version helpers of eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/ImpTest.hs
(``minorFollow`` :2451-2453, ``majorFollow`` :2455-2458, ``genCantFollow`` :2460-2488,
``genCantFollowCurrent`` :2491-2505). Each case runs at protocol versions 9, 10 and 11
(the Imp tests run the Conway spec at every version of the era); ``whenPostBootstrap``
cases skip PV 9, and ``submitBootstrapAwareFailingProposal`` cases check the PV 9 and
the post-bootstrap failures separately.

The Imp tests build their state through whole transactions; here the state those
transactions leave is written directly (:class:`_gov.World`) and only GOV runs, on the
typed proposals and votes (decoding them is M7.1.9's, LEDGER is M7.4.21's).

Not transcribed (the property is another rule's), with the owner:

* "Subtrees are pruned when proposals expire" (GovSpec.hs:262-297): the pruning is
  EPOCH's (``proposalsApplyEnactment``, M7.4.17); the GOV half (the trees the
  submissions build) is transcribed below.
* "... over multiple rounds" (:298-473), "Subtrees are pruned when competing proposals
  are enacted" (:474-510) and its multi-round and expiry variants (:511-687), "Votes
  from subsequent epochs are considered for ratification" (:688-704), "CC cannot ratify
  if below threshold" (:835-885): ratification and enactment (M7.4.17).
* "Unknown CostModels / Are accepted" (:68-88): the enactment is M7.4.17's; the GOV
  half (proposal and votes accepted) is transcribed.
"""

from __future__ import annotations

import dataclasses
import random

import pytest

from vibe.cardano.ledger.core.base_types import EpochInterval, Mismatch, Network, ProtVer
from vibe.cardano.ledger.core.coin import Coin, CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.plutus.cost_models import CostModels
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    CommitteeVoter,
    Constitution,
    DRepVoter,
    GovActionId,
    GovPurposeId,
    HardForkInitiation,
    InfoAction,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    StakePoolVoter,
    TreasuryWithdrawals,
    UpdateCommittee,
    Vote,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    proposals_ids,
    proposals_lookup_id,
)
from vibe.cardano.ledger.eras.conway.rules.gov import (
    ConflictingCommitteeUpdate,
    DisallowedProposalDuringBootstrap,
    DisallowedVoters,
    DisallowedVotesDuringBootstrap,
    ExpirationEpochTooSmall,
    GovActionsDoNotExist,
    InvalidGuardrailsScriptHash,
    InvalidPrevGovActionId,
    MalformedProposal,
    ProposalCantFollow,
    ProposalDepositIncorrect,
    ProposalProcedureNetworkIdMismatch,
    ProposalReturnAccountDoesNotExist,
    TreasuryWithdrawalReturnAccountsDoNotExist,
    TreasuryWithdrawalsNetworkIdMismatch,
    UnelectedCommitteeVoters,
    VotersDoNotExist,
    VotingOnExpiredGovAction,
    ZeroTreasuryWithdrawals,
)
from vibe.cardano.ledger.eras.conway.tx_cert import ConwayUnRegDRep
from vibe.cardano.ledger.eras.shelley.pparams import succ_version

from ._gov import ANCHOR, DEPOSIT, World, acct, cred, kh, ppu, script_hash, unit

pytestmark = pytest.mark.unit

PVS = (9, 10, 11)
POST = (10, 11)


def _min_fee_update(prev: GovPurposeId | None = None, fee: int = 500) -> ParameterChange:
    """``mkMinFeeUpdateGovAction`` / ``paramAction``: a ``txFeePerByte`` update."""
    return ParameterChange(prev, ppu(cpp_tx_fee_per_byte=CoinPerByte(CompactCoin(fee))), None)


def _bootstrap_aware(w: World, failures: list, bootstrap: list, post: list) -> None:
    """``submitBootstrapAwareFailingProposal_`` with ``FailBoth``."""
    assert failures == (bootstrap if w.bootstrap else post)


# -- unknownCostModelsSpec (GovSpec.hs:63-88) ----------------------------------------------


@pytest.mark.parametrize("pv", PVS)
def test_unknown_cost_models_are_accepted(pv: int) -> None:
    """GovSpec.hs:69-88, the GOV half: the proposal and the votes are accepted."""
    w = World(pv)
    hot = w.register_initial_committee()
    drep = w.register_drep("drep")
    models = CostModels(unknown={7: (1, 2, 3)})
    gai = w.submit_gov_action(ParameterChange(None, ppu(cpp_cost_models=models), None))
    if not w.bootstrap:
        assert w.vote(DRepVoter(drep), gai) == []
    assert w.vote(CommitteeVoter(hot[0]), gai) == []


# -- predicateFailuresSpec (GovSpec.hs:85-162) ---------------------------------------------


@pytest.mark.parametrize("pv", PVS)
def test_proposal_return_account_does_not_exist(pv: int) -> None:
    """GovSpec.hs:91-98: only after the bootstrap phase (Gov.hs:504-511)."""
    w = World(pv)
    w.submit_ok([w.proposal(InfoAction())])
    unregistered = acct("fresh-unregistered")
    _, failures = w.submit([w.proposal(InfoAction(), return_addr=unregistered)])
    _bootstrap_aware(w, failures, [], [ProposalReturnAccountDoesNotExist(unregistered)])


@pytest.mark.parametrize("pv", PVS)
def test_expiration_epoch_too_small(pv: int) -> None:
    """GovSpec.hs:100-118: a new member expiring at epoch 1, after ``passEpoch``."""
    w = World(pv, epoch=1)
    c = cred("committee-c")
    action = UpdateCommittee(None, frozenset(), {c: 1}, unit(0, 1))
    w.epoch = 2  # passEpoch
    proposal = w.proposal(action)
    _, failures = w.submit([proposal])
    expected = ExpirationEpochTooSmall({c: 1})
    _bootstrap_aware(
        w, failures, [DisallowedProposalDuringBootstrap(proposal), expected], [expected]
    )


@pytest.mark.parametrize("pv", PVS)
def test_proposal_deposit_incorrect(pv: int) -> None:
    """GovSpec.hs:120-138."""
    w = World(pv)
    proposal = w.proposal(InfoAction(), deposit=DEPOSIT - 1)
    _, failures = w.submit([proposal])
    assert failures == [ProposalDepositIncorrect(Mismatch(Coin(DEPOSIT - 1), Coin(DEPOSIT)))]


@pytest.mark.parametrize("pv", PVS)
def test_conflicting_committee_update(pv: int) -> None:
    """GovSpec.hs:139-160."""
    w = World(pv)
    c = cred("committee-c")
    action = UpdateCommittee(None, frozenset({c}), {c: w.epoch + 1}, unit(1, 1))
    proposal = w.proposal(action)
    _, failures = w.submit([proposal])
    expected = ConflictingCommitteeUpdate(frozenset({c}))
    _bootstrap_aware(
        w, failures, [DisallowedProposalDuringBootstrap(proposal), expected], [expected]
    )


# -- hardForkSpec (GovSpec.hs:164-178, 1160-1268) ------------------------------------------


def minor_follow(pv: ProtVer) -> ProtVer:
    return ProtVer(pv.major, pv.minor + 1)


def major_follow(pv: ProtVer) -> ProtVer:
    nxt = succ_version(pv.major)
    assert nxt is not None
    return ProtVer(nxt, 0)


def gen_cant_follow(rng: random.Random, pv: ProtVer) -> ProtVer:
    """``genCantFollow`` (ImpTest.hs:2460-2488), one of its three generators."""
    max_minor = 2**32 - 1

    def cant_follow_minor() -> ProtVer:
        if pv.minor == max_minor - 1:
            return ProtVer(pv.major, rng.randint(0, pv.minor - 1))
        return ProtVer(pv.major, rng.randint(pv.minor + 2, max_minor))

    def cant_follow_major() -> ProtVer:
        if 13 - pv.major >= 2:
            return cant_follow_minor()
        return ProtVer(rng.randint(0, pv.major - 1), pv.minor)

    which = rng.randrange(3)
    if which == 0:
        return cant_follow_major()
    if which == 1:
        return cant_follow_minor()
    return dataclasses.replace(major_follow(pv), minor=rng.randint(1, 2**31))


def gen_cant_follow_current(rng: random.Random, pv: ProtVer) -> ProtVer | None:
    """``genCantFollowCurrent`` (ImpTest.hs:2491-2505)."""
    if 13 - pv.major < 2:
        return None
    major = rng.randint(pv.major + 2, 13)
    return rng.choice([ProtVer(major, pv.minor), ProtVer(major, 0)])


SEEDS = range(8)


@pytest.mark.parametrize("pv", PVS)
@pytest.mark.parametrize("follow", [minor_follow, major_follow], ids=["minor", "major"])
def test_first_hard_fork_follows(pv: int, follow: object) -> None:
    """GovSpec.hs:166-167, ``firstHardForkFollows`` (:1166-1173)."""
    w = World(pv)
    w.submit_gov_action(HardForkInitiation(None, follow(w.pp.cpp_protocol_version)))  # type: ignore[operator]


@pytest.mark.parametrize("pv", PVS)
@pytest.mark.parametrize("seed", SEEDS)
def test_first_hard_fork_cant_follow(pv: int, seed: int) -> None:
    """GovSpec.hs:168, ``firstHardForkCantFollow`` (:1176-1194)."""
    w = World(pv)
    cur = w.pp.cpp_protocol_version
    nxt = gen_cant_follow(random.Random(seed), cur)
    proposal = w.proposal(HardForkInitiation(None, nxt))
    _, failures = w.submit([proposal])
    assert failures == [ProposalCantFollow(None, Mismatch(nxt, cur))]


@pytest.mark.parametrize("pv", PVS)
@pytest.mark.parametrize("follow", [minor_follow, major_follow], ids=["minor", "major"])
def test_second_hard_fork_follows(pv: int, follow: object) -> None:
    """GovSpec.hs:170-171, ``secondHardForkFollows`` (:1197-1208)."""
    w = World(pv)
    pv1 = minor_follow(w.pp.cpp_protocol_version)
    gaid1 = w.submit_gov_action(HardForkInitiation(None, pv1))
    w.submit_gov_action(HardForkInitiation(GovPurposeId(gaid1), follow(pv1)))  # type: ignore[operator]


@pytest.mark.parametrize("pv", PVS)
@pytest.mark.parametrize("seed", SEEDS)
def test_second_hard_fork_cant_follow(pv: int, seed: int) -> None:
    """GovSpec.hs:172, ``secondHardForkCantFollow`` (:1211-1245)."""
    rng = random.Random(seed)
    w = World(pv)
    cur = w.pp.cpp_protocol_version
    nxt = minor_follow(cur)
    gaid1 = w.submit_gov_action(HardForkInitiation(None, nxt))
    bad = gen_cant_follow(rng, nxt)
    prev = GovPurposeId(gaid1)
    _, failures = w.submit([w.proposal(HardForkInitiation(prev, bad))])
    if bad.major > succ_version(cur.major):  # type: ignore[operator]
        # Two majors above the current one: compared with the current version (Gov.hs:681-689).
        assert failures == [ProposalCantFollow(prev, Mismatch(bad, cur))]
    else:
        assert failures == [ProposalCantFollow(prev, Mismatch(bad, nxt))]
    too_high = gen_cant_follow_current(rng, cur)
    assert too_high is not None  # PV 9-11 are at least two below MaxVersion (13)
    _, failures = w.submit([w.proposal(HardForkInitiation(prev, too_high))])
    assert failures == [ProposalCantFollow(prev, Mismatch(too_high, cur))]


@pytest.mark.parametrize("pv", PVS)
@pytest.mark.parametrize("seed", SEEDS)
def test_second_hard_fork_cant_follow_major(pv: int, seed: int) -> None:
    """GovSpec.hs:173, ``secondHardForkCantFollowMajor`` (:1247-1268)."""
    w = World(pv)
    cur = w.pp.cpp_protocol_version
    gaid1 = w.submit_gov_action(HardForkInitiation(None, major_follow(cur)))
    too_high = gen_cant_follow_current(random.Random(seed), cur)
    assert too_high is not None
    prev = GovPurposeId(gaid1)
    _, failures = w.submit([w.proposal(HardForkInitiation(prev, too_high))])
    assert failures == [ProposalCantFollow(prev, Mismatch(too_high, cur))]


# -- pparamUpdateSpec (GovSpec.hs:180-241) ---------------------------------------------------


MALFORMED = [
    ("ppuMaxBBSizeL", "cpp_max_b_b_size", 0),
    ("ppuMaxTxSizeL", "cpp_max_tx_size", 0),
    ("ppuMaxBHSizeL", "cpp_max_b_h_size", 0),
    ("ppuMaxValSizeL", "cpp_max_val_size", 0),
    ("ppuCollateralPercentageL", "cpp_collateral_percentage", 0),
    ("ppuCommitteeMaxTermLengthL", "cpp_committee_max_term_length", EpochInterval(0)),
    ("ppuGovActionLifetimeL", "cpp_gov_action_lifetime", EpochInterval(0)),
    ("ppuPoolDepositL", "cpp_pool_deposit", CompactCoin(0)),
    ("ppuGovActionDepositL", "cpp_gov_action_deposit", CompactCoin(0)),
    ("ppuDRepDepositL", "cpp_d_rep_deposit", CompactCoin(0)),
]


@pytest.mark.parametrize("pv", PVS)
@pytest.mark.parametrize(("lens", "attr", "value"), MALFORMED, ids=[m[0] for m in MALFORMED])
def test_ppu_needs_to_be_wellformed(pv: int, lens: str, attr: str, value: object) -> None:
    """GovSpec.hs:182-230: "<lens> cannot be 0"."""
    w = World(pv)
    ga = ParameterChange(None, ppu(**{attr: value}), None)
    _, failures = w.submit([w.proposal(ga)])
    assert failures == [MalformedProposal(ga)]


@pytest.mark.parametrize("pv", PVS)
def test_ppu_cannot_be_empty(pv: int) -> None:
    """GovSpec.hs:231-236."""
    w = World(pv)
    ga = ParameterChange(None, ppu(), None)
    _, failures = w.submit([w.proposal(ga)])
    assert failures == [MalformedProposal(ga)]


# -- proposalsSpec (GovSpec.hs:243-746), the GOV parts -----------------------------------------


def _submit_parameter_change_tree(w: World, parent: GovPurposeId | None, shape: list) -> list:
    """``submitGovActionTree`` of parameter changes: ``shape`` is a list of children
    shapes; returns ``[(id, children)]``.
    """
    out = []
    for children in shape:
        gaid = w.submit_gov_action(_min_fee_update(parent))
        out.append((gaid, _submit_parameter_change_tree(w, GovPurposeId(gaid), children)))
    return out


@pytest.mark.parametrize("pv", PVS)
def test_proposals_submitted_without_proper_parent_fail(pv: int) -> None:
    """GovSpec.hs:245-261."""
    w = World(pv)
    [(p1, [(_p11, [])])] = _submit_parameter_change_tree(w, None, [[[]]])
    corrupt = GovActionId(p1.tx_id, p1.gov_action_ix + 999)
    proposal = w.proposal(_min_fee_update(GovPurposeId(corrupt)))
    _, failures = w.submit([proposal])
    assert failures == [InvalidPrevGovActionId(proposal)]


@pytest.mark.parametrize("pv", PVS)
def test_subtrees_before_expiry_have_the_submitted_shape(pv: int) -> None:
    """GovSpec.hs:262-286 up to the first ``getProposalsForest``: a tree under ``p1`` and
    a tree under the root, in the parameter-change forest.
    """
    w = World(pv)
    w.pp = dataclasses.replace(w.pp, cpp_gov_action_lifetime=EpochInterval(4))
    p1 = w.submit_gov_action(_min_fee_update())
    w.epoch += 3
    # ``Node () [Node () [], Node () []]`` under p1, ``Node () [Node () []]`` under the root.
    [(a, [(a1, []), (a2, [])])] = _submit_parameter_change_tree(w, GovPurposeId(p1), [[[], []]])
    [(b, [(b1, [])])] = _submit_parameter_change_tree(w, None, [[[]]])
    graph = w.proposals.p_graph.gr_pparam_update.un_p_graph
    root = w.proposals.p_roots.gr_pparam_update
    assert root.pr_root is None and root.pr_children == {p1, b}
    assert graph[p1].pe_children == {a}
    assert graph[a].pe_children == {a1, a2}
    assert graph[b].pe_children == {b1}
    assert proposals_lookup_id(p1, w.proposals).gas_expires_after == w.epoch - 3 + 4  # type: ignore[union-attr]


@pytest.mark.parametrize("pv", POST)
def test_proposals_are_stored_in_the_expected_order(pv: int) -> None:
    """GovSpec.hs:705-746 (``whenPostBootstrap``)."""
    w = World(pv)
    ret = w.register_account("return")
    wdrl = TreasuryWithdrawals({ret: 1_000}, None)
    anchors = [dataclasses.replace(ANCHOR, url=f"https://vibe.example/{i}") for i in range(4)]
    props = [
        w.proposal(a, anchor=an)
        for a, an in zip(
            [InfoAction(), NoConfidence(None), InfoAction(), wdrl], anchors, strict=True
        )
    ]
    w.submit_ok([props[0]])
    w.submit_ok([props[1]])

    def anchors_of() -> list:
        return [g.gas_proposal_procedure.anchor for g in w.proposals.p_props.values()]

    assert anchors_of() == anchors[:2]
    w.submit_ok([props[2]])
    w.submit_ok([props[3]])
    assert anchors_of() == anchors


# -- votingSpec (GovSpec.hs:747-899) -------------------------------------------------------------


@pytest.mark.parametrize("pv", PVS)
def test_voters_do_not_exist(pv: int) -> None:
    """GovSpec.hs:748-775, with ``UnelectedCommitteeVoters`` first from PV 11."""
    w = World(pv)
    cur = w.pp.cpp_protocol_version
    ga_id = w.submit_gov_action(HardForkInitiation(None, minor_follow(cur)))
    hot = cred("fresh-hot")
    failures = w.vote(CommitteeVoter(hot), ga_id)
    if pv > 10:
        assert failures == [
            UnelectedCommitteeVoters((hot,)),
            VotersDoNotExist((CommitteeVoter(hot),)),
        ]
    else:
        assert failures == [VotersDoNotExist((CommitteeVoter(hot),))]
    pool = kh("fresh-pool")
    assert w.vote(StakePoolVoter(pool), ga_id) == [VotersDoNotExist((StakePoolVoter(pool),))]
    drep = cred("fresh-drep")
    assert w.vote(DRepVoter(drep), ga_id) == [VotersDoNotExist((DRepVoter(drep),))]


@pytest.mark.parametrize("pv", PVS)
def test_drep_votes_are_removed(pv: int) -> None:
    """GovSpec.hs:776-797: the DRep's vote goes when a later transaction unregisters it."""
    w = World(pv)
    ga_id = w.submit_gov_action(InfoAction())
    drep = w.register_drep("drep")
    assert w.vote(DRepVoter(drep), ga_id, Vote.VOTE_NO) == []
    assert dict(proposals_lookup_id(ga_id, w.proposals).gas_drep_votes) == {drep: Vote.VOTE_NO}  # type: ignore[union-attr]
    del w.dreps[drep]  # GOVCERT's unregistration, which runs before GOV
    w.submit_ok(certs=[ConwayUnRegDRep(drep, 0)])
    assert dict(proposals_lookup_id(ga_id, w.proposals).gas_drep_votes) == {}  # type: ignore[union-attr]


@pytest.mark.parametrize("pv", PVS)
def test_expired_gov_actions(pv: int) -> None:
    """GovSpec.hs:798-810: lifetime 2, three epochs later the action is expired."""
    w = World(pv)
    w.pp = dataclasses.replace(w.pp, cpp_gov_action_lifetime=EpochInterval(2))
    drep = w.register_drep("drep")
    ga_id = w.submit_gov_action(InfoAction())
    w.epoch += 3
    assert w.vote(DRepVoter(drep), ga_id) == [
        VotingOnExpiredGovAction(((DRepVoter(drep), ga_id),))
    ]


@pytest.mark.parametrize("pv", PVS)
def test_a_vote_in_the_action_s_last_epoch_is_not_expired(pv: int) -> None:
    """The boundary of GovSpec.hs:798-810: ``checkVotesAreNotForExpiredActions`` allows
    ``curEpoch <= gasExpiresAfter`` (Gov.hs:356-362), so two epochs on (``gasExpiresAfter
    = proposedIn + 2``) the vote is still accepted; one epoch later it is expired.
    """
    w = World(pv)
    w.pp = dataclasses.replace(w.pp, cpp_gov_action_lifetime=EpochInterval(2))
    drep = w.register_drep("drep")
    ga_id = w.submit_gov_action(InfoAction())
    w.epoch += 2
    assert w.vote(DRepVoter(drep), ga_id) == []
    w.epoch += 1
    assert w.vote(DRepVoter(drep), ga_id) == [
        VotingOnExpiredGovAction(((DRepVoter(drep), ga_id),))
    ]


@pytest.mark.parametrize("pv", PVS)
def test_non_existent_gov_actions(pv: int) -> None:
    """GovSpec.hs:811-818."""
    w = World(pv)
    drep = w.register_drep("drep")
    ga_id = w.submit_gov_action(InfoAction())
    dummy = GovActionId(ga_id.tx_id, 99)
    assert w.vote(DRepVoter(drep), dummy) == [GovActionsDoNotExist((dummy,))]


def _update_committee(w: World) -> GovActionId:
    """``submitUpdateCommittee Nothing mempty newMembers threshold``."""
    new = {cred(f"new-member-{i}"): w.epoch + 1 + i for i in range(3)}
    return w.submit_gov_action(UpdateCommittee(None, frozenset(), new, unit(1, 2)))


@pytest.mark.parametrize("pv", POST)
def test_committee_member_can_not_vote_on_update_committee(pv: int) -> None:
    """GovSpec.hs:819-832."""
    w = World(pv)
    (hot,) = w.register_initial_committee()
    gaid = _update_committee(w)
    voter = CommitteeVoter(hot)
    assert w.vote(voter, gaid) == [DisallowedVoters(((voter, gaid),))]


@pytest.mark.parametrize("pv", POST)
def test_committee_member_can_not_vote_on_no_confidence(pv: int) -> None:
    """GovSpec.hs:833-840."""
    w = World(pv)
    (hot,) = w.register_initial_committee()
    gaid = w.submit_gov_action(NoConfidence(None))
    voter = CommitteeVoter(hot)
    assert w.vote(voter, gaid, Vote.VOTE_NO) == [DisallowedVoters(((voter, gaid),))]


@pytest.mark.parametrize("pv", POST)
def test_committee_member_mixed_with_other_voters(pv: int) -> None:
    """GovSpec.hs:841-842, ``ccVoteOnConstitutionFailsWithMultipleVotes`` (:1270-1302)."""
    w = World(pv)
    (cc,) = w.register_initial_committee()
    d1, d2 = w.register_drep("drep1"), w.register_drep("drep2")
    gaid = w.submit_gov_action(
        UpdateCommittee(None, frozenset(), {cred("new-member"): w.epoch + 10}, unit(1, 2))
    )
    _, failures = w.submit(
        votes={
            DRepVoter(d2): {gaid: Vote.VOTE_YES},
            CommitteeVoter(cc): {gaid: Vote.VOTE_NO},
            DRepVoter(d1): {gaid: Vote.VOTE_YES},
        }
    )
    assert failures == [DisallowedVoters(((CommitteeVoter(cc), gaid),))]


@pytest.mark.parametrize("pv", PVS)
def test_can_submit_spo_votes(pv: int) -> None:
    """GovSpec.hs:886-899: ``txFeePerByte`` is in the security group, so SPOs may vote."""
    w = World(pv)
    spo = w.register_pool("spo")
    w.epoch += 3
    gaid = w.submit_gov_action(_min_fee_update(fee=100))
    assert w.vote(StakePoolVoter(spo), gaid) == []


# -- constitutionSpec (GovSpec.hs:901-980) -------------------------------------------------------


def _constitution(tag: str = "c") -> Constitution:
    return Constitution(dataclasses.replace(ANCHOR, url=f"https://vibe.example/{tag}"), None)


@pytest.mark.parametrize("pv", PVS)
def test_constitution_empty_prev_before_the_first_is_enacted(pv: int) -> None:
    """GovSpec.hs:903-908: rejected in the bootstrap phase, accepted twice after it."""
    w = World(pv)
    for tag in ("a", "b"):
        proposal = w.proposal(NewConstitution(None, _constitution(tag)))
        _, failures = w.submit([proposal])
        _bootstrap_aware(w, failures, [DisallowedProposalDuringBootstrap(proposal)], [])


@pytest.mark.parametrize("pv", POST)
def test_constitution_valid_gov_purpose_id(pv: int) -> None:
    """GovSpec.hs:909-921: once the first is enacted (the root, ENACT's), a proposal
    naming it is accepted.
    """
    w = World(pv)
    first = w.submit_gov_action(NewConstitution(None, _constitution("a")))
    w.enact_root("gr_constitution", GovPurposeId(first))
    w.submit_gov_action(NewConstitution(GovPurposeId(first), _constitution("b")))


@pytest.mark.parametrize("pv", POST)
def test_constitution_empty_prev_after_the_first_was_enacted(pv: int) -> None:
    """GovSpec.hs:923-940."""
    w = World(pv)
    first = w.submit_gov_action(NewConstitution(None, _constitution("a")))
    w.enact_root("gr_constitution", GovPurposeId(first))
    proposal = w.proposal(NewConstitution(None, _constitution("b")))
    _, failures = w.submit([proposal])
    assert failures == [InvalidPrevGovActionId(proposal)]


@pytest.mark.parametrize("pv", POST)
def test_constitution_invalid_index_in_gov_purpose_id(pv: int) -> None:
    """GovSpec.hs:941-957."""
    w = World(pv)
    first = w.submit_gov_action(NewConstitution(None, _constitution("a")))
    w.epoch += 2
    bad = GovPurposeId(GovActionId(first.tx_id, 1))
    proposal = w.proposal(NewConstitution(bad, _constitution("b")))
    _, failures = w.submit([proposal])
    assert failures == [InvalidPrevGovActionId(proposal)]


@pytest.mark.parametrize("pv", POST)
def test_constitution_valid_gov_purpose_id_but_invalid_purpose(pv: int) -> None:
    """GovSpec.hs:958-972."""
    w = World(pv)
    first = w.submit_gov_action(NewConstitution(None, _constitution("a")))
    w.epoch += 2
    proposal = w.proposal(NoConfidence(GovPurposeId(first)))
    _, failures = w.submit([proposal])
    assert failures == [InvalidPrevGovActionId(proposal)]


# -- policySpec (GovSpec.hs:982-1022) --------------------------------------------------------------


@pytest.mark.parametrize("pv", POST)
def test_policy_is_respected_by_proposals(pv: int) -> None:
    """GovSpec.hs:983-1022: the constitution's guardrails script hash is enacted."""
    w = World(pv)
    good, wrong = script_hash("guardrails"), script_hash("wrong")
    w.guardrails = good
    w.submit_ok([w.proposal(ParameterChange(None, ppu(cpp_committee_min_size=1), good))])
    a1 = w.register_account("w1")
    w.submit_ok([w.proposal(TreasuryWithdrawals({a1: 1000}, good))])
    pc = w.proposal(ParameterChange(None, ppu(cpp_committee_min_size=2), wrong))
    assert w.submit([pc])[1] == [InvalidGuardrailsScriptHash(wrong, good)]
    a2 = w.register_account("w2")
    tw = w.proposal(TreasuryWithdrawals({a2: 1000}, wrong))
    assert w.submit([tw])[1] == [InvalidGuardrailsScriptHash(wrong, good)]


# -- networkIdSpec (GovSpec.hs:1024-1057) --------------------------------------------------------


@pytest.mark.parametrize("pv", PVS)
def test_invalid_network_id_in_proposal_return_address(pv: int) -> None:
    """GovSpec.hs:1029-1057."""
    w = World(pv)
    bad = acct("mainnet-account", Network.MAINNET)
    _, failures = w.submit([w.proposal(InfoAction(), return_addr=bad)])
    mismatch = ProposalProcedureNetworkIdMismatch(bad, Network.TESTNET)
    _bootstrap_aware(w, failures, [mismatch], [ProposalReturnAccountDoesNotExist(bad), mismatch])


# -- withdrawalsSpec (GovSpec.hs:1059-1131) --------------------------------------------------------


@pytest.mark.parametrize("pv", PVS)
def test_treasury_withdrawal_nonexistent_return_address(pv: int) -> None:
    """GovSpec.hs:1063-1084."""
    w = World(pv)
    unregistered = acct("unregistered")
    registered = w.register_account("registered")
    proposal = w.proposal(TreasuryWithdrawals({unregistered: 5, registered: 7}, None))
    _, failures = w.submit([proposal])
    _bootstrap_aware(
        w,
        failures,
        [DisallowedProposalDuringBootstrap(proposal)],
        [TreasuryWithdrawalReturnAccountsDoNotExist((unregistered,))],
    )


@pytest.mark.parametrize("pv", PVS)
def test_treasury_withdrawal_invalid_network_id(pv: int) -> None:
    """GovSpec.hs:1085-1107."""
    w = World(pv)
    bad = acct("mainnet-account", Network.MAINNET)
    proposal = w.proposal(TreasuryWithdrawals({bad: 100_000_000}, None))
    _, failures = w.submit([proposal])
    mismatch = TreasuryWithdrawalsNetworkIdMismatch(frozenset({bad}), Network.TESTNET)
    _bootstrap_aware(
        w,
        failures,
        [DisallowedProposalDuringBootstrap(proposal), mismatch],
        [TreasuryWithdrawalReturnAccountsDoNotExist((bad,)), mismatch],
    )


@pytest.mark.parametrize("pv", PVS)
def test_fails_for_empty_withdrawals(pv: int) -> None:
    """GovSpec.hs:1108-1131."""
    w = World(pv)

    def expect_zero(wdrls: TreasuryWithdrawals) -> None:
        proposal = w.proposal(wdrls)
        _, failures = w.submit([proposal])
        zero = ZeroTreasuryWithdrawals(wdrls)
        _bootstrap_aware(w, failures, [DisallowedProposalDuringBootstrap(proposal), zero], [zero])

    expect_zero(TreasuryWithdrawals({}, None))
    a1 = w.register_account("a1")
    expect_zero(TreasuryWithdrawals({a1: 0}, None))
    a2 = w.register_account("a2")
    expect_zero(TreasuryWithdrawals({a1: 0, a2: 0}, None))
    # ``withdrawals ++ [(a2, 100_000)]``: Map.fromList keeps the last value for a2.
    proposal = w.proposal(TreasuryWithdrawals({a1: 0, a2: 100_000}, None))
    _, failures = w.submit([proposal])
    _bootstrap_aware(w, failures, [DisallowedProposalDuringBootstrap(proposal)], [])


# -- bootstrapPhaseSpec (GovSpec.hs:1304-1343) ---------------------------------------------------


def _check_voting_failure(w: World, voter: object, gid: GovActionId) -> None:
    """``checkVotingFailure``: a DRep vote fails only in the bootstrap phase."""
    failures = w.vote(voter, gid, Vote.ABSTAIN)  # type: ignore[arg-type]
    _bootstrap_aware(w, failures, [DisallowedVotesDuringBootstrap(((voter, gid),))], [])


def _voters(w: World) -> tuple[object, object, object]:
    (committee,) = w.register_initial_committee()
    return (
        CommitteeVoter(committee),
        DRepVoter(w.register_drep("drep")),
        StakePoolVoter(w.register_pool("spo")),
    )


@pytest.mark.parametrize("pv", PVS)
def test_bootstrap_parameter_change(pv: int) -> None:
    """GovSpec.hs:1290-1297."""
    w = World(pv)
    gid = w.submit_gov_action(_min_fee_update())
    committee, drep, spo = _voters(w)
    _check_voting_failure(w, drep, gid)
    assert w.vote(spo, gid) == []  # type: ignore[arg-type]
    assert w.vote(committee, gid) == []  # type: ignore[arg-type]


@pytest.mark.parametrize("pv", PVS)
def test_bootstrap_hardfork_initiation(pv: int) -> None:
    """GovSpec.hs:1298-1309."""
    w = World(pv)
    gid = w.submit_gov_action(HardForkInitiation(None, major_follow(w.pp.cpp_protocol_version)))
    committee, drep, spo = _voters(w)
    _check_voting_failure(w, drep, gid)
    assert w.vote(spo, gid) == []  # type: ignore[arg-type]
    assert w.vote(committee, gid) == []  # type: ignore[arg-type]


@pytest.mark.parametrize("pv", PVS)
def test_bootstrap_info_action(pv: int) -> None:
    """GovSpec.hs:1310-1317: everyone may vote on an ``InfoAction``."""
    w = World(pv)
    gid = w.submit_gov_action(InfoAction())
    committee, drep, spo = _voters(w)
    for voter in (drep, spo, committee):
        assert w.vote(voter, gid) == []  # type: ignore[arg-type]


def _check_proposal_failure(w: World, proposal: object) -> None:
    _, failures = w.submit([proposal])  # type: ignore[list-item]
    _bootstrap_aware(w, failures, [DisallowedProposalDuringBootstrap(proposal)], [])  # type: ignore[arg-type]


@pytest.mark.parametrize("pv", PVS)
def test_bootstrap_treasury_withdrawal(pv: int) -> None:
    """GovSpec.hs:1318-1322."""
    w = World(pv)
    a = w.register_account("account")
    _check_proposal_failure(w, w.proposal(TreasuryWithdrawals({a: 1000}, None), return_addr=a))


@pytest.mark.parametrize("pv", PVS)
def test_bootstrap_no_confidence(pv: int) -> None:
    """GovSpec.hs:1323-1325."""
    w = World(pv)
    _check_proposal_failure(w, w.proposal(NoConfidence(None)))


@pytest.mark.parametrize("pv", PVS)
def test_bootstrap_update_committee(pv: int) -> None:
    """GovSpec.hs:1326-1331."""
    w = World(pv)
    members = {cred("c"): w.epoch + 30}
    _check_proposal_failure(w, w.proposal(UpdateCommittee(None, frozenset(), members, unit(1, 1))))


@pytest.mark.parametrize("pv", PVS)
def test_bootstrap_new_constitution(pv: int) -> None:
    """GovSpec.hs:1332-1334."""
    w = World(pv)
    _check_proposal_failure(w, w.proposal(NewConstitution(None, _constitution())))


# -- what the Imp tests assume of the rule's bookkeeping --------------------------------------------


@pytest.mark.parametrize("pv", PVS)
def test_new_action_ids_number_the_transaction_proposals(pv: int) -> None:
    """``GovActionId txid idx`` from ``indexedGovProps`` (Gov.hs:486, Procedures.hs:535-541)."""
    w = World(pv)
    tx = w.submit_ok([w.proposal(InfoAction()), w.proposal(InfoAction())])
    assert list(proposals_ids(w.proposals)) == [GovActionId(tx, 0), GovActionId(tx, 1)]
    gas = proposals_lookup_id(GovActionId(tx, 1), w.proposals)
    assert gas is not None and gas.gas_proposed_in == w.epoch
    assert gas.gas_expires_after == w.epoch + 30
