"""The Conway GOV rule: a transaction's proposals and votes against the active proposals.

GOV judges the governance part of one transaction, after CERTS: each proposal procedure
in order (bootstrap restriction, hard-fork succession, well-formedness, return and
withdrawal accounts, deposit, network ids, guardrails script hash, committee update,
then the proposal trees' ancestry), then every vote (voters that exist, actions that
exist, the bootstrap restriction, expiry, which voter kinds may vote on which action).
Its state is the ``Proposals``; votes are recorded, and the votes of DReps the
transaction unregisters are removed from every action.

Every check is a non-fatal predicate (``?!``, ``failOnNonEmpty``, ``runTest``): under
``ValidateAll`` all of them run and their failures accumulate in program order, and a
proposal whose ancestry check fails leaves the proposals unchanged so the next one is
judged against the same state (``proposals <$ failBecause``).

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.Gov``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Gov.hs, ``G``
below): ``GovEnv`` G:149-157, ``ConwayGovPredFailure`` G:177-226 with its CBOR
G:235-298, ``ConwayGovEvent`` G:300-307, ``GovSignal`` G:312-316, the ``STS`` instance
G:334-354, the helpers G:356-443, ``conwayGovTransition`` G:445-631 and
``isBootstrapAction``, ``checkDisallowedVotes``, ``unelectedCommitteeVoters``,
``preceedingHardFork`` G:633-695. The voting-allowed predicates are
``Cardano.Ledger.Conway.Governance.Internal`` (``isVotingAllowed``,
``isStakePoolVotingAllowed``, ``isCommitteeVotingAllowed``, ``isDRepVotingAllowed``,
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:350-527)
and ``authorizedElectedHotCommitteeCredentials``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:583-595).

The LEDGER rule builds the environment (Conway Rules/Ledger.hs:405-428): the
transaction id, the current epoch, the current parameters, the constitution's
guardrails script hash, the certificate state *after* CERTS, and the committee. The
signal is typed: decoding a transaction's proposals and votes is M7.1.9's, embedding
GOV in LEDGER is M7.4.21's. Nothing on the live path calls this rule before checkpoint
C2.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.address import AccountAddress
from vibe.cardano.ledger.core.base_types import EpochInterval, Mismatch, Network, ProtVer
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.keys import ScriptHash
from vibe.cardano.ledger.core.state.account import is_account_registered
from vibe.cardano.ledger.core.state.cert_state import (
    CommitteeState,
    authorized_hot_committee_credentials,
)
from vibe.cardano.ledger.core.state_codec import (
    cred_ord,
    enc_account_address,
    enc_coin,
    enc_credential,
)
from vibe.cardano.ledger.core.tx_in import TxId
from vibe.cardano.ledger.eras.conway.era import (
    hardfork_conway_bootstrap_phase,
    hardfork_conway_disallow_unelected_committee_from_voting,
)
from vibe.cardano.ledger.eras.conway.governance import _wire
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    CommitteeVoter,
    DRepVoter,
    GovAction,
    GovActionId,
    GovPurposeId,
    HardForkInitiation,
    InfoAction,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    ProposalProcedure,
    TreasuryWithdrawals,
    UpdateCommittee,
    Voter,
    VotingProcedures,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    GovRelation,
    Proposals,
    proposals_actions_map,
    proposals_add_action,
    proposals_add_vote,
    proposals_lookup_id,
    to_prev_gov_action_ids,
)
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.pparams import (
    ConwayPParams,
    StakePoolGroup,
    modified_pp_groups,
    pp_u_well_formed,
)
from vibe.cardano.ledger.eras.conway.tx_cert import ConwayUnRegDRep
from vibe.cardano.ledger.eras.shelley.pparams import pv_can_follow, succ_version
from vibe.cardano.ledger.small_steps import STS, Rule

__all__ = [
    "GOV",
    "ConflictingCommitteeUpdate",
    "ConwayGovEvent",
    "ConwayGovPredFailure",
    "DisallowedProposalDuringBootstrap",
    "DisallowedVoters",
    "DisallowedVotesDuringBootstrap",
    "ExpirationEpochTooSmall",
    "GovActionsDoNotExist",
    "GovEnv",
    "GovNewProposals",
    "GovRemovedVotes",
    "GovSignal",
    "InvalidGuardrailsScriptHash",
    "InvalidPrevGovActionId",
    "MalformedProposal",
    "ProposalCantFollow",
    "ProposalDepositIncorrect",
    "ProposalProcedureNetworkIdMismatch",
    "ProposalReturnAccountDoesNotExist",
    "TreasuryWithdrawalReturnAccountsDoNotExist",
    "TreasuryWithdrawalsNetworkIdMismatch",
    "UnelectedCommitteeVoters",
    "VotersDoNotExist",
    "VotingOnExpiredGovAction",
    "ZeroTreasuryWithdrawals",
    "action_well_formed",
    "authorized_elected_hot_committee_credentials",
    "check_bootstrap_proposal",
    "check_bootstrap_votes",
    "check_disallowed_votes",
    "check_guardrails_script_hash",
    "check_policy",
    "check_voters_are_valid",
    "check_votes_are_not_for_expired_actions",
    "conway_gov_transition",
    "enc_conway_gov_pred_failure",
    "is_bootstrap_action",
    "is_committee_voting_allowed",
    "is_drep_voting_allowed",
    "is_stake_pool_voting_allowed",
    "mk_gov_action_state",
    "preceeding_hard_fork",
    "unelected_committee_voters",
]


# ---------------------------------------------------------------------------
# Environment and signal
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GovEnv:
    """``data GovEnv era = GovEnv {geTxId, geEpoch, gePParams, geGuardrailsScriptHash,
    geCertState, geCommittee}`` (G:149-157).

    ``ge_cert_state`` is the ``ConwayCertState`` after CERTS (Ledger.hs:405-428): the
    vote checks see the DReps, pools and hot keys the transaction's own certificates
    registered. ``ge_committee`` is ``StrictMaybe Committee`` (``None`` = ``SNothing``).
    """

    ge_tx_id: TxId
    ge_epoch: int
    ge_pparams: ConwayPParams
    ge_guardrails_script_hash: ScriptHash | None
    ge_cert_state: Any
    ge_committee: Committee | None


@dataclass(frozen=True, slots=True)
class GovSignal:
    """``data GovSignal era = GovSignal {gsVotingProcedures, gsProposalProcedures,
    gsCertificates}`` (G:312-316).

    ``gs_proposal_procedures`` is the transaction's ``OSet``: insertion order, which
    numbers the new actions (``indexedGovProps``, Procedures.hs:535-541).
    ``gs_certificates`` are the transaction's certificates (only ``UnRegDRepTxCert`` is
    read, to drop the unregistered DReps' votes).
    """

    gs_voting_procedures: VotingProcedures
    gs_proposal_procedures: Sequence[ProposalProcedure]
    gs_certificates: Sequence[Any]


# ---------------------------------------------------------------------------
# ConwayGovPredFailure (G:177-226), in constructor order; CBOR tags 0-18
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GovActionsDoNotExist:
    """``GovActionsDoNotExist (NonEmpty GovActionId)``: votes on unknown actions. Tag 0."""

    gov_action_ids: tuple[GovActionId, ...]


@dataclass(frozen=True, slots=True)
class MalformedProposal:
    """``MalformedProposal (GovAction era)``: ``ppuWellFormed`` failed. Tag 1."""

    gov_action: GovAction


@dataclass(frozen=True, slots=True)
class ProposalProcedureNetworkIdMismatch:
    """``ProposalProcedureNetworkIdMismatch AccountAddress Network``. Tag 2."""

    account: AccountAddress
    network: Network


@dataclass(frozen=True, slots=True)
class TreasuryWithdrawalsNetworkIdMismatch:
    """``TreasuryWithdrawalsNetworkIdMismatch (NonEmptySet AccountAddress) Network``. Tag 3."""

    accounts: frozenset[AccountAddress]
    network: Network


@dataclass(frozen=True, slots=True)
class ProposalDepositIncorrect:
    """``ProposalDepositIncorrect (Mismatch RelEQ Coin)``. Tag 4 (the mismatch inline)."""

    mismatch: Mismatch[Coin]


@dataclass(frozen=True, slots=True)
class DisallowedVoters:
    """``DisallowedVoters (NonEmpty (Voter, GovActionId))``: a voter kind that may not
    vote on that action. Tag 5.
    """

    votes: tuple[tuple[Voter, GovActionId], ...]


@dataclass(frozen=True, slots=True)
class ConflictingCommitteeUpdate:
    """``ConflictingCommitteeUpdate (NonEmptySet (Credential ColdCommitteeRole))``:
    members both removed and added. Tag 6.
    """

    members: frozenset[Credential]


@dataclass(frozen=True, slots=True)
class ExpirationEpochTooSmall:
    """``ExpirationEpochTooSmall (NonEmptyMap (Credential ColdCommitteeRole) EpochNo)``:
    new members whose expiry is not after the current epoch. Tag 7.
    """

    members: Mapping[Credential, int]


@dataclass(frozen=True, slots=True)
class InvalidPrevGovActionId:
    """``InvalidPrevGovActionId (ProposalProcedure era)``: the parent is not in the
    proposal's tree. Tag 8.
    """

    proposal: ProposalProcedure


@dataclass(frozen=True, slots=True)
class VotingOnExpiredGovAction:
    """``VotingOnExpiredGovAction (NonEmpty (Voter, GovActionId))``. Tag 9."""

    votes: tuple[tuple[Voter, GovActionId], ...]


@dataclass(frozen=True, slots=True)
class ProposalCantFollow:
    """``ProposalCantFollow (StrictMaybe (GovPurposeId 'HardForkPurpose)) (Mismatch RelGT
    ProtVer)``: the proposed version cannot follow the previous one. Tag 10 (the
    mismatch inline).
    """

    prev_gov_action_id: GovPurposeId | None
    mismatch: Mismatch[ProtVer]


@dataclass(frozen=True, slots=True)
class InvalidGuardrailsScriptHash:
    """``InvalidGuardrailsScriptHash (StrictMaybe ScriptHash) (StrictMaybe ScriptHash)``:
    the proposal's hash, then the constitution's. Tag 11.
    """

    got: ScriptHash | None
    expected: ScriptHash | None


@dataclass(frozen=True, slots=True)
class DisallowedProposalDuringBootstrap:
    """``DisallowedProposalDuringBootstrap (ProposalProcedure era)`` (PV 9). Tag 12."""

    proposal: ProposalProcedure


@dataclass(frozen=True, slots=True)
class DisallowedVotesDuringBootstrap:
    """``DisallowedVotesDuringBootstrap (NonEmpty (Voter, GovActionId))`` (PV 9). Tag 13."""

    votes: tuple[tuple[Voter, GovActionId], ...]


@dataclass(frozen=True, slots=True)
class VotersDoNotExist:
    """``VotersDoNotExist (NonEmpty Voter)``: voters not in the ledger state. Tag 14."""

    voters: tuple[Voter, ...]


@dataclass(frozen=True, slots=True)
class ZeroTreasuryWithdrawals:
    """``ZeroTreasuryWithdrawals (GovAction era)``: withdrawals summing to zero. Tag 15."""

    gov_action: GovAction


@dataclass(frozen=True, slots=True)
class ProposalReturnAccountDoesNotExist:
    """``ProposalReturnAccountDoesNotExist AccountAddress`` (from PV 10). Tag 16."""

    account: AccountAddress


@dataclass(frozen=True, slots=True)
class TreasuryWithdrawalReturnAccountsDoNotExist:
    """``TreasuryWithdrawalReturnAccountsDoNotExist (NonEmpty AccountAddress)`` (from PV 10).
    Tag 17.
    """

    accounts: tuple[AccountAddress, ...]


@dataclass(frozen=True, slots=True)
class UnelectedCommitteeVoters:
    """``UnelectedCommitteeVoters (NonEmpty (Credential HotCommitteeRole))`` (from PV 11).
    Tag 18.
    """

    hot_credentials: tuple[Credential, ...]


ConwayGovPredFailure = (
    GovActionsDoNotExist
    | MalformedProposal
    | ProposalProcedureNetworkIdMismatch
    | TreasuryWithdrawalsNetworkIdMismatch
    | ProposalDepositIncorrect
    | DisallowedVoters
    | ConflictingCommitteeUpdate
    | ExpirationEpochTooSmall
    | InvalidPrevGovActionId
    | VotingOnExpiredGovAction
    | ProposalCantFollow
    | InvalidGuardrailsScriptHash
    | DisallowedProposalDuringBootstrap
    | DisallowedVotesDuringBootstrap
    | VotersDoNotExist
    | ZeroTreasuryWithdrawals
    | ProposalReturnAccountDoesNotExist
    | TreasuryWithdrawalReturnAccountsDoNotExist
    | UnelectedCommitteeVoters
)
"""``data ConwayGovPredFailure era`` (G:177-226); the union is in constructor order."""

_TAGS: Mapping[type, int] = MappingProxyType(
    {cls: i for i, cls in enumerate(ConwayGovPredFailure.__args__)}  # type: ignore[attr-defined]
)


# ---------------------------------------------------------------------------
# CBOR (EncCBOR (ConwayGovPredFailure era), G:258-298; DecCBOR G:235-256)
# ---------------------------------------------------------------------------


def _enc_list(e: Enc, xs: Sequence[Any], enc: Callable[[Enc, Any], None]) -> None:
    """``EncCBOR (NonEmpty a)`` = ``encodeList`` (definite up to 23, then indefinite)."""
    e.list_(xs, enc)


def _enc_vote_pair(e: Enc, p: tuple[Voter, GovActionId]) -> None:
    """``EncCBOR (a, b)``: ``[voter, govActionId]`` (EncCBOR.hs:228-229)."""
    e.list_len(2)
    e.raw(_wire.enc_voter(p[0]))
    e.raw(_wire.enc_gov_action_id(p[1]))


def _enc_prot_ver(e: Enc, pv: ProtVer) -> None:
    """``EncCBOR ProtVer`` (``CBORGroup``): ``[major, minor]`` (BaseTypes.hs:214-245)."""
    e.list_len(2)
    e.word(pv.major)
    e.word(pv.minor)


def _enc_script_hash_maybe(e: Enc, h: ScriptHash | None) -> None:
    """``EncCBOR (StrictMaybe ScriptHash)`` = ``encodeStrictMaybe``: ``[]`` or ``[hash]``."""
    e.strict_maybe(h, lambda e, x: e.bytes_(bytes(x)))


def _enc_account_set(e: Enc, accounts: Set[AccountAddress]) -> None:
    """``EncCBOR (NonEmptySet AccountAddress)`` = ``encodeSet`` (tag 258 from version 9)."""
    e.set_(accounts, enc_account_address, key=_wire.account_address_key)


def enc_conway_gov_pred_failure(e: Enc, f: ConwayGovPredFailure) -> None:
    """``EncCBOR (ConwayGovPredFailure era)``: ``Sum`` with tags 0-18 (G:258-298).

    ``Sum c t !> To x`` is ``[t, x]``; ``ToGroup`` writes a ``Mismatch``'s two fields
    inline (BaseTypes.hs:875-877), so ``ProposalDepositIncorrect`` is ``[4, supplied,
    expected]`` and ``ProposalCantFollow`` ``[10, prev, supplied, expected]``.
    """
    tag = _TAGS[type(f)]
    match f:
        case GovActionsDoNotExist(gids):
            e.list_len(2), e.word(tag)
            _enc_list(e, gids, lambda e, g: e.raw(_wire.enc_gov_action_id(g)))
        case MalformedProposal(ga) | ZeroTreasuryWithdrawals(ga):
            e.list_len(2), e.word(tag)
            e.raw(_wire.enc_gov_action(ga))
        case ProposalProcedureNetworkIdMismatch(acct, nid):
            e.list_len(3), e.word(tag)
            enc_account_address(e, acct)
            e.word(int(nid))
        case TreasuryWithdrawalsNetworkIdMismatch(accts, nid):
            e.list_len(3), e.word(tag)
            _enc_account_set(e, accts)
            e.word(int(nid))
        case ProposalDepositIncorrect(mm):
            e.list_len(3), e.word(tag)
            enc_coin(e, mm.supplied)
            enc_coin(e, mm.expected)
        case DisallowedVoters(votes) | VotingOnExpiredGovAction(votes):
            e.list_len(2), e.word(tag)
            _enc_list(e, votes, _enc_vote_pair)
        case DisallowedVotesDuringBootstrap(votes):
            e.list_len(2), e.word(tag)
            _enc_list(e, votes, _enc_vote_pair)
        case ConflictingCommitteeUpdate(members):
            e.list_len(2), e.word(tag)
            e.set_(members, enc_credential, key=cred_ord)
        case ExpirationEpochTooSmall(members):
            e.list_len(2), e.word(tag)
            e.map_(members, enc_credential, lambda e, n: e.word(n), key=cred_ord)
        case InvalidPrevGovActionId(proposal) | DisallowedProposalDuringBootstrap(proposal):
            e.list_len(2), e.word(tag)
            e.raw(_wire.enc_proposal_procedure(proposal))
        case ProposalCantFollow(prev, mm):
            e.list_len(4), e.word(tag)
            e.strict_maybe(prev, lambda e, g: e.raw(_wire.enc_gov_action_id(g)))
            _enc_prot_ver(e, mm.supplied)
            _enc_prot_ver(e, mm.expected)
        case InvalidGuardrailsScriptHash(got, expected):
            e.list_len(3), e.word(tag)
            _enc_script_hash_maybe(e, got)
            _enc_script_hash_maybe(e, expected)
        case VotersDoNotExist(voters):
            e.list_len(2), e.word(tag)
            _enc_list(e, voters, lambda e, v: e.raw(_wire.enc_voter(v)))
        case ProposalReturnAccountDoesNotExist(acct):
            e.list_len(2), e.word(tag)
            enc_account_address(e, acct)
        case TreasuryWithdrawalReturnAccountsDoNotExist(accts):
            e.list_len(2), e.word(tag)
            _enc_list(e, accts, enc_account_address)
        case UnelectedCommitteeVoters(creds):
            e.list_len(2), e.word(tag)
            _enc_list(e, creds, enc_credential)
        case _:
            raise TypeError(f"not a ConwayGovPredFailure: {f!r}")


# ---------------------------------------------------------------------------
# Events (G:300-307)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GovNewProposals:
    """``GovNewProposals !TxId !(Proposals era)``: the proposals after the transaction."""

    tx_id: TxId
    proposals: Proposals


@dataclass(frozen=True, slots=True)
class GovRemovedVotes:
    """``GovRemovedVotes !TxId !(Set (Voter, GovActionId)) !(Set (Credential DRepRole))``:
    the votes this transaction replaced, and the DReps whose votes it removed.
    """

    tx_id: TxId
    replaced_votes: frozenset[tuple[Voter, GovActionId]]
    unregistered_dreps: frozenset[Credential]


ConwayGovEvent = GovNewProposals | GovRemovedVotes
"""``data ConwayGovEvent era`` (G:300-307)."""


# ---------------------------------------------------------------------------
# Voting-allowed predicates (Governance/Internal.hs:350-527)
# ---------------------------------------------------------------------------


def is_stake_pool_voting_allowed(action: GovAction) -> bool:
    """``isStakePoolVotingAllowed`` (Internal.hs:356-366): ``isVotingAllowed`` of
    ``votingStakePoolThresholdInternal emptyPParams False``.

    Only the constructor matters for whether voting is allowed (Internal.hs:385-412):
    ``NewConstitution`` and ``TreasuryWithdrawals`` are ``NoVotingAllowed``; a
    ``ParameterChange`` is ``NoVotingAllowed`` unless it modifies a parameter of the
    security group; every other action has a threshold or ``NoVotingThreshold``.
    """
    if isinstance(action, NewConstitution | TreasuryWithdrawals):
        return False
    if isinstance(action, ParameterChange):
        return any(
            g.stake_pool_group == StakePoolGroup.SecurityGroup
            for g in modified_pp_groups(action.pparams_update)  # type: ignore[arg-type]
        )
    return True


def is_committee_voting_allowed(
    current_epoch: int, committee_state: CommitteeState, action: GovAction
) -> bool:
    """``isCommitteeVotingAllowed`` (Internal.hs:414-430): ``isVotingAllowed`` of
    ``votingCommitteeThresholdInternal currentEpoch def SNothing committeeState``.

    With no committee the threshold of every other action is ``NoVotingThreshold``
    (Internal.hs:458-485), so only ``NoConfidence`` and ``UpdateCommittee``
    (``NoVotingAllowed``) are disallowed; the epoch and committee state do not matter.
    """
    del current_epoch, committee_state
    return not isinstance(action, NoConfidence | UpdateCommittee)


def is_drep_voting_allowed(action: GovAction) -> bool:
    """``isDRepVotingAllowed`` (Internal.hs:487-497): every action has a DRep threshold
    or ``NoVotingThreshold`` (``InfoAction``, Internal.hs:516-534), so DReps may vote on
    all of them (the bootstrap phase restricts them separately, :func:`check_bootstrap_votes`).
    """
    del action
    return True


def authorized_elected_hot_committee_credentials(
    committee: Committee | None, committee_state: CommitteeState
) -> frozenset[Credential]:
    """The hot keys authorized by the cold keys of the elected committee's members.

    Haskell: ``authorizedElectedHotCommitteeCredentials`` (Governance.hs:583-595):
    ``SNothing`` gives the empty set; otherwise ``authorizedHotCommitteeCredentials`` of
    ``csCommitteeCreds `Map.intersection` committeeMembers``.
    """
    if committee is None:
        return frozenset()
    members = committee.committee_members
    return frozenset(
        authorized_hot_committee_credentials(
            CommitteeState(
                {c: a for c, a in committee_state.cs_committee_creds.items() if c in members}
            )
        )
    )


# ---------------------------------------------------------------------------
# Helpers (G:356-443, 633-695). A ``Test`` is a list of failures (empty = Success).
# ---------------------------------------------------------------------------


def _pv_of(pp: ConwayPParams) -> ProtVer:
    return pp.cpp_protocol_version


def _as_prot_ver(pv: Any) -> ProtVer:
    # ``HardForkInitiation``'s field is ``(major, minor)`` until the base types land.
    return pv if isinstance(pv, ProtVer) else ProtVer(*pv)


def _as_coin(c: Any) -> Coin:
    return c if isinstance(c, Coin) else Coin(int(c))


def _gas_action(gas: GovActionState) -> GovAction:
    """``gasAction`` (Procedures.hs:268-269)."""
    return gas.gas_proposal_procedure.gov_action


def check_disallowed_votes(
    votes: Sequence[tuple[Voter, GovActionState]],
    failure: Callable[[tuple[tuple[Voter, GovActionId], ...]], ConwayGovPredFailure],
    can_be_voted_on_by: Callable[[GovActionState, Voter], bool],
) -> list[ConwayGovPredFailure]:
    """``checkDisallowedVotes`` (G:641-650): ``failureOnNonEmpty`` of the votes, in
    order, that ``can_be_voted_on_by`` rejects.
    """
    bad = tuple((v, gas.gas_id) for v, gas in votes if not can_be_voted_on_by(gas, v))
    return [failure(bad)] if bad else []


def check_votes_are_not_for_expired_actions(
    current_epoch: int, votes: Sequence[tuple[Voter, GovActionState]]
) -> list[ConwayGovPredFailure]:
    """``checkVotesAreNotForExpiredActions`` (G:356-362): ``curEpoch <= gasExpiresAfter``."""
    return check_disallowed_votes(
        votes, VotingOnExpiredGovAction, lambda gas, _v: current_epoch <= gas.gas_expires_after
    )


def check_voters_are_valid(
    current_epoch: int,
    committee_state: CommitteeState,
    votes: Sequence[tuple[Voter, GovActionState]],
) -> list[ConwayGovPredFailure]:
    """``checkVotersAreValid`` (G:364-376): each voter kind's voting-allowed predicate."""

    def ok(gas: GovActionState, voter: Voter) -> bool:
        action = _gas_action(gas)
        if isinstance(voter, CommitteeVoter):
            return is_committee_voting_allowed(current_epoch, committee_state, action)
        if isinstance(voter, DRepVoter):
            return is_drep_voting_allowed(action)
        return is_stake_pool_voting_allowed(action)

    return check_disallowed_votes(votes, DisallowedVoters, ok)


def is_bootstrap_action(action: GovAction) -> bool:
    """``isBootstrapAction`` (G:633-639): ``ParameterChange``, ``HardForkInitiation``,
    ``InfoAction``.
    """
    return isinstance(action, ParameterChange | HardForkInitiation | InfoAction)


def check_bootstrap_votes(
    pp: ConwayPParams, votes: Sequence[tuple[Voter, GovActionState]]
) -> list[ConwayGovPredFailure]:
    """``checkBootstrapVotes`` (G:378-391): in the bootstrap phase a DRep may vote only
    on an ``InfoAction``, any other voter only on a bootstrap action.
    """
    if not hardfork_conway_bootstrap_phase(_pv_of(pp)):
        return []

    def ok(gas: GovActionState, voter: Voter) -> bool:
        action = _gas_action(gas)
        if isinstance(voter, DRepVoter):
            return isinstance(action, InfoAction)
        return is_bootstrap_action(action)

    return check_disallowed_votes(votes, DisallowedVotesDuringBootstrap, ok)


def action_well_formed(pv: ProtVer, ga: GovAction) -> list[ConwayGovPredFailure]:
    """``actionWellFormed`` (G:393-399): a ``ParameterChange``'s update must pass
    ``ppuWellFormed``; every other action is well formed.
    """
    if isinstance(ga, ParameterChange) and not pp_u_well_formed(pv, ga.pparams_update):  # type: ignore[arg-type]
        return [MalformedProposal(ga)]
    return []


def mk_gov_action_state(
    action_id: GovActionId,
    proposal: ProposalProcedure,
    expiry_interval: EpochInterval,
    cur_epoch: int,
) -> GovActionState:
    """``mkGovActionState`` (G:401-418): no votes, proposed in ``cur_epoch``, expiring
    after ``addEpochInterval cur_epoch expiry_interval``.
    """
    from vibe.cardano.ledger.core.base_types import add_epoch_interval

    return GovActionState(
        gas_id=action_id,
        gas_committee_votes=MappingProxyType({}),
        gas_drep_votes=MappingProxyType({}),
        gas_stake_pool_votes=MappingProxyType({}),
        gas_proposal_procedure=proposal,
        gas_proposed_in=cur_epoch,
        gas_expires_after=add_epoch_interval(cur_epoch, expiry_interval),
    )


def check_guardrails_script_hash(
    expected_hash: ScriptHash | None, actual_hash: ScriptHash | None
) -> list[ConwayGovPredFailure]:
    """``checkGuardrailsScriptHash`` (G:420-426): the proposal's hash must be the
    constitution's; the failure lists the proposal's first.
    """
    if actual_hash == expected_hash:
        return []
    return [InvalidGuardrailsScriptHash(actual_hash, expected_hash)]


#: ``checkPolicy`` (G:428-433), deprecated in favour of ``checkGuardrailsScriptHash``.
check_policy = check_guardrails_script_hash


def check_bootstrap_proposal(
    pp: ConwayPParams, proposal: ProposalProcedure
) -> list[ConwayGovPredFailure]:
    """``checkBootstrapProposal`` (G:435-443): in the bootstrap phase only bootstrap
    actions may be proposed.
    """
    if hardfork_conway_bootstrap_phase(_pv_of(pp)) and not is_bootstrap_action(
        proposal.gov_action
    ):
        return [DisallowedProposalDuringBootstrap(proposal)]
    return []


def unelected_committee_voters(
    committee: Committee | None,
    committee_state: CommitteeState,
    voting_procedures: VotingProcedures,
) -> frozenset[Credential]:
    """The committee voters whose hot key no elected member authorized.

    Haskell: ``unelectedCommitteeVoters`` (G:652-665).
    """
    elected = authorized_elected_hot_committee_credentials(committee, committee_state)
    return frozenset(
        v.credential
        for v in voting_procedures.procedures
        if isinstance(v, CommitteeVoter) and v.credential not in elected
    )


def preceeding_hard_fork(
    pp: ConwayPParams,
    pgaids: GovRelation[GovPurposeId | None],
    ps: Proposals,
    action: GovAction,
) -> tuple[GovPurposeId | None, ProtVer, ProtVer] | None:
    """For a ``HardForkInitiation``: its parent, its version and the version it must
    follow; ``None`` for any other action, or when the parent is not a hard fork
    (another check reports that).

    The version to follow is the current one when the parent is the last enacted hard
    fork, or when the proposed major is above ``succVersion`` of the current major
    (``Just new > succVersion cur``; ``Nothing`` compares below every ``Just``);
    otherwise it is the parent proposal's.

    Haskell: ``preceedingHardFork`` (G:667-695, the name's spelling is Haskell's).
    """
    if not isinstance(action, HardForkInitiation):
        return None
    m_prev = action.prev_gov_action_id
    new_pv = _as_prot_ver(action.protocol_version)
    cur_pv = _pv_of(pp)
    succ = succ_version(cur_pv.major)
    if m_prev == pgaids.gr_hard_fork or succ is None or new_pv.major > succ:
        return m_prev, new_pv, cur_pv
    if m_prev is None:
        return None
    gas = proposals_lookup_id(m_prev, ps)
    if gas is None or not isinstance(_gas_action(gas), HardForkInitiation):
        return None
    return m_prev, new_pv, _as_prot_ver(_gas_action(gas).protocol_version)  # type: ignore[union-attr]


def _withdrawals_total(withdrawals: Mapping[AccountAddress, Any]) -> int:
    return sum(_as_coin(c).un_coin for c in withdrawals.values())


def _map_proposals(f: Callable[[GovActionState], GovActionState], ps: Proposals) -> Proposals:
    """``mapProposals`` (Proposals.hs:258-259): ``f`` over every action; trees unchanged."""
    return dataclasses.replace(
        ps, p_props=MappingProxyType({k: f(v) for k, v in ps.p_props.items()})
    )


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------


def _process_proposal(
    r: Rule,
    env: GovEnv,
    network: Network,
    prev_gov_action_ids: GovRelation[GovPurposeId | None],
    proposals: Proposals,
    idx: int,
    proposal: ProposalProcedure,
) -> Proposals:
    """``processProposal`` (G:483-566), one ``foldlM'`` step over ``indexedGovProps``."""
    pp = env.ge_pparams
    pv = _pv_of(pp)
    accounts = env.ge_cert_state.dstate.ds_accounts
    r.validate(check_bootstrap_proposal(pp, proposal))

    new_gaid = GovActionId(env.ge_tx_id, idx)

    # In a HardFork, check that the ProtVer can follow (G:488-499).
    bad_hard_fork = None
    phf = preceeding_hard_fork(pp, prev_gov_action_ids, proposals, proposal.gov_action)
    if phf is not None:
        prev_gaid, new_pv, prev_pv = phf
        if not pv_can_follow(prev_pv, new_pv):
            bad_hard_fork = ProposalCantFollow(prev_gaid, Mismatch(new_pv, prev_pv))
    r.fail_on_just(bad_hard_fork, lambda f: f)

    # PParamsUpdate well-formedness (G:501-502).
    r.validate(action_well_formed(pv, proposal.gov_action))

    ga = proposal.gov_action
    if not hardfork_conway_bootstrap_phase(pv):
        refund = proposal.return_addr
        r.check(
            lambda: is_account_registered(refund.account_id.credential, accounts),
            ProposalReturnAccountDoesNotExist(refund),
        )
        if isinstance(ga, TreasuryWithdrawals):
            # ``Map.keys`` of the filtered map: ascending ``AccountAddress`` order.
            unregistered = [
                a
                for a in sorted(ga.withdrawals, key=_wire.account_address_key)
                if not is_account_registered(a.account_id.credential, accounts)
            ]
            r.fail_on_non_empty(unregistered, TreasuryWithdrawalReturnAccountsDoNotExist)

    # Deposit check (G:522-530).
    expected_deposit = Coin(pp.cpp_gov_action_deposit.un_compact_coin)
    supplied = _as_coin(proposal.deposit)
    r.check(
        supplied == expected_deposit,
        ProposalDepositIncorrect(Mismatch(supplied, expected_deposit)),
    )

    # Return address network id check (G:532-535).
    r.check(
        proposal.return_addr.network_id == network,
        ProposalProcedureNetworkIdMismatch(proposal.return_addr, network),
    )

    # Treasury withdrawals, committee updates, guardrails (G:537-559).
    if isinstance(ga, TreasuryWithdrawals):
        mismatched = frozenset(a for a in ga.withdrawals if a.network_id != network)
        r.fail_on_non_empty_set(
            mismatched, lambda m: TreasuryWithdrawalsNetworkIdMismatch(m, network)
        )
        r.validate(
            check_guardrails_script_hash(env.ge_guardrails_script_hash, ga.guardrails_script_hash)
        )
        r.check(_withdrawals_total(ga.withdrawals) != 0, ZeroTreasuryWithdrawals(ga))
    elif isinstance(ga, UpdateCommittee):
        conflicting = frozenset(ga.members_to_add) & frozenset(ga.members_to_remove)
        r.fail_on_non_empty_set(conflicting, ConflictingCommitteeUpdate)
        invalid = {
            c: ga.members_to_add[c]
            for c in sorted(ga.members_to_add, key=cred_ord)
            if ga.members_to_add[c] <= env.ge_epoch
        }
        r.fail_on_non_empty_map(invalid, ExpirationEpochTooSmall)
    elif isinstance(ga, ParameterChange):
        r.validate(
            check_guardrails_script_hash(env.ge_guardrails_script_hash, ga.guardrails_script_hash)
        )

    # Ancestry checks and accept proposal (G:561-566).
    action_state = mk_gov_action_state(
        new_gaid, proposal, pp.cpp_gov_action_lifetime, env.ge_epoch
    )
    updated = proposals_add_action(action_state, proposals)
    if updated is None:
        r.fail_because(InvalidPrevGovActionId(proposal))
        return proposals
    return updated


def _intern_voter(
    voter: Voter,
    known_committee: Set[Credential],
    known_dreps: Mapping[Credential, Any],
    known_pools: Mapping[Any, Any],
) -> bool:
    """``internVoter`` (G:593-596): whether the voter is in the ledger state."""
    if isinstance(voter, CommitteeVoter):
        return voter.credential in known_committee
    if isinstance(voter, DRepVoter):
        return voter.credential in known_dreps
    return voter.pool_id in known_pools


def _is_vote_replaced(voter: Voter, gas: GovActionState) -> bool:
    """``isVoteReplaced`` (G:579-583): the voter already voted on this action."""
    if isinstance(voter, CommitteeVoter):
        return voter.credential in gas.gas_committee_votes
    if isinstance(voter, DRepVoter):
        return voter.credential in gas.gas_drep_votes
    return voter.pool_id in gas.gas_stake_pool_votes


def conway_gov_transition(r: Rule) -> Proposals:
    """``conwayGovTransition`` (G:445-631).

    Order of the checks, which is the order of the failures:
    ``UnelectedCommitteeVoters`` (from PV 11), each proposal's checks in proposal order,
    then ``VotersDoNotExist``, ``GovActionsDoNotExist``, the bootstrap votes, votes on
    expired actions, and disallowed voters. Votes are judged against the proposals
    *after* this transaction's proposals (``proposalsActionsMap proposals``); only
    votes of known voters on known actions are checked further and recorded.
    """
    ctx = r.judgment_context()
    env: GovEnv = ctx.env
    st: Proposals = ctx.state
    sig: GovSignal = ctx.signal
    pp = env.ge_pparams
    pv = _pv_of(pp)
    prev_gov_action_ids = to_prev_gov_action_ids(st.p_roots)
    cert_state = env.ge_cert_state
    committee_state: CommitteeState = cert_state.vstate.vs_committee_state
    known_dreps = cert_state.vstate.vs_dreps
    known_pools = cert_state.pstate.ps_stake_pools
    known_committee = authorized_hot_committee_credentials(committee_state)

    network: Network = r.lift_sts(lambda g: g.network_id)

    vps = sig.gs_voting_procedures
    if hardfork_conway_disallow_unelected_committee_from_voting(pv):
        unelected = unelected_committee_voters(env.ge_committee, committee_state, vps)
        r.fail_on_non_empty(sorted(unelected, key=cred_ord), UnelectedCommitteeVoters)

    proposals = st
    for idx, proposal in enumerate(sig.gs_proposal_procedures):
        proposals = _process_proposal(
            r, env, network, prev_gov_action_ids, proposals, idx, proposal
        )

    # The voters split into known and unknown (``partitionEithers`` over
    # ``Map.toList``: ascending voters), then ``foldrVotingProcedures`` over the known
    # ones: a right fold, so every list below is in ascending (voter, action id) order.
    cur_gov_action_ids = proposals_actions_map(proposals)
    known_voters: list[Voter] = []
    unknown_voters: list[Voter] = []
    for voter in sorted(vps.procedures, key=_wire.voter_key):
        if _intern_voter(voter, known_committee, known_dreps, known_pools):
            known_voters.append(voter)
        else:
            unknown_voters.append(voter)
    unknown_gov_action_ids: list[GovActionId] = []
    known_votes_with_cast: list[tuple[Voter, Any, GovActionState]] = []
    replaced_votes: set[tuple[Voter, GovActionId]] = set()
    for voter in known_voters:
        votes = vps.procedures[voter]
        for gaid in sorted(votes):
            gas = cur_gov_action_ids.get(gaid)
            if gas is None:
                unknown_gov_action_ids.append(gaid)
                continue
            if _is_vote_replaced(voter, gas):
                replaced_votes.add((voter, gaid))
            known_votes_with_cast.append((voter, votes[gaid].vote, gas))
    known_votes = [(voter, gas) for voter, _vote, gas in known_votes_with_cast]

    r.fail_on_non_empty(unknown_voters, VotersDoNotExist)
    r.fail_on_non_empty(unknown_gov_action_ids, GovActionsDoNotExist)
    r.validate(check_bootstrap_votes(pp, known_votes))
    r.validate(check_votes_are_not_for_expired_actions(env.ge_epoch, known_votes))
    r.validate(check_voters_are_valid(env.ge_epoch, committee_state, known_votes))

    updated = proposals
    for voter, vote, gas in known_votes_with_cast:
        updated = proposals_add_vote(voter, vote, gas.gas_id, updated)
    unregistered_dreps = frozenset(
        c.credential for c in sig.gs_certificates if isinstance(c, ConwayUnRegDRep)
    )
    if unregistered_dreps:
        # ``gasDRepVotesL %~ (`Map.withoutKeys` unregisteredDReps)`` on every action.
        def cleanup(gas: GovActionState) -> GovActionState:
            return dataclasses.replace(
                gas,
                gas_drep_votes={
                    k: v for k, v in gas.gas_drep_votes.items() if k not in unregistered_dreps
                },
            )

        updated = _map_proposals(cleanup, updated)

    r.tell_event(GovNewProposals(env.ge_tx_id, updated))
    r.tell_event(GovRemovedVotes(env.ge_tx_id, frozenset(replaced_votes), unregistered_dreps))
    return updated


class GOV(STS):
    """``instance STS (GOV era)`` (G:334-354): ``State = Proposals``, ``Signal =
    GovSignal``, ``Environment = GovEnv``, ``BaseM = ShelleyBase`` (a ``Globals``; only
    ``networkId`` is read), ``PredicateFailure = ConwayGovPredFailure``, ``Event =
    ConwayGovEvent``; no initial rules, one transition rule.
    """

    name = "GOV"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        return (conway_gov_transition,)
