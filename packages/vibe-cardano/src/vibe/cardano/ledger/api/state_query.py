"""Ledger-state queries for local state query: contract for ``Cardano.Ledger.Api.State.Query``.

The pure functions LocalStateQuery (m7.8.12, m7.8.13) answers with: each reads a
``NewEpochState`` and returns a ledger value. The consensus query codec (which query
tag maps to which function, and the result encodings) is consensus's
``Ouroboros.Consensus.Shelley.Ledger.Query`` and is not part of this contract.
Includes the re-exported ``Query.Account`` and ``Query.Governance`` modules.

Haskell: Cardano.Ledger.Api.State.Query
(vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query.hs),
Cardano.Ledger.Api.State.Query.Governance (``.../Query/Governance.hs``) and
Cardano.Ledger.Api.State.Query.Account (``.../Query/Account.hs``).

Python representation: ``Map`` is ``Mapping``, ``Set`` is ``AbstractSet``,
``StrictSeq``/``Seq`` are ``Sequence``, ``Maybe``/``StrictMaybe a`` is ``a | None``,
``Rational`` is ``Fraction``, ``EpochNo`` is ``int``; ``Either Coin (Credential
Staking)`` keys are ``Coin | Credential``.

Forward references (not on ``main`` yet; named in annotations only, never imported):
``Coin``, ``CompactCoin`` (m7.4.0a ``ledger.core.coin``); ``NonZero``,
``UnitInterval``, ``Network``, ``Globals`` (m7.4.0a ``ledger.core.base_types``);
``ConwayPParams`` (m7.4.0a ``ledger.eras.conway.pparams``); ``Credential`` (m7.1.0
``ledger.core.credential``); ``KeyHash``, ``VRFVerKeyHash`` (m7.1.0
``ledger.core.keys``); ``SafeHash`` (m7.1.0 ``ledger.core.hashes``); ``DRep``,
``DRepState`` (m7.1.0 ``ledger.core``); ``Anchor``, ``Constitution``,
``GovActionId`` (m7.1.0 ``ledger.eras.conway.governance.procedures``).

Non-contract names (annotations only, never imported, so this contract imports
no implementation module): ``PulsingSnapshot`` (m7.4.16
``ledger.eras.conway.governance.drep_pulser``).
"""

# ruff: noqa: F821

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING

from vibe.cardano.ledger.core.state.stake_pool import BlsKey

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolParams, StakePoolRelay
    from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState
    from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState
    from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState, DefaultVote
    from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__haskell_api__ = "Cardano.Ledger.Api.State.Query"

_OWNER = "m7.4.20-api-state-query"

# ---------------------------------------------------------------------------
# Result records (Query.hs)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class QueryPoolStateResult:
    """Result of ``queryPoolState``.

    Haskell: Cardano.Ledger.Api.State.Query.QueryPoolStateResult
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query.hs:465-472).
    """

    qpsr_stake_pool_params: Mapping[KeyHash, StakePoolParams]
    qpsr_future_stake_pool_params: Mapping[KeyHash, StakePoolParams]
    qpsr_retiring: Mapping[KeyHash, int]
    qpsr_deposits: Mapping[KeyHash, Coin]


@dataclass(frozen=True, slots=True)
class StakeSnapshot:
    """One pool's stake in the mark, set and go snapshots.

    Haskell: Cardano.Ledger.Api.State.Query.StakeSnapshot
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query.hs:543-548).
    """

    ss_mark_pool: Coin
    ss_set_pool: Coin
    ss_go_pool: Coin


@dataclass(frozen=True, slots=True)
class StakeSnapshots:
    """Result of ``queryStakeSnapshots``: per-pool stake and the three snapshot totals.

    Haskell: Cardano.Ledger.Api.State.Query.StakeSnapshots
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query.hs:588-594).
    """

    ss_stake_snapshots: Mapping[KeyHash, StakeSnapshot]
    ss_mark_total: NonZero[Coin]
    ss_set_total: NonZero[Coin]
    ss_go_total: NonZero[Coin]


@dataclass(frozen=True, slots=True)
class QueryResultIndividualPoolStake:
    """One pool's entry in ``QueryResultPoolDistr``.

    Haskell: Cardano.Ledger.Api.State.Query.QueryResultIndividualPoolStake
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query.hs:748-755).
    """

    qrips_stake: Fraction
    qrips_total_stake: CompactCoin
    qrips_vrf: VRFVerKeyHash
    qrips_bls: BlsKey | None


@dataclass(frozen=True, slots=True)
class QueryResultPoolDistr:
    """Result of ``querySetSnapshotStakePoolDistr``.

    Haskell: Cardano.Ledger.Api.State.Query.QueryResultPoolDistr
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query.hs:757-762).
    """

    qrpd_distr: Mapping[KeyHash, QueryResultIndividualPoolStake]
    qrpd_total_active_stake: NonZero[Coin]


@dataclass(frozen=True, slots=True)
class QueryResultNonMyopicMemberRewards:
    """Result of ``queryNonMyopicMemberRewards``: per stake amount or credential, per pool.

    Haskell: Cardano.Ledger.Api.State.Query.QueryResultNonMyopicMemberRewards
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query.hs:840-844).
    """

    un_non_myopic_member_rewards: Mapping[Coin | Credential, Mapping[KeyHash, Coin]]


# ---------------------------------------------------------------------------
# Committee query types (Query/Governance.hs)
# ---------------------------------------------------------------------------


class MemberStatus(enum.IntEnum):
    """Committee member status; CBOR is the enum index.

    Haskell: Cardano.Ledger.Api.State.Query.Governance.MemberStatus
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query/Governance.hs:34-48).
    """

    ACTIVE = 0
    EXPIRED = 1
    UNRECOGNIZED = 2


@dataclass(frozen=True, slots=True)
class MemberAuthorized:
    """``MemberAuthorized`` (tag 0): the member's hot credential."""

    credential: Credential


@dataclass(frozen=True, slots=True)
class MemberNotAuthorized:
    """``MemberNotAuthorized`` (tag 1): enacted, but no hot credential registered."""


@dataclass(frozen=True, slots=True)
class MemberResigned:
    """``MemberResigned`` (tag 2): resigned, with the optional resignation anchor."""

    anchor: Anchor | None


type HotCredAuthStatus = MemberAuthorized | MemberNotAuthorized | MemberResigned
"""Haskell: Cardano.Ledger.Api.State.Query.Governance.HotCredAuthStatus
(vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query/Governance.hs:50-70)."""


class NextEpochChangeTag(enum.IntEnum):
    """CBOR tags of ``NextEpochChange`` (Governance.hs:82-90)."""

    TO_BE_ENACTED = 0
    TO_BE_REMOVED = 1
    NO_CHANGE_EXPECTED = 2
    TO_BE_EXPIRED = 3
    TERM_ADJUSTED = 4


@dataclass(frozen=True, slots=True)
class ToBeEnacted:
    """``ToBeEnacted`` (tag 0): not a member yet; will be at the next epoch."""


@dataclass(frozen=True, slots=True)
class ToBeRemoved:
    """``ToBeRemoved`` (tag 1)."""


@dataclass(frozen=True, slots=True)
class NoChangeExpected:
    """``NoChangeExpected`` (tag 2)."""


@dataclass(frozen=True, slots=True)
class ToBeExpired:
    """``ToBeExpired`` (tag 3)."""


@dataclass(frozen=True, slots=True)
class TermAdjusted:
    """``TermAdjusted`` (tag 4): the member's new expiry epoch."""

    epoch_no: int


type NextEpochChange = ToBeEnacted | ToBeRemoved | NoChangeExpected | ToBeExpired | TermAdjusted
"""Haskell: Cardano.Ledger.Api.State.Query.Governance.NextEpochChange
(vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query/Governance.hs:72-99)."""


@dataclass(frozen=True, slots=True)
class CommitteeMemberState:
    """One committee member's state.

    Haskell: Cardano.Ledger.Api.State.Query.Governance.CommitteeMemberState
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query/Governance.hs:101-109).
    """

    cms_hot_cred_auth_status: HotCredAuthStatus
    cms_status: MemberStatus
    cms_expiration: int | None
    cms_next_epoch_change: NextEpochChange


@dataclass(frozen=True, slots=True)
class CommitteeMembersState:
    """Result of ``queryCommitteeMembersState``.

    Haskell: Cardano.Ledger.Api.State.Query.Governance.CommitteeMembersState
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query/Governance.hs:141-148).
    """

    cs_committee: Mapping[Credential, CommitteeMemberState]
    cs_threshold: UnitInterval | None
    cs_epoch_no: int


# ---------------------------------------------------------------------------
# Query functions (Query.hs), in export-list order
# ---------------------------------------------------------------------------


def query_current_epoch_no(nes: NewEpochState) -> int:
    """``nesEL``. Haskell: ``queryCurrentEpochNo`` (Query.hs:713-714)."""
    raise NotImplementedError(_OWNER)


def query_chain_account_state(nes: NewEpochState) -> ChainAccountState:
    """Treasury and reserves. Haskell: ``queryChainAccountState`` (Query.hs:717-720)."""
    raise NotImplementedError(_OWNER)


def query_stake_pool_delegs_and_rewards(
    nes: NewEpochState, creds: Set[Credential]
) -> tuple[Mapping[Credential, KeyHash], Mapping[Credential, Coin]]:
    """Pool delegations and reward balances of registered credentials.

    Haskell: ``queryStakePoolDelegsAndRewards`` (Query.hs:162-175).
    """
    raise NotImplementedError(_OWNER)


def query_gov_state(nes: NewEpochState) -> ConwayGovState:
    """Haskell: ``queryGovState`` (Query.hs:187-189)."""
    raise NotImplementedError(_OWNER)


def query_constitution(nes: NewEpochState) -> Constitution:
    """Haskell: ``queryConstitution`` (Query.hs:177-178)."""
    raise NotImplementedError(_OWNER)


def query_constitution_hash(nes: NewEpochState) -> SafeHash:
    """The constitution anchor's data hash. Haskell: ``queryConstitutionHash`` (Query.hs:180-185)."""
    raise NotImplementedError(_OWNER)


def query_drep_state(nes: NewEpochState, creds: Set[Credential]) -> Mapping[Credential, DRepState]:
    """DRep states, all when ``creds`` is empty. Haskell: ``queryDRepState`` (Query.hs:191-205)."""
    raise NotImplementedError(_OWNER)


def query_drep_delegations(nes: NewEpochState, dreps: Set[DRep]) -> Mapping[DRep, Set[Credential]]:
    """Delegators of each DRep (incl. AlwaysAbstain/NoConfidence), all when empty.

    Haskell: ``queryDRepDelegations`` (Query.hs:207-244).
    """
    raise NotImplementedError(_OWNER)


def _finished_pulsing_snapshot(nes: NewEpochState) -> PulsingSnapshot:
    """``fst . finishedPulserState`` (Query.hs:444-448): lazy in the ratify state, so the
    stake queries never run RATIFY (m7.4.16).
    """
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import finish_pulsing_snapshot

    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    return finish_pulsing_snapshot(gov.cgs_drep_pulsing_state)


def query_drep_stake_distr(nes: NewEpochState, dreps: Set[DRep]) -> Mapping[DRep, Coin]:
    """DRep stake from the finished pulser, all DReps when ``dreps`` is empty.

    Haskell: ``queryDRepStakeDistr`` (Query.hs:246-259): ``Map.map fromCompact`` of
    ``psDRepDistr . fst $ finishedPulserState``, ``restrictKeys`` when DReps are given.
    """
    distr = _finished_pulsing_snapshot(nes).ps_drep_distr
    keys = distr if not dreps else (d for d in distr if d in dreps)
    return {d: distr[d].from_compact() for d in keys}


def query_registered_drep_stake_distr(
    nes: NewEpochState, creds: Set[Credential]
) -> Mapping[Credential, Coin]:
    """Stake of registered DReps only, all of them when ``creds`` is empty.

    Not from the pulser: for each registered DRep, the sum over its ``drepDelegs`` of
    the current instant stake plus proposal deposits (``CompactCoin`` sums, wrapping as
    ``Word64``; no account balance), each delegator contributing 0 when it has neither.

    Haskell: ``queryRegisteredDRepStakeDistr`` (Query.hs:261-285).
    """
    from vibe.cardano.ledger.core.coin import CompactCoin, add_compact_coin
    from vibe.cardano.ledger.eras.conway.governance.proposals import proposals_deposits

    ls = nes.nes_es.es_l_state
    registered = ls.ls_cert_state.vstate.vs_dreps
    instant = ls.ls_utxo_state.utxos_instant_stake.cis_credential_stake
    deposits = proposals_deposits(ls.ls_utxo_state.utxos_gov_state.cgs_proposals)
    zero = CompactCoin(0)
    out: dict[Credential, Coin] = {}
    for cred in registered if not creds else (c for c in registered if c in creds):
        total = zero
        for member in registered[cred].drep_delegs:
            s, d = instant.get(member), deposits.get(member)
            v = (
                (zero if d is None else d)
                if s is None
                else (s if d is None else add_compact_coin(s, d))
            )
            total = add_compact_coin(total, v)
        out[cred] = total.from_compact()
    return out


def query_spo_stake_distr(nes: NewEpochState, pools: Set[KeyHash]) -> Mapping[KeyHash, Coin]:
    """SPO voting stake from the finished pulser, all pools when ``pools`` is empty.

    Haskell: ``querySPOStakeDistr`` (Query.hs:287-299): ``psPoolDistr`` of the finished
    pulser (stake plus proposal deposits).
    """
    distr = _finished_pulsing_snapshot(nes).ps_pool_distr
    keys = distr if not pools else (k for k in distr if k in pools)
    return {k: distr[k].from_compact() for k in keys}


def query_committee_members_state(
    cold_creds: Set[Credential],
    hot_creds: Set[Credential],
    statuses: Set[MemberStatus],
    nes: NewEpochState,
) -> CommitteeMembersState:
    """Committee member states, filtered (empty filter = no filter).

    Haskell: ``queryCommitteeMembersState`` (Query.hs:301-395).
    """
    raise NotImplementedError(_OWNER)


def get_next_epoch_committee_members(nes: NewEpochState) -> Mapping[Credential, int]:
    """Committee members (with expiry) after the next epoch boundary.

    Haskell: ``getNextEpochCommitteeMembers`` (Query.hs:397-404).
    """
    raise NotImplementedError(_OWNER)


def query_current_pparams(nes: NewEpochState) -> ConwayPParams:
    """Haskell: ``queryCurrentPParams`` (Query.hs:406-410)."""
    raise NotImplementedError(_OWNER)


def query_future_pparams(nes: NewEpochState) -> ConwayPParams | None:
    """Parameters likely adopted at the next boundary. Haskell: ``queryFuturePParams`` (Query.hs:412-420)."""
    raise NotImplementedError(_OWNER)


def query_proposals(nes: NewEpochState, ids: Set[GovActionId]) -> Sequence[GovActionState]:
    """Proposals considered for ratification, all when empty. Haskell: ``queryProposals`` (Query.hs:422-438)."""
    raise NotImplementedError(_OWNER)


def query_ratify_state(nes: NewEpochState) -> RatifyState:
    """Finishes the DRep pulser. Haskell: ``queryRatifyState`` (Query.hs:440-442)."""
    raise NotImplementedError(_OWNER)


def query_stake_pool_default_vote(nes: NewEpochState, pool: KeyHash) -> DefaultVote:
    """Haskell: ``queryStakePoolDefaultVote`` (Query.hs:453-461)."""
    raise NotImplementedError(_OWNER)


def query_pool_parameters(
    network: Network, nes: NewEpochState, pools: Set[KeyHash]
) -> Mapping[KeyHash, StakePoolParams]:
    """Haskell: ``queryPoolParameters`` (Query.hs:527-535)."""
    raise NotImplementedError(_OWNER)


def query_pool_state(
    nes: NewEpochState, pools: Set[KeyHash] | None, network: Network
) -> QueryPoolStateResult:
    """Haskell: ``queryPoolState`` (Query.hs:515-524)."""
    raise NotImplementedError(_OWNER)


def query_set_snapshot_stake_pool_distr(
    nes: NewEpochState, pools: Set[KeyHash]
) -> QueryResultPoolDistr:
    """The set-snapshot pool distribution. Haskell: ``querySetSnapshotStakePoolDistr`` (Query.hs:830-838)."""
    raise NotImplementedError(_OWNER)


def query_stake_snapshots(nes: NewEpochState, pools: Set[KeyHash] | None) -> StakeSnapshots:
    """Haskell: ``queryStakeSnapshots`` (Query.hs:655-710)."""
    raise NotImplementedError(_OWNER)


def query_stake_pool_relays(
    nes: NewEpochState,
) -> Mapping[KeyHash, tuple[Fraction, Sequence[StakePoolRelay]]]:
    """Pool relays with relative stake (ledger peers). Haskell: ``queryStakePoolRelays`` (Query.hs:730-746)."""
    raise NotImplementedError(_OWNER)


def query_non_myopic_member_rewards(
    globals_: Globals, nes: NewEpochState, keys: Set[Coin | Credential]
) -> QueryResultNonMyopicMemberRewards:
    """Haskell: ``queryNonMyopicMemberRewards`` (Query.hs:854-861)."""
    raise NotImplementedError(_OWNER)


def query_accounts_deposits(
    nes: NewEpochState, creds: Set[Credential]
) -> Mapping[Credential, Coin]:
    """Deposits of registered credentials, all when empty.

    Haskell: Cardano.Ledger.Api.State.Query.Account.queryAccountsDeposits
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query/Account.hs:20-34).
    """
    raise NotImplementedError(_OWNER)


def query_drep_delegatees(nes: NewEpochState, creds: Set[Credential]) -> Mapping[Credential, DRep]:
    """DRep delegatee of each credential (undelegated omitted), all when empty.

    Haskell: Cardano.Ledger.Api.State.Query.Account.queryDRepDelegatees
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query/Account.hs:36-51).
    """
    raise NotImplementedError(_OWNER)
