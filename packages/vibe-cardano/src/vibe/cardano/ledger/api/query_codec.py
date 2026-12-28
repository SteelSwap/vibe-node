"""CBOR of the ledger-state query results (``EncCBOR``/``DecCBOR`` of each query's answer).

One encoder and one decoder per ``query*`` function of ``ledger.api.state_query``: the
result records of Query.hs and Query/Governance.hs, and the plain ``Map``s, pairs and
``Maybe``s of ledger types the other queries return. These are the bytes inside the
consensus result envelope (``encodeShelleyResult``); the envelope and the query tags
are S8a's (M7.8.12, M7.8.13). Maps and sets are written in the key's Haskell ``Ord``.
The m7.4.4 records (pool parameters, DRep states, account deposits, snapshot totals)
came first; m7.4.20 added the rest and checks all 24 cardano-ledger-api Conway goldens.

Haskell: vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query.hs
(``QueryPoolStateResult`` :465-485, ``StakeSnapshot`` :543-570, ``StakeSnapshots``
:588-619, ``QueryResultIndividualPoolStake`` :794-812, ``QueryResultPoolDistr``
:814-823, ``QueryResultNonMyopicMemberRewards`` :848-852) and
.../Query/Governance.hs (``MemberStatus`` :44-48, ``HotCredAuthStatus`` :57-70,
``NextEpochChange`` :82-99, ``CommitteeMemberState`` :114-130,
``CommitteeMembersState`` :152-167).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_map,
    decode_record_named,
    enforce_size,
)
from vibe.cardano.binary.encoder import (
    Encoder,
    encode_map,
    encode_rational,
    encode_seq,
    encode_set,
    encode_strict_maybe,
)
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.api.state_query import (
    CommitteeMembersState,
    CommitteeMemberState,
    HotCredAuthStatus,
    NextEpochChange,
    QueryPoolStateResult,
    QueryResultIndividualPoolStake,
    QueryResultNonMyopicMemberRewards,
    QueryResultPoolDistr,
    StakeSnapshot,
    StakeSnapshots,
)
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import cred_ord
from vibe.cardano.ledger.core.state.stake_pool import StakePoolParams, StakePoolRelay
from vibe.cardano.ledger.core.state_codec import (
    dec_anchor,
    dec_bls_key,
    dec_chain_account_state,
    dec_coin,
    dec_compact_coin,
    dec_credential,
    dec_drep,
    dec_key_hash,
    dec_non_zero_coin,
    dec_relay,
    dec_stake_pool_params,
    dec_unit_interval,
    enc_anchor,
    enc_bls_key,
    enc_bytes,
    enc_chain_account_state,
    enc_coin,
    enc_compact_coin,
    enc_credential,
    enc_drep,
    enc_relay,
    enc_stake_pool_params,
    enc_unit_interval,
)
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState, dec_drep_state, enc_drep_state
from vibe.cardano.ledger.eras.conway.tx_cert import DRep

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState
    from vibe.cardano.ledger.eras.conway.governance.procedures import Constitution
    from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState
    from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState, DefaultVote
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

D = VersionedDecoder

__all__ = [
    "QUERY_RESULT_CODECS",
    "dec_accounts_deposits",
    "dec_committee_members_state",
    "dec_constitution",
    "dec_constitution_hash",
    "dec_default_vote",
    "dec_drep_delegatees",
    "dec_drep_delegations",
    "dec_drep_stake_distr",
    "dec_drep_state_map",
    "dec_epoch_no",
    "dec_future_pparams",
    "dec_gov_state",
    "dec_non_myopic_member_rewards",
    "dec_pool_parameters",
    "dec_pparams",
    "dec_proposals",
    "dec_query_pool_state_result",
    "dec_query_result_pool_distr",
    "dec_ratify_state",
    "dec_registered_drep_stake_distr",
    "dec_spo_stake_distr",
    "dec_stake_pool_delegs_and_rewards",
    "dec_stake_pool_relays",
    "dec_stake_snapshots",
    "enc_accounts_deposits",
    "enc_committee_members_state",
    "enc_constitution",
    "enc_constitution_hash",
    "enc_default_vote",
    "enc_drep_delegatees",
    "enc_drep_delegations",
    "enc_drep_stake_distr",
    "enc_drep_state_map",
    "enc_epoch_no",
    "enc_future_pparams",
    "enc_gov_state",
    "enc_non_myopic_member_rewards",
    "enc_pool_parameters",
    "enc_pparams",
    "enc_proposals",
    "enc_query_pool_state_result",
    "enc_query_result_pool_distr",
    "enc_ratify_state",
    "enc_registered_drep_stake_distr",
    "enc_spo_stake_distr",
    "enc_stake_pool_delegs_and_rewards",
    "enc_stake_pool_relays",
    "enc_stake_snapshots",
]


def dec_pool_parameters(d: D) -> dict[KeyHash, StakePoolParams]:
    """``queryPoolParameters``: ``Map (KeyHash StakePool) StakePoolParams``."""
    return decode_map(d, dec_key_hash, dec_stake_pool_params)


def enc_pool_parameters(e: Encoder, m: Mapping[KeyHash, StakePoolParams]) -> None:
    encode_map(e, enc_bytes, enc_stake_pool_params, m)


def dec_query_pool_state_result(d: D) -> QueryPoolStateResult:
    """``DecCBOR QueryPoolStateResult`` (Query.hs:478-485)."""

    def body(d: D) -> QueryPoolStateResult:
        return QueryPoolStateResult(
            dec_pool_parameters(d),
            dec_pool_parameters(d),
            decode_map(d, dec_key_hash, lambda d: d.decode_word64()),
            decode_map(d, dec_key_hash, dec_coin),
        )

    return decode_record_named(d, "QueryPoolStateResult", lambda _r: 4, body)


def enc_query_pool_state_result(e: Encoder, r: QueryPoolStateResult) -> None:
    """``EncCBOR QueryPoolStateResult`` (Query.hs:474-476)."""
    e.encode_list_len(4)
    enc_pool_parameters(e, r.qpsr_stake_pool_params)
    enc_pool_parameters(e, r.qpsr_future_stake_pool_params)
    encode_map(e, enc_bytes, lambda e, n: e.encode_word(n), r.qpsr_retiring)
    encode_map(e, enc_bytes, enc_coin, r.qpsr_deposits)


def _dec_stake_snapshot(d: D) -> StakeSnapshot:
    """``DecCBOR StakeSnapshot``: ``enforceSize 3`` (Query.hs:564-570)."""
    enforce_size(d, "StakeSnapshot", 3)
    return StakeSnapshot(dec_coin(d), dec_coin(d), dec_coin(d))


def _enc_stake_snapshot(e: Encoder, s: StakeSnapshot) -> None:
    e.encode_list_len(3)
    enc_coin(e, s.ss_mark_pool)
    enc_coin(e, s.ss_set_pool)
    enc_coin(e, s.ss_go_pool)


def dec_stake_snapshots(d: D) -> StakeSnapshots:
    """``DecCBOR StakeSnapshots``: ``enforceSize 4`` (Query.hs:612-619)."""
    enforce_size(d, "StakeSnapshots", 4)
    m = decode_map(d, dec_key_hash, _dec_stake_snapshot)
    return StakeSnapshots(m, dec_non_zero_coin(d), dec_non_zero_coin(d), dec_non_zero_coin(d))


def enc_stake_snapshots(e: Encoder, s: StakeSnapshots) -> None:
    """``EncCBOR StakeSnapshots`` (Query.hs:598-610)."""
    e.encode_list_len(4)
    encode_map(e, enc_bytes, _enc_stake_snapshot, s.ss_stake_snapshots)
    enc_coin(e, s.ss_mark_total.un_non_zero)
    enc_coin(e, s.ss_set_total.un_non_zero)
    enc_coin(e, s.ss_go_total.un_non_zero)


def dec_accounts_deposits(d: D) -> dict[Credential, Coin]:
    """``queryAccountsDeposits``: ``Map (Credential Staking) Coin``."""
    return decode_map(d, dec_credential, dec_coin, key=cred_ord)


def enc_accounts_deposits(e: Encoder, m: Mapping[Credential, Coin]) -> None:
    encode_map(e, enc_credential, enc_coin, m, key=cred_ord)


def dec_drep_state_map(d: D) -> dict[Credential, DRepState]:
    """``queryDRepState``: ``Map (Credential DRepRole) DRepState``."""
    return decode_map(d, dec_credential, dec_drep_state, key=cred_ord)


def enc_drep_state_map(e: Encoder, m: Mapping[Credential, DRepState]) -> None:
    encode_map(e, enc_credential, enc_drep_state, m, key=cred_ord)


def dec_stake_pool_delegs_and_rewards(
    d: D,
) -> tuple[dict[Credential, KeyHash], dict[Credential, Coin]]:
    """``queryStakePoolDelegsAndRewards``: the pair ``(delegations, rewards)``.

    ``DecCBOR (a, b)``: ``decodeRecordNamed "(,)" (const 2)`` (DecCBOR.hs:566-571).
    """

    def body(d: D) -> tuple[dict[Credential, KeyHash], dict[Credential, Coin]]:
        delegs = decode_map(d, dec_credential, dec_key_hash, key=cred_ord)
        return delegs, decode_map(d, dec_credential, dec_coin, key=cred_ord)

    return decode_record_named(d, "(,)", lambda _p: 2, body)


def enc_stake_pool_delegs_and_rewards(
    e: Encoder, p: tuple[Mapping[Credential, KeyHash], Mapping[Credential, Coin]]
) -> None:
    e.encode_list_len(2)
    encode_map(e, enc_credential, enc_bytes, p[0], key=cred_ord)
    encode_map(e, enc_credential, enc_coin, p[1], key=cred_ord)


# ---------------------------------------------------------------------------
# The remaining results (m7.4.20)
# ---------------------------------------------------------------------------
#
# Haskell instances: cardano-ledger-binary EncCBOR.hs/DecCBOR.hs for the containers
# (``Maybe`` is ``encodeMaybe`` ``[] / [x]`` :312-313, ``Either`` is ``[0, a] / [1, b]``
# :305-307, ``Seq`` is ``encodeSeq``, ``Set`` is ``encodeSet``), Query.hs and
# Query/Governance.hs for the result records.


def _w():  # type: ignore[no-untyped-def]
    from vibe.cardano.ledger.eras.conway.governance import _wire

    return _wire


def enc_epoch_no(e: Encoder, n: int) -> None:
    """``queryCurrentEpochNo``: ``EpochNo`` is a ``Word64``."""
    e.encode_word(n)


def dec_epoch_no(d: D) -> int:
    return d.decode_word64()


def enc_constitution(e: Encoder, c: Constitution) -> None:
    """``queryConstitution``: ``EncCBOR Constitution`` (Procedures.hs:1058-1063)."""
    e.encode_pre_encoded(_w().enc_constitution(c))


def dec_constitution(d: D) -> Constitution:
    return _w().dec_constitution(d)


def enc_constitution_hash(e: Encoder, h: bytes) -> None:
    """``queryConstitutionHash``: a ``SafeHash`` is its 32 hash bytes."""
    e.encode_bytes(h)


def dec_constitution_hash(d: D) -> bytes:
    return _w().dec_safe_hash(d)


def enc_pparams(e: Encoder, pp: ConwayPParams) -> None:
    """``queryCurrentPParams``: ``EncCBOR (PParams ConwayEra)`` (m7.4.2)."""
    e.encode_pre_encoded(_w().enc_pparams(pp))


def dec_pparams(d: D) -> ConwayPParams:
    return _w().dec_pparams(d)


def enc_future_pparams(e: Encoder, pp: ConwayPParams | None) -> None:
    """``queryFuturePParams``: ``Maybe (PParams era)``, ``encodeMaybe`` (``[]`` / ``[pp]``)."""
    encode_strict_maybe(e, enc_pparams, pp)


def dec_future_pparams(d: D) -> ConwayPParams | None:
    from vibe.cardano.binary.decoder import decode_maybe

    return decode_maybe(d, dec_pparams)


def enc_gov_state(e: Encoder, gs: ConwayGovState) -> None:
    """``queryGovState``: ``EncCBOR (ConwayGovState era)`` (Governance.hs:358-368)."""
    from vibe.cardano.ledger.eras.conway.governance.state import encode_conway_gov_state

    e.encode_pre_encoded(encode_conway_gov_state(gs))


def dec_gov_state(d: D) -> ConwayGovState:
    from vibe.cardano.ledger.eras.conway.governance.state import decode_conway_gov_state

    return decode_conway_gov_state(d)


def enc_proposals(e: Encoder, ps: Sequence[GovActionState]) -> None:
    """``queryProposals``: ``Seq (GovActionState era)``, ``encodeSeq``."""
    from vibe.cardano.ledger.eras.conway.governance.proposals import encode_gov_action_state

    encode_seq(e, lambda e, g: e.encode_pre_encoded(encode_gov_action_state(g)), ps)


def dec_proposals(d: D) -> list[GovActionState]:
    from vibe.cardano.binary.decoder import decode_seq
    from vibe.cardano.ledger.eras.conway.governance.proposals import decode_gov_action_state

    return decode_seq(d, decode_gov_action_state)


def enc_ratify_state(e: Encoder, rs: RatifyState) -> None:
    """``queryRatifyState``: ``EncCBOR (RatifyState era)`` (Internal.hs:670-678)."""
    from vibe.cardano.ledger.eras.conway.governance.enact import encode_ratify_state

    e.encode_pre_encoded(encode_ratify_state(rs))


def dec_ratify_state(d: D) -> RatifyState:
    from vibe.cardano.ledger.eras.conway.governance.enact import decode_ratify_state

    return decode_ratify_state(d)


def _drep_key(x: DRep) -> tuple[int, bytes]:
    return _w().drep_key(x)


def enc_drep_stake_distr(e: Encoder, m: Mapping[DRep, Coin]) -> None:
    """``queryDRepStakeDistr``: ``Map DRep Coin`` in ``Ord DRep``."""
    encode_map(e, enc_drep, enc_coin, m, key=_drep_key)


def dec_drep_stake_distr(d: D) -> dict[DRep, Coin]:
    return decode_map(d, dec_drep, dec_coin, key=_drep_key)


def enc_registered_drep_stake_distr(e: Encoder, m: Mapping[Credential, Coin]) -> None:
    """``queryRegisteredDRepStakeDistr``: ``Map (Credential DRepRole) Coin``."""
    encode_map(e, enc_credential, enc_coin, m, key=cred_ord)


def dec_registered_drep_stake_distr(d: D) -> dict[Credential, Coin]:
    return decode_map(d, dec_credential, dec_coin, key=cred_ord)


def enc_spo_stake_distr(e: Encoder, m: Mapping[KeyHash, Coin]) -> None:
    """``querySPOStakeDistr``: ``Map (KeyHash StakePool) Coin``."""
    encode_map(e, enc_bytes, enc_coin, m)


def dec_spo_stake_distr(d: D) -> dict[KeyHash, Coin]:
    return decode_map(d, dec_key_hash, dec_coin)


def enc_drep_delegations(e: Encoder, m: Mapping[DRep, Set[Credential]]) -> None:
    """``queryDRepDelegations``: ``Map DRep (Set (Credential Staking))``."""
    encode_map(
        e, enc_drep, lambda e, s: encode_set(e, enc_credential, s, key=cred_ord), m, key=_drep_key
    )


def dec_drep_delegations(d: D) -> dict[DRep, frozenset[Credential]]:
    from vibe.cardano.binary.decoder import decode_set

    return decode_map(
        d, dec_drep, lambda d: decode_set(d, dec_credential, key=cred_ord), key=_drep_key
    )


def enc_drep_delegatees(e: Encoder, m: Mapping[Credential, DRep]) -> None:
    """``queryDRepDelegatees``: ``Map (Credential Staking) DRep``."""
    encode_map(e, enc_credential, enc_drep, m, key=cred_ord)


def dec_drep_delegatees(d: D) -> dict[Credential, DRep]:
    return decode_map(d, dec_credential, dec_drep, key=cred_ord)


def enc_default_vote(e: Encoder, v: DefaultVote) -> None:
    """``queryStakePoolDefaultVote``: ``encodeWord8`` of the constructor (Governance.hs:542-546)."""
    e.encode_word(int(v))


def dec_default_vote(d: D) -> DefaultVote:
    """``DecCBOR DefaultVote`` (Governance.hs:548-556): a ``Word8`` 0-2."""
    from vibe.cardano.ledger.eras.conway.governance.state import DefaultVote

    tag = d.decode_word8()
    if tag > 2:
        d.fail(f"Invalid DefaultVote tag {tag}")
    return DefaultVote(tag)


def _enc_individual_stake(e: Encoder, s: QueryResultIndividualPoolStake) -> None:
    """``EncCBOR QueryResultIndividualPoolStake`` (Query.hs:794-802): 3 fields, 4 from version 12."""
    v12 = e.version >= 12
    e.encode_list_len(4 if v12 else 3)
    encode_rational(e, s.qrips_stake)
    enc_compact_coin(e, s.qrips_total_stake)
    e.encode_bytes(s.qrips_vrf)
    if v12:
        encode_strict_maybe(e, enc_bls_key, s.qrips_bls)


def _dec_individual_stake(d: D) -> QueryResultIndividualPoolStake:
    """``DecCBOR QueryResultIndividualPoolStake`` (Query.hs:804-812)."""
    from vibe.cardano.binary.decoder import decode_rational, decode_strict_maybe

    v12 = d.version >= 12

    def body(d: D) -> QueryResultIndividualPoolStake:
        stake = decode_rational(d)
        total = dec_compact_coin(d)
        vrf = d.decode_fixed_sized(32)
        bls = decode_strict_maybe(d, dec_bls_key) if v12 else None
        return QueryResultIndividualPoolStake(stake, total, vrf, bls)  # type: ignore[arg-type]

    return decode_record_named(
        d, "QueryResultIndividualPoolStake", lambda _s: 4 if v12 else 3, body
    )


def enc_query_result_pool_distr(e: Encoder, r: QueryResultPoolDistr) -> None:
    """``querySetSnapshotStakePoolDistr``: ``[distr, total]`` (Query.hs:814-818)."""
    e.encode_list_len(2)
    encode_map(e, enc_bytes, _enc_individual_stake, r.qrpd_distr)
    enc_coin(e, r.qrpd_total_active_stake.un_non_zero)


def dec_query_result_pool_distr(d: D) -> QueryResultPoolDistr:
    """``DecCBOR QueryResultPoolDistr`` (Query.hs:820-823)."""

    def body(d: D) -> QueryResultPoolDistr:
        m = decode_map(d, dec_key_hash, _dec_individual_stake)
        return QueryResultPoolDistr(m, dec_non_zero_coin(d))

    return decode_record_named(d, "QueryResultPoolDistr", lambda _s: 2, body)


def enc_stake_pool_relays(
    e: Encoder, m: Mapping[KeyHash, tuple[Fraction, Sequence[StakePoolRelay]]]
) -> None:
    """``queryStakePoolRelays``: ``Map (KeyHash StakePool) (Rational, StrictSeq StakePoolRelay)``.

    A pair is ``[a, b]``; the relays are ``encodeStrictSeq``.
    """

    def value(e: Encoder, p: tuple[Fraction, Sequence[StakePoolRelay]]) -> None:
        e.encode_list_len(2)
        encode_rational(e, p[0])
        encode_seq(e, enc_relay, p[1])

    encode_map(e, enc_bytes, value, m)


def dec_stake_pool_relays(d: D) -> dict[KeyHash, tuple[Fraction, tuple[StakePoolRelay, ...]]]:
    from vibe.cardano.binary.decoder import decode_rational, decode_seq

    def value(d: D) -> tuple[Fraction, tuple[StakePoolRelay, ...]]:
        def body(d: D) -> tuple[Fraction, tuple[StakePoolRelay, ...]]:
            return decode_rational(d), tuple(decode_seq(d, dec_relay))

        return decode_record_named(d, "(,)", lambda _p: 2, body)

    return decode_map(d, dec_key_hash, value)


# -- CommitteeMembersState (Query/Governance.hs) ------------------------------------


def _enc_hot_cred_auth_status(e: Encoder, s: HotCredAuthStatus) -> None:
    """``EncCBOR HotCredAuthStatus`` (Governance.hs:57-62): ``Sum`` tags 0-2."""
    from vibe.cardano.ledger.api.state_query import MemberAuthorized, MemberResigned

    if isinstance(s, MemberAuthorized):
        e.encode_list_len(2)
        e.encode_word(0)
        enc_credential(e, s.credential)
    elif isinstance(s, MemberResigned):
        e.encode_list_len(2)
        e.encode_word(2)
        encode_strict_maybe(e, enc_anchor, s.anchor)
    else:
        e.encode_list_len(1)
        e.encode_word(1)


def _dec_hot_cred_auth_status(d: D) -> HotCredAuthStatus:
    """``DecCBOR HotCredAuthStatus`` (Governance.hs:64-70)."""
    from vibe.cardano.binary.decoder import decode_maybe, decode_record_sum
    from vibe.cardano.ledger.api.state_query import (
        MemberAuthorized,
        MemberNotAuthorized,
        MemberResigned,
    )

    def body(d: D, tag: int) -> tuple[int, HotCredAuthStatus]:
        if tag == 0:
            return 2, MemberAuthorized(dec_credential(d))
        if tag == 1:
            return 1, MemberNotAuthorized()
        if tag == 2:
            return 2, MemberResigned(decode_maybe(d, dec_anchor))
        d.fail(f"Unexpected tag {tag} for HotCredAuthStatus")
        raise AssertionError  # unreachable

    return decode_record_sum(d, "HotCredAuthStatus", body)


def _enc_next_epoch_change(e: Encoder, c: NextEpochChange) -> None:
    """``EncCBOR NextEpochChange`` (Governance.hs:82-89): ``Sum`` tags 0-4."""
    from vibe.cardano.ledger.api.state_query import (
        NoChangeExpected,
        TermAdjusted,
        ToBeEnacted,
        ToBeExpired,
        ToBeRemoved,
    )

    if isinstance(c, TermAdjusted):
        e.encode_list_len(2)
        e.encode_word(4)
        e.encode_word(c.epoch_no)
        return
    tags = {ToBeEnacted: 0, ToBeRemoved: 1, NoChangeExpected: 2, ToBeExpired: 3}
    e.encode_list_len(1)
    e.encode_word(tags[type(c)])


def _dec_next_epoch_change(d: D) -> NextEpochChange:
    """``DecCBOR NextEpochChange`` (Governance.hs:91-99)."""
    from vibe.cardano.binary.decoder import decode_record_sum
    from vibe.cardano.ledger.api.state_query import (
        NoChangeExpected,
        TermAdjusted,
        ToBeEnacted,
        ToBeExpired,
        ToBeRemoved,
    )

    nullary = {0: ToBeEnacted, 1: ToBeRemoved, 2: NoChangeExpected, 3: ToBeExpired}

    def body(d: D, tag: int) -> tuple[int, NextEpochChange]:
        if tag in nullary:
            return 1, nullary[tag]()
        if tag == 4:
            return 2, TermAdjusted(d.decode_word64())
        d.fail(f"Unexpected tag {tag} for NextEpochChange")
        raise AssertionError  # unreachable

    return decode_record_sum(d, "NextEpochChange", body)


def _enc_member_state(e: Encoder, s: CommitteeMemberState) -> None:
    """``EncCBOR CommitteeMemberState``: ``Rec`` of 4 (Governance.hs:114-121)."""
    e.encode_list_len(4)
    _enc_hot_cred_auth_status(e, s.cms_hot_cred_auth_status)
    e.encode_word(int(s.cms_status))  # encodeEnum
    encode_strict_maybe(e, lambda e, n: e.encode_word(n), s.cms_expiration)
    _enc_next_epoch_change(e, s.cms_next_epoch_change)


def _dec_member_state(d: D) -> CommitteeMemberState:
    """``DecCBOR CommitteeMemberState``: ``RecD`` of 4 (Governance.hs:123-130)."""
    from vibe.cardano.binary.decoder import decode_enum_bounded, decode_maybe, decode_rec_d
    from vibe.cardano.ledger.api.state_query import CommitteeMemberState, MemberStatus

    def body(d: D) -> CommitteeMemberState:
        auth = _dec_hot_cred_auth_status(d)
        status = MemberStatus(decode_enum_bounded(d, 0, 2))
        expiry = decode_maybe(d, lambda d: d.decode_word64())
        return CommitteeMemberState(auth, status, expiry, _dec_next_epoch_change(d))

    return decode_rec_d(d, 4, body)


def enc_committee_members_state(e: Encoder, s: CommitteeMembersState) -> None:
    """``queryCommitteeMembersState``: ``Rec`` of 3 (Governance.hs:152-159)."""
    e.encode_list_len(3)
    encode_map(e, enc_credential, _enc_member_state, s.cs_committee, key=cred_ord)
    encode_strict_maybe(e, enc_unit_interval, s.cs_threshold)
    e.encode_word(s.cs_epoch_no)


def dec_committee_members_state(d: D) -> CommitteeMembersState:
    """``DecCBOR CommitteeMembersState``: ``RecD`` of 3 (Governance.hs:161-167)."""
    from vibe.cardano.binary.decoder import decode_maybe, decode_rec_d
    from vibe.cardano.ledger.api.state_query import CommitteeMembersState

    def body(d: D) -> CommitteeMembersState:
        m = decode_map(d, dec_credential, _dec_member_state, key=cred_ord)
        return CommitteeMembersState(m, decode_maybe(d, dec_unit_interval), d.decode_word64())

    return decode_rec_d(d, 3, body)


# -- QueryResultNonMyopicMemberRewards (Query.hs:840-852) ---------------------------


def _either_key(k: Coin | Credential) -> tuple[int, Any]:
    """``Ord (Either Coin (Credential Staking))``: every ``Left`` before every ``Right``."""
    return (0, k.un_coin) if isinstance(k, Coin) else (1, cred_ord(k))


def enc_non_myopic_member_rewards(e: Encoder, r: QueryResultNonMyopicMemberRewards) -> None:
    """``EncCBOR QueryResultNonMyopicMemberRewards``: the map itself (Query.hs:848-849).

    Keys are ``Either Coin (Credential Staking)`` (``[0, coin]`` / ``[1, cred]``).
    """

    def key(e: Encoder, k: Coin | Credential) -> None:
        e.encode_list_len(2)
        if isinstance(k, Coin):
            e.encode_word(0)
            enc_coin(e, k)
        else:
            e.encode_word(1)
            enc_credential(e, k)

    encode_map(
        e,
        key,
        lambda e, m: encode_map(e, enc_bytes, enc_coin, m),
        r.un_non_myopic_member_rewards,
        key=_either_key,
    )


def dec_non_myopic_member_rewards(d: D) -> QueryResultNonMyopicMemberRewards:
    from vibe.cardano.binary.decoder import decode_either
    from vibe.cardano.ledger.api.state_query import QueryResultNonMyopicMemberRewards

    def key(d: D) -> Coin | Credential:
        return decode_either(d, dec_coin, dec_credential)[1]

    return QueryResultNonMyopicMemberRewards(
        decode_map(d, key, lambda d: decode_map(d, dec_key_hash, dec_coin), key=_either_key)
    )


# ---------------------------------------------------------------------------
# By query
# ---------------------------------------------------------------------------

#: The result codec of each ``Cardano.Ledger.Api.State.Query`` function, keyed by the
#: Haskell name (the cardano-ledger-api golden's file stem): ``(decoder, encoder)``.
#: ``queryNonMyopicMemberRewards`` has no ledger-api golden (its consensus golden is
#: ``Result_Conway_NonMyopicMemberRewards``).
QUERY_RESULT_CODECS: Mapping[str, tuple[Any, Any]] = {
    "queryAccountsDeposits": (dec_accounts_deposits, enc_accounts_deposits),
    "queryChainAccountState": (dec_chain_account_state, enc_chain_account_state),
    "queryCommitteeMembersState": (dec_committee_members_state, enc_committee_members_state),
    "queryConstitution": (dec_constitution, enc_constitution),
    "queryConstitutionHash": (dec_constitution_hash, enc_constitution_hash),
    "queryCurrentEpochNo": (dec_epoch_no, enc_epoch_no),
    "queryCurrentPParams": (dec_pparams, enc_pparams),
    "queryDRepDelegatees": (dec_drep_delegatees, enc_drep_delegatees),
    "queryDRepDelegations": (dec_drep_delegations, enc_drep_delegations),
    "queryDRepStakeDistr": (dec_drep_stake_distr, enc_drep_stake_distr),
    "queryDRepState": (dec_drep_state_map, enc_drep_state_map),
    "queryFuturePParams": (dec_future_pparams, enc_future_pparams),
    "queryGovState": (dec_gov_state, enc_gov_state),
    "queryNonMyopicMemberRewards": (dec_non_myopic_member_rewards, enc_non_myopic_member_rewards),
    "queryPoolParameters": (dec_pool_parameters, enc_pool_parameters),
    "queryPoolState": (dec_query_pool_state_result, enc_query_pool_state_result),
    "queryProposals": (dec_proposals, enc_proposals),
    "queryRatifyState": (dec_ratify_state, enc_ratify_state),
    "queryRegisteredDRepStakeDistr": (
        dec_registered_drep_stake_distr,
        enc_registered_drep_stake_distr,
    ),
    "querySPOStakeDistr": (dec_spo_stake_distr, enc_spo_stake_distr),
    "querySetSnapshotStakePoolDistr": (dec_query_result_pool_distr, enc_query_result_pool_distr),
    "queryStakePoolDefaultVote": (dec_default_vote, enc_default_vote),
    "queryStakePoolDelegsAndRewards": (
        dec_stake_pool_delegs_and_rewards,
        enc_stake_pool_delegs_and_rewards,
    ),
    "queryStakePoolRelays": (dec_stake_pool_relays, enc_stake_pool_relays),
    "queryStakeSnapshots": (dec_stake_snapshots, enc_stake_snapshots),
}
