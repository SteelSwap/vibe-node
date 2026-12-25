"""Builders and Hypothesis strategies for RATIFY and ENACT tests (M7.4.17).

The records are the real ones (``EnactState``, ``RatifyState``, ``RatifyEnv``,
``GovActionState``, ``ConwayPParams``); the strategies stand for the conway testlib's
``Arbitrary`` instances where a transcribed property quantifies over them
(vendor/cardano-ledger/eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Arbitrary.hs).
Hypothesis runs derandomized with no database, so every run is the same.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from hypothesis import strategies as st

from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import (
    EpochInterval,
    ProtVer,
    UnitInterval,
    unsafe_non_zero,
)
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import Credential, KeyHashObj, ScriptHashObj
from vibe.cardano.ledger.core.keys import KeyHash, ScriptHash
from vibe.cardano.ledger.core.state.cert_state import CommitteeState
from vibe.cardano.ledger.core.tx_in import TxId
from vibe.cardano.ledger.eras.conway.governance.enact import (
    EnactState,
    RatifyEnv,
    RatifyState,
    VotingStakePoolDistr,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    Constitution,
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
    Vote,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState, GovRelation
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.pparams import (
    ConwayPParams,
    DRepVotingThresholds,
    PoolVotingThresholds,
    PParamsUpdate,
)
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake


def cred_key(c: Credential) -> tuple[int, bytes]:
    """Haskell ``Ord`` on credentials (``ScriptHashObj`` < ``KeyHashObj``)."""
    from vibe.cardano.ledger.core.state_codec import cred_ord

    return cred_ord(c)


# ---------------------------------------------------------------------------
# Plain builders
# ---------------------------------------------------------------------------


def h28(tag: int, i: int) -> bytes:
    return bytes([tag]) + i.to_bytes(27, "big")


def kcred(i: int, tag: int = 1) -> Credential:
    return KeyHashObj(KeyHash(h28(tag, i)))


def scred(i: int, tag: int = 1) -> Credential:
    return ScriptHashObj(ScriptHash(h28(tag, i)))


def pool_id(i: int) -> KeyHash:
    return KeyHash(h28(9, i))


def gid(i: int) -> GovActionId:
    return GovActionId(TxId(i.to_bytes(32, "big")), 0)


def ui(r: Fraction | int) -> UnitInterval:
    u = UnitInterval.bound_rational(Fraction(r))
    assert u is not None
    return u


#: The Imp initial thresholds (Test/Cardano/Ledger/Conway/ImpTest.hs:272-300).
IMP_POOL = PoolVotingThresholds(
    ui(Fraction(51, 100)),
    ui(Fraction(65, 100)),
    ui(Fraction(65, 100)),
    ui(Fraction(51, 100)),
    ui(Fraction(51, 100)),
)
IMP_DREP = DRepVotingThresholds(
    ui(Fraction(51, 100)),
    ui(Fraction(65, 100)),
    ui(Fraction(65, 100)),
    ui(Fraction(65, 100)),
    ui(Fraction(51, 100)),
    ui(Fraction(51, 100)),
    ui(Fraction(51, 100)),
    ui(Fraction(51, 100)),
    ui(Fraction(75, 100)),
    ui(Fraction(51, 100)),
)


def pparams(major: int = 10, **over: Any) -> ConwayPParams:
    """``emptyPParams`` with the Imp governance parameters (ImpTest.hs:272-300)."""
    import dataclasses

    base = dataclasses.replace(
        ConwayPParams.empty(),
        cpp_protocol_version=ProtVer(major, 0),
        cpp_pool_voting_thresholds=IMP_POOL,
        cpp_d_rep_voting_thresholds=IMP_DREP,
        cpp_committee_min_size=1,
        cpp_committee_max_term_length=EpochInterval(20),
        cpp_gov_action_lifetime=EpochInterval(30),
        cpp_d_rep_activity=EpochInterval(100),
    )
    return dataclasses.replace(base, **over)


CONSTITUTION = Constitution(Anchor("https://constitution.example", bytes(32)), None)
NO_PREV: GovRelation[GovPurposeId | None] = GovRelation(None, None, None, None)


def enact_state(
    *,
    committee: Committee | None = None,
    pp: ConwayPParams | None = None,
    treasury: int = 0,
    prev: GovRelation[GovPurposeId | None] = NO_PREV,
    withdrawals: Mapping[Credential, Coin] | None = None,
) -> EnactState:
    p = pparams() if pp is None else pp
    return EnactState(committee, CONSTITUTION, p, p, Coin(treasury), dict(withdrawals or {}), prev)


def ratify_state(es: EnactState, delayed: bool = False) -> RatifyState:
    return RatifyState(es, (), frozenset(), delayed)


def ratify_env(
    *,
    epoch: int = 0,
    committee_state: Mapping[Credential, Any] | None = None,
    drep_distr: Mapping[Any, int] | None = None,
    drep_state: Mapping[Credential, Any] | None = None,
    pool_stake: Mapping[KeyHash, int] | None = None,
    total_pool_stake: int | None = None,
    stake_pools: Mapping[KeyHash, Any] | None = None,
    accounts: Mapping[Credential, Any] | None = None,
) -> RatifyEnv:
    ps = dict(pool_stake or {})
    total = sum(ps.values()) if total_pool_stake is None else total_pool_stake
    return RatifyEnv(
        re_instant_stake=ConwayInstantStake({}),
        re_voting_stake_pool_distr=VotingStakePoolDistr(
            {k: CompactCoin(v) for k, v in ps.items()}, unsafe_non_zero(Coin(max(total, 1)))
        ),
        re_drep_distr={k: CompactCoin(v) for k, v in (drep_distr or {}).items()},
        re_drep_state=dict(drep_state or {}),
        re_current_epoch=epoch,
        re_committee_state=CommitteeState(dict(committee_state or {})),
        re_accounts=dict(accounts or {}),
        re_stake_pools=dict(stake_pools or {}),
    )


def gas(
    i: int,
    action: GovAction,
    *,
    cc: Mapping[Credential, Vote] | None = None,
    drep: Mapping[Credential, Vote] | None = None,
    spo: Mapping[KeyHash, Vote] | None = None,
    proposed_in: int = 0,
    expires_after: int = 30,
    deposit: int = 123,
) -> GovActionState:
    return GovActionState(
        gid(i),
        dict(cc or {}),
        dict(drep or {}),
        dict(spo or {}),
        ProposalProcedure(
            Coin(deposit),
            AccountAddress(0, AccountId(kcred(i, tag=7))),
            action,
            Anchor("", bytes(32)),
        ),
        proposed_in,
        expires_after,
    )


# ---------------------------------------------------------------------------
# Strategies (``Arbitrary``)
# ---------------------------------------------------------------------------


def credentials(tag: int = 1) -> st.SearchStrategy[Credential]:
    return st.builds(
        lambda i, s: scred(i, tag) if s else kcred(i, tag),
        st.integers(0, 10_000),
        st.booleans(),
    )


unit_intervals = st.builds(
    lambda d, n: ui(Fraction(n % (d + 1), d)), st.integers(1, 100), st.integers(0, 100)
)
votes = st.sampled_from([Vote.VOTE_NO, Vote.VOTE_YES, Vote.ABSTAIN])
epochs = st.integers(0, 1_000)


def _ppu(fields: list[str]) -> PParamsUpdate:
    values: dict[str, Any] = {
        "cpp_key_deposit": CompactCoin(2_000_000),
        "cpp_n_opt": 150,
        "cpp_max_tx_size": 20_000,
        "cpp_max_b_h_size": 1_200,
        "cpp_gov_action_deposit": CompactCoin(5),
        "cpp_committee_min_size": 3,
        "cpp_tx_fee_fixed": CompactCoin(7),
        "cpp_max_collateral_inputs": 4,
        "cpp_collateral_percentage": 120,
        "cpp_rho": ui(Fraction(1, 300)),
    }
    return PParamsUpdate(**{f: values[f] for f in fields})


pparams_updates = st.lists(
    st.sampled_from(
        [
            "cpp_key_deposit",
            "cpp_n_opt",
            "cpp_max_tx_size",
            "cpp_max_b_h_size",
            "cpp_gov_action_deposit",
            "cpp_committee_min_size",
            "cpp_tx_fee_fixed",
            "cpp_max_collateral_inputs",
            "cpp_collateral_percentage",
            "cpp_rho",
        ]
    ),
    unique=True,
    max_size=4,
).map(_ppu)

purpose_ids = st.one_of(st.none(), st.integers(0, 3).map(lambda i: GovPurposeId(gid(i))))

gov_actions: st.SearchStrategy[GovAction] = st.one_of(
    st.builds(ParameterChange, purpose_ids, pparams_updates, st.none()),
    st.builds(
        HardForkInitiation,
        purpose_ids,
        st.sampled_from([ProtVer(10, 0), ProtVer(11, 0), ProtVer(10, 1)]),
    ),
    st.builds(
        TreasuryWithdrawals,
        st.dictionaries(
            credentials(5).map(lambda c: AccountAddress(0, AccountId(c))),
            st.integers(0, 10**9).map(Coin),
            max_size=3,
        ),
        st.none(),
    ),
    st.builds(NoConfidence, purpose_ids),
    st.builds(
        UpdateCommittee,
        purpose_ids,
        st.frozensets(credentials(2), max_size=3),
        st.dictionaries(credentials(2), epochs, max_size=3),
        unit_intervals,
    ),
    st.builds(NewConstitution, purpose_ids, st.just(CONSTITUTION)),
    st.just(InfoAction()),
)

pparams_st = st.builds(
    lambda major, pvt, dvt, min_size, term: pparams(
        major,
        cpp_pool_voting_thresholds=pvt,
        cpp_d_rep_voting_thresholds=dvt,
        cpp_committee_min_size=min_size,
        cpp_committee_max_term_length=EpochInterval(term),
    ),
    st.sampled_from([9, 10, 11]),
    st.builds(PoolVotingThresholds, *[unit_intervals] * 5),
    st.builds(DRepVotingThresholds, *[unit_intervals] * 10),
    st.integers(0, 5),
    st.integers(0, 100),
)

committees = st.one_of(
    st.none(),
    st.builds(Committee, st.dictionaries(credentials(2), epochs, max_size=5), unit_intervals),
)

ratify_states = st.builds(
    lambda c, pp, t, delayed: ratify_state(enact_state(committee=c, pp=pp, treasury=t), delayed),
    committees,
    pparams_st,
    st.integers(0, 10**12),
    st.booleans(),
)


def _committee_auth(c: Credential, resigned: bool) -> Any:
    from vibe.cardano.ledger.core.state.cert_state import (
        CommitteeHotCredential,
        CommitteeMemberResigned,
    )

    return CommitteeMemberResigned(None) if resigned else CommitteeHotCredential(c)


def drep_of(c: Credential) -> Any:
    """``DRepCredential c``."""
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash, DRepScriptHash

    if isinstance(c, KeyHashObj):
        return DRepKeyHash(c.key_hash)
    return DRepScriptHash(c.script_hash)


def predefined(kind: str) -> Any:
    """``DRepAlwaysAbstain`` or ``DRepAlwaysNoConfidence``."""
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepAlwaysAbstain, DRepAlwaysNoConfidence

    return DRepAlwaysAbstain() if kind == "abstain" else DRepAlwaysNoConfidence()


dreps = st.one_of(
    credentials(4).map(drep_of),
    st.sampled_from(["abstain", "no-confidence"]).map(predefined),
)

ratify_envs = st.builds(
    lambda epoch, cs, distr, pools: ratify_env(
        epoch=epoch,
        committee_state={k: _committee_auth(v, r) for k, (v, r) in cs.items()},
        drep_distr=distr,
        pool_stake=pools,
    ),
    epochs,
    st.dictionaries(credentials(2), st.tuples(credentials(3), st.booleans()), max_size=5),
    st.dictionaries(dreps, st.integers(0, 10**9), max_size=5),
    st.dictionaries(st.integers(0, 50).map(pool_id), st.integers(1, 10**9), max_size=5),
)

gov_action_states = st.builds(
    lambda i, a, cc, dv, sv, exp: gas(i, a, cc=cc, drep=dv, spo=sv, expires_after=exp),
    st.integers(0, 100),
    gov_actions,
    st.dictionaries(credentials(3), votes, max_size=5),
    st.dictionaries(credentials(4), votes, max_size=5),
    st.dictionaries(st.integers(0, 50).map(pool_id), votes, max_size=5),
    epochs,
)
