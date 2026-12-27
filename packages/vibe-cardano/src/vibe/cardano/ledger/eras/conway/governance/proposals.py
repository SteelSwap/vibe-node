"""Active proposals and their trees: contract for ``Cardano.Ledger.Conway.Governance.Proposals``.

Also holds ``GovActionState`` and ``GovRelation``. Haskell defines both in
``Cardano.Ledger.Conway.Governance.Procedures``, but neither is a transaction wire type,
so they are state (plan §2.3 #17: m7.4.3 adds ``GovActionState``, ``Proposals``,
``EnactState``, ``RatifyState``; m7.1.9 owns the procedure wire types).

``Proposals`` is four proposal trees (one per ``GovActionPurpose``) over an
insertion-ordered map of action states (Haskell's ``OMap``). The order of ``p_props``
is consensus-relevant (it is the ratification order), so it is an insertion-ordered
``Mapping`` and ``Proposals`` equality compares that order, as ``Eq (OMap k v)`` does.

Haskell: Cardano.Ledger.Conway.Governance.Proposals
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs),
``Data.OMap.Strict`` (vendor/cardano-ledger/libs/cardano-data/src/Data/OMap/Strict.hs).

Assertions: the Haskell functions guard their invariants with ``assert``, which is
compiled out unless cardano-ledger-conway is built with its ``asserts`` flag
(default ``False``, vendor/cardano-ledger/eras/conway/impl/cardano-ledger-conway.cabal:27-29,
135-136). The node runs without it, so these ports take the ``assert``'s fallback
value (an unknown id is skipped) instead of raising.

Python representation: ``Map``/``OMap`` are ``Mapping`` (insertion-ordered for
``OMap``), ``Set`` is ``frozenset``, ``StrictSeq``/``Seq`` are ``Sequence``,
``StrictMaybe a`` is ``a | None``, ``EpochNo`` is ``int``. ``GovRelation`` is generic
over its field type (Haskell's ``GovRelation f`` is generic over the functor ``f``).

CBOR (``encode_*``/``decode_*``) is that of the Conway protocol versions 9-11;
foreign leaves (credentials, procedures, ...) go through
``vibe.cardano.ledger.eras.conway.governance._wire``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoding import Decoder, DecoderErrorCustom
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.credential import cred_ord, decode_credential
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    CommitteeVoter,
    DRepVoter,
    GovActionId,
    GovPurposeId,
    HardForkInitiation,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    ProposalProcedure,
    StakePoolVoter,
    UpdateCommittee,
    Vote,
    Voter,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.coin import CompactCoin

__haskell_api__ = "Cardano.Ledger.Conway.Governance.Proposals"


def _w() -> Any:
    # Lazy: a contract module imports only contracts at import time.
    from vibe.cardano.ledger.eras.conway.governance import _wire

    return _wire


def _bd() -> Any:
    from vibe.cardano.binary import decoder

    return decoder


@dataclass(frozen=True, slots=True)
class GovActionState:
    """A proposed governance action with the votes cast on it so far.

    Encoded as the 7-element list of its fields in this order.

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


@dataclass(frozen=True, slots=True, eq=False)
class Proposals:
    """The active proposals: action states in proposal order plus the four trees.

    Encoded as ``[prev_gov_action_ids, [gov_action_state ...]]``; the trees are rebuilt
    on decode by ``mkProposals``. Equality compares ``p_props`` in order (``Eq (OMap
    k v)`` derives over the key sequence and the map, Data/OMap/Strict.hs:92-96).

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.Proposals
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:217-244,
    codec :385-406).
    """

    p_props: Mapping[GovActionId, GovActionState]
    p_roots: GovRelation[PRoot[GovPurposeId]]
    p_graph: GovRelation[PGraph[GovPurposeId]]

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Proposals):
            return NotImplemented
        return (
            list(self.p_props.items()) == list(other.p_props.items())
            and self.p_roots == other.p_roots
            and self.p_graph == other.p_graph
        )

    __hash__ = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# GovRelation helpers
# ---------------------------------------------------------------------------

_GR_FIELDS = ("gr_pparam_update", "gr_hard_fork", "gr_committee", "gr_constitution")


def hoist_gov_relation[A, B](f: Callable[[A], B], gr: GovRelation[A]) -> GovRelation[B]:
    """Apply ``f`` to each of the four fields.

    Haskell: Cardano.Ledger.Conway.Governance.Procedures.hoistGovRelation
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs:838-846).
    """
    return GovRelation(*(f(getattr(gr, name)) for name in _GR_FIELDS))


def _gr_set[A](gr: GovRelation[A], field: str, value: A) -> GovRelation[A]:
    return dataclasses.replace(gr, **{field: value})


def empty_proposals() -> Proposals:
    """``def :: Proposals era``: no actions, childless empty roots, empty graphs.

    Haskell: ``deriving anyclass Default`` on ``Proposals`` (Proposals.hs:240-244).
    """
    return Proposals(
        MappingProxyType({}),
        GovRelation(*(PRoot(None, frozenset()) for _ in _GR_FIELDS)),
        GovRelation(*(PGraph(MappingProxyType({})) for _ in _GR_FIELDS)),
    )


def with_gov_action_parent(gas: GovActionState) -> tuple[str, GovPurposeId | None] | None:
    """The purpose field and the parent an action names, or ``None`` if it has no purpose.

    ``TreasuryWithdrawals`` and ``InfoAction`` have no parent (``None``); the others map to
    their ``GovRelation`` field and their ``prev_gov_action_id``.

    Haskell: Cardano.Ledger.Conway.Governance.Procedures.withGovActionParent
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs:848-868).
    """
    ga = gas.gas_proposal_procedure.gov_action
    if isinstance(ga, ParameterChange):
        return "gr_pparam_update", ga.prev_gov_action_id
    if isinstance(ga, HardForkInitiation):
        return "gr_hard_fork", ga.prev_gov_action_id
    if isinstance(ga, NoConfidence | UpdateCommittee):
        return "gr_committee", ga.prev_gov_action_id
    if isinstance(ga, NewConstitution):
        return "gr_constitution", ga.prev_gov_action_id
    return None


# ---------------------------------------------------------------------------
# OMap operations (Data.OMap.Strict)
# ---------------------------------------------------------------------------


def _omap_snoc_replace(
    props: Mapping[GovActionId, GovActionState], gas: GovActionState
) -> Mapping[GovActionId, GovActionState]:
    """``(||>)``: append, or replace the value in place when the key exists (Strict.hs:194-205)."""
    out = dict(props)
    out[gas.gas_id] = gas
    return MappingProxyType(out)


def _omap_extract_keys(
    keys: Set[GovActionId], props: Mapping[GovActionId, GovActionState]
) -> tuple[Mapping[GovActionId, GovActionState], dict[GovActionId, GovActionState]]:
    """``extractKeys``: the OMap without ``keys`` (order kept) and the extracted ``Map``.

    Data/OMap/Strict.hs:277-285; the extracted map iterates in ascending key order.
    """
    retained = {k: v for k, v in props.items() if k not in keys}
    extracted = {k: props[k] for k in sorted(keys) if k in props}
    return MappingProxyType(retained), extracted


def _map_union(left: Mapping[Any, Any], right: Mapping[Any, Any]) -> dict[Any, Any]:
    """``Map.union``: left-biased, ascending keys."""
    merged = {**right, **left}
    return {k: merged[k] for k in sorted(merged)}


# ---------------------------------------------------------------------------
# Construction and update
# ---------------------------------------------------------------------------


def proposals_add_action(gas: GovActionState, proposals: Proposals) -> Proposals | None:
    """Add a new action; ``None`` if its parent is not in the tree of its purpose.

    The action is appended to the ``OMap`` (``||>``). If its parent is the root of its
    purpose's tree it becomes a root child; if the parent is a node of the tree it
    becomes that node's child; otherwise the addition fails. Actions without a purpose
    (``TreasuryWithdrawals``, ``InfoAction``) are only appended.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsAddAction and
    runProposalsAddAction
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:297-332).
    """
    ps_with_gas = dataclasses.replace(
        proposals, p_props=_omap_snoc_replace(proposals.p_props, gas)
    )
    purpose = with_gov_action_parent(gas)
    if purpose is None:
        return ps_with_gas
    field, parent = purpose
    new_id = GovPurposeId(gas.gas_id)
    root: PRoot[GovPurposeId] = getattr(proposals.p_roots, field)
    nodes = getattr(proposals.p_graph, field).un_p_graph
    if parent == root.pr_root:
        new_nodes = dict(nodes)
        new_nodes[new_id] = PEdges(parent, frozenset())
        return dataclasses.replace(
            ps_with_gas,
            p_roots=_gr_set(
                proposals.p_roots, field, PRoot(root.pr_root, root.pr_children | {new_id})
            ),
            p_graph=_gr_set(proposals.p_graph, field, PGraph(MappingProxyType(new_nodes))),
        )
    if parent is not None and parent in nodes:
        new_nodes = dict(nodes)
        # Map.insert newId (PEdges parent {}) . Map.adjust (children += newId) parentId:
        # the adjust runs first, then the insert.
        pe = new_nodes[parent]
        new_nodes[parent] = PEdges(pe.pe_parent, pe.pe_children | {new_id})
        new_nodes[new_id] = PEdges(parent, frozenset())
        return dataclasses.replace(
            ps_with_gas,
            p_graph=_gr_set(proposals.p_graph, field, PGraph(MappingProxyType(new_nodes))),
        )
    return None


def mk_proposals(
    prev_gov_action_ids: GovRelation[GovPurposeId | None],
    props: Mapping[GovActionId, GovActionState] | Iterable[GovActionState],
) -> Proposals:
    """Build proposals from the enacted roots and the action states, checking the trees.

    Adds each action in order with ``proposals_add_action``; fails (``MonadFail``) when
    an action's parent is unknown, or when the rebuilt map differs from the input.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.mkProposals
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:338-356).

    Raises:
        DecoderErrorCustom: on either failure (a decoder ``fail`` when decoding).
    """
    gass = list(props.values()) if isinstance(props, Mapping) else list(props)
    expected = list(props.items()) if isinstance(props, Mapping) else [(g.gas_id, g) for g in gass]
    ps = dataclasses.replace(
        empty_proposals(), p_roots=from_prev_gov_action_ids(prev_gov_action_ids)
    )
    for gas in gass:
        nxt = proposals_add_action(gas, ps)
        if nxt is None:
            raise DecoderErrorCustom(
                "Proposals", f"mkProposals: Could not add a proposal{gas.gas_id!r}"
            )
        ps = nxt
    if list(ps.p_props.items()) != expected:
        raise DecoderErrorCustom("Proposals", "mkProposals: OMap is malformed")
    return ps


def proposals_add_vote(
    voter: Voter, vote: Vote, gai: GovActionId, proposals: Proposals
) -> Proposals:
    """Record a vote (``Map.insert``: a voter's later vote replaces the earlier one).

    A no-op if the action is not present.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsAddVote
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:408-429).
    """
    gas = proposals.p_props.get(gai)
    if gas is None:
        return proposals
    if isinstance(voter, DRepVoter):
        updated = dataclasses.replace(
            gas, gas_drep_votes={**gas.gas_drep_votes, voter.credential: vote}
        )
    elif isinstance(voter, StakePoolVoter):
        updated = dataclasses.replace(
            gas, gas_stake_pool_votes={**gas.gas_stake_pool_votes, voter.pool_id: vote}
        )
    elif isinstance(voter, CommitteeVoter):
        updated = dataclasses.replace(
            gas, gas_committee_votes={**gas.gas_committee_votes, voter.credential: vote}
        )
    else:
        raise TypeError(f"not a Voter: {voter!r}")
    # OMap.adjust with the key unchanged replaces the value in place (Strict.hs:317-325).
    return dataclasses.replace(proposals, p_props=_omap_snoc_replace(proposals.p_props, updated))


def proposals_remove_ids(
    gais: Set[GovActionId], proposals: Proposals
) -> tuple[Proposals, dict[GovActionId, GovActionState]]:
    """Remove exactly these actions from the forest; also returns what was removed.

    Each removed action is unlinked from its parent (the root's children, or its parent
    node's children) and dropped from its tree's graph; its own children keep their
    edges (callers remove descendants too).

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsRemoveIds
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:435-462).
    """
    retained, removed = _omap_extract_keys(gais, proposals.p_props)
    roots, graph = proposals.p_roots, proposals.p_graph
    for gas in removed.values():
        purpose = with_gov_action_parent(gas)
        if purpose is None:
            continue
        field, parent = purpose
        gpi = GovPurposeId(gas.gas_id)
        root: PRoot[GovPurposeId] = getattr(roots, field)
        nodes = dict(getattr(graph, field).un_p_graph)
        nodes.pop(gpi, None)
        if parent == root.pr_root:
            roots = _gr_set(roots, field, PRoot(root.pr_root, root.pr_children - {gpi}))
        elif parent is not None and parent in nodes:
            pe = nodes[parent]
            nodes[parent] = PEdges(pe.pe_parent, pe.pe_children - {gpi})
        graph = _gr_set(graph, field, PGraph(MappingProxyType(nodes)))
    return Proposals(retained, roots, graph), removed


def proposals_remove_with_descendants(
    gais: Set[GovActionId], proposals: Proposals
) -> tuple[Proposals, Mapping[GovActionId, GovActionState]]:
    """Remove actions and all their descendants; also returns what was removed.

    Cannot remove enacted actions (roots). An id that is not active contributes no
    descendants (the ``assert False`` branch, compiled out in the node).

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsRemoveWithDescendants
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:465-483).
    """
    descendants: set[GovActionId] = set()
    for gai in gais:
        gas = proposals.p_props.get(gai)
        if gas is None:
            continue
        purpose = with_gov_action_parent(gas)
        if purpose is None:
            continue
        nodes = getattr(proposals.p_graph, purpose[0]).un_p_graph
        stack = [GovPurposeId(gai)]
        while stack:
            edges = nodes.get(stack.pop())
            if edges is None:
                continue
            for child in edges.pe_children:
                descendants.add(child)
                stack.append(child)
    return proposals_remove_ids(frozenset(gais) | descendants, proposals)


def proposals_apply_enactment(
    enacted: Sequence[GovActionState], expired: Set[GovActionId], proposals: Proposals
) -> tuple[
    Proposals,
    Mapping[GovActionId, GovActionState],
    Mapping[GovActionId, GovActionState],
    Mapping[GovActionId, GovActionState],
]:
    """Promote enacted actions to roots, prune siblings and expired actions.

    First the expired actions and their descendants are removed; then each enacted
    action, in order, becomes the root of its tree, and its siblings (with their
    descendants) are removed. Returns the new proposals and the enacted,
    removed-due-to-enactment and expired action states.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsApplyEnactment
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:486-556).
    """
    ps, expired_removed = proposals_remove_with_descendants(expired, proposals)
    enacted_map: dict[GovActionId, GovActionState] = {}
    removed_map: dict[GovActionId, GovActionState] = {}
    for gas in enacted:
        gai = gas.gas_id
        purpose = with_gov_action_parent(gas)
        if purpose is None:
            # enactWithoutRoot
            new_omap, enacted_action = _omap_extract_keys({gai}, ps.p_props)
            ps = dataclasses.replace(ps, p_props=new_omap)
            enacted_map = _map_union(enacted_map, enacted_action)
            continue
        # enactFromRoot
        field = purpose[0]
        gpi = GovPurposeId(gai)
        root: PRoot[GovPurposeId] = getattr(ps.p_roots, field)
        siblings = root.pr_children - {gai}
        edges = getattr(ps.p_graph, field).un_p_graph.get(gpi)
        new_root_children = edges.pe_children if edges is not None else frozenset()
        without_siblings, removed_actions = proposals_remove_with_descendants(siblings, ps)
        new_nodes = dict(getattr(without_siblings.p_graph, field).un_p_graph)
        new_nodes.pop(gpi, None)
        new_omap, enacted_action = _omap_extract_keys({gai}, without_siblings.p_props)
        ps = Proposals(
            new_omap,
            _gr_set(without_siblings.p_roots, field, PRoot(gpi, new_root_children)),
            _gr_set(without_siblings.p_graph, field, PGraph(MappingProxyType(new_nodes))),
        )
        enacted_map = _map_union(enacted_map, enacted_action)
        removed_map = _map_union(removed_map, removed_actions)
    return ps, enacted_map, removed_map, expired_removed


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def proposals_actions(proposals: Proposals) -> Sequence[GovActionState]:
    """Action states in proposal order.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsActions
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:557-562).
    """
    return tuple(proposals.p_props.values())


def proposals_deposits(proposals: Proposals) -> Mapping[Credential, CompactCoin]:
    """Proposal deposits summed per return-account staking credential.

    A deposit that does not fit a ``Word64`` counts as 0 (``fromMaybe (CompactCoin 0)
    . toCompact``).

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsDeposits
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:564-579).
    """
    from vibe.cardano.ledger.core.coin import Coin, CompactCoin, add_compact_coin

    out: dict[Credential, CompactCoin] = {}
    for gas in proposals.p_props.values():
        pp = gas.gas_proposal_procedure
        cred = pp.return_addr.account_id.credential
        deposit = pp.deposit if isinstance(pp.deposit, Coin) else Coin(pp.deposit)
        amount = deposit.to_compact() or CompactCoin(0)
        out[cred] = add_compact_coin(amount, out[cred]) if cred in out else amount
    return {c: out[c] for c in sorted(out, key=cred_ord)}


def proposals_ids(proposals: Proposals) -> Sequence[GovActionId]:
    """Action ids in proposal order.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsIds
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:581-585).
    """
    return tuple(proposals.p_props)


def proposals_actions_map(proposals: Proposals) -> Mapping[GovActionId, GovActionState]:
    """Action states by id (``OMap.toMap``: ascending ids, proposal order lost).

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsActionsMap
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:587-591).
    """
    return {k: proposals.p_props[k] for k in sorted(proposals.p_props)}


def proposals_size(proposals: Proposals) -> int:
    """Number of active actions.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsSize
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:593-594).
    """
    return len(proposals.p_props)


def proposals_lookup_id(gai: GovActionId, proposals: Proposals) -> GovActionState | None:
    """The state of one action, if active.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsLookupId
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:596-600).
    """
    return proposals.p_props.get(gai)


def proposals_with_purpose(
    field: str, proposals: Proposals
) -> Mapping[GovPurposeId, GovActionState]:
    """The active actions of one purpose, by purpose id: ``field`` is the
    ``GovRelation`` field (``"gr_committee"`` for ``grCommitteeL``, ...).

    Every node of the purpose's graph looked up in ``pProps`` (``Map.traverseWithKey``
    over ``unPGraph (pGraph ^. propL)``), in ``Map`` order. The graph and the actions are
    consistent by construction; Haskell's slow fallback for an inconsistent state
    (``assert False``) is not ported, a missing action raises ``KeyError``.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.proposalsWithPurpose
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:274-294).
    """
    graph = getattr(proposals.p_graph, field).un_p_graph
    return {pid: proposals.p_props[pid] for pid in sorted(graph)}


def to_prev_gov_action_ids(
    roots: GovRelation[PRoot[GovPurposeId]],
) -> GovRelation[GovPurposeId | None]:
    """The last enacted action id of each purpose.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.toPrevGovActionIds
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:602-603).
    """
    return hoist_gov_relation(lambda r: r.pr_root, roots)


def from_prev_gov_action_ids(
    prev: GovRelation[GovPurposeId | None],
) -> GovRelation[PRoot[GovPurposeId]]:
    """Childless roots from the last enacted action ids.

    Haskell: Cardano.Ledger.Conway.Governance.Proposals.fromPrevGovActionIds
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Proposals.hs:605-606).
    """
    return hoist_gov_relation(lambda r: PRoot(r, frozenset()), prev)


# ---------------------------------------------------------------------------
# CBOR
# ---------------------------------------------------------------------------


def encode_gov_action_state(gas: GovActionState) -> bytes:
    """``EncCBOR (GovActionState era)``: the 7 fields as a list (``Rec``).

    Vote maps are written in ascending key order (credentials: script hashes first).

    Haskell: Procedures.hs:333-343.
    """
    w = _w()
    return (
        b"\x87"
        + w.enc_gov_action_id(gas.gas_id)
        + w.enc_map(gas.gas_committee_votes, w.enc_credential, w.enc_vote, cred_ord)
        + w.enc_map(gas.gas_drep_votes, w.enc_credential, w.enc_vote, cred_ord)
        + w.enc_map(gas.gas_stake_pool_votes, w.enc_hash, w.enc_vote)
        + w.enc_proposal_procedure(gas.gas_proposal_procedure)
        + w.enc_word(gas.gas_proposed_in)
        + w.enc_word(gas.gas_expires_after)
    )


def decode_gov_action_state(d: Decoder) -> GovActionState:
    """``DecCBOR (GovActionState era)``: ``decodeRecordNamedT "GovActionState" (const 7)``.

    The vote maps use ``decodeMap`` (duplicate keys rejected from version 9).

    Haskell: Procedures.hs:308-331 (``decSharePlusCBOR``; ``decCBOR = decNoShareCBOR``).
    """
    w = _w()
    bd = _bd()

    def body(d: Decoder) -> GovActionState:
        gid = w.dec_gov_action_id(d)
        committee = bd.decode_map(d, decode_credential, w.dec_vote, cred_ord)
        dreps = bd.decode_map(d, decode_credential, w.dec_vote, cred_ord)
        pools = bd.decode_map(d, w.dec_key_hash, w.dec_vote)
        procedure = w.dec_proposal_procedure(d)
        proposed_in = w.dec_epoch_no(d)
        expires_after = w.dec_epoch_no(d)
        return GovActionState(gid, committee, dreps, pools, procedure, proposed_in, expires_after)

    return bd.decode_record_named(d, "GovActionState", lambda _: 7, body)


def encode_gov_relation[T](gr: GovRelation[T], enc: Callable[[T], bytes]) -> bytes:
    """``EncCBOR (GovRelation f)``: ``encodeListLen 4`` then the fields (Procedures.hs:797-807)."""
    return b"\x84" + b"".join(enc(getattr(gr, name)) for name in _GR_FIELDS)


def decode_gov_relation[T](d: Decoder, dec: Callable[[Decoder], T]) -> GovRelation[T]:
    """``DecCBOR (GovRelation f)``: ``decodeRecordNamed "GovRelation" (const 4)`` (Procedures.hs:785-795)."""

    def body(d: Decoder) -> GovRelation[T]:
        return GovRelation(dec(d), dec(d), dec(d), dec(d))

    return _bd().decode_record_named(d, "GovRelation", lambda _: 4, body)


def encode_prev_gov_action_ids(prev: GovRelation[GovPurposeId | None]) -> bytes:
    """``EncCBOR (GovRelation StrictMaybe)`` (Procedures.hs:797-807): four ``[]``/``[gaid]``."""
    w = _w()
    return encode_gov_relation(prev, lambda x: w.enc_strict_maybe(x, w.enc_gov_action_id))


def decode_prev_gov_action_ids(d: Decoder) -> GovRelation[GovPurposeId | None]:
    """``DecCBOR (GovRelation StrictMaybe)`` (Procedures.hs:785-795): four ``decodeStrictMaybe`` ids."""
    w = _w()
    bd = _bd()
    return decode_gov_relation(d, lambda d: bd.decode_strict_maybe(d, w.dec_gov_action_id))


def encode_proposals(proposals: Proposals) -> bytes:
    """``EncCBOR (Proposals era)``: ``encCBOR (toPrevGovActionIds roots, omap)``.

    The ``OMap`` is ``encodeStrictSeq`` of its values in order (Strict.hs:422-423).

    Haskell: Proposals.hs:385-388.
    """
    return (
        b"\x82"
        + encode_prev_gov_action_ids(to_prev_gov_action_ids(proposals.p_roots))
        + _w().enc_seq(list(proposals.p_props.values()), encode_gov_action_state)
    )


def _snoc_all(items: list[GovActionState]) -> dict[GovActionId, GovActionState]:
    # Folding ``OMap.|>`` (snoc): a repeated id keeps the first value and position
    # (Data/OMap/Strict.hs:179-184).
    out: dict[GovActionId, GovActionState] = {}
    for gas in items:
        out.setdefault(gas.gas_id, gas)
    return out


def decode_proposals(d: Decoder) -> Proposals:
    """``DecCBOR (Proposals era)``: ``decCBOR >>= uncurry mkProposals``.

    The pair is ``decodeTuple 2`` (a definite 2-element list below version 12,
    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/DecCBOR.hs:297-309);
    the ``OMap`` is ``decodeOMap`` (Data/OMap/Strict.hs:425-433): a list in which a
    repeated action id fails ("Final number of elements ...").

    Haskell: Proposals.hs:390-391.
    """
    bd = _bd()

    def omap(d: Decoder) -> dict[GovActionId, GovActionState]:
        def finalize(items: list[GovActionState]) -> tuple[int, dict[GovActionId, GovActionState]]:
            m = _snoc_all(items)
            return len(m), m

        return bd.decode_list_like_enforce_no_duplicates(
            d, lambda d: d.decode_list_len_or_indef(), decode_gov_action_state, finalize
        )

    def pair(d: Decoder) -> tuple[GovRelation[GovPurposeId | None], dict]:
        return decode_prev_gov_action_ids(d), omap(d)

    if d.version >= 12:
        prev, props = bd.decode_record_named(d, "Tuple", lambda _: 2, pair)
    else:
        d.decode_list_len_of(2)
        prev, props = pair(d)
    return mk_proposals(prev, props)


def decode_proposals_share(d: Decoder) -> Proposals:
    """``DecShareCBOR (Proposals era)``, the decoder ``ConwayGovState`` uses.

    ``decodeRecordNamedT "Proposals" (const 2)`` (definite or indefinite) of the
    previous ids and a list folded with ``OMap.|>``, which silently keeps the first of
    two actions with the same id; then ``mkProposals``.

    Haskell: Proposals.hs:393-406.
    """
    bd = _bd()

    def body(d: Decoder) -> Proposals:
        prev = decode_prev_gov_action_ids(d)
        props = _snoc_all(bd.decode_seq(d, decode_gov_action_state))
        return mk_proposals(prev, props)

    return bd.decode_record_named(d, "Proposals", lambda _: 2, body)
