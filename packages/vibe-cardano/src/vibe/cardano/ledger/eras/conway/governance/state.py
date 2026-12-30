"""Conway governance state: contract for ``Cardano.Ledger.Conway.Governance``.

Holds ``ConwayGovState`` (Conway's ``GovState era``), the ``Committee`` state record
and ``DefaultVote``, with their CBOR. The procedure wire types (``GovAction``,
``ProposalProcedure``, ``VotingProcedures``, ``Voter``, ``GovActionId``, ``Anchor``,
``Constitution``, ``GovPurposeId``) are m7.1.9's, in
``ledger.eras.conway.governance.procedures`` (plan §2.3 #17).

Haskell: Cardano.Ledger.Conway.Governance
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs), and
``Committee`` from Cardano.Ledger.Conway.Governance.Procedures
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs),
which ``Cardano.Ledger.Conway.Governance`` re-exports.

Forward references (named in annotations only, never imported): ``ConwayPParams``
(``ledger.eras.conway.pparams``, codec m7.4.2); ``UnitInterval``
(``ledger.core.base_types``); ``DRepPulsingState`` (the implementation module
``ledger.eras.conway.governance.drep_pulser``, m7.4.16);
``ConwayAccounts`` (m7.4.4, ``ledger.eras.conway.state.account``).
"""

# ruff: noqa: F821

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import cred_ord, decode_credential
from vibe.cardano.ledger.core.state.governance import (
    DefinitePParamsUpdate,
    FuturePParams,
    NoPParamsUpdate,
    PotentialPParamsUpdate,
    decode_future_pparams,
    encode_future_pparams,
)
from vibe.cardano.ledger.eras.conway.governance.enact import EnactState
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Constitution,
    HardForkInitiation,
    ParameterChange,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    Proposals,
    decode_proposals_share,
    encode_proposals,
    proposals_actions,
    to_prev_gov_action_ids,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.state.cert_state import Obligations
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolState
    from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState
    from vibe.cardano.ledger.eras.conway.tx_cert import DRep

__haskell_api__ = "Cardano.Ledger.Conway.Governance"


def _w() -> Any:
    # Lazy: a contract module imports only contracts at import time.
    from vibe.cardano.ledger.eras.conway.governance import _wire

    return _wire


def _bd() -> Any:
    from vibe.cardano.binary import decoder

    return decoder


@dataclass(frozen=True, slots=True)
class Committee:
    """Constitutional committee: member expiry epochs and the voting threshold.

    Haskell: Cardano.Ledger.Conway.Governance.Procedures.Committee
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs:613-620,
    codec :636-654).
    """

    committee_members: Mapping[Credential, int]
    committee_threshold: UnitInterval


@dataclass(frozen=True, slots=True)
class ConwayGovState:
    """Conway's governance state; encoded as a 7-element list in this field order.

    ``cgs_drep_pulsing_state`` is serialized in its completed form (Haskell forces the
    pulser before encoding).

    It is the ``EraGov ConwayEra`` instance (Governance.hs:409-424): the three pparams
    lenses are the properties below, and :meth:`obligation_gov_state` holds the proposal
    deposits, so ``next_epoch_pparams`` and ``total_obligation`` take it.

    Haskell: Cardano.Ledger.Conway.Governance.ConwayGovState
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:246-263,
    codec :341-373).
    """

    cgs_proposals: Proposals
    cgs_committee: Committee | None
    cgs_constitution: Constitution
    cgs_cur_pparams: ConwayPParams
    cgs_prev_pparams: ConwayPParams
    cgs_future_pparams: FuturePParams
    cgs_drep_pulsing_state: DRepPulsingState

    @property
    def cur_pparams(self) -> ConwayPParams:
        """``curPParamsGovStateL = cgsCurPParamsL`` (Governance.hs:412)."""
        return self.cgs_cur_pparams

    @property
    def prev_pparams(self) -> ConwayPParams:
        """``prevPParamsGovStateL = cgsPrevPParamsL`` (Governance.hs:414)."""
        return self.cgs_prev_pparams

    @property
    def future_pparams(self) -> FuturePParams:
        """``futurePParamsGovStateL = cgsFuturePParamsL`` (Governance.hs:416)."""
        return self.cgs_future_pparams

    def obligation_gov_state(self) -> Obligations:
        """The proposal deposits; the other three obligations are 0 (Governance.hs:418-424).

        ``oblProposal = foldMap' gasDeposit (proposalsActions (st ^. cgsProposalsL))``:
        an ``Integer`` ``Coin`` sum of every active action's ``pProcDeposit``.
        """
        from vibe.cardano.ledger.core.state.cert_state import Obligations

        total = sum(
            _coin_int(gas.gas_proposal_procedure.deposit)
            for gas in proposals_actions(self.cgs_proposals)
        )
        z = Coin(0)
        return Obligations(obl_stake=z, obl_pool=z, obl_drep=z, obl_proposal=Coin(total))


def _coin_int(c: Coin | int) -> int:
    # ``pProcDeposit`` is a Coin; the procedure wire type stores it as a plain int or Coin.
    return c.un_coin if isinstance(c, Coin) else int(c)


class DefaultVote(enum.IntEnum):
    """A pool's default vote, from its reward account's DRep delegation (CBOR word8).

    Haskell: Cardano.Ledger.Conway.Governance.DefaultVote
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:529-556).
    """

    DEFAULT_NO = 0
    DEFAULT_ABSTAIN = 1
    DEFAULT_NO_CONFIDENCE = 2


def get_ratify_state(gov_state: ConwayGovState) -> RatifyState:
    """The ratify state, completing the DRep pulser if needed.

    Haskell: Cardano.Ledger.Conway.Governance.getRatifyState
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:297-298).
    """
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import finish_drep_pulser

    return finish_drep_pulser(gov_state.cgs_drep_pulsing_state)[1]


def conway_gov_state_drep_distr_g(gov_state: ConwayGovState) -> Mapping[DRep, CompactCoin]:
    """The DRep distribution of the pulser, finished if needed (RATIFY is not run).

    Haskell: Cardano.Ledger.Conway.Governance.conwayGovStateDRepDistrG
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:292-295):
    ``psDRepDistr . fst . finishDRepPulser``, lazy in the ratify state.
    """
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import ps_drep_distr_g

    return ps_drep_distr_g(gov_state.cgs_drep_pulsing_state)


def predict_future_pparams(gov_state: ConwayGovState) -> ConwayGovState:
    """Re-predict next epoch's parameters from the DRep pulser, lazily.

    A ``NoPParamsUpdate`` or ``DefinitePParamsUpdate`` (already solidified) is kept: the
    state is returned as it is. Any ``PotentialPParamsUpdate`` is replaced by a lazy one
    (:meth:`PotentialPParamsUpdate.lazy`) whose thunk is Haskell's ``newFuturePParams``:
    ``rs = extractDRepPulsingState`` of this state's pulser, then
    ``ensCurPParams (rsEnactState rs)`` if any of ``rsEnacted`` is a ``ParameterChange``
    or a ``HardForkInitiation``, else ``Nothing``. Nothing is computed here: the thunk
    runs when ``solidifyFuturePParams`` (TICK, two stability windows before the epoch
    end) or the encoder reads it, so a pulser that is still running (``DRPulsing``) is
    not finished, and RATIFY not run, on every tick.

    Called by NEWEPOCH's ``newEpochTransition`` outside the boundary (NewEpoch.hs:154-166)
    and by ``setFreshDRepPulsingState`` (Governance.hs:462-497).

    Haskell: Cardano.Ledger.Conway.Governance.predictFuturePParams
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:300-327).
    """
    future = gov_state.cgs_future_pparams
    if isinstance(future, (NoPParamsUpdate, DefinitePParamsUpdate)):
        return gov_state
    pulsing = gov_state.cgs_drep_pulsing_state

    def new_future_pparams() -> ConwayPParams | None:
        from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
            extract_drep_pulsing_state,
        )

        ratify_state = extract_drep_pulsing_state(pulsing)
        if any(_has_changes_to_pparams(gas) for gas in ratify_state.rs_enacted):
            return ratify_state.rs_enact_state.ens_cur_pparams
        return None

    return dataclasses.replace(
        gov_state, cgs_future_pparams=PotentialPParamsUpdate.lazy(new_future_pparams)
    )


def _has_changes_to_pparams(gas: Any) -> bool:
    """``hasChangesToPParams`` (Governance.hs:323-327)."""
    return isinstance(gas.gas_proposal_procedure.gov_action, (ParameterChange, HardForkInitiation))


def mk_enact_state(gov_state: ConwayGovState) -> EnactState:
    """The enact state seeded from the governance state (zero treasury, no withdrawals).

    Haskell: Cardano.Ledger.Conway.Governance.mkEnactState
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:329-339).
    """
    return EnactState(
        ens_committee=gov_state.cgs_committee,
        ens_constitution=gov_state.cgs_constitution,
        ens_cur_pparams=gov_state.cgs_cur_pparams,
        ens_prev_pparams=gov_state.cgs_prev_pparams,
        ens_treasury=Coin(0),
        ens_withdrawals={},
        ens_prev_gov_action_ids=to_prev_gov_action_ids(gov_state.cgs_proposals.p_roots),
    )


def default_stake_pool_vote(
    pool_id: KeyHash,
    stake_pools: Mapping[KeyHash, StakePoolState],
    accounts: ConwayAccounts | Mapping[Credential, Any],
) -> DefaultVote:
    """A pool's default vote, from the DRep delegation of its reward account.

    ``accounts`` is an ``Accounts`` (its ``accountsMapL``) or the account map itself; the
    DRep pulser's ``reAccounts`` is the ``DRepPulserAccount`` projection (Q26), which keeps
    the DRep delegation this reads. An unregistered pool, an unregistered reward account
    and a delegation to a DRep credential all give ``DefaultNo``.

    Haskell: Cardano.Ledger.Conway.Governance.defaultStakePoolVote
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:564-581).
    """
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepAlwaysAbstain, DRepAlwaysNoConfidence

    account_map = getattr(accounts, "accounts_map", accounts)
    spp = stake_pools.get(pool_id)
    drep = None
    if spp is not None:
        account = account_map.get(spp.sps_account_id.credential)
        if account is not None:
            drep = account.drep_delegation
    if isinstance(drep, DRepAlwaysAbstain):
        return DefaultVote.DEFAULT_ABSTAIN
    if isinstance(drep, DRepAlwaysNoConfidence):
        return DefaultVote.DEFAULT_NO_CONFIDENCE
    return DefaultVote.DEFAULT_NO


# ---------------------------------------------------------------------------
# CBOR
# ---------------------------------------------------------------------------


def encode_committee(c: Committee) -> bytes:
    """``EncCBOR (Committee era)``: ``[members, threshold]`` (Procedures.hs:648-654).

    Members are a ``Map`` in ascending credential order (script hashes first).
    """
    w = _w()
    return (
        b"\x82"
        + w.enc_map(c.committee_members, w.enc_credential, w.enc_word, cred_ord)
        + w.enc_unit_interval(c.committee_threshold)
    )


def decode_committee(d: Decoder) -> Committee:
    """``DecCBOR (Committee era)``: ``[decodeMap, UnitInterval]``, ``RecD`` below version 12.

    Haskell: Procedures.hs:636-647.
    """
    w = _w()
    bd = _bd()

    def body(d: Decoder) -> Committee:
        members = bd.decode_map(d, decode_credential, w.dec_epoch_no, cred_ord)
        return Committee(members, w.dec_unit_interval(d))

    return w.rec_d_below_12(d, "Committee", 2, body)


def encode_conway_gov_state(gs: ConwayGovState) -> bytes:
    """``EncCBOR (ConwayGovState era)``: ``Rec`` of the 7 fields (Governance.hs:358-368).

    The DRep pulsing state is written in its completed form (``DRComplete``).
    """
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
        encode_drep_pulsing_state,
    )

    w = _w()
    return (
        b"\x87"
        + encode_proposals(gs.cgs_proposals)
        + w.enc_strict_maybe(gs.cgs_committee, encode_committee)
        + w.enc_constitution(gs.cgs_constitution)
        + w.enc_pparams(gs.cgs_cur_pparams)
        + w.enc_pparams(gs.cgs_prev_pparams)
        + encode_future_pparams(gs.cgs_future_pparams, w.enc_pparams)
        + encode_drep_pulsing_state(gs.cgs_drep_pulsing_state)
    )


def decode_conway_gov_state(d: Decoder) -> ConwayGovState:
    """``DecCBOR (ConwayGovState era)`` = ``decNoShareCBOR``.

    ``decodeRecordNamedT "ConwayGovState" (const 7)``; the proposals use their share
    decoder (a repeated action id is dropped, not rejected), the DRep pulsing state is
    read as ``DRComplete``.

    Haskell: Governance.hs:341-356.
    """
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
        decode_drep_pulsing_state,
    )

    bd = _bd()

    def body(d: Decoder) -> ConwayGovState:
        return ConwayGovState(*_decode_fields_before_pulser(d), decode_drep_pulsing_state(d))

    return bd.decode_record_named(d, "ConwayGovState", lambda _: 7, body)


def _decode_fields_before_pulser(d: Decoder) -> tuple[Any, ...]:
    """The six fields of ``decSharePlusCBOR (ConwayGovState era)`` before
    ``cgsDRepPulsingState`` (Governance.hs:349-356): the proposals with their share
    decoder, then ``lift decCBOR`` of the committee, constitution, the current and
    previous parameters and ``FuturePParams``.
    """
    w = _w()
    bd = _bd()
    proposals = decode_proposals_share(d)
    committee = bd.decode_strict_maybe(d, decode_committee)
    constitution = w.dec_constitution(d)
    cur = w.dec_pparams(d)
    prev = w.dec_pparams(d)
    future = decode_future_pparams(d, w.dec_pparams)
    return proposals, committee, constitution, cur, prev, future


def decode_conway_gov_state_around(
    version: int, head: bytes, ps_drep_state: Mapping[Credential, Any], tail: bytes
) -> ConwayGovState:
    """``DecCBOR (ConwayGovState era)`` of a record split around ``psDRepState``.

    The typed view of the state store's ``StoredPulserGovState``
    (``state_store.snapshots``): ``head`` is the record's bytes up to ``psDRepState``
    (the record header, the six fields, the ``DRComplete`` and ``PulsingSnapshot``
    headers, ``psProposals``, ``psDRepDistr``), ``tail`` the bytes after it
    (``psPoolDistr``, the ``RatifyState`` and the record's end), and ``ps_drep_state``
    the map the store holds in its place. Each field is read with the decoder
    :func:`decode_conway_gov_state` uses, in Haskell's order
    (``decSharePlusCBOR`` = ``decodeRecordNamedT "ConwayGovState" (const 7)``,
    Governance.hs:349-358; ``RecD DRComplete`` and ``RecD PulsingSnapshot`` in the two
    ``decShareCBOR`` equations, DRepPulser.hs:482-486 and 164-170), so
    the result is the record :func:`decode_conway_gov_state` gives on the whole bytes,
    with ``psDRepState`` the store's map (nothing is copied out of the store).
    ``encode_conway_gov_state`` of it writes the same bytes back.
    """
    from vibe.cardano.binary.decoder import DecoderErrorCustom, decode_full, match_size
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
        DRComplete,
        PulsingSnapshot,
        dec_ps_drep_distr,
        dec_ps_pool_distr,
        dec_ps_proposals,
    )
    from vibe.cardano.ledger.eras.conway.governance.enact import decode_ratify_state

    w = _w()

    def before(d: Decoder) -> tuple[Any, ...]:
        n = d.decode_list_len_or_indef()
        fields = _decode_fields_before_pulser(d)
        w.rec_d(d, 2, lambda _d: None)  # RecD DRComplete
        w.rec_d(d, 4, lambda _d: None)  # RecD PulsingSnapshot
        return n, fields, dec_ps_proposals(d), dec_ps_drep_distr(d)

    n, fields, ps_proposals, ps_drep_distr = decode_full(
        Version(version), "ConwayGovState", before, head
    )

    def after(d: Decoder) -> tuple[Any, Any]:
        pool_distr = dec_ps_pool_distr(d)
        ratify_state = decode_ratify_state(d)
        if n is None:
            if not d.decode_break_or():
                raise DecoderErrorCustom("ConwayGovState", "Excess terms in array")
        else:
            match_size("Record ConwayGovState", n, 7)
        return pool_distr, ratify_state

    ps_pool_distr, ratify_state = decode_full(Version(version), "ConwayGovState", after, tail)
    snapshot = PulsingSnapshot(ps_proposals, ps_drep_distr, ps_drep_state, ps_pool_distr)
    return ConwayGovState(*fields, DRComplete(snapshot, ratify_state))


def typed_conway_gov_state(gov: Any) -> ConwayGovState:
    """A Conway ``GovState`` as the typed ``ConwayGovState``, however the state holds it.

    Haskell holds one ``ConwayGovState`` (``data ConwayGovState``,
    vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:246-263),
    so it has no such function; vibe has three forms of it: the typed record (what
    ``ledger_state_codec`` decodes a Conway gov state into at load, M7.4.3b), the
    store-held ``StoredPulserGovState`` (the completed pulser's ``psDRepState`` in the
    state store) and one undecoded term (``UndecodedGovState``, which the codec keeps
    only for a pre-Conway gov state; a Conway one exists only where a caller builds it).
    The first is returned as it is, the second viewed with
    :func:`decode_conway_gov_state_around` (its ``psDRepState`` stays the store's map),
    the third decoded with :func:`decode_conway_gov_state` at Conway's version.
    The caller must know the state is Conway's: an undecoded term does not say its era.

    Raises:
        TypeError: any other value.
    """
    if isinstance(gov, ConwayGovState):
        return gov
    from vibe.cardano.ledger.state_store.snapshots import StoredPulserGovState

    if isinstance(gov, StoredPulserGovState):
        return gov.typed()
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import CONWAY, UndecodedGovState

    if isinstance(gov, UndecodedGovState):
        return decode_full(CONWAY.version, "ConwayGovState", decode_conway_gov_state, gov.raw)
    raise TypeError(f"not a Conway gov state: {type(gov).__name__}")
