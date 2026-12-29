"""Ledger-state queries for local state query: ``Cardano.Ledger.Api.State.Query``.

The pure functions LocalStateQuery (m7.8.12, m7.8.13) answers with: each reads a
``NewEpochState`` and returns a ledger value (m7.4.20). Which query tag maps to which
function, and the HFC wrapping, are consensus's
``Ouroboros.Consensus.Shelley.Ledger.Query.answerPureBlockQuery``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs:361-458)
and are not here; that caller fixes some inputs: ``GetPoolDistr2 Nothing`` passes the
empty set (all pools), ``GetStakePoolParams``/``GetPoolState`` the genesis network id, and
``GetNonMyopicMemberRewards`` the ledger ``Globals``. The result codecs are
``ledger.api.query_codec``. Includes the re-exported ``Query.Account`` and
``Query.Governance`` modules.

Filters follow Haskell exactly: some queries read an empty set as "all"
(``queryDRepState``, ``queryDRepStakeDistr``, ``querySPOStakeDistr``,
``queryAccountsDeposits``, ``queryDRepDelegatees``, ``queryProposals``,
``querySetSnapshotStakePoolDistr``), others restrict to it as given
(``queryStakePoolDelegsAndRewards``, ``queryPoolParameters``). Store-backed account maps
are read through the ``Mapping`` interface only (a lookup per requested key, a scan for
"all").

A state decoded from a snapshot holds its gov state typed (``ConwayGovState``, decoded in
place by the ``NewEpochState`` codec, M7.4.3b), or with its pulser's ``psDRepState`` in
the state store (``StoredPulserGovState``). The
parameter queries (``queryCurrentPParams``, ``queryFuturePParams``,
``queryStakeSnapshots``'s version, the wallet's ``pp``) read through
``curPParamsEpochStateL`` (``cur_pparams_epoch_state``), as Haskell does; the other
gov-state queries read its typed view (``typed_conway_gov_state``, M7.4.3), so both
answer on a store-held state as on the typed one.

Haskell: Cardano.Ledger.Api.State.Query
(vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query.hs),
Cardano.Ledger.Api.State.Query.Governance (``.../Query/Governance.hs``) and
Cardano.Ledger.Api.State.Query.Account (``.../Query/Account.hs``), at cardano-ledger
8af7a3a9. ``updateDormantDRepExpiry`` is the CERTS rule module's
(``eras.conway.rules.certs``, Conway Rules/Certs.hs:286-307), as in Haskell.

Python representation: ``Map`` is ``Mapping``, ``Set`` is ``AbstractSet``,
``StrictSeq``/``Seq`` are ``Sequence``, ``Maybe``/``StrictMaybe a`` is ``a | None``,
``Rational`` is ``Fraction``, ``EpochNo`` is ``int``; ``Either Coin (Credential
Staking)`` keys are ``Coin | Credential``.

This is a contract module: it imports only contracts at module level; implementation
modules are imported inside the functions, and names used only in annotations
(``Coin``, ``Credential``, ``KeyHash``, ``Globals``, ``ConwayPParams``, ``DRep``,
``DRepState``, ``Constitution``, ``GovActionId``, ``PulsingSnapshot``, ...) are never
imported.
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
    """``MemberAuthorized`` (Query/Governance.hs:51): the member's hot credential.

    Tag 0 in ``instance EncCBOR HotCredAuthStatus`` (Query/Governance.hs:57-60).
    """

    credential: Credential


@dataclass(frozen=True, slots=True)
class MemberNotAuthorized:
    """``MemberNotAuthorized`` (Query/Governance.hs:53): enacted, no hot credential registered.

    Tag 1 in ``instance EncCBOR HotCredAuthStatus`` (Query/Governance.hs:57-61).
    """


@dataclass(frozen=True, slots=True)
class MemberResigned:
    """``MemberResigned`` (Query/Governance.hs:54): resigned, with the optional anchor.

    Tag 2 in ``instance EncCBOR HotCredAuthStatus`` (Query/Governance.hs:57-62).
    """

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
    """``ToBeEnacted`` (Query/Governance.hs:74): not a member yet; will be at the next epoch.

    Tag 0 in ``instance EncCBOR NextEpochChange`` (Query/Governance.hs:82-85).
    """


@dataclass(frozen=True, slots=True)
class ToBeRemoved:
    """``ToBeRemoved`` (Query/Governance.hs:76).

    Tag 1 in ``instance EncCBOR NextEpochChange`` (Query/Governance.hs:82-86).
    """


@dataclass(frozen=True, slots=True)
class NoChangeExpected:
    """``NoChangeExpected`` (Query/Governance.hs:77).

    Tag 2 in ``instance EncCBOR NextEpochChange`` (Query/Governance.hs:82-87).
    """


@dataclass(frozen=True, slots=True)
class ToBeExpired:
    """``ToBeExpired`` (Query/Governance.hs:78).

    Tag 3 in ``instance EncCBOR NextEpochChange`` (Query/Governance.hs:82-88).
    """


@dataclass(frozen=True, slots=True)
class TermAdjusted:
    """``TermAdjusted`` (Query/Governance.hs:79): the member's new expiry epoch.

    Tag 4 in ``instance EncCBOR NextEpochChange`` (Query/Governance.hs:82-89).
    """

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
#
# Each reads the ``NewEpochState`` through the same path as the Haskell lenses. Maps
# that may live in the state store (accounts, DReps, instant stake, snapshot pools) are
# read through their ``Mapping`` interface only: ``restrictKeys`` with a key set is one
# ``get`` per key, and only the "empty set means all" queries iterate a whole map.
# Results are plain ``dict``s/``frozenset``s; their encoders write them in Haskell
# ``Ord`` (``ledger.api.query_codec``).

_W64 = 1 << 64


def _restrict[K, V](m: Mapping[K, V], keys: Set[K]) -> dict[K, V]:
    """``Map.restrictKeys m keys``: one lookup per key (the set is the small side)."""
    out: dict[K, V] = {}
    for k in keys:
        v = m.get(k)
        if v is not None:
            out[k] = v
    return out


def _all_or_restrict[K, V](m: Mapping[K, V], keys: Set[K]) -> Mapping[K, V]:
    """``if null keys then m else m `Map.restrictKeys` keys``."""
    return m if not keys else _restrict(m, keys)


def _gov(nes: NewEpochState) -> ConwayGovState:
    """``nesEpochStateL . epochStateGovStateL``: the UTxO state's governance state.

    The typed ``ConwayGovState`` (a state decoded from bytes holds it typed, M7.4.3b),
    or the typed view of a store-held or explicitly undecoded one
    (``typed_conway_gov_state``, M7.4.3): a ``StoredPulserGovState`` over a store, or an
    ``UndecodedGovState``; these queries are Conway's. The parameter queries do not come here
    (``cur_pparams_epoch_state``).
    """
    from vibe.cardano.ledger.eras.conway.governance.state import typed_conway_gov_state

    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    if hasattr(gov, "cgs_drep_pulsing_state"):  # typed (a test may pass a stand-in record)
        return gov
    return typed_conway_gov_state(gov)


def _accounts_map(nes: NewEpochState) -> Mapping[Credential, object]:
    """``nesEsL . esLStateL . lsCertStateL . certDStateL . accountsL . accountsMapL``."""
    return nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map


def query_current_epoch_no(nes: NewEpochState) -> int:
    """``nesEL``. Haskell: ``queryCurrentEpochNo`` (Query.hs:713-714)."""
    return nes.nes_el


def query_chain_account_state(nes: NewEpochState) -> ChainAccountState:
    """Treasury and reserves. Haskell: ``queryChainAccountState`` (Query.hs:717-720)."""
    return nes.nes_es.es_chain_account_state


def query_stake_pool_delegs_and_rewards(
    nes: NewEpochState, creds: Set[Credential]
) -> tuple[Mapping[Credential, KeyHash], Mapping[Credential, Coin]]:
    """Pool delegations and reward balances of registered credentials.

    ``restrictKeys`` with no "empty means all" case: an empty set gives two empty maps.
    The delegations keep the accounts that delegate to a pool (``Map.mapMaybe``), the
    balances every registered account (``fromCompact``).

    Haskell: ``queryStakePoolDelegsAndRewards`` (Query.hs:162-175).
    """
    accounts = _restrict(_accounts_map(nes), creds)
    delegs = {
        c: a.stake_pool_delegation  # type: ignore[attr-defined]
        for c, a in accounts.items()
        if a.stake_pool_delegation is not None  # type: ignore[attr-defined]
    }
    rewards = {c: a.balance.from_compact() for c, a in accounts.items()}  # type: ignore[attr-defined]
    return delegs, rewards


def query_gov_state(nes: NewEpochState) -> ConwayGovState:
    """``nes ^. nesEpochStateL . epochStateGovStateL``. Haskell: ``queryGovState`` (Query.hs:187-189)."""
    return _gov(nes)


def query_constitution(nes: NewEpochState) -> Constitution:
    """``constitutionGovStateL`` of the gov state. Haskell: ``queryConstitution`` (Query.hs:177-178)."""
    return _gov(nes).cgs_constitution


def query_constitution_hash(nes: NewEpochState) -> SafeHash:
    """The constitution anchor's data hash. Haskell: ``queryConstitutionHash`` (Query.hs:180-185)."""
    return query_constitution(nes).anchor.data_hash


def query_drep_state(nes: NewEpochState, creds: Set[Credential]) -> Mapping[Credential, DRepState]:
    """DRep states, all when ``creds`` is empty, with the dormant epochs applied.

    ``updateDormantDRepExpiry`` (at ``nesEL``) runs on the ``VState`` restricted to
    ``creds`` (or the whole one), so the reported expiries are the ones the next
    ``CERTS`` would see.

    Haskell: ``queryDRepState`` (Query.hs:191-205).
    """
    import dataclasses

    vstate = nes.nes_es.es_l_state.ls_cert_state.vstate
    if creds:
        vstate = dataclasses.replace(vstate, vs_dreps=_restrict(vstate.vs_dreps, creds))
    from vibe.cardano.ledger.eras.conway.rules.certs import update_dormant_drep_expiry

    out = update_dormant_drep_expiry(nes.nes_el, vstate).vs_dreps
    return dict(out.items())


def _drep_to_cred(drep: DRep) -> Credential | None:
    """``dRepToCred`` (DRep.hs:121-124): the credential of a ``DRepCredential``, else ``Nothing``."""
    from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash, DRepScriptHash

    if isinstance(drep, DRepKeyHash):
        return key_hash_obj(drep.key_hash)
    if isinstance(drep, DRepScriptHash):
        return script_hash_obj(drep.script_hash)
    return None


def _cred_to_drep(cred: Credential) -> DRep:
    """``credToDRep`` (DRep.hs:126-128)."""
    from vibe.cardano.ledger.core.credential import credential_hash, is_key_hash_obj
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash, DRepScriptHash

    if is_key_hash_obj(cred):
        return DRepKeyHash(credential_hash(cred))
    return DRepScriptHash(credential_hash(cred))


def query_drep_delegations(nes: NewEpochState, dreps: Set[DRep]) -> Mapping[DRep, Set[Credential]]:
    """Delegators of each DRep (incl. AlwaysAbstain/NoConfidence), all when empty.

    When every requested DRep is a credential, the answer is the ``drepDelegs`` of those
    registered DReps (``restrictKeys`` on ``vsDReps``). Otherwise (no DReps given, or an
    ``AlwaysAbstain``/``AlwaysNoConfidence`` among them) it folds over every account:
    each account delegating to a requested DRep (any, when none is given) is added to
    that DRep's set, so an unregistered DRep credential with delegators appears too.

    Haskell: ``queryDRepDelegations`` (Query.hs:207-244).
    """
    creds: set[Credential] | None = None
    if dreps:
        creds = set()
        for d in dreps:
            c = _drep_to_cred(d)
            if c is None:
                creds = None
                break
            creds.add(c)
    if creds is not None:
        registered = _restrict(nes.nes_es.es_l_state.ls_cert_state.vstate.vs_dreps, creds)
        return {_cred_to_drep(c): frozenset(s.drep_delegs) for c, s in registered.items()}
    out: dict[DRep, set[Credential]] = {}
    for cred, cas in _accounts_map(nes).items():
        drep = cas.drep_delegation  # type: ignore[attr-defined]
        if drep is not None and (not dreps or drep in dreps):
            out.setdefault(drep, set()).add(cred)
    return {d: frozenset(s) for d, s in out.items()}


def _finished_pulsing_snapshot(nes: NewEpochState) -> PulsingSnapshot:
    """``fst . finishedPulserState`` (Query.hs:444-448): lazy in the ratify state, so the
    stake queries never run RATIFY (m7.4.16).
    """
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import finish_pulsing_snapshot

    return finish_pulsing_snapshot(_gov(nes).cgs_drep_pulsing_state)


def query_drep_stake_distr(nes: NewEpochState, dreps: Set[DRep]) -> Mapping[DRep, Coin]:
    """DRep stake from the finished pulser, all DReps when ``dreps`` is empty.

    Haskell: ``queryDRepStakeDistr`` (Query.hs:246-259): ``Map.map fromCompact`` of
    ``psDRepDistr . fst $ finishedPulserState``, ``restrictKeys`` when DReps are given.
    """
    distr = _all_or_restrict(_finished_pulsing_snapshot(nes).ps_drep_distr, dreps)
    return {d: c.from_compact() for d, c in distr.items()}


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
    registered = _all_or_restrict(ls.ls_cert_state.vstate.vs_dreps, creds)
    instant = ls.ls_utxo_state.utxos_instant_stake.cis_credential_stake
    deposits = proposals_deposits(_gov(nes).cgs_proposals)
    zero = CompactCoin(0)
    out: dict[Credential, Coin] = {}
    for cred, state in registered.items():
        total = zero
        for member in state.drep_delegs:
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
    distr = _all_or_restrict(_finished_pulsing_snapshot(nes).ps_pool_distr, pools)
    return {k: c.from_compact() for k, c in distr.items()}


def query_committee_members_state(
    cold_creds: Set[Credential],
    hot_creds: Set[Credential],
    statuses: Set[MemberStatus],
    nes: NewEpochState,
) -> CommitteeMembersState:
    """Committee member states, filtered (empty filter = no filter).

    The members considered are the current committee's, plus (unless the status filter
    excludes ``Unrecognized``) the committee state's cold credentials and the next
    epoch's committee members (from the finished pulser's ratify state); a hot-key
    filter keeps the cold credentials whose authorized hot key is in it. A member's
    status is ``Unrecognized`` when it is not in the current committee, else
    ``Expired`` past its expiry, else ``Active``; ``nextEpochChange`` compares the
    current and next terms as Haskell does.

    Haskell: ``queryCommitteeMembersState`` (Query.hs:301-395).
    """
    from vibe.cardano.ledger.core.state.cert_state import (
        CommitteeHotCredential,
        CommitteeMemberResigned,
    )

    committee = _gov(nes).cgs_committee
    com_members: Mapping[Credential, int] = (
        {} if committee is None else committee.committee_members
    )
    # ``nextComMembers`` is a lazy binding in Haskell: the pulser is finished (RATIFY run)
    # only when a member is built or the ``Unrecognized`` branch asks for its keys.
    next_cache: list[Mapping[Credential, int]] = []

    def next_com_members() -> Mapping[Credential, int]:
        if not next_cache:
            next_cache.append(get_next_epoch_committee_members(nes))
        return next_cache[0]

    com_state_members = (
        nes.nes_es.es_l_state.ls_cert_state.vstate.vs_committee_state.cs_committee_creds
    )

    def with_filtered_cold_creds(s: set[Credential]) -> set[Credential]:
        return s if not cold_creds else s & set(cold_creds)

    if not statuses or MemberStatus.UNRECOGNIZED in statuses:
        relevant_cold = with_filtered_cold_creds(
            set(com_members) | set(com_state_members) | set(next_com_members())
        )
    else:
        relevant_cold = with_filtered_cold_creds(set(com_members))
    if not hot_creds:
        relevant = relevant_cold
    else:
        relevant_hot = {
            ck
            for ck, a in com_state_members.items()
            if isinstance(a, CommitteeHotCredential) and a.hot_credential in hot_creds
        }
        relevant = relevant_cold & relevant_hot
    current_epoch = nes.nes_el

    def next_epoch_change(ck: Credential) -> NextEpochChange:
        cur = com_members.get(ck)
        nxt = next_com_members().get(ck)
        in_current, in_next = cur is not None, nxt is not None
        expiring_current = cur == current_epoch
        expiring_next = nxt == current_epoch
        if not in_current and in_next:
            return ToBeEnacted()
        if not in_next:
            return ToBeRemoved()
        if cur is not None and nxt is not None and cur != nxt and not expiring_next:
            return TermAdjusted(nxt)
        if expiring_current or expiring_next:
            return ToBeExpired()
        return NoChangeExpected()

    cms: dict[Credential, CommitteeMemberState] = {}
    for cold in relevant:
        expiry = com_members.get(cold)
        if expiry is None:
            status = MemberStatus.UNRECOGNIZED
        elif current_epoch > expiry:
            status = MemberStatus.EXPIRED
        else:
            status = MemberStatus.ACTIVE
        if statuses and status not in statuses:
            continue
        auth = com_state_members.get(cold)
        hk_status: HotCredAuthStatus
        if auth is None:
            hk_status = MemberNotAuthorized()
        elif isinstance(auth, CommitteeMemberResigned):
            hk_status = MemberResigned(auth.anchor)
        else:
            hk_status = MemberAuthorized(auth.hot_credential)
        cms[cold] = CommitteeMemberState(hk_status, status, expiry, next_epoch_change(cold))
    return CommitteeMembersState(
        cs_committee=cms,
        cs_threshold=None if committee is None else committee.committee_threshold,
        cs_epoch_no=current_epoch,
    )


def get_next_epoch_committee_members(nes: NewEpochState) -> Mapping[Credential, int]:
    """Committee members (with expiry) after the next epoch boundary.

    ``foldMap' committeeMembers`` of the finished pulser's ratify state's committee.

    Haskell: ``getNextEpochCommitteeMembers`` (Query.hs:397-404).
    """
    committee = query_ratify_state(nes).rs_enact_state.ens_committee
    return {} if committee is None else committee.committee_members


def query_current_pparams(nes: NewEpochState) -> ConwayPParams:
    """``curPParamsGovStateL`` of the gov state. Haskell: ``queryCurrentPParams`` (Query.hs:406-410).

    Read with ``cur_pparams_epoch_state`` (``curPParamsEpochStateL``, the same lens path),
    which also answers for a store-held gov state (``StoredPulserGovState``).
    """
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state

    return cur_pparams_epoch_state(nes.nes_es)


def query_future_pparams(nes: NewEpochState) -> ConwayPParams | None:
    """Parameters likely adopted at the next boundary.

    ``NoPParamsUpdate`` gives ``Nothing``, ``PotentialPParamsUpdate mpp`` gives ``mpp``,
    ``DefinitePParamsUpdate pp`` gives ``Just pp``.

    Haskell: ``queryFuturePParams`` (Query.hs:412-420).
    """
    from vibe.cardano.ledger.core.state.governance import (
        DefinitePParamsUpdate,
        PotentialPParamsUpdate,
    )
    from vibe.cardano.ledger.eras.shelley.ledger_state import future_pparams_epoch_state

    future = future_pparams_epoch_state(nes.nes_es)
    if isinstance(future, (PotentialPParamsUpdate, DefinitePParamsUpdate)):
        return future.pparams
    return None


def query_proposals(nes: NewEpochState, ids: Set[GovActionId]) -> Sequence[GovActionState]:
    """Proposals considered for ratification, all when ``ids`` is empty.

    The pulser's proposals: the snapshot's of a ``DRComplete``, ``dpProposals`` of a
    ``DRPulsing`` (not the live ``Proposals`` of the gov state), in their order.

    Haskell: ``queryProposals`` (Query.hs:422-438).
    """
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import DRComplete

    state = _gov(nes).cgs_drep_pulsing_state
    proposals = (
        state.snapshot.ps_proposals if isinstance(state, DRComplete) else state.pulser.dp_proposals
    )
    if not ids:
        return tuple(proposals)
    return tuple(g for g in proposals if g.gas_id in ids)


def query_ratify_state(nes: NewEpochState) -> RatifyState:
    """``snd . finishedPulserState``: finishes the DRep pulser (runs RATIFY when pulsing).

    Haskell: ``queryRatifyState`` (Query.hs:440-442).
    """
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import finish_drep_pulser

    return finish_drep_pulser(_gov(nes).cgs_drep_pulsing_state)[1]


def query_stake_pool_default_vote(nes: NewEpochState, pool: KeyHash) -> DefaultVote:
    """The pool's default vote from its reward account's DRep delegation.

    Haskell: ``queryStakePoolDefaultVote`` (Query.hs:453-461): ``defaultStakePoolVote``
    over ``epochStateStakePoolsL`` and the accounts.
    """
    from vibe.cardano.ledger.eras.conway.governance.state import default_stake_pool_vote

    cert = nes.nes_es.es_l_state.ls_cert_state
    return default_stake_pool_vote(pool, cert.pstate.ps_stake_pools, cert.dstate.ds_accounts)


def mk_query_pool_state_result(
    pools: Set[KeyHash] | None, ps: PState, network: Network
) -> QueryPoolStateResult:
    """``mkQueryPoolStateResult f ps network`` with ``f = restrictKeys pools`` (``id`` for ``None``).

    The current pools' parameters are rebuilt with ``stakePoolStateToStakePoolParams``,
    their deposits are ``spsDeposit``; future parameters and retirements are restricted
    the same way.

    Haskell: ``mkQueryPoolStateResult`` (Query.hs:496-510).
    """
    from vibe.cardano.ledger.core.state.stake_pool import stake_pool_state_to_stake_pool_params

    def f[V](m: Mapping[KeyHash, V]) -> Mapping[KeyHash, V]:
        return m if pools is None else _restrict(m, pools)

    restricted = f(ps.ps_stake_pools)
    return QueryPoolStateResult(
        qpsr_stake_pool_params={
            k: stake_pool_state_to_stake_pool_params(network, k, s) for k, s in restricted.items()
        },
        qpsr_future_stake_pool_params=dict(f(ps.ps_future_stake_pool_params).items()),
        qpsr_retiring=dict(f(ps.ps_retiring).items()),
        qpsr_deposits={k: s.sps_deposit.from_compact() for k, s in restricted.items()},
    )


def query_pool_parameters(
    network: Network, nes: NewEpochState, pools: Set[KeyHash]
) -> Mapping[KeyHash, StakePoolParams]:
    """Current parameters of the given pools (an empty set gives none).

    Haskell: ``queryPoolParameters`` (Query.hs:527-535).
    """
    from vibe.cardano.ledger.core.state.stake_pool import stake_pool_state_to_stake_pool_params

    registered = _restrict(nes.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools, pools)
    return {k: stake_pool_state_to_stake_pool_params(network, k, s) for k, s in registered.items()}


def query_pool_state(
    nes: NewEpochState, pools: Set[KeyHash] | None, network: Network
) -> QueryPoolStateResult:
    """The pool state in the pre-``StakePoolState`` shape; ``None`` means every pool.

    Haskell: ``queryPoolState`` (Query.hs:515-524).
    """
    return mk_query_pool_state_result(pools, nes.nes_es.es_l_state.ls_cert_state.pstate, network)


def to_query_result_individual_pool_stake(
    ips: IndividualPoolStake,
) -> QueryResultIndividualPoolStake:
    """``toQueryResultIndividualPoolStake`` (Query.hs:764-770)."""
    return QueryResultIndividualPoolStake(
        ips.individual_pool_stake,
        ips.individual_total_pool_stake,
        ips.individual_pool_stake_vrf,
        ips.individual_pool_stake_bls,
    )


def to_query_result_pool_distr(pd: PoolDistr) -> QueryResultPoolDistr:
    """``toQueryResultPoolDistr`` (Query.hs:772-776)."""
    return QueryResultPoolDistr(
        {k: to_query_result_individual_pool_stake(v) for k, v in pd.un_pool_distr.items()},
        pd.pd_total_active_stake,
    )


def query_set_snapshot_stake_pool_distr(
    nes: NewEpochState, pools: Set[KeyHash]
) -> QueryResultPoolDistr:
    """``nesPd`` (the set-snapshot pool distribution), restricted unless ``pools`` is empty.

    The total active stake is ``pdTotalActiveStake`` either way.

    Haskell: ``querySetSnapshotStakePoolDistr`` (Query.hs:830-838).
    """
    import dataclasses

    pd = nes.nes_pd
    if pools:
        pd = dataclasses.replace(pd, un_pool_distr=_restrict(pd.un_pool_distr, pools))
    return to_query_result_pool_distr(pd)


def query_stake_snapshots(nes: NewEpochState, pools: Set[KeyHash] | None) -> StakeSnapshots:
    """Per-pool stake in the mark, set and go snapshots, and the three totals.

    Before protocol version 11, ``None`` selects the pools with a delegator in some
    snapshot and every selected pool gets an entry (0 where absent). From 11, ``None``
    selects the pools with non-zero stake in some snapshot, and a pool is kept only when
    the ``CompactForm Coin`` sum (``Word64``) of its present stakes is above 0, also for
    pools named in ``pools``. The totals are each snapshot's ``ssTotalActiveStake``.

    Haskell: ``queryStakeSnapshots`` (Query.hs:655-710).
    """
    from vibe.cardano.ledger.core.coin import Coin

    snaps = nes.nes_es.es_snapshots
    mark = snaps.ss_stake_mark.ms_snap_shot
    set_ = snaps.ss_stake_set.ss_snap_shot
    go = snaps.ss_stake_go.gs_snap_shot
    views = [s.ss_stake_pools_snap_shot for s in (mark, set_, go)]
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state

    # ``nesEsL . curPParamsEpochStateL . ppProtocolVersionL`` (Query.hs:689)
    version = cur_pparams_epoch_state(nes.nes_es).cpp_protocol_version.major
    if pools is None:
        pool_ids: set[KeyHash] = set()
        for v in views:
            if version < 11:
                pool_ids.update(k for k, s in v.items() if s.spss_num_delegators > 0)
            else:
                pool_ids.update(k for k, s in v.items() if s.spss_stake.un_compact_coin > 0)
    else:
        pool_ids = set(pools)

    def stake(v: Mapping[KeyHash, object], pool_id: KeyHash) -> int | None:
        s = v.get(pool_id)
        return None if s is None else s.spss_stake.un_compact_coin  # type: ignore[attr-defined]

    out: dict[KeyHash, StakeSnapshot] = {}
    for pool_id in pool_ids:
        m, s, g = (stake(v, pool_id) for v in views)
        if version >= 11:
            present = [x for x in (m, s, g) if x is not None]
            # ``fold [..] > Just mempty``: the Word64 sum of the present stakes, if any.
            if not present or sum(present) % _W64 == 0:
                continue
        out[pool_id] = StakeSnapshot(Coin(m or 0), Coin(s or 0), Coin(g or 0))
    return StakeSnapshots(
        out, mark.ss_total_active_stake, set_.ss_total_active_stake, go.ss_total_active_stake
    )


def query_stake_pool_relays(
    nes: NewEpochState,
) -> Mapping[KeyHash, tuple[Fraction, Sequence[StakePoolRelay]]]:
    """Pool relays with relative stake (ledger peers).

    For each pool of ``nesPd``: its current relays (``spsRelays``) followed by its
    pending re-registration's (``sppRelays`` of the future parameters), paired with
    ``individualPoolStake``; pools with no relay at all are left out.

    Haskell: ``queryStakePoolRelays`` (Query.hs:730-746).
    """
    pstate = nes.nes_es.es_l_state.ls_cert_state.pstate
    current, future = pstate.ps_stake_pools, pstate.ps_future_stake_pool_params
    out: dict[KeyHash, tuple[Fraction, Sequence[StakePoolRelay]]] = {}
    for pool_id, ips in nes.nes_pd.un_pool_distr.items():
        cur, fut = current.get(pool_id), future.get(pool_id)
        relays = (
            *(() if cur is None else cur.sps_relays),
            *(() if fut is None else fut.spp_relays),
        )
        if relays:
            out[pool_id] = (ips.individual_pool_stake, relays)
    return out


def query_non_myopic_member_rewards(
    globals_: Globals, nes: NewEpochState, keys: Set[Coin | Credential]
) -> QueryResultNonMyopicMemberRewards:
    """``Wallet.getNonMyopicMemberRewards`` wrapped in the result newtype.

    Haskell: ``queryNonMyopicMemberRewards`` (Query.hs:854-861); the ranking is
    ``ledger.eras.shelley.api.wallet.get_non_myopic_member_rewards``.
    """
    from vibe.cardano.ledger.eras.shelley.api.wallet import get_non_myopic_member_rewards

    return QueryResultNonMyopicMemberRewards(get_non_myopic_member_rewards(globals_, nes, keys))


def query_accounts_deposits(
    nes: NewEpochState, creds: Set[Credential]
) -> Mapping[Credential, Coin]:
    """Deposits of registered credentials, all when empty.

    Haskell: Cardano.Ledger.Api.State.Query.Account.queryAccountsDeposits
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query/Account.hs:20-34).
    """
    selected = _all_or_restrict(_accounts_map(nes), creds)
    return {c: a.deposit.from_compact() for c, a in selected.items()}  # type: ignore[attr-defined]


def query_drep_delegatees(nes: NewEpochState, creds: Set[Credential]) -> Mapping[Credential, DRep]:
    """DRep delegatee of each credential (undelegated omitted), all when empty.

    Haskell: Cardano.Ledger.Api.State.Query.Account.queryDRepDelegatees
    (vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query/Account.hs:36-51).
    """
    selected = _all_or_restrict(_accounts_map(nes), creds)
    return {
        c: a.drep_delegation  # type: ignore[attr-defined]
        for c, a in selected.items()
        if a.drep_delegation is not None  # type: ignore[attr-defined]
    }
