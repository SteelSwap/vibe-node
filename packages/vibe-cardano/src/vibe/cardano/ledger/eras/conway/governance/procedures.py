"""Conway governance wire types: the contract for ``Cardano.Ledger.Conway.Governance.Procedures``.

These are the canonical definitions of the procedure types (rework plan §2.3,
conflict 17): the ledger state lane (m7.4.3) adds only ``GovActionState``,
``Proposals``, ``EnactState`` and ``RatifyState`` and imports everything here.
Module m7.1.9 (certs-governance) fills the decoder stubs.

Haskell counterpart (11.2.4 pins, ``P`` =
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs).

Placeholders until other contracts merge (each switches in the PR that lands
the type, per CONVENTIONS §1):

* ``Coin`` and ``EpochNo`` are ``int``; ``UnitInterval`` is ``fractions.Fraction``;
  ``ProtVer`` is ``(major, minor)`` (ledger base types, m7.4.1).
* ``PParamsUpdate`` is ``object`` (ledger pparams, m7.4.2, rework plan §2.3
  conflict 18).
* ``StrictMaybe`` is ``X | None``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, IntEnum
from fractions import Fraction
from typing import NewType

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.memo_bytes import SafeHash
from vibe.cardano.ledger.core.address import AccountAddress
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.keys import KeyHash, ScriptHash
from vibe.cardano.ledger.core.tx_in import TxId

__haskell_api__ = "Cardano.Ledger.Conway.Governance.Procedures"


@dataclass(frozen=True, slots=True)
class Anchor:
    """A URL and the hash of the document it points to.

    Haskell defines ``Anchor`` in ``Cardano.Ledger.BaseTypes``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:991-994);
    the plan places it with the governance wire types it is used by.

    Attributes:
        url: ``anchorUrl`` (a ``Url``: text of at most 128 bytes).
        data_hash: ``anchorDataHash`` (``SafeHash AnchorData``, 32 bytes).
    """

    url: str
    data_hash: SafeHash


@dataclass(frozen=True, slots=True, order=True)
class GovActionId:
    """The id of a governance action: the proposing tx and the proposal's index.

    Haskell: ``data GovActionId = GovActionId {gaidTxId :: !TxId, gaidGovActionIx ::
    !GovActionIx}`` with ``GovActionIx`` a ``Word16`` (P:160, 174-177); codec P:181-196.
    """

    tx_id: TxId
    gov_action_ix: int


class GovActionPurpose(Enum):
    """The purpose index of ``GovPurposeId``.

    Haskell: ``data GovActionPurpose = PParamUpdatePurpose | HardForkPurpose |
    CommitteePurpose | ConstitutionPurpose`` (P:671-676), used only as a type
    index; it has no CBOR form.
    """

    PPARAM_UPDATE = "PParamUpdatePurpose"
    HARD_FORK = "HardForkPurpose"
    COMMITTEE = "CommitteePurpose"
    CONSTITUTION = "ConstitutionPurpose"


GovPurposeId = NewType("GovPurposeId", GovActionId)
"""The id of the last enacted action of one purpose, as a new action names it.

Haskell: ``newtype GovPurposeId (p :: GovActionPurpose) = GovPurposeId
{unGovPurposeId :: GovActionId}`` (P:704-707); its CBOR is the ``GovActionId``'s
(``deriving newtype``, P:711-714). The purpose index ``p`` is not modelled
(like key roles); the ``GovAction`` field it appears in fixes it.
"""


@dataclass(frozen=True, slots=True)
class CommitteeVoter:
    """Haskell: ``CommitteeVoter !(Credential HotCommitteeRole)`` (P:352)."""

    credential: Credential


@dataclass(frozen=True, slots=True)
class DRepVoter:
    """Haskell: ``DRepVoter !(Credential DRepRole)`` (P:353)."""

    credential: Credential


@dataclass(frozen=True, slots=True)
class StakePoolVoter:
    """Haskell: ``StakePoolVoter !(KeyHash StakePool)`` (P:354)."""

    pool_id: KeyHash


Voter = CommitteeVoter | DRepVoter | StakePoolVoter
"""Who casts a vote. Haskell: ``data Voter`` (P:351-354); codec P:384-406."""


class Vote(IntEnum):
    """Haskell: ``data Vote = VoteNo | VoteYes | Abstain`` (P:411-414), encoded as 0/1/2."""

    VOTE_NO = 0
    VOTE_YES = 1
    ABSTAIN = 2


@dataclass(frozen=True, slots=True)
class VotingProcedure:
    """One vote with an optional anchor.

    Haskell: ``data VotingProcedure era = VotingProcedure {vProcVote, vProcAnchor}``
    (P:485-488); codec P:495-512.
    """

    vote: Vote
    anchor: Anchor | None


@dataclass(frozen=True, slots=True)
class VotingProcedures:
    """All votes in a transaction, by voter and then by action.

    Haskell: ``newtype VotingProcedures era = VotingProcedures {unVotingProcedures ::
    Map Voter (Map GovActionId (VotingProcedure era))}`` (P:431-433); codec
    P:447-455 (non-empty inner maps).
    """

    procedures: Mapping[Voter, Mapping[GovActionId, VotingProcedure]]


@dataclass(frozen=True, slots=True)
class Constitution:
    """Haskell: ``data Constitution era = Constitution {constitutionAnchor,
    constitutionGuardrailsScriptHash}`` (P:1008-1011); codec P:1044-1061.
    """

    anchor: Anchor
    guardrails_script_hash: ScriptHash | None


@dataclass(frozen=True, slots=True)
class ParameterChange:
    """Haskell: ``ParameterChange (StrictMaybe (GovPurposeId 'PParamUpdatePurpose))
    (PParamsUpdate era) (StrictMaybe ScriptHash)`` (P:873-880).
    """

    prev_gov_action_id: GovPurposeId | None
    pparams_update: object
    guardrails_script_hash: ScriptHash | None


@dataclass(frozen=True, slots=True)
class HardForkInitiation:
    """Haskell: ``HardForkInitiation (StrictMaybe (GovPurposeId 'HardForkPurpose))
    ProtVer`` (P:881-886).
    """

    prev_gov_action_id: GovPurposeId | None
    protocol_version: tuple[int, int]


@dataclass(frozen=True, slots=True)
class TreasuryWithdrawals:
    """Haskell: ``TreasuryWithdrawals (Map AccountAddress Coin) (StrictMaybe ScriptHash)``
    (P:887-891).
    """

    withdrawals: Mapping[AccountAddress, int]
    guardrails_script_hash: ScriptHash | None


@dataclass(frozen=True, slots=True)
class NoConfidence:
    """Haskell: ``NoConfidence (StrictMaybe (GovPurposeId 'CommitteePurpose))`` (P:892-895)."""

    prev_gov_action_id: GovPurposeId | None


@dataclass(frozen=True, slots=True)
class UpdateCommittee:
    """Haskell: ``UpdateCommittee (StrictMaybe (GovPurposeId 'CommitteePurpose))
    (Set (Credential ColdCommitteeRole)) (Map (Credential ColdCommitteeRole) EpochNo)
    UnitInterval`` (P:896-905).
    """

    prev_gov_action_id: GovPurposeId | None
    members_to_remove: frozenset[Credential]
    members_to_add: Mapping[Credential, int]
    threshold: Fraction


@dataclass(frozen=True, slots=True)
class NewConstitution:
    """Haskell: ``NewConstitution (StrictMaybe (GovPurposeId 'ConstitutionPurpose))
    (Constitution era)`` (P:906-910).
    """

    prev_gov_action_id: GovPurposeId | None
    constitution: Constitution


@dataclass(frozen=True, slots=True)
class InfoAction:
    """Haskell: ``InfoAction`` (P:911)."""


GovAction = (
    ParameterChange
    | HardForkInitiation
    | TreasuryWithdrawals
    | NoConfidence
    | UpdateCommittee
    | NewConstitution
    | InfoAction
)
"""A governance action. Haskell: ``data GovAction era`` (P:872-912); codec P:935-1006,
tags 0-6 in constructor order."""


@dataclass(frozen=True, slots=True)
class ProposalProcedure:
    """A governance proposal.

    Haskell: ``data ProposalProcedure era = ProposalProcedure {pProcDeposit,
    pProcReturnAddr, pProcGovAction, pProcAnchor}`` (P:543-548); codec P:567-589.

    Attributes:
        deposit: ``pProcDeposit`` (Coin, lovelace).
        return_addr: ``pProcReturnAddr``.
        gov_action: ``pProcGovAction``.
        anchor: ``pProcAnchor``.
    """

    deposit: int
    return_addr: AccountAddress
    gov_action: GovAction
    anchor: Anchor


def decode_voting_procedures(d: Decoder) -> VotingProcedures:
    """Haskell: ``DecCBOR (VotingProcedures era)`` (P:447-455)."""
    raise NotImplementedError("m7.1.9 certs-governance")


def decode_proposal_procedure(d: Decoder) -> ProposalProcedure:
    """Haskell: ``DecCBOR (ProposalProcedure era)`` (P:567-580)."""
    raise NotImplementedError("m7.1.9 certs-governance")


def decode_gov_action(d: Decoder) -> GovAction:
    """Haskell: ``DecCBOR (GovAction era)`` (P:935-985)."""
    raise NotImplementedError("m7.1.9 certs-governance")
