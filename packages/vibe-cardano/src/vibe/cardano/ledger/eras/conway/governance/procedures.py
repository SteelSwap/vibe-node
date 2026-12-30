"""Conway governance wire types: the contract for ``Cardano.Ledger.Conway.Governance.Procedures``.

These are the canonical definitions of the procedure types (rework plan §2.3,
conflict 17): the ledger state lane (m7.4.3) adds only ``GovActionState``,
``Proposals``, ``EnactState`` and ``RatifyState`` and imports everything here.
Module m7.1.9 (certs-governance) fills the decoder stubs.

Haskell counterpart (11.2.4 pins, ``P`` =
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs).

Python representation: ``Coin`` and ``EpochNo`` are ``int``, ``StrictMaybe`` is
``X | None``. A decoded ``UpdateCommittee`` threshold is a ``UnitInterval`` and a
``HardForkInitiation`` version a ``ProtVer`` (``ledger.core.base_types``), a
``ParameterChange`` update a ``PParamsUpdate`` (``ledger.eras.conway.pparams``, whose
codec m7.4.2 owns; rework plan §2.3 conflict 18). Values built by hand may still use
``Fraction`` and ``(major, minor)``: the encoders accept both.

The decoders (m7.1.9) read the caller's ``Decoder`` at the caller's version, so the
transaction-body decoder (m7.1.11) can run them on the memoised body's key-19 and
key-20 slices with Haskell's failure offsets. Their leaf decoders are the governance
``_wire`` module's, imported when they run (contracts import only contracts at
import time).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, IntEnum
from fractions import Fraction
from typing import TYPE_CHECKING, NewType

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.memo_bytes import SafeHash
from vibe.cardano.core_types import Credential, KeyHash, ScriptHash, TxId
from vibe.cardano.ledger.core.address import AccountAddress

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import ProtVer, UnitInterval
    from vibe.cardano.ledger.eras.conway.pparams import PParamsUpdate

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
(``deriving newtype instance EncCBOR`` and ``DecCBOR`` of ``GovPurposeId``, P:711-714).
The purpose index ``p`` is not modelled (like key roles); the ``GovAction`` field it
appears in fixes it.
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
    pparams_update: PParamsUpdate
    guardrails_script_hash: ScriptHash | None


@dataclass(frozen=True, slots=True)
class HardForkInitiation:
    """Haskell: ``HardForkInitiation (StrictMaybe (GovPurposeId 'HardForkPurpose))
    ProtVer`` (P:881-886).
    """

    prev_gov_action_id: GovPurposeId | None
    protocol_version: ProtVer | tuple[int, int]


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
    threshold: UnitInterval | Fraction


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


def voter_ord(v: Voter) -> tuple[int, tuple[int, bytes]]:
    """Haskell's derived ``Ord Voter``: constructor order, then the credential or key hash.

    ``data Voter = CommitteeVoter .. | DRepVoter .. | StakePoolVoter ..`` (P:351-354);
    credentials in their derived ``Ord`` (``cred_ord``: ``ScriptHashObj`` first).
    """
    from vibe.cardano.ledger.core.credential import cred_ord

    if isinstance(v, CommitteeVoter):
        return (0, cred_ord(v.credential))
    if isinstance(v, DRepVoter):
        return (1, cred_ord(v.credential))
    return (2, (0, bytes(v.pool_id)))


def decode_voter(d: Decoder) -> Voter:
    """Haskell: ``DecCBOR Voter`` (P:384-392): ``decodeRecordSum "Voter"``, tags 0-4.

    Tags 0/1 are a committee hot key or script hash, 2/3 a DRep key or script hash,
    4 a pool key hash (each ``[tag, hash]``); tag 5, a pool script, fails.
    """
    from vibe.cardano.binary.coders import invalid_key
    from vibe.cardano.binary.decoder import decode_record_sum
    from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
    from vibe.cardano.ledger.eras.conway.governance._wire import dec_key_hash

    def by_tag(d: Decoder, tag: int) -> tuple[int, Voter]:
        if tag == 0:
            return 2, CommitteeVoter(key_hash_obj(dec_key_hash(d)))
        if tag == 1:
            return 2, CommitteeVoter(script_hash_obj(dec_key_hash(d)))
        if tag == 2:
            return 2, DRepVoter(key_hash_obj(dec_key_hash(d)))
        if tag == 3:
            return 2, DRepVoter(script_hash_obj(dec_key_hash(d)))
        if tag == 4:
            return 2, StakePoolVoter(dec_key_hash(d))
        if tag == 5:
            d.fail("Script objects are not allowed for StakePool votes")
        invalid_key(tag, "(Int,Voter)")

    return decode_record_sum(d, "Voter", by_tag)


def decode_voting_procedure(d: Decoder) -> VotingProcedure:
    """Haskell: ``DecCBOR (VotingProcedure era)`` (P:495-508): ``[vote, anchor / null]``.

    Below version 12 ``RecD`` (a definite array of 2); from 12 ``decodeRecordNamed``.
    """
    from vibe.cardano.binary.decoder import decode_null_strict_maybe
    from vibe.cardano.ledger.eras.conway.governance._wire import (
        dec_anchor,
        dec_vote,
        rec_d_below_12,
    )

    def body(d: Decoder) -> VotingProcedure:
        vote = dec_vote(d)
        return VotingProcedure(vote, decode_null_strict_maybe(d, dec_anchor))

    return rec_d_below_12(d, "VotingProcedure", 2, body)


def decode_voting_procedures(d: Decoder) -> VotingProcedures:
    """Haskell: ``DecCBOR (VotingProcedures era)`` (P:447-455).

    ``decodeMapByKey decCBOR`` over the voters; each voter's ``Map GovActionId
    VotingProcedure`` must be non-empty, else ``fail``. The outer map may be empty
    here: the transaction body refuses an empty field 19 itself (``bodyFields 19`` is a
    ``fieldGuarded``, Conway TxBody.hs:244-249, m7.1.11). Both maps follow ``decodeMap``'s version
    rules (from 9 a duplicate key fails) and iterate in Haskell ``Ord``.
    """
    from vibe.cardano.binary.decoder import decode_map, decode_map_by_key
    from vibe.cardano.ledger.eras.conway.governance._wire import dec_gov_action_id

    def votes(d: Decoder, voter: Voter) -> Mapping[GovActionId, VotingProcedure]:
        sub = decode_map(d, dec_gov_action_id, decode_voting_procedure)
        if not sub:
            d.fail(
                f"VotingProcedures require votes, but Voter: {show_voter(voter)} didn't have any"
            )
        return sub

    return VotingProcedures(decode_map_by_key(d, decode_voter, votes, voter_ord))


def show_voter(v: Voter) -> str:
    """Haskell's derived ``Show Voter`` (P:351-354), as the ``fail`` texts print it."""
    from vibe.cardano.ledger.core.credential import credential_hash, is_key_hash_obj

    def cred(c: Credential) -> str:
        h = bytes(credential_hash(c)).hex()
        if is_key_hash_obj(c):
            return f'KeyHashObj (KeyHash {{unKeyHash = "{h}"}})'
        return f'ScriptHashObj (ScriptHash "{h}")'

    if isinstance(v, CommitteeVoter):
        return f"CommitteeVoter ({cred(v.credential)})"
    if isinstance(v, DRepVoter):
        return f"DRepVoter ({cred(v.credential)})"
    return f'StakePoolVoter (KeyHash {{unKeyHash = "{bytes(v.pool_id).hex()}"}})'


def decode_proposal_procedure(d: Decoder) -> ProposalProcedure:
    """Haskell: ``DecCBOR (ProposalProcedure era)`` (P:567-580).

    ``[deposit, return account, gov action, anchor]``: below version 12 ``RecD`` (a
    definite array of 4), from 12 ``decodeRecordNamed``. ``Coin`` is ``decodeWord64``,
    the return account ``fromCborAccountAddress``.
    """
    from vibe.cardano.ledger.core.address import from_cbor_account_address
    from vibe.cardano.ledger.eras.conway.governance._wire import dec_anchor, rec_d_below_12

    def body(d: Decoder) -> ProposalProcedure:
        deposit = d.decode_word64()
        return_addr = from_cbor_account_address(d)
        gov_action = decode_gov_action(d)
        return ProposalProcedure(deposit, return_addr, gov_action, dec_anchor(d))

    return rec_d_below_12(d, "ProposalProcedure", 4, body)


def decode_gov_action(d: Decoder) -> GovAction:
    """Haskell: ``DecCBOR (GovAction era)`` (P:935-985).

    Below version 12 ``Summands "GovAction"``, from 12 ``decodeRecordSum "GovAction"``;
    both are ``decodeRecordSum`` (``decodeCount`` and ``decodeClosed`` of ``Summands``,
    cardano-ledger-binary Decoding/Coders.hs:479, 514), so one decoder serves both.
    Tags 0-6 in constructor order; each ``StrictMaybe`` field is
    ``decodeNullStrictMaybe``. The ``ParameterChange`` update is m7.4.2's
    ``PParamsUpdate.decode`` (``SparseKeyed``; an empty map decodes and GOV's
    ``ppuWellFormed`` rejects it), the ``HardForkInitiation`` version
    ``decodeProtVer @ConwayEra`` (a major above 12 fails).
    """
    from vibe.cardano.binary.coders import invalid_key
    from vibe.cardano.binary.decoder import (
        decode_map,
        decode_null_strict_maybe,
        decode_record_sum,
        decode_set,
    )
    from vibe.cardano.ledger.core.address import from_cbor_account_address
    from vibe.cardano.ledger.core.base_types import decode_prot_ver
    from vibe.cardano.ledger.core.credential import cred_ord, decode_credential
    from vibe.cardano.ledger.eras.conway.era import CONWAY_PROT_VER_HIGH
    from vibe.cardano.ledger.eras.conway.governance._wire import (
        account_address_key,
        dec_constitution,
        dec_gov_action_id,
        dec_script_hash,
        dec_unit_interval,
    )
    from vibe.cardano.ledger.eras.conway.pparams import PParamsUpdate

    def purpose(d: Decoder) -> GovPurposeId | None:
        return decode_null_strict_maybe(d, dec_gov_action_id)  # type: ignore[return-value]

    def policy(d: Decoder) -> ScriptHash | None:
        return decode_null_strict_maybe(d, dec_script_hash)

    def by_tag(d: Decoder, tag: int) -> tuple[int, GovAction]:
        if tag == 0:
            gid = purpose(d)
            ppu = PParamsUpdate.decode(d)
            return 4, ParameterChange(gid, ppu, policy(d))
        if tag == 1:
            gid = purpose(d)
            return 3, HardForkInitiation(gid, decode_prot_ver(d, CONWAY_PROT_VER_HIGH))
        if tag == 2:
            withdrawals = decode_map(
                d, from_cbor_account_address, lambda d: d.decode_word64(), account_address_key
            )
            return 3, TreasuryWithdrawals(withdrawals, policy(d))
        if tag == 3:
            return 2, NoConfidence(purpose(d))
        if tag == 4:
            gid = purpose(d)
            remove = decode_set(d, decode_credential, cred_ord)
            add = decode_map(d, decode_credential, lambda d: d.decode_word64(), cred_ord)
            return 5, UpdateCommittee(gid, remove, add, dec_unit_interval(d))
        if tag == 5:
            gid = purpose(d)
            return 3, NewConstitution(gid, dec_constitution(d))
        if tag == 6:
            return 1, InfoAction()
        invalid_key(tag, "(Int,(GovAction ConwayEra))")

    return decode_record_sum(d, "GovAction", by_tag)
