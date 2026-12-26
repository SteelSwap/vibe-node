"""The conway Imp ``RATIFY`` ``Active voting stake`` cases, through the DRep pulser (M7.4.16b).

Source (cardano-ledger 8af7a3a9): ``eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/
Imp/RatifySpec.hs:764-1283`` (the ``DRep`` and ``StakePool`` groups; the ``Predefined
DReps`` cases, :948-1057, are in ``test_ratify_imp_specs.py``), with the set-up helpers
of ``Test/Cardano/Ledger/Conway/ImpTest.hs`` (``setupSingleDRep`` :500-515,
``setupDRepWithoutStake`` :481-497, ``setupPoolWithStake`` :549-569,
``setupPoolWithoutStake`` :571-586, ``submitAndExpireProposalToMakeReward`` :756-776) and
the Imp genesis (``initGenesis`` :255-305).

Each case claims that one part of an account, its UTxO (instant) stake, its reward
balance, or the deposit of a proposal returning to it, counts as voting stake of the
DRep or the pool it delegates to, under its current delegation. vibe's transaction
rules are other modules' (M7.4.22), so the state those transactions leave is written
directly (registrations, delegations, UTxO stake, balances, proposals and votes), and
``passNEpochs`` is Conway's EPOCH rule plus NEWEPOCH's ``nesPd`` step
(``_boundary.boundary``). That runs the whole path under test: SNAP takes the pool
stake, EPOCH builds the fresh DRep pulser (``setFreshDRepPulsingState``,
Governance.hs:462-520) with vibe's RATIFY as its default rule, the pulser folds every
account (``computeDRepDistr``, DRepPulser.hs:200-242) and runs RATIFY, and the next
EPOCH enacts what it ratified. ``getLastEnactedCommittee`` is the committee root of the
proposals. The Imp's minimum-UTxO padding of a zero output (``setupPoolWithStake
mempty``) is a small stake here.
"""

from __future__ import annotations

import dataclasses
from fractions import Fraction
from typing import Any

import pytest

from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import EpochInterval
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.state.governance import NoPParamsUpdate
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import DRComplete, DRPulsing
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    GovActionId,
    GovPurposeId,
    ProposalProcedure,
    UpdateCommittee,
    Vote,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    proposals_add_action,
    to_prev_gov_action_ids,
)
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.pparams import DRepVotingThresholds, PoolVotingThresholds
from vibe.cardano.ledger.eras.conway.rules.ratify import ratify_transition
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash

from ..shelley._boundary import (
    account,
    base_nes,
    boundary,
    cred,
    kh,
    params,
    pool_state,
    vrf,
    with_ledger,
)
from . import _ratify as g

pytestmark = pytest.mark.unit

YES, NO = Vote.VOTE_YES, Vote.VOTE_NO
KEY_DEPOSIT = 400_000
POOL_DEPOSIT = 500_000_000
SMALL = 1_000_000  # the Imp's minimum-UTxO padding of ``setupPoolWithStake mempty``

# ---------------------------------------------------------------------------
# The state the Imp transactions leave
# ---------------------------------------------------------------------------


def pool(i: int) -> Any:
    return kh(i)


def drep(i: int) -> Any:
    return cred(40 + i)


def deleg(i: int) -> Any:
    return cred(60 + i)


IMP_COMMITTEE = Committee({cred(90): 15, cred(91): 15}, g.ui(1))  # ImpTest.hs:257-260
SPO_THRESHOLDS = PoolVotingThresholds(  # ``def {pvtCommitteeNormal, pvtCommitteeNoConfidence}``
    g.ui(0), g.ui(Fraction(51, 100)), g.ui(Fraction(51, 100)), g.ui(0), g.ui(0)
)
DREP_DEF = DRepVotingThresholds(*(g.ui(0) for _ in range(10)))  # ``def``


@dataclasses.dataclass
class Imp:
    """The world: accounts (credential -> (UTxO stake, balance, pool, DRep)), the
    registered DReps and pools, and the proposals with their votes.
    """

    accounts: dict[Any, tuple[int, int, Any, Any]] = dataclasses.field(default_factory=dict)
    dreps: list[Any] = dataclasses.field(default_factory=list)
    pools: list[Any] = dataclasses.field(default_factory=list)
    proposals: list[GovActionState] = dataclasses.field(default_factory=list)
    pp: dict[str, Any] = dataclasses.field(default_factory=dict)

    def nes(self) -> Any:
        nes = base_nes()
        accounts, instant = {}, {}
        for c, (utxo, balance, p, d) in self.accounts.items():
            accounts[c] = account(
                balance, p, KEY_DEPOSIT, None if d is None else DRepKeyHash(_hash(d))
            )
            if utxo:
                instant[c] = utxo
        pools = {}
        for i, p in enumerate(self.pools):
            members = [c for c, a in self.accounts.items() if a[2] == p]
            pools[p] = pool_state(params(p, vrf(i + 1), cred(80 + i)), POOL_DEPOSIT, members)
        dreps = {
            d: DRepState(
                100,
                None,
                CompactCoin(70_000_000),
                frozenset(c for c, a in self.accounts.items() if a[3] == d),
            )
            for d in self.dreps
        }
        gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
        imp = {
            "cpp_pool_voting_thresholds": g.IMP_POOL,
            "cpp_d_rep_voting_thresholds": g.IMP_DREP,
            "cpp_committee_min_size": 1,
            "cpp_committee_max_term_length": EpochInterval(20),
            "cpp_gov_action_lifetime": EpochInterval(30),
        }
        pp = dataclasses.replace(gov.cgs_cur_pparams, **{**imp, **self.pp})
        props = gov.cgs_proposals
        for gas in self.proposals:
            nxt = proposals_add_action(gas, props)
            assert nxt is not None
            props = nxt
        done = gov.cgs_drep_pulsing_state
        assert isinstance(done, DRComplete)
        rs = done.ratify_state
        # EPOCH takes the committee from the last pulser's enact state (Epoch.hs:322-325)
        rs = dataclasses.replace(
            rs, rs_enact_state=dataclasses.replace(rs.rs_enact_state, ens_committee=IMP_COMMITTEE)
        )
        gov = dataclasses.replace(
            gov,
            cgs_proposals=props,
            cgs_committee=IMP_COMMITTEE,
            cgs_cur_pparams=pp,
            cgs_prev_pparams=pp,
            cgs_future_pparams=NoPParamsUpdate(),
            cgs_drep_pulsing_state=dataclasses.replace(done, ratify_state=rs),
        )
        return with_ledger(
            nes,
            accounts=accounts,
            instant=instant,
            pools=pools,
            vrfs={vrf(i + 1): 1 for i in range(len(self.pools))},
            dreps=dreps,
            gov=gov,
            deposited=0,
        )


def _hash(c: Any) -> Any:
    from vibe.cardano.ledger.core.credential import credential_hash

    return credential_hash(c)


def update_committee(i: int, *, to: Any = None, deposit: int = 123) -> GovActionState:
    """``submitUpdateCommittee Nothing mempty [(cc, EpochInterval 10)] (75 %! 100)``, its
    deposit returned to ``to`` (``mkProposalWithAccountAddress``; default an unregistered
    account).
    """
    action = UpdateCommittee(None, frozenset(), {cred(100 + i): 10}, g.ui(Fraction(3, 4)))
    return GovActionState(
        GovActionId(g.gid(i).tx_id, 0),
        {},
        {},
        {},
        ProposalProcedure(
            Coin(deposit),
            AccountAddress(0, AccountId(cred(120 + i) if to is None else to)),
            action,
            Anchor("", bytes(32)),
        ),
        0,
        30,
    )


def vote(gas: GovActionState, *, dreps: Any = None, spos: Any = None) -> GovActionState:
    return dataclasses.replace(
        gas,
        gas_drep_votes={**gas.gas_drep_votes, **(dreps or {})},
        gas_stake_pool_votes={**gas.gas_stake_pool_votes, **(spos or {})},
    )


def pass_n_epochs(nes: Any, n: int) -> Any:
    for _ in range(n):
        nes, _ = boundary(nes)
    return nes


def last_enacted_committee(nes: Any) -> GovPurposeId | None:
    """``getLastEnactedCommittee``: the committee purpose's root."""
    props = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_proposals
    return to_prev_gov_action_ids(props.p_roots).gr_committee


def edit(nes: Any, **changes: Any) -> Any:
    """``modifyNES``/a transaction between boundaries: new accounts, stake or proposals."""
    es = nes.nes_es
    ls = es.es_l_state
    cs = ls.ls_cert_state
    out = {}
    if "balance" in changes:
        accounts = dict(cs.dstate.ds_accounts.accounts_map)
        for c, add in changes["balance"].items():
            a = accounts[c]
            accounts[c] = dataclasses.replace(
                a, balance=CompactCoin(a.balance.un_compact_coin + add)
            )
        out["accounts"] = accounts
    if "utxo" in changes:
        instant = {
            c: v.un_compact_coin
            for c, v in ls.ls_utxo_state.utxos_instant_stake.cis_credential_stake.items()
        }
        for c, add in changes["utxo"].items():
            instant[c] = instant.get(c, 0) + add
        out["instant"] = instant
    if "proposal" in changes:
        gov = ls.ls_utxo_state.utxos_gov_state
        nxt = proposals_add_action(changes["proposal"], gov.cgs_proposals)
        assert nxt is not None
        out["gov"] = dataclasses.replace(gov, cgs_proposals=nxt)
    return with_ledger(nes, **out)


def _check_pulser_default(nes: Any) -> None:
    pulsing = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_drep_pulsing_state
    assert isinstance(pulsing, DRPulsing) and pulsing.pulser.dp_ratify is ratify_transition


def _ratified_after_bump(w: Imp, gas: GovActionState, **bump: Any) -> None:
    """``passNEpochs 2``: not enacted; the bump; ``passNEpochs 2``: enacted."""
    nes = pass_n_epochs(w.nes(), 2)
    _check_pulser_default(nes)
    assert last_enacted_committee(nes) is None
    nes = pass_n_epochs(edit(nes, **bump), 2)
    assert last_enacted_committee(nes) == GovPurposeId(gas.gas_id)


# ---------------------------------------------------------------------------
# DRep (RatifySpec.hs:765-947)
# ---------------------------------------------------------------------------


def _two_dreps_and_a_pool(stake1: int, stake2: int, *, balances: tuple[int, int] = (0, 0)) -> Imp:
    """``setupSingleDRep`` twice (or ``setupDRepWithoutStake``: stake 0) and
    ``setupPoolWithStake``: the pool's delegator has no DRep.
    """
    return Imp(
        accounts={
            deleg(1): (stake1, balances[0], None, drep(1)),
            deleg(2): (stake2, balances[1], None, drep(2)),
            deleg(9): (SMALL, 0, pool(1), None),
        },
        dreps=[drep(1), drep(2)],
        pools=[pool(1)],
    )


def test_drep_utxos_contribute_to_active_voting_stake() -> None:
    """``UTxOs contribute to active voting stake`` (RatifySpec.hs:766-788): 1000 ada each,
    0.5 < 65%; 857_142_858 lovelace more to the voter's UTxO passes.
    """
    w = _two_dreps_and_a_pool(1_000_000_000, 1_000_000_000)
    gas = vote(update_committee(1), dreps={drep(1): YES}, spos={pool(1): YES})
    w.proposals = [gas]
    _ratified_after_bump(w, gas, utxo={deleg(1): 857_142_858})


def test_drep_rewards_contribute_to_active_voting_stake() -> None:
    """``Rewards contribute to active voting stake`` (RatifySpec.hs:789-812):
    ``addToBalanceAccounts`` 857_142_858 on the voter's delegator.
    """
    w = _two_dreps_and_a_pool(1_000_000_000, 1_000_000_000)
    gas = vote(update_committee(1), dreps={drep(1): YES}, spos={pool(1): YES})
    w.proposals = [gas]
    _ratified_after_bump(w, gas, balance={deleg(1): 857_142_858})


def test_drep_rewards_contribute_without_stake_distribution() -> None:
    """``Rewards contribute to active voting stake even in the absence of StakeDistr``
    (RatifySpec.hs:815-856): both delegators hold only a refunded 1 ada proposal deposit
    as balance (``submitAndExpireProposalToMakeReward``); a refunded 858_000 pool deposit
    (``registerAndRetirePoolToMakeReward``) on the voter's makes 65.01%.
    """
    w = _two_dreps_and_a_pool(0, 0, balances=(1_000_000, 1_000_000))
    w.accounts[deleg(9)] = (42_000_000, 0, pool(1), None)  # setupPoolWithStake 42 ada
    w.pp = {"cpp_gov_action_deposit": CompactCoin(1_000_000)}
    gas = vote(update_committee(1), dreps={drep(1): YES}, spos={pool(1): YES})
    w.proposals = [gas]
    _ratified_after_bump(w, gas, balance={deleg(1): 858_000})


def test_drep_proposal_deposits_contribute_directly() -> None:
    """``Proposal deposits contribute to active voting stake``/``Directly``
    (RatifySpec.hs:858-896): the proposal's own 1 ada deposit returns to DRep #1's
    delegator (1 : 1, 50%); a second one makes 2 : 1.
    """
    w = _two_dreps_and_a_pool(0, 1_000_000)
    w.accounts[deleg(9)] = (42_000_000, 0, pool(1), None)
    w.pp = {"cpp_gov_action_deposit": CompactCoin(1_000_000)}
    gas = vote(
        update_committee(1, to=deleg(1), deposit=1_000_000),
        dreps={drep(1): YES},
        spos={pool(1): YES},
    )
    w.proposals = [gas]
    _ratified_after_bump(w, gas, proposal=update_committee(2, to=deleg(1), deposit=1_000_000))


def test_drep_proposal_deposits_contribute_after_switching_delegations() -> None:
    """``Proposal deposits contribute to active voting stake``/``After switching
    delegations`` (RatifySpec.hs:897-947): 1 ada of deposit each on DReps #1 and #3, 1 ada
    of UTxO on #2 (1/3); DRep #3's delegator switches to #1 (2/3).
    """
    w = Imp(
        accounts={
            deleg(1): (0, 0, None, drep(1)),
            deleg(2): (1_000_000, 0, None, drep(2)),
            deleg(3): (0, 0, None, drep(3)),
            deleg(9): (42_000_000, 0, pool(1), None),
        },
        dreps=[drep(1), drep(2), drep(3)],
        pools=[pool(1)],
        pp={"cpp_gov_action_deposit": CompactCoin(1_000_000)},
    )
    gas = vote(
        update_committee(1, to=deleg(1), deposit=1_000_000),
        dreps={drep(1): YES},
        spos={pool(1): YES},
    )
    w.proposals = [gas, update_committee(2, to=deleg(3), deposit=1_000_000)]
    nes = pass_n_epochs(w.nes(), 2)
    _check_pulser_default(nes)
    assert last_enacted_committee(nes) is None
    nes = pass_n_epochs(_switch_drep(nes, deleg(3), drep(3), drep(1)), 2)
    assert last_enacted_committee(nes) == GovPurposeId(gas.gas_id)


def _switch_drep(nes: Any, c: Any, old: Any, new: Any) -> Any:
    """``DelegTxCert c (DelegVote (DRepCredential new))``: the account's delegation and
    both DReps' delegator sets.
    """
    cs = nes.nes_es.es_l_state.ls_cert_state
    accounts = dict(cs.dstate.ds_accounts.accounts_map)
    accounts[c] = dataclasses.replace(accounts[c], drep_delegation=DRepKeyHash(_hash(new)))
    dreps = dict(cs.vstate.vs_dreps)
    dreps[old] = dataclasses.replace(dreps[old], drep_delegs=dreps[old].drep_delegs - {c})
    dreps[new] = dataclasses.replace(dreps[new], drep_delegs=dreps[new].drep_delegs | {c})
    return with_ledger(nes, accounts=accounts, dreps=dreps)


# ---------------------------------------------------------------------------
# StakePool (RatifySpec.hs:1058-1283)
# ---------------------------------------------------------------------------

SPO_PP = {"cpp_pool_voting_thresholds": SPO_THRESHOLDS, "cpp_d_rep_voting_thresholds": DREP_DEF}


def _two_pools(stake1: int, stake2: int, *, balances: tuple[int, int] = (0, 0)) -> Imp:
    """``setupPoolWithStake`` twice (or ``setupPoolWithoutStake``: stake 0)."""
    return Imp(
        accounts={
            deleg(1): (stake1, balances[0], pool(1), None),
            deleg(2): (stake2, balances[1], pool(2), None),
        },
        pools=[pool(1), pool(2)],
        pp=dict(SPO_PP),
    )


def _spo_vote(gas: GovActionState) -> GovActionState:
    return vote(gas, spos={pool(1): YES, pool(2): NO})


def test_spo_utxos_contribute_to_active_voting_stake() -> None:
    """``UTxOs contribute to active voting stake`` (RatifySpec.hs:1059-1089): 1000 ada
    each, 50% < 51%; 40.9 ada more to pool #1's delegator passes.
    """
    w = _two_pools(1_000_000_000, 1_000_000_000)
    gas = _spo_vote(update_committee(1))
    w.proposals = [gas]
    _ratified_after_bump(w, gas, utxo={deleg(1): 40_900_000})


def test_spo_rewards_contribute_to_active_voting_stake() -> None:
    """``Rewards contribute to active voting stake`` (RatifySpec.hs:1090-1122):
    ``addToBalanceAccounts`` 200 ada on pool #1's delegator.
    """
    w = _two_pools(1_000_000_000, 1_000_000_000)
    gas = _spo_vote(update_committee(1))
    w.proposals = [gas]
    _ratified_after_bump(w, gas, balance={deleg(1): 200_000_000})


def test_spo_rewards_contribute_without_stake_distribution() -> None:
    """``Rewards contribute to active voting stake even in the absence of StakeDistr``
    (RatifySpec.hs:1123-1177): ``setupPoolWithoutStake`` twice, each delegator holding a
    refunded 1 ada proposal deposit; a refunded 0.2 ada pool deposit on pool #1's.
    """
    w = _two_pools(0, 0, balances=(1_000_000, 1_000_000))
    w.pp["cpp_gov_action_deposit"] = CompactCoin(1_000_000)
    w.pp["cpp_pool_deposit"] = CompactCoin(200_000)
    gas = _spo_vote(update_committee(1))
    w.proposals = [gas]
    _ratified_after_bump(w, gas, balance={deleg(1): 200_000})


def test_spo_proposal_deposits_contribute_directly() -> None:
    """``Proposal deposits contribute to active voting stake``/``Directly``
    (RatifySpec.hs:1179-1228): pool #1's delegator has no stake but the 0.6 ada deposit
    of the proposal (0.6 : 1); a second proposal's deposit makes 1.2 : 1. A pool with no
    stake is still in the voting distribution, so the pulser credits it the deposits
    (``addToPoolDistr``, DRepPulser.hs:229-241).
    """
    w = _two_pools(0, 1_000_000)
    w.pp["cpp_gov_action_deposit"] = CompactCoin(600_000)
    gas = _spo_vote(update_committee(1, to=deleg(1), deposit=600_000))
    w.proposals = [gas]
    _ratified_after_bump(w, gas, proposal=update_committee(2, to=deleg(1), deposit=600_000))


def test_spo_proposal_deposits_contribute_after_switching_delegations() -> None:
    """``Proposal deposits contribute to active voting stake``/``After switching
    delegations`` (RatifySpec.hs:1229-1283): 1 ada of deposit each on pools #1 and #3, 1
    ada of UTxO on #2; pool #3 does not vote (``DefaultNo``), 1/3; pool #3's delegator
    switches to pool #1, 2/3.
    """
    w = Imp(
        accounts={
            deleg(1): (0, 0, pool(1), None),
            deleg(2): (1_000_000, 0, pool(2), None),
            deleg(3): (0, 0, pool(3), None),
        },
        pools=[pool(1), pool(2), pool(3)],
        pp={**SPO_PP, "cpp_gov_action_deposit": CompactCoin(1_000_000)},
    )
    gas = _spo_vote(update_committee(1, to=deleg(1), deposit=1_000_000))
    w.proposals = [gas, update_committee(2, to=deleg(3), deposit=1_000_000)]
    nes = pass_n_epochs(w.nes(), 2)
    _check_pulser_default(nes)
    assert last_enacted_committee(nes) is None
    nes = pass_n_epochs(_switch_pool(nes, deleg(3), pool(3), pool(1)), 2)
    assert last_enacted_committee(nes) == GovPurposeId(gas.gas_id)


def _switch_pool(nes: Any, c: Any, old: Any, new: Any) -> Any:
    """``DelegTxCert c (DelegStake new)``: the account's delegation and both pools'
    delegator sets.
    """
    cs = nes.nes_es.es_l_state.ls_cert_state
    accounts = dict(cs.dstate.ds_accounts.accounts_map)
    accounts[c] = dataclasses.replace(accounts[c], stake_pool_delegation=new)
    pools = dict(cs.pstate.ps_stake_pools)
    pools[old] = dataclasses.replace(pools[old], sps_delegators=pools[old].sps_delegators - {c})
    pools[new] = dataclasses.replace(pools[new], sps_delegators=pools[new].sps_delegators | {c})
    return with_ledger(nes, accounts=accounts, pools=pools)
