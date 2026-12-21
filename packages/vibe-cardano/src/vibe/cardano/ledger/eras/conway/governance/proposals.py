"""Active proposals and their trees: contract for ``Cardano.Ledger.Conway.Governance.Proposals``.

Also holds ``GovActionState`` and ``GovRelation``. Haskell defines both in
``Cardano.Ledger.Conway.Governance.Procedures``, but neither is a transaction wire type,
so they are state (plan §2.3 #17: m7.4.3 adds ``GovActionState``, ``Proposals``,
``EnactState``, ``RatifyState``; m7.1.9 owns the procedure wire types).

``Proposals`` is four proposal trees (one per ``GovActionPurpose``) over an
insertion-ordered map of action states. The order of ``p_props`` is consensus-relevant
(it is the ratification order), so it must be an insertion-ordered ``Mapping``.

Haskell: Cardano.Ledger.Conway.Governance.Proposals
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs).

Python representation: ``Map``/``OMap`` are ``Mapping`` (insertion-ordered for
``OMap``), ``Set`` is ``AbstractSet``, ``StrictSeq``/``Seq`` are ``Sequence``,
``StrictMaybe a`` is ``a | None``, ``EpochNo`` is ``int``. ``GovRelation`` is generic
over its field type (Haskell's ``GovRelation f`` is generic over the functor ``f``).

Forward references (not on ``main`` yet; named in annotations only, never imported):
``Coin``, ``CompactCoin`` (m7.4.0a ``ledger.core.coin``); ``Credential`` (m7.1.0
``ledger.core.credential``); ``KeyHash`` (m7.1.0 ``ledger.core.keys``);
``GovActionId``, ``GovPurposeId``, ``ProposalProcedure``, ``Vote``, ``Voter`` (m7.1.0
``ledger.eras.conway.governance.procedures``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass

__haskell_api__ = "Cardano.Ledger.Conway.Governance.Proposals"

_OWNER = "m7.4.3-conway-gov-types"


@dataclass(frozen=True, slots=True)
class GovActionState:
    """A proposed governance action with the votes cast on it so far.

    Haskell: Cardano.Ledger.Conway.Governance.Procedures.GovActionState
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs:232-241,
    codec :308-346).
    """

    gas_id: GovActionId
    gas_committee_votes: Mapping[Credential, Vote]
    gas_drep_votes: Mapping[Credential, Vote]
    gas_stake_pool_votes: Mapping[KeyHash, Vote]
    gas_proposal_procedure: ProposalProcedure
    gas_proposed_in: int
    gas_expires_after: int


@dataclass(frozen=True, slots=True)
class GovRelation[T]:
    """One value per governance purpose; encoded as a 4-element list in this order.

    Haskell: Cardano.Ledger.Conway.Governance.Procedures.GovRelation
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs:730-745,
    codec :785-807).
    """

    gr_pparam_update: T
    gr_hard_fork: T
    gr_committee: T
    gr_constitution: T


@dataclass(frozen=True, slots=True)
class PRoot[A]:
    """Root of one proposal tree: the last enacted action of that purpose, and its children.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.PRoot
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:170-178).
    """

    pr_root: A | None
    pr_children: Set[A]


@dataclass(frozen=True, slots=True)
class PEdges[A]:
    """Parent and children of a non-root node of a proposal tree.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.PEdges
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:188-196).
    """

    pe_parent: A | None
    pe_children: Set[A]


@dataclass(frozen=True, slots=True)
class PGraph[A]:
    """All non-root nodes of one proposal tree, with their edges.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.PGraph
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:198-204).
    """

    un_p_graph: Mapping[A, PEdges[A]]


@dataclass(frozen=True, slots=True)
class Proposals:
    """The active proposals: action states in proposal order plus the four trees.

    Encoded as ``[prev_gov_action_ids, [gov_action_state ...]]``; the trees are rebuilt
    on decode by ``mkProposals``.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.Proposals
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:217-244,
    codec :385-406).
    """

    p_props: Mapping[GovActionId, GovActionState]
    p_roots: GovRelation[PRoot[GovPurposeId]]
    p_graph: GovRelation[PGraph[GovPurposeId]]


def mk_proposals(
    prev_gov_action_ids: GovRelation[GovPurposeId | None],
    props: Mapping[GovActionId, GovActionState],
) -> Proposals:
    """Build proposals from the enacted roots and the action states, checking the trees.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.mkProposals
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:338-356).
    """
    raise NotImplementedError(_OWNER)


def proposals_add_action(gas: GovActionState, proposals: Proposals) -> Proposals | None:
    """Add a new action; ``None`` if its parent is not in the tree of its purpose.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsAddAction
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:297-303).
    """
    raise NotImplementedError(_OWNER)


def proposals_add_vote(
    voter: Voter, vote: Vote, gai: GovActionId, proposals: Proposals
) -> Proposals:
    """Record a vote; a no-op if the action is not present.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsAddVote
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:408-429).
    """
    raise NotImplementedError(_OWNER)


def proposals_remove_with_descendants(
    gais: Set[GovActionId], proposals: Proposals
) -> tuple[Proposals, Mapping[GovActionId, GovActionState]]:
    """Remove actions and all their descendants; also returns what was removed.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsRemoveWithDescendants
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:465-483).
    """
    raise NotImplementedError(_OWNER)


def proposals_apply_enactment(
    enacted: Sequence[GovActionState], expired: Set[GovActionId], proposals: Proposals
) -> tuple[
    Proposals,
    Mapping[GovActionId, GovActionState],
    Mapping[GovActionId, GovActionState],
    Mapping[GovActionId, GovActionState],
]:
    """Promote enacted actions to roots, prune siblings and expired actions.

    Returns the new proposals and the enacted, removed-due-to-enactment and expired
    action states.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsApplyEnactment
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:486-556).
    """
    raise NotImplementedError(_OWNER)


def proposals_actions(proposals: Proposals) -> Sequence[GovActionState]:
    """Action states in proposal order.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsActions
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:557-562).
    """
    raise NotImplementedError(_OWNER)


def proposals_deposits(proposals: Proposals) -> Mapping[Credential, CompactCoin]:
    """Proposal deposits summed per return-account staking credential.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsDeposits
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:564-579).
    """
    raise NotImplementedError(_OWNER)


def proposals_ids(proposals: Proposals) -> Sequence[GovActionId]:
    """Action ids in proposal order.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsIds
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:581-585).
    """
    raise NotImplementedError(_OWNER)


def proposals_actions_map(proposals: Proposals) -> Mapping[GovActionId, GovActionState]:
    """Action states by id (unordered).

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsActionsMap
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:587-591).
    """
    raise NotImplementedError(_OWNER)


def proposals_size(proposals: Proposals) -> int:
    """Number of active actions.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsSize
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:593-594).
    """
    raise NotImplementedError(_OWNER)


def proposals_lookup_id(gai: GovActionId, proposals: Proposals) -> GovActionState | None:
    """The state of one action, if active.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsLookupId
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:596-600).
    """
    raise NotImplementedError(_OWNER)


def to_prev_gov_action_ids(
    roots: GovRelation[PRoot[GovPurposeId]],
) -> GovRelation[GovPurposeId | None]:
    """The last enacted action id of each purpose.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.toPrevGovActionIds
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:602-603).
    """
    raise NotImplementedError(_OWNER)


def from_prev_gov_action_ids(
    prev: GovRelation[GovPurposeId | None],
) -> GovRelation[PRoot[GovPurposeId]]:
    """Childless roots from the last enacted action ids.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.fromPrevGovActionIds
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:605-606).
    """
    raise NotImplementedError(_OWNER)
