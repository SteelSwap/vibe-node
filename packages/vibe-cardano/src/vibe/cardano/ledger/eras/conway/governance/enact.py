"""Enactment and ratification state: contract for ``Cardano.Ledger.Conway.Governance.Internal``.

``EnactState`` is what ENACT updates; ``RatifyState`` is what RATIFY threads through
and what the DRep pulser yields when it completes. ``RatifyEnv`` and ``RatifySignal``
are RATIFY's environment and signal. The RATIFY and ENACT rules themselves are
m7.4.17's; this module has the records, their CBOR, and the ratification order
(``action_priority``, ``reorder_actions``).

Haskell: Cardano.Ledger.Conway.Governance.Internal
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs).

Python representation: ``Map`` is ``Mapping``, ``Set`` is ``AbstractSet``,
``Seq``/``StrictSeq`` are ``Sequence``, ``StrictMaybe a`` is ``a | None``, ``EpochNo``
is ``int``.

Forward references (not on ``main`` yet; named in annotations only, never imported):
``NonZero`` (``ledger.core.base_types``); ``ConwayPParams``
(``ledger.eras.conway.pparams``, codec m7.4.2); ``DRepState``
(``Cardano.Ledger.DRep``; m7.1.0b ``ledger.core.drep``); ``ConwayInstantStake``,
``ConwayAccounts`` (m7.4.4, ``ledger.eras.conway.state``).

Non-contract names (annotations only, never imported, so this contract imports
no implementation module): ``DRepPulserAccount`` (m7.4.4c
``ledger.state_store.snapshots``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import cred_ord, decode_credential
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Constitution,
    GovAction,
    GovActionId,
    GovPurposeId,
    HardForkInitiation,
    InfoAction,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    TreasuryWithdrawals,
    UpdateCommittee,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    GovRelation,
    decode_gov_action_state,
    decode_prev_gov_action_ids,
    encode_gov_action_state,
    encode_prev_gov_action_ids,
)
from vibe.cardano.ledger.eras.conway.tx_cert import DRep

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.cert_state import CommitteeState
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolState
    from vibe.cardano.ledger.eras.conway.governance.state import Committee

__haskell_api__ = "Cardano.Ledger.Conway.Governance.Internal"


def _w() -> Any:
    # Lazy: a contract module imports only contracts at import time.
    from vibe.cardano.ledger.eras.conway.governance import _wire

    return _wire


def _bd() -> Any:
    from vibe.cardano.binary import decoder

    return decoder


@dataclass(frozen=True, slots=True)
class EnactState:
    """The governance-controlled state that enacted actions change.

    Encoded as a 7-element list in field order.

    Haskell: Cardano.Ledger.Conway.Governance.Internal.EnactState
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:135-147,
    codec :219-245).
    """

    ens_committee: Committee | None
    ens_constitution: Constitution
    ens_cur_pparams: ConwayPParams
    ens_prev_pparams: ConwayPParams
    ens_treasury: Coin
    ens_withdrawals: Mapping[Credential, Coin]
    ens_prev_gov_action_ids: GovRelation[GovPurposeId | None]


@dataclass(frozen=True, slots=True)
class RatifyState:
    """Result of ratification: enact state, actions to enact and to expire, delay flag.

    Encoded as a 4-element list in field order.

    Haskell: Cardano.Ledger.Conway.Governance.Internal.RatifyState
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:252-283,
    codec :670-703).
    """

    rs_enact_state: EnactState
    rs_enacted: Sequence[GovActionState]
    rs_expired: Set[GovActionId]
    rs_delayed: bool


@dataclass(frozen=True, slots=True)
class RatifySignal:
    """The actions RATIFY considers, in priority order.

    Haskell: Cardano.Ledger.Conway.Governance.Internal.RatifySignal
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:552-553).
    """

    un_ratify_signal: Sequence[GovActionState]


@dataclass(frozen=True, slots=True)
class VotingStakePoolDistr:
    """Pool stake for SPO voting, including proposal deposits.

    Haskell: Cardano.Ledger.Conway.Governance.Internal.VotingStakePoolDistr
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:705-715).
    """

    vspd_individual_stake: Mapping[KeyHash, CompactCoin]
    vspd_total_voting_stake: NonZero[Coin]


@dataclass(frozen=True, slots=True)
class RatifyEnv:
    """RATIFY's environment, assembled by the DRep pulser when it completes.

    ``re_accounts`` is the pulser's ``dpAccounts``: the ``DRepPulserAccount`` projection
    (balance, pool and DRep delegation) of each account, in ``Ord`` (Q26, 2026-12-23).
    Haskell reads ``reAccounts`` only in ``defaultStakePoolVote``, through the DRep
    delegation (Governance.hs:564-581).

    Haskell: Cardano.Ledger.Conway.Governance.Internal.RatifyEnv
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:560-570).
    """

    re_instant_stake: ConwayInstantStake
    re_voting_stake_pool_distr: VotingStakePoolDistr
    re_drep_distr: Mapping[DRep, CompactCoin]
    re_drep_state: Mapping[Credential, DRepState]
    re_current_epoch: int
    re_committee_state: CommitteeState
    re_accounts: Mapping[Credential, DRepPulserAccount]
    re_stake_pools: Mapping[KeyHash, StakePoolState]


def action_priority(action: GovAction) -> int:
    """Ratification priority of an action: lower is ratified first.

    Haskell: Cardano.Ledger.Conway.Governance.Internal.actionPriority
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:540-547).
    """
    if isinstance(action, NoConfidence):
        return 0
    if isinstance(action, UpdateCommittee):
        return 1
    if isinstance(action, NewConstitution):
        return 2
    if isinstance(action, HardForkInitiation):
        return 3
    if isinstance(action, ParameterChange):
        return 4
    if isinstance(action, TreasuryWithdrawals):
        return 5
    if isinstance(action, InfoAction):
        return 6
    raise TypeError(f"not a GovAction: {action!r}")


def reorder_actions(actions: Sequence[GovActionState]) -> Sequence[GovActionState]:
    """Stable-sort actions by ratification priority (``sortOn``, a stable sort).

    Haskell: Cardano.Ledger.Conway.Governance.Internal.reorderActions
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:549-550).
    """
    return tuple(
        sorted(actions, key=lambda gas: action_priority(gas.gas_proposal_procedure.gov_action))
    )


# ---------------------------------------------------------------------------
# CBOR
# ---------------------------------------------------------------------------


def encode_enact_state(es: EnactState) -> bytes:
    """``EncCBOR (EnactState era)``: ``Rec`` of the 7 fields (Internal.hs:234-245).

    ``ens_committee`` is a ``StrictMaybe`` (``[]``/``[committee]``); withdrawals are a
    ``Map`` in ascending credential order.
    """
    from vibe.cardano.ledger.eras.conway.governance.state import encode_committee

    w = _w()
    return (
        b"\x87"
        + w.enc_strict_maybe(es.ens_committee, encode_committee)
        + w.enc_constitution(es.ens_constitution)
        + w.enc_pparams(es.ens_cur_pparams)
        + w.enc_pparams(es.ens_prev_pparams)
        + w.enc_coin(es.ens_treasury)
        + w.enc_map(es.ens_withdrawals, w.enc_credential, w.enc_coin, cred_ord)
        + encode_prev_gov_action_ids(es.ens_prev_gov_action_ids)
    )


def decode_enact_state(d: Decoder) -> EnactState:
    """``DecCBOR (EnactState era)`` (``decNoShareCBOR``): ``RecD EnactState``, 7 fields.

    ``RecD`` at every version: definite length only (``_wire.rec_d``).

    Haskell: Internal.hs:219-232.
    """
    from vibe.cardano.ledger.eras.conway.governance.state import decode_committee

    w = _w()
    bd = _bd()

    def body(d: Decoder) -> EnactState:
        committee = bd.decode_strict_maybe(d, decode_committee)
        constitution = w.dec_constitution(d)
        cur = w.dec_pparams(d)
        prev = w.dec_pparams(d)
        treasury = w.dec_coin(d)
        withdrawals = bd.decode_map(d, decode_credential, w.dec_coin, cred_ord)
        prev_ids = decode_prev_gov_action_ids(d)
        return EnactState(committee, constitution, cur, prev, treasury, withdrawals, prev_ids)

    return w.rec_d(d, 7, body)


def encode_ratify_state(rs: RatifyState) -> bytes:
    """``EncCBOR (RatifyState era)``: ``Rec`` of the 4 fields (Internal.hs:670-678).

    ``rs_enacted`` is ``encodeSeq``; ``rs_expired`` is ``encodeSet`` (tag 258,
    ascending ids).
    """
    w = _w()
    return (
        b"\x84"
        + encode_enact_state(rs.rs_enact_state)
        + w.enc_seq(rs.rs_enacted, encode_gov_action_state)
        + w.enc_set(rs.rs_expired, w.enc_gov_action_id)
        + w.enc_bool(rs.rs_delayed)
    )


def decode_ratify_state(d: Decoder) -> RatifyState:
    """``DecCBOR (RatifyState era)``: ``RecD RatifyState <! From <! From <! From <! From``.

    ``Seq`` is ``decodeSeq``, ``Set`` is ``decodeSet`` (duplicates rejected from
    version 9). The ``DecShareCBOR`` instance reads the same bytes.

    Haskell: Internal.hs:686-703.
    """
    w = _w()
    bd = _bd()

    def body(d: Decoder) -> RatifyState:
        es = decode_enact_state(d)
        enacted = tuple(bd.decode_seq(d, decode_gov_action_state))
        expired = bd.decode_set(d, w.dec_gov_action_id)
        return RatifyState(es, enacted, expired, w.dec_bool(d))

    return w.rec_d(d, 4, body)
