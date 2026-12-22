"""``Proposals`` forest properties and ratification order, transcribed from Haskell's tests.

Sources (11.2.4 pins, ``T`` = vendor/cardano-ledger/eras/conway/impl/testlib/Test/Cardano/Ledger/Conway):

* ``T/Proposals.hs`` (``spec``, describe "Proposals"): the properties below keep
  Haskell's test names. The three "... throws an AssertionFailure" properties
  (T/Proposals.hs:51-54, 73-76, 91-94) are not ported: they observe ``assert``, which
  the node is built without (``flag asserts`` default False,
  vendor/cardano-ledger/eras/conway/impl/cardano-ledger-conway.cabal:27-29).
* ``T/GovActionReorderSpec.hs`` (describe "Conway governance actions reordering").
* The generators are ports of Haskell's ``Arbitrary`` instances in ``T/Arbitrary.hs``:
  ``genProposals`` (:404-424), ``genGovAction`` (:426-450), ``ProposalsNewActions``
  (:378-389), ``ProposalsForEnactment`` with ``chooseLineage``/``sequenceLineages``
  (:296-376), ``ShuffledGovActionStates`` (:499-510). Fields the tree logic never
  reads (votes, deposit, anchor, the ``PParamsUpdate``) get fixed values.
* The consistency check is a port of ``toGovRelationTreeEither``
  (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:627-746),
  the invariant Haskell's ``checkInvariantAfterAddition``/``...Deletion`` assert.

Hypothesis runs derandomized (fixed seed), so every run sees the same cases.
"""

from __future__ import annotations

import dataclasses
import itertools
import random
from collections.abc import Sequence
from fractions import Fraction

from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.credential import KeyHashObj
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.tx_in import TxId
from vibe.cardano.ledger.eras.conway.governance.enact import action_priority, reorder_actions
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    CommitteeVoter,
    Constitution,
    DRepVoter,
    GovAction,
    GovActionId,
    HardForkInitiation,
    InfoAction,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    ProposalProcedure,
    StakePoolVoter,
    TreasuryWithdrawals,
    UpdateCommittee,
    Vote,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    GovRelation,
    Proposals,
    _omap_snoc_replace,
    _snoc_all,
    empty_proposals,
    from_prev_gov_action_ids,
    proposals_actions_map,
    proposals_add_action,
    proposals_add_vote,
    proposals_apply_enactment,
    proposals_ids,
    proposals_lookup_id,
    proposals_remove_with_descendants,
    proposals_size,
    with_gov_action_parent,
)

SETTINGS = settings(max_examples=150, derandomize=True, deadline=None)
_FIELDS = ("gr_pparam_update", "gr_hard_fork", "gr_committee", "gr_constitution")
_ANCHOR = Anchor("", b"\x00" * 32)  # type: ignore[arg-type]
_RETURN = AccountAddress(0, AccountId(KeyHashObj(KeyHash(b"\x00" * 28))))


# ---------------------------------------------------------------------------
# Generators (ports of T/Arbitrary.hs)
# ---------------------------------------------------------------------------


_SERIAL = itertools.count()


def _gid(r: random.Random) -> GovActionId:
    # Haskell's arbitrary ids are distinct with overwhelming probability; Hypothesis'
    # derandomized bytes are not (it shrinks toward zeros), so a serial keeps them apart.
    tx_id = r.randbytes(24) + next(_SERIAL).to_bytes(8, "big")
    return GovActionId(TxId(tx_id), r.randrange(2**16))  # type: ignore[arg-type]


def _gas(r: random.Random, action: GovAction) -> GovActionState:
    """``genGovActionState`` (T/Arbitrary.hs:483-492)."""
    return GovActionState(
        gas_id=_gid(r),
        gas_committee_votes={},
        gas_drep_votes={},
        gas_stake_pool_votes={},
        gas_proposal_procedure=ProposalProcedure(r.randrange(10**9), _RETURN, action, _ANCHOR),
        gas_proposed_in=r.randrange(1000),
        gas_expires_after=r.randrange(1000),
    )


def _with_parent(field: str, parent: GovActionId | None, r: random.Random) -> GovAction:
    if field == "gr_pparam_update":
        return ParameterChange(parent, object(), None)  # type: ignore[arg-type]
    if field == "gr_hard_fork":
        return HardForkInitiation(parent, (10, r.randrange(4)))  # type: ignore[arg-type]
    if field == "gr_committee":
        if r.random() < 0.5:
            return NoConfidence(parent)  # type: ignore[arg-type]
        return UpdateCommittee(parent, frozenset(), {}, Fraction(1, 2))  # type: ignore[arg-type]
    return NewConstitution(parent, Constitution(_ANCHOR, None))  # type: ignore[arg-type]


def _gen_gov_action(r: random.Random, ps: Proposals) -> GovAction:
    """``genGovAction ps``: a purpose-relative parent chosen among the root and the graph."""
    choice = r.randrange(6)
    if choice == 2:
        return TreasuryWithdrawals({}, None)
    if choice == 5:
        return InfoAction()
    field = _FIELDS[(0, 1, None, 2, 3)[choice]]  # type: ignore[index]
    candidates = [getattr(ps.p_roots, field).pr_root, *getattr(ps.p_graph, field).un_p_graph]
    return _with_parent(field, r.choice(candidates), r)


def _gen_proposals(r: random.Random, lo: int, hi: int) -> Proposals:
    """``genProposals (lo, hi)``: random roots, then ``n`` actions added one by one."""
    prev = GovRelation(*(_gid(r) if r.random() < 0.5 else None for _ in _FIELDS))
    ps = Proposals(
        empty_proposals().p_props, from_prev_gov_action_ids(prev), empty_proposals().p_graph
    )
    for _ in range(r.randint(lo, hi)):
        nxt = proposals_add_action(_gas(r, _gen_gov_action(r, ps)), ps)
        assert nxt is not None, "Error adding GovActionState to Proposals"
        ps = nxt
    return ps


def _proposals_new_actions(r: random.Random) -> tuple[Proposals, list[GovActionState]]:
    """``ProposalsNewActions``: proposals, and 2-20 new actions whose parents are in them."""
    ps = _gen_proposals(r, 0, 30)
    return ps, [_gas(r, _gen_gov_action(r, ps)) for _ in range(r.randint(2, 20))]


def _no_lineage(gas: GovActionState) -> bool:
    return with_gov_action_parent(gas) is None


def _proposals_for_enactment(
    r: random.Random,
) -> tuple[Proposals, list[GovActionState], frozenset[GovActionId], frozenset[GovActionId]]:
    """``ProposalsForEnactment``: (proposals, to enact, to remove, to retain)."""
    ps = _gen_proposals(r, 2, 50)
    actions = proposals_actions_map(ps)

    def choose_lineage(field: str) -> list[GovActionState]:
        lineage: list[GovActionState] = []
        children = getattr(ps.p_roots, field).pr_children
        nodes = getattr(ps.p_graph, field).un_p_graph
        while children:
            child = r.choice(sorted(children))
            lineage.append(actions[child])
            children = nodes[child].pe_children
        return lineage

    lineages = [choose_lineage(f) for f in _FIELDS]
    no_lineage = [g for g in actions.values() if _no_lineage(g) and r.random() < 0.5]
    r.shuffle(no_lineage)
    lineages.append(no_lineage)
    queues = [list(lin) for lin in lineages if lin]
    to_enact: list[GovActionState] = []
    while queues:  # sequenceLineages: interleave, keeping each lineage's order
        i = r.randrange(len(queues))
        to_enact.append(queues[i].pop(0))
        queues = [q for q in queues if q]
    enacted_ids = {g.gas_id for g in to_enact}
    not_enacted = set(proposals_ids(ps)) - enacted_ids
    retained = frozenset(g for g in not_enacted if _no_lineage(actions[g]))
    return ps, to_enact, frozenset(not_enacted - retained), retained


def _all_priorities(r: random.Random) -> list[GovActionState]:
    """``ShuffledGovActionStates``: one action of each of the seven constructors."""
    actions: list[GovAction] = [
        ParameterChange(None, object(), None),  # type: ignore[arg-type]
        HardForkInitiation(None, (10, 0)),
        TreasuryWithdrawals({}, None),
        NoConfidence(None),
        UpdateCommittee(None, frozenset(), {}, Fraction(1, 2)),
        NewConstitution(None, Constitution(_ANCHOR, None)),
        InfoAction(),
    ]
    return [_gas(r, a) for a in actions]


def _arbitrary_gass(r: random.Random, n: int) -> list[GovActionState]:
    """``Arbitrary (StrictSeq (GovActionState era))``: actions of any constructor."""
    out = []
    for _ in range(n):
        out.append(_all_priorities(r)[r.randrange(7)])
    return out


# ---------------------------------------------------------------------------
# toGovRelationTreeEither (Proposals.hs:627-746)
# ---------------------------------------------------------------------------


def _tree_consistent(ps: Proposals) -> str | None:
    """``None`` if the forest is consistent, else the Haskell error it would report."""
    props = dict(ps.p_props)
    all_nodes: list[GovActionId] = []
    for field in _FIELDS:
        root = getattr(ps.p_roots, field)
        graph = dict(getattr(ps.p_graph, field).un_p_graph)
        child_parent = {}
        for gas in props.values():
            purpose = with_gov_action_parent(gas)
            if purpose is not None and purpose[0] == field:
                child_parent[gas.gas_id] = purpose[1]
        seen: list[GovActionId] = []
        stack = [(root.pr_root, c) for c in root.pr_children]
        while stack:
            parent, child = stack.pop()
            edges = graph.pop(child, None)
            if edges is None:
                return f"Cannot find the node: {child}"
            if edges.pe_parent != parent:
                return f"Incorrect parent listed for the node: {child}"
            if child not in child_parent:
                return f"Node is not found in the governance states map: {child}"
            if child_parent[child] != parent:
                return f"Parent of {child} specified in the GovAction does not match the Graph"
            seen.append(child)
            stack.extend((child, c) for c in edges.pe_children)
        if len(set(seen)) != len(seen):
            return "Detected duplicate nodes"
        if graph:
            return "Discovered unreachable nodes in the graph"
        all_nodes.extend(seen)
    if set(all_nodes) - set(props):
        return "Discovered unrecognized nodes"
    if len(set(all_nodes)) != len(all_nodes):
        return "Duplicate govActionIds found between different purposes"
    return None


# ---------------------------------------------------------------------------
# describe "Proposals" (T/Proposals.hs:27-103)
# ---------------------------------------------------------------------------


@SETTINGS
@given(st.randoms(use_true_random=False))
def test_adding_new_nodes_keeps_proposals_consistent(r: random.Random) -> None:
    """Construction: "Adding new nodes keeps Proposals consistent" (T/Proposals.hs:31-39)."""
    ps, actions = _proposals_new_actions(r)
    for action in actions:
        nxt = proposals_add_action(action, ps)
        assert nxt is not None, "Unable to add action"
        ps = nxt
    assert _tree_consistent(ps) is None
    actions_map = {g.gas_id: g for g in actions}
    after = proposals_actions_map(ps)
    assert {k: after[k] for k in actions_map if k in after} == actions_map


@SETTINGS
@given(st.randoms(use_true_random=False))
def test_removing_leaf_nodes_keeps_proposals_consistent(r: random.Random) -> None:
    """Removal: "Removing leaf nodes keeps Proposals consistent" (T/Proposals.hs:41-45)."""
    ps = _gen_proposals(r, 0, 30)
    gais = frozenset(proposals_ids(ps)[-4:])
    ps2, _ = proposals_remove_with_descendants(gais, ps)
    assert proposals_size(ps2) == proposals_size(ps) - len(gais)
    assert _tree_consistent(ps2) is None


@SETTINGS
@given(st.randoms(use_true_random=False))
def test_removing_root_nodes_keeps_proposals_consistent(r: random.Random) -> None:
    """Removal: "Removing root nodes keeps Proposals consistent" (T/Proposals.hs:46-50)."""
    ps = _gen_proposals(r, 0, 30)
    gais = frozenset(proposals_ids(ps)[:4])
    ps2, _ = proposals_remove_with_descendants(gais, ps)
    assert proposals_size(ps2) <= proposals_size(ps)
    assert _tree_consistent(ps2) is None


@SETTINGS
@given(st.randoms(use_true_random=False))
def test_adding_votes_preserves_consistency(r: random.Random) -> None:
    """Enactment: "Adding votes preserves consistency" (T/Proposals.hs:56-63)."""
    ps, to_enact, _, _ = _proposals_for_enactment(r)
    cred = KeyHashObj(KeyHash(r.randbytes(28)))
    voter = r.choice(
        [CommitteeVoter(cred), DRepVoter(cred), StakePoolVoter(KeyHash(r.randbytes(28)))]
    )
    vote = Vote(r.randrange(3))
    if to_enact:
        ps2 = proposals_add_vote(voter, vote, to_enact[0].gas_id, ps)
        assert _tree_consistent(ps2) is None


@SETTINGS
@given(st.randoms(use_true_random=False))
def test_enacting_exhaustive_lineages_reduces_proposals_to_their_roots(r: random.Random) -> None:
    """Enactment: "Enacting exhaustive lineages reduces Proposals to their roots" (T/Proposals.hs:64-72)."""
    ps, to_enact, to_remove, to_retain = _proposals_for_enactment(r)
    ps2, enacted, removed_due_to_enactment, expired_removed = proposals_apply_enactment(
        to_enact, frozenset(), ps
    )
    assert expired_removed == {}
    assert enacted == {g.gas_id: g for g in to_enact}
    assert set(removed_due_to_enactment) == to_remove
    assert proposals_size(ps2) == len(to_retain)
    assert _tree_consistent(ps2) is None


@SETTINGS
@given(st.randoms(use_true_random=False))
def test_expiring_compliments_of_exhaustive_lineages_keeps_proposals_consistent(
    r: random.Random,
) -> None:
    """Enactment: "Expiring compliments of exhaustive lineages keeps proposals consistent".

    T/Proposals.hs:77-90.
    """
    ps, to_enact, to_remove, to_retain = _proposals_for_enactment(r)
    ps2, enacted, removed_due_to_enactment, expired_removed = proposals_apply_enactment(
        (), to_remove, ps
    )
    assert enacted == {}
    assert removed_due_to_enactment == {}
    assert set(expired_removed) == to_remove
    assert ps2 == proposals_remove_with_descendants(to_remove, ps)[0]
    enact_map = {g.gas_id: g for g in to_enact}
    empty, enacted_map = proposals_remove_with_descendants(frozenset(enact_map), ps2)
    assert proposals_size(empty) == len(to_retain)
    assert enacted_map == enact_map


@SETTINGS
@given(st.randoms(use_true_random=False))
def test_enacting_and_expiring_conflicting_proposals_does_not_lead_to_removal_due_to_enactment(
    r: random.Random,
) -> None:
    """Enactment: "Enacting and expiring conflicting proposals does not lead to removal due to
    enactment" (T/Proposals.hs:95-103).
    """
    ps, to_enact, to_remove, to_retain = _proposals_for_enactment(r)
    ps2, enacted, enacted_removed, expired_removed = proposals_apply_enactment(
        to_enact, to_remove, ps
    )
    assert set(expired_removed) == to_remove
    assert enacted_removed == {}
    assert enacted == {g.gas_id: g for g in to_enact}
    assert proposals_size(ps2) == len(to_retain)
    assert all(proposals_lookup_id(g, ps2) is not None for g in to_retain)


# ---------------------------------------------------------------------------
# OMap order (describe "OMap.Strict",
# vendor/cardano-ledger/libs/cardano-data/test/Test/Cardano/Data/OMap/StrictSpec.hs)
# ---------------------------------------------------------------------------


@SETTINGS
@given(st.randoms(use_true_random=False))
def test_snoc_duplicate_is_a_no_op_and_snoc_prime_adjusts_in_place(r: random.Random) -> None:
    """OMap "when snoc-ing: adding a duplicate results in a no-op" (StrictSpec.hs:50-58) and
    "snoc' - (||>)" (StrictSpec.hs:114-120: a member is ``adjust (const i)``, which keeps
    the key's position, Data/OMap/Strict.hs:313-314 doctest).

    ``|>`` is the fold of ``ConwayGovState``'s proposals decoder (Proposals.hs:404), so
    a repeated id keeps the first action in its place; ``||>`` is ``proposalsAddAction``'s
    (Proposals.hs:312), so re-adding an id replaces it in place.
    """
    gass = [_gas(r, InfoAction()) for _ in range(r.randint(2, 8))]
    i = r.randrange(len(gass))
    dup = dataclasses.replace(gass[i], gas_proposed_in=gass[i].gas_proposed_in + 1)
    kept = _snoc_all([*gass, dup])
    assert list(kept.items()) == [(g.gas_id, g) for g in gass]
    replaced = _omap_snoc_replace(kept, dup)
    assert list(replaced) == [g.gas_id for g in gass]
    assert replaced[dup.gas_id] is dup


@SETTINGS
@given(st.randoms(use_true_random=False))
def test_adding_a_vote_keeps_proposal_order(r: random.Random) -> None:
    """``proposalsAddVote`` is ``OMap.adjust`` with the key unchanged (Proposals.hs:416-417),
    which replaces the value in place: "adjust" (StrictSpec.hs:100-105) and its doctest
    ``adjust adjustingFn 1 m`` (Data/OMap/Strict.hs:313-314). The order is the
    ratification order, so a vote must never move an action.
    """
    ps = _gen_proposals(r, 2, 30)
    ids = proposals_ids(ps)
    gai = ids[r.randrange(len(ids))]
    cred = KeyHashObj(KeyHash(r.randbytes(28)))
    ps2 = proposals_add_vote(DRepVoter(cred), Vote.VOTE_YES, gai, ps)
    assert proposals_ids(ps2) == ids
    assert proposals_lookup_id(gai, ps2).gas_drep_votes[cred] == Vote.VOTE_YES  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# describe "Conway governance actions reordering" (T/GovActionReorderSpec.hs:20-37)
# ---------------------------------------------------------------------------


def _priorities(gass: Sequence[GovActionState]) -> list[int]:
    return [action_priority(g.gas_proposal_procedure.gov_action) for g in gass]


@SETTINGS
@given(st.randoms(use_true_random=False), st.integers(0, 30))
def test_reorder_preserves_length_and_sorts_by_priority(r: random.Random, n: int) -> None:
    """Haskell: "preserves length when reordered", "sorts by priority" (GovActionReorderSpec.hs:23-29)."""
    actions = _arbitrary_gass(r, n)
    reordered = reorder_actions(actions)
    assert len(reordered) == len(actions)
    assert sorted(_priorities(actions)) == _priorities(reordered)


@SETTINGS
@given(st.randoms(use_true_random=False), st.integers(0, 30))
def test_same_priority_actions_are_not_rearranged(r: random.Random, n: int) -> None:
    """Haskell: "same priority actions are not rearranged" (GovActionReorderSpec.hs:30-34).

    Haskell's property compares ``reorderActions`` with itself; this checks what its name
    states, against the input order: ``sortOn`` is stable.
    """
    actions = _arbitrary_gass(r, n + 1)
    prio = _priorities(actions[:1])[0]
    same = [g for g in actions if _priorities([g])[0] == prio]
    assert [g for g in reorder_actions(actions) if _priorities([g])[0] == prio] == same


@SETTINGS
@given(st.randoms(use_true_random=False))
def test_orders_actions_correctly_with_shuffles(r: random.Random) -> None:
    """Haskell: "orders actions correctly with shuffles" (GovActionReorderSpec.hs:35-37)."""
    gass = _all_priorities(r)
    shuffled = list(gass)
    r.shuffle(shuffled)
    assert reorder_actions(gass) == reorder_actions(shuffled)
    # actionPriority (Internal.hs:540-547): NoConfidence, UpdateCommittee,
    # NewConstitution, HardForkInitiation, ParameterChange, TreasuryWithdrawals, InfoAction.
    assert [type(g.gas_proposal_procedure.gov_action) for g in reorder_actions(shuffled)] == [
        NoConfidence,
        UpdateCommittee,
        NewConstitution,
        HardForkInitiation,
        ParameterChange,
        TreasuryWithdrawals,
        InfoAction,
    ]
