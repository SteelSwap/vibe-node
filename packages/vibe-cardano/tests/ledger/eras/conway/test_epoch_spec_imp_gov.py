"""Transcription of Conway Imp/EpochSpec.hs's proposal, DRep-voting, treasury and event cases (M7.4.23).

Source (cardano-ledger 8af7a3a9, ``eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/
Imp/EpochSpec.hs``): :63-84 "Proposals survive multiple epochs without any activity",
:85-106 "Expired proposal deposit refunded", :108-140 "Proposals are expired and removed
as expected", :355-391 "proposal is accepted after two epochs", :402-403
"TreasuryWithdrawal" and :405-411 "TreasuryWithdrawalExtra" (both through
``treasuryWithdrawalExpectation`` :417-449), :412-414 "deposit is moved to treasury when
the reward address is not registered" (``depositMovesToTreasuryWhenStakingAddressUnregisters``
:451-486) and :498-562 "GovInfoEvent". The other case of the file, :339-345, is in
``test_epoch_spec_imp.py``. The three ``disableInConformanceIt`` DRep-expiry cases
(:150-186, :189-239, :240-337) are at the end of this file.

As in ``test_ratify_active_voting_stake.py``, whose world (:class:`Imp`) this reuses,
vibe's transaction rules are other modules', so the state the Imp transactions leave is
written directly: registrations, delegations, UTxO stake, committee hot keys, donations
and the proposals with their votes (a proposal made in epoch ``e`` with lifetime ``l``
expires after ``e + l``, Conway Rules/Gov.hs ``gasExpiresAfter``). ``passEpoch`` is
one TICK inside the epoch (solidify and ``predictFuturePParams``) and then Conway's EPOCH
rule plus NEWEPOCH's ``nesPd`` step (``_boundary.boundary``), so what runs is vibe's: SNAP, POOLREAP, the proposal deposits returned or sent to the treasury, the
enacted withdrawals and parameters, ``updateNumDormantEpochs``, the committee state and
the fresh DRep pulser with RATIFY in it; ``GovInfoEvent`` is EPOCH's own event (Epoch.hs:
341-348). NEWEPOCH's reward update is not applied (no ``nesRu`` here), so the treasury
does not grow at the boundary, which is what the Imp's ``disableTreasuryExpansion`` does.
Imp's random values (``uniformRM``, ``choose``) are fixed values from the same ranges.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from vibe.cardano.core_types import TxId
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import EpochInterval
from vibe.cardano.ledger.core.coin import Coin, CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.state.cert_state import CommitteeHotCredential
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    extract_drep_pulsing_state,
    finish_pulsing_snapshot,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    Constitution,
    GovActionId,
    GovPurposeId,
    NewConstitution,
    ParameterChange,
    ProposalProcedure,
    TreasuryWithdrawals,
    Vote,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    empty_proposals,
    proposals_ids,
)
from vibe.cardano.ledger.eras.conway.pparams import PParamsUpdate
from vibe.cardano.ledger.eras.conway.rules.epoch import GovInfoEvent

from ..shelley._boundary import account, boundary, cred, with_ledger
from . import _ratify as g
from .test_ratify_active_voting_stake import IMP_COMMITTEE, Imp, deleg, drep, edit, pool

pytestmark = pytest.mark.unit

YES = Vote.VOTE_YES
CC_HOT = {c: cred(190 + i) for i, c in enumerate(sorted(IMP_COMMITTEE.committee_members))}


# ---------------------------------------------------------------------------
# The Imp helpers, as the state they leave
# ---------------------------------------------------------------------------


def _gov(nes: Any) -> Any:
    return nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state


def _pp(nes: Any) -> Any:
    return _gov(nes).cgs_cur_pparams


def _accounts(nes: Any) -> dict[Any, Any]:
    return dict(nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map)


def _treasury(nes: Any) -> int:
    return nes.nes_es.es_chain_account_state.cas_treasury.un_coin


def _balance(nes: Any, c: Any) -> int:
    a = _accounts(nes).get(c)
    return 0 if a is None else a.balance.un_compact_coin


def _ids(nes: Any) -> list[GovActionId]:
    return list(proposals_ids(_gov(nes).cgs_proposals))


def _tx(n: int) -> TxId:
    return TxId(bytes([0x70, n]) * 16)  # type: ignore[arg-type]


def proposal(
    n: int,
    action: Any,
    *,
    epoch: int,
    lifetime: int,
    deposit: int = 123,
    to: Any = None,
    ix: int = 0,
) -> GovActionState:
    """``submitProposal`` in epoch ``epoch``: GOV's ``GovActionState`` (no votes yet), its
    deposit returned to ``to`` (``mkProposalWithAccountAddress``); by default to
    ``return_account(n)``, ``mkProposal``'s fresh registered account (ImpTest.hs
    ``mkProposal``), which :func:`add` registers.
    """
    ret = return_account(n) if to is None else to
    return GovActionState(
        GovActionId(_tx(n), ix),
        {},
        {},
        {},
        ProposalProcedure(
            Coin(deposit), AccountAddress(0, AccountId(ret)), action, Anchor("", bytes(32))
        ),
        epoch,
        epoch + lifetime,
    )


def return_account(n: int) -> Any:
    return cred(120 + n)


def add(nes: Any, *proposals: GovActionState) -> Any:
    """``submitProposal``: the proposals, and ``mkProposal``'s registered return accounts."""
    accounts = _accounts(nes)
    for gas in proposals:
        c = gas.gas_proposal_procedure.return_addr.account_id.credential
        if c not in accounts and c == return_account(int(gas.gas_id.tx_id[1])):
            accounts[c] = account(0, None, 400_000)
    nes = with_ledger(nes, accounts=accounts)
    for gas in proposals:
        nes = edit(nes, proposal=gas)
    return nes


def min_fee_update(prev: GovActionId | None, value: int) -> ParameterChange:
    """``mkMinFeeUpdateGovAction``: ``txFeePerByte`` set to ``value`` (30 to 1000)."""
    ppu = PParamsUpdate(cpp_tx_fee_per_byte=CoinPerByte(CompactCoin(value)))
    return ParameterChange(None if prev is None else GovPurposeId(prev), ppu, None)


def voted(gas: GovActionState, *, cc: bool = False, drep_: Any = None, spo: Any = None) -> Any:
    """``submitYesVoteCCs_`` (every elected member's hot key), ``DRepVoter``, ``StakePoolVoter``."""
    return dataclasses.replace(
        gas,
        gas_committee_votes={
            **gas.gas_committee_votes,
            **({h: YES for h in CC_HOT.values()} if cc else {}),
        },
        gas_drep_votes={**gas.gas_drep_votes, **({drep_: YES} if drep_ is not None else {})},
        gas_stake_pool_votes={
            **gas.gas_stake_pool_votes,
            **({spo: YES} if spo is not None else {}),
        },
    )


def with_cc_hot_keys(nes: Any) -> Any:
    """``registerInitialCommittee``: a hot key for each elected member."""
    return with_ledger(
        nes, committee_creds={c: CommitteeHotCredential(h) for c, h in CC_HOT.items()}
    )


def replace_proposal(nes: Any, gas: GovActionState) -> Any:
    """Votes cast on a proposal already in the state (``submitVote_``)."""
    from vibe.cardano.ledger.eras.conway.governance.proposals import proposals_add_vote

    props = _gov(nes).cgs_proposals
    for voter_votes, kind in (
        (gas.gas_committee_votes, "committee"),
        (gas.gas_drep_votes, "drep"),
        (gas.gas_stake_pool_votes, "spo"),
    ):
        for voter, v in voter_votes.items():
            props = proposals_add_vote(_voter(kind, voter), v, gas.gas_id, props)
    return with_ledger(nes, gov=dataclasses.replace(_gov(nes), cgs_proposals=props))


def _voter(kind: str, who: Any) -> Any:
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        CommitteeVoter,
        DRepVoter,
        StakePoolVoter,
    )

    return {"committee": CommitteeVoter, "drep": DRepVoter, "spo": StakePoolVoter}[kind](who)


def pass_epoch(nes: Any) -> tuple[Any, list[Any]]:
    """``passEpoch`` (Shelley ImpTest.hs:1849-1897): TICKs inside the epoch, then the one
    that crosses. One TICK inside the epoch does what the in-epoch ticks do here
    (Shelley Rules/Tick.hs): solidify (on the devnet's 500-slot epochs every slot is past
    the point of no return) and NEWEPOCH's ``predictFuturePParams`` (Conway
    Rules/NewEpoch.hs, ``eNo /= succ nesEL``), which ``nextEpochPParams`` reads at the
    boundary (Epoch.hs:324); RUPD is too early at the epoch's second slot.
    """
    from vibe.cardano.ledger.eras.shelley.api.validation import apply_tick_no_events

    from ..shelley._boundary import devnet_globals

    slot = 500 * nes.nes_el + 1
    nes = apply_tick_no_events(devnet_globals(slot), nes, slot)
    return boundary(nes)


def pass_n(nes: Any, n: int) -> Any:
    for _ in range(n):
        nes, _ = pass_epoch(nes)
    return nes


def gov_info(events: list[Any]) -> list[GovInfoEvent]:
    return [e for e in events if isinstance(e, GovInfoEvent)]


# ---------------------------------------------------------------------------
# Proposals (EpochSpec.hs:61-142)
# ---------------------------------------------------------------------------


def test_proposals_survive_multiple_epochs_without_any_activity() -> None:
    """EpochSpec.hs:63-84: lifetime 4, a tree of parameter changes (``Node () [Node ()
    [Node () [], Node () []], Node () []]``: five proposals, a root with no parent, two
    children of it and two grandchildren under the first child; ``submitGovActionTree``,
    ImpTest.hs:1528-1538, submits them depth first with ``unfoldTreeM``); after 5 epochs
    the proposals are unchanged, after the 6th they are ``def``.
    """
    root = proposal(1, min_fee_update(None, 31), epoch=0, lifetime=4)
    child = proposal(2, min_fee_update(root.gas_id, 32), epoch=0, lifetime=4)
    grand1 = proposal(3, min_fee_update(child.gas_id, 33), epoch=0, lifetime=4)
    grand2 = proposal(4, min_fee_update(child.gas_id, 34), epoch=0, lifetime=4)
    child2 = proposal(5, min_fee_update(root.gas_id, 35), epoch=0, lifetime=4)
    tree = (root, child, grand1, grand2, child2)
    w = Imp(pp={"cpp_gov_action_lifetime": EpochInterval(4)})
    nes = add(w.nes(), *tree)
    forest = _gov(nes).cgs_proposals
    assert _ids(nes) == [p.gas_id for p in tree]
    nes = pass_n(nes, 5)
    assert _gov(nes).cgs_proposals == forest
    nes, _ = pass_epoch(nes)
    assert _gov(nes).cgs_proposals == empty_proposals()


def test_expired_proposal_deposit_refunded() -> None:
    """EpochSpec.hs:85-106: lifetime 1, deposit 999 returned to a registered account; after
    3 epochs the proposal is gone, ``txFeePerByte`` is unchanged, the account holds 999.
    """
    ret = deleg(1)
    gas = proposal(1, min_fee_update(None, 500), epoch=0, lifetime=1, deposit=999, to=ret)
    w = Imp(
        accounts={ret: (0, 0, None, None)},
        pp={
            "cpp_gov_action_lifetime": EpochInterval(1),
            "cpp_gov_action_deposit": CompactCoin(999),
        },
    )
    nes = add(w.nes(), gas)
    initial = _pp(nes).cpp_tx_fee_per_byte
    assert gas.gas_id in _ids(nes)
    nes = pass_n(nes, 3)
    assert gas.gas_id not in _ids(nes)
    assert _pp(nes).cpp_tx_fee_per_byte == initial
    assert _balance(nes, ret) == 999


def test_proposals_are_expired_and_removed_as_expected() -> None:
    """EpochSpec.hs:108-140 (post-bootstrap, PV 10): lifetime 1, a ``NewConstitution``;
    nothing is enacted; after 2 epochs the pulser's ratify state has it expired.
    """
    constitution = Constitution(Anchor("https://constitution.example/new", bytes(32)), None)
    gas = proposal(1, NewConstitution(None, constitution), epoch=0, lifetime=1)
    before = Imp(pp={"cpp_gov_action_lifetime": EpochInterval(1)}).nes()
    nes = add(before, gas)
    assert _gov(nes).cgs_constitution == _gov(before).cgs_constitution
    assert _gov(nes).cgs_drep_pulsing_state == _gov(before).cgs_drep_pulsing_state
    assert gas.gas_id in _ids(nes)
    nes = pass_n(nes, 2)
    rs = extract_drep_pulsing_state(_gov(nes).cgs_drep_pulsing_state)
    assert rs.rs_expired == frozenset({gas.gas_id})
    assert _gov(nes).cgs_constitution == _gov(before).cgs_constitution


# ---------------------------------------------------------------------------
# DRep voting (EpochSpec.hs:353-391)
# ---------------------------------------------------------------------------


def _drep_accepted(nes: Any, gaid: GovActionId) -> bool:
    """``isDRepAccepted`` (ImpTest.hs:1194-1201): ``dRepAccepted`` with ``getRatifyEnv``
    (:1030-1050) and a ratify state of the current enact state (:1178-1190).

    ``dRepAccepted`` reads only the environment's DRep distribution (``psDRepDistrG`` of
    the pulsing state), DRep states and current epoch (``eNo - 1``) (Ratify.hs:229-282),
    so the other fields are left empty.
    """
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import ps_drep_distr_g
    from vibe.cardano.ledger.eras.conway.governance.enact import RatifyEnv, RatifyState
    from vibe.cardano.ledger.eras.conway.governance.proposals import proposals_lookup_id
    from vibe.cardano.ledger.eras.conway.governance.state import mk_enact_state
    from vibe.cardano.ledger.eras.conway.rules.ratify import drep_accepted

    gov = _gov(nes)
    vs = nes.nes_es.es_l_state.ls_cert_state.vstate
    env = RatifyEnv(
        re_instant_stake=None,
        re_voting_stake_pool_distr=None,
        re_drep_distr=ps_drep_distr_g(gov.cgs_drep_pulsing_state),
        re_drep_state=vs.vs_dreps,
        re_current_epoch=nes.nes_el - 1,
        re_committee_state=None,
        re_accounts=None,
        re_stake_pools=None,
    )
    rs = RatifyState(mk_enact_state(gov), (), frozenset(), False)
    gas = proposals_lookup_id(gaid, gov.cgs_proposals)
    assert gas is not None
    return drep_accepted(env, rs, gas)


def test_proposal_is_accepted_after_two_epochs() -> None:
    """EpochSpec.hs:355-391: the DRep economic threshold 1; a ``txFeePerByte`` change
    (current + 300); the committee's hot keys, one DRep with 1,000,000 and a pool with
    42,000,000; after one epoch the DReps have not accepted it; the DRep, the pool and the
    committee vote yes and the DReps accept it; one epoch later it is accepted and not yet
    enacted, one more and ``txFeePerByte`` is the proposed value.
    """
    dreps = dataclasses.replace(g.IMP_DREP, dvt_p_p_economic_group=g.ui(1))
    w = Imp(
        accounts={
            deleg(1): (1_000_000, 0, None, drep(1)),
            deleg(9): (42_000_000, 0, pool(1), None),
        },
        dreps=[drep(1)],
        pools=[pool(1)],
        pp={"cpp_d_rep_voting_thresholds": dreps},
    )
    nes0 = w.nes()
    initial = _pp(nes0).cpp_tx_fee_per_byte
    proposed = CoinPerByte(CompactCoin(initial.un_coin_per_byte.un_compact_coin + 300))
    ppu = PParamsUpdate(cpp_tx_fee_per_byte=proposed)
    gas = proposal(1, ParameterChange(None, ppu, None), epoch=0, lifetime=30)
    nes = with_cc_hot_keys(add(nes0, gas))
    nes, _ = pass_epoch(nes)
    assert not _drep_accepted(nes, gas.gas_id)
    nes = replace_proposal(nes, voted(gas, cc=True, drep_=drep(1), spo=pool(1)))
    assert _drep_accepted(nes, gas.gas_id)
    nes, _ = pass_epoch(nes)
    assert _drep_accepted(nes, gas.gas_id)
    assert _pp(nes).cpp_tx_fee_per_byte == initial
    nes, _ = pass_epoch(nes)
    assert _pp(nes).cpp_tx_fee_per_byte == proposed


# ---------------------------------------------------------------------------
# Treasury (EpochSpec.hs:396-486)
# ---------------------------------------------------------------------------


def _treasury_withdrawal_expectation(amount: int, extra: list[tuple[Any, int]]) -> None:
    """``treasuryWithdrawalExpectation`` (EpochSpec.hs:417-449)."""
    receiver = deleg(5)
    others = {c: (0, 0, None, None) for c, _ in extra}
    w = Imp(
        accounts={deleg(1): (1_000_000, 0, None, drep(1)), receiver: (0, 0, None, None), **others},
        dreps=[drep(1)],
    )
    nes = w.nes()
    # donateToTreasury: the donation reaches the treasury at the boundary
    nes = with_ledger(nes, donation=amount)
    assert _treasury(nes) == 0
    nes, _ = pass_epoch(nes)
    assert _treasury(nes) == amount
    nes = with_cc_hot_keys(nes)
    start = _treasury(nes)
    assert start == amount
    e = nes.nes_el
    main = proposal(
        1,
        TreasuryWithdrawals({AccountAddress(0, AccountId(receiver)): amount}, None),
        epoch=e,
        lifetime=30,
    )
    extras = [
        proposal(
            1,
            TreasuryWithdrawals({AccountAddress(0, AccountId(c)): v}, None),
            epoch=e,
            lifetime=30,
            ix=i + 1,
        )
        for i, (c, v) in enumerate(extra)
    ]
    nes = add(nes, main, *extras)
    nes = replace_proposal(nes, voted(main, cc=True, drep_=drep(1)))
    nes, _ = pass_epoch(nes)  # the 1st crossing starts the DRep pulser
    assert _balance(nes, receiver) == 0
    nes, _ = pass_epoch(nes)  # the 2nd enacts what it ratified
    assert main.gas_id not in _ids(nes)
    assert start - _treasury(nes) == amount
    assert _balance(nes, receiver) == amount


@pytest.mark.parametrize("amount", [1, 123_456_789, 1_000_000_000])
def test_treasury_withdrawal(amount: int) -> None:
    """EpochSpec.hs:402-403 (``withdrawalAmount <- uniformRM (Coin 1, Coin 1_000_000_000)``)."""
    _treasury_withdrawal_expectation(amount, [])


def test_treasury_withdrawal_extra() -> None:
    """EpochSpec.hs:405-411: two more withdrawals (667 and 668) in the same transaction."""
    _treasury_withdrawal_expectation(500_000, [(deleg(6), 667), (deleg(7), 668)])


def test_deposit_is_moved_to_treasury_when_the_reward_address_is_not_registered() -> None:
    """EpochSpec.hs:412-414, 451-486: lifetime 8, deposit 100, committee max term 0; the
    return account is unregistered after 5 epochs; 5 epochs later the proposal is gone
    and its deposit is in the treasury.
    """
    ret = deleg(1)
    ppu = PParamsUpdate(cpp_gov_action_deposit=CompactCoin(1_000_000))
    gas = proposal(1, ParameterChange(None, ppu, None), epoch=0, lifetime=8, deposit=100, to=ret)
    w = Imp(
        accounts={ret: (0, 0, None, None)},
        pp={
            "cpp_gov_action_lifetime": EpochInterval(8),
            "cpp_gov_action_deposit": CompactCoin(100),
            "cpp_committee_max_term_length": EpochInterval(0),
        },
    )
    nes = add(w.nes(), gas)
    initial = _treasury(nes)
    assert gas.gas_id in _ids(nes)
    nes = pass_n(nes, 5)
    assert _treasury(nes) == initial
    assert ret in _accounts(nes)
    accounts = _accounts(nes)
    del accounts[ret]  # UnRegDepositTxCert: the account and its deposit go
    nes = with_ledger(nes, accounts=accounts)
    nes = pass_n(nes, 5)
    assert gas.gas_id not in _ids(nes)
    assert _treasury(nes) == initial + 100


# ---------------------------------------------------------------------------
# Events (EpochSpec.hs:494-562)
# ---------------------------------------------------------------------------


def test_gov_info_event() -> None:
    """EpochSpec.hs:498-562: lifetime 10, the SPO security threshold 1, the DRep economic
    threshold ``def`` (0); proposals A and B (``coinsPerUTxOByte``) and, one epoch later, C
    returning to an account that is unregistered before the end. For nine epochs
    ``GovInfoEvent`` is empty; then A is voted (SPO and committee), and the epoch after
    the next one gives ``GovInfoEvent {A} {C} {B} {C: deposit}``: A enacted, C removed
    because A's enactment made it a stale sibling, B expired, C's deposit unclaimed.
    """
    acct = deleg(5)
    lifetime = 10
    dreps = dataclasses.replace(g.IMP_DREP, dvt_p_p_economic_group=g.ui(0))
    pools = dataclasses.replace(g.IMP_POOL, pvt_p_p_security_group=g.ui(1))
    w = Imp(
        accounts={deleg(9): (42_000_000, 0, pool(1), None), acct: (0, 0, None, None)},
        pools=[pool(1)],
        pp={
            "cpp_gov_action_lifetime": EpochInterval(lifetime),
            "cpp_pool_voting_thresholds": pools,
            "cpp_d_rep_voting_thresholds": dreps,
        },
    )
    deposit = 123
    w.pp["cpp_gov_action_deposit"] = CompactCoin(deposit)

    def coins_per_byte(n: int, v: int, epoch: int, to: Any = None) -> GovActionState:
        ppu = PParamsUpdate(cpp_coins_per_u_tx_o_byte=CoinPerByte(CompactCoin(v)))
        return proposal(
            n,
            ParameterChange(None, ppu, None),
            epoch=epoch,
            lifetime=lifetime,
            deposit=deposit,
            to=to,
        )

    a = coins_per_byte(1, 4310, 0)
    b = coins_per_byte(2, 5000, 0)
    nes = with_cc_hot_keys(add(w.nes(), a, b))
    nes, _ = pass_epoch(nes)
    c = coins_per_byte(3, 6000, 1, to=acct)
    nes = add(nes, c)
    empty = GovInfoEvent((), (), (), {})
    for _ in range(lifetime - 1):
        nes, evs = pass_epoch(nes)
        assert gov_info(evs) == [empty]
    nes = replace_proposal(nes, voted(a, cc=True, spo=pool(1)))
    gas_a, gas_b, gas_c = (_lookup(nes, x.gas_id) for x in (a, b, c))
    accounts = _accounts(nes)
    del accounts[acct]  # UnRegDepositTxCert accountCred keyDeposit
    nes = with_ledger(nes, accounts=accounts)
    nes, evs = pass_epoch(nes)
    assert gov_info(evs) == [empty]
    nes, evs = pass_epoch(nes)
    assert _pp(nes).cpp_coins_per_u_tx_o_byte == CoinPerByte(CompactCoin(4310))
    assert gov_info(evs) == [GovInfoEvent((gas_a,), (gas_c,), (gas_b,), {c.gas_id: Coin(deposit)})]


def _lookup(nes: Any, gaid: GovActionId) -> GovActionState:
    from vibe.cardano.ledger.eras.conway.governance.proposals import proposals_lookup_id

    gas = proposals_lookup_id(gaid, _gov(nes).cgs_proposals)
    assert gas is not None
    return gas


# ---------------------------------------------------------------------------
# DRep expiry and the dormant epochs (EpochSpec.hs:141-337, ``dRepSpec``)
#
# The three cases are ``disableInConformanceIt`` (formal-ledger-specifications issues 923
# and 926: the spec disagrees), so they are Haskell's behaviour, which is what vibe
# follows. EPOCH counts the dormant epochs (``updateNumDormantEpochs``, Epoch.hs:201-205);
# a transaction with proposals adds them to every DRep's expiry and resets the counter
# (``updateDormantDRepExpiries``, Certs.hs:227-245, before CERTS); a DRep's vote or
# update sets its expiry to ``computeDRepExpiry`` (Certs.hs:247-272, GovCert.hs:265-269,
# :294-306). vibe's own helpers for those steps run here on the state the transactions
# would see; the proposals themselves are added as the GOV rule leaves them.
# ---------------------------------------------------------------------------


def _vstate(nes: Any) -> Any:
    return nes.nes_es.es_l_state.ls_cert_state.vstate


def _with_cert_state(nes: Any, cs: Any) -> Any:
    es = nes.nes_es
    ls = dataclasses.replace(es.es_l_state, ls_cert_state=cs)
    return dataclasses.replace(nes, nes_es=dataclasses.replace(es, es_l_state=ls))


def _cert_state(nes: Any) -> Any:
    """The cert state with ``vsDReps`` as a ``StateMap`` (what the LEDGER helpers update)."""
    from vibe.cardano.ledger.core.state.state_map import InMemoryStateMap
    from vibe.cardano.ledger.core.state_codec import cred_ord

    cs = nes.nes_es.es_l_state.ls_cert_state
    vs = cs.vstate
    dreps = InMemoryStateMap(cred_ord, dict(vs.vs_dreps))
    return dataclasses.replace(cs, conway_cert_v_state=dataclasses.replace(vs, vs_dreps=dreps))


def _submit(nes: Any, gas: GovActionState) -> Any:
    """A transaction with one proposal: ``updateDormantDRepExpiries`` then GOV's proposal."""
    from vibe.cardano.ledger.eras.conway.rules.certs import update_dormant_drep_expiries
    from vibe.tools.oracle.certs_standin import LedgerSignal

    tx = LedgerSignal(proposal_procedures=(gas.gas_proposal_procedure,))
    nes = _with_cert_state(nes, update_dormant_drep_expiries(tx, nes.nes_el, _cert_state(nes)))
    return add(nes, gas)


def _vote(nes: Any, gas: GovActionState, who: Any) -> Any:
    """``submitYesVote_ (DRepVoter who)``: ``updateVotingDRepExpiries`` then the vote."""
    from vibe.cardano.ledger.eras.conway.governance.procedures import DRepVoter, VotingProcedures
    from vibe.cardano.ledger.eras.conway.rules.certs import update_voting_drep_expiries
    from vibe.tools.oracle.certs_standin import LedgerSignal

    tx = LedgerSignal(voting_procedures=VotingProcedures({DRepVoter(who): {}}))
    activity = _pp(nes).cpp_d_rep_activity
    cs = update_voting_drep_expiries(tx, nes.nes_el, activity, _cert_state(nes))
    return replace_proposal(_with_cert_state(nes, cs), voted(gas, drep_=who))


def _update_drep(nes: Any, who: Any) -> Any:
    """``updateDRep``: ``ConwayUpdateDRep`` sets ``computeDRepExpiry`` (GovCert.hs:265-269)."""
    from vibe.cardano.ledger.eras.conway.rules.govcert import compute_drep_expiry

    vs = _vstate(nes)
    expiry = compute_drep_expiry(_pp(nes).cpp_d_rep_activity, nes.nes_el, vs.vs_num_dormant_epochs)
    dreps = dict(vs.vs_dreps)
    dreps[who] = dataclasses.replace(dreps[who], drep_expiry=expiry)
    return with_ledger(nes, dreps=dreps)


def _dormant(nes: Any) -> int:
    return _vstate(nes).vs_num_dormant_epochs


def _expiry(nes: Any, who: Any) -> int:
    """``expectDRepExpiry``: the stored ``drepExpiry``."""
    return _vstate(nes).vs_dreps[who].drep_expiry


def _actual_expiry(nes: Any, who: Any) -> int:
    """``expectActualDRepExpiry``: ``vsActualDRepExpiry`` = expiry + dormant epochs."""
    return _dormant(nes) + _expiry(nes, who)


def _is_expired(nes: Any, who: Any) -> bool:
    """``isDRepExpired`` (ImpTest.hs:1605-1617): ``dormant + expiry < currentEpoch``."""
    return _actual_expiry(nes, who) < nes.nes_el


def _drep_world(activity: int, n: int) -> Any:
    """Lifetime 2 and ``ppDRepActivity`` ``activity``; ``setupSingleDRep`` ``n`` times in
    epoch 0 (expiry ``0 + activity - 0``, GovCert.hs:278-292 at PV 10), each with a
    delegator of 1,000,000.
    """
    w = Imp(
        accounts={deleg(i): (1_000_000, 0, None, drep(i)) for i in range(1, n + 1)},
        dreps=[drep(i) for i in range(1, n + 1)],
        pp={
            "cpp_gov_action_lifetime": EpochInterval(2),
            "cpp_d_rep_activity": EpochInterval(activity),
        },
    )
    nes = w.nes()
    dreps = {
        d: dataclasses.replace(s, drep_expiry=activity) for d, s in _vstate(nes).vs_dreps.items()
    }
    return with_ledger(nes, dreps=dreps)


def _param_change(n: int, epoch: int) -> GovActionState:
    """``mkMinFeeUpdateGovAction SNothing >>= submitGovAction_``."""
    return proposal(n, min_fee_update(None, 300 + n), epoch=epoch, lifetime=2)


def test_expiry_is_updated_based_on_the_number_of_dormant_epochs() -> None:
    """EpochSpec.hs:150-186 (default ``ppDRepActivity`` 100)."""
    nes = _drep_world(100, 1)
    d = drep(1)
    assert _dormant(nes) == 0
    nes = _submit(nes, _param_change(1, 0))
    for _ in range(2):
        nes, _ = pass_epoch(nes)
        assert (_dormant(nes), _expiry(nes, d)) == (0, 100)
    for dormant in (1, 2, 3):  # entering epochs 3, 4, 5; the proposal has expired
        nes, _ = pass_epoch(nes)
        assert (_dormant(nes), _expiry(nes, d)) == (dormant, 100)
    nes = _submit(nes, _param_change(2, 5))
    assert (_dormant(nes), _expiry(nes, d)) == (0, 103)
    nes, _ = pass_epoch(nes)
    assert (_dormant(nes), _expiry(nes, d)) == (0, 103)


def test_expiry_is_not_updated_for_inactive_dreps() -> None:
    """EpochSpec.hs:189-239 (``ppDRepActivity`` 2)."""
    activity = 2
    nes = _drep_world(activity, 1)
    d = drep(1)
    nes = _submit(nes, _param_change(1, 0))
    for _ in range(2):
        nes, _ = pass_epoch(nes)
        assert (_dormant(nes), _expiry(nes, d)) == (0, activity)
    nes, _ = pass_epoch(nes)  # entering epoch 3
    assert (_dormant(nes), _expiry(nes, d), _actual_expiry(nes, d)) == (1, activity, activity + 1)
    assert not _is_expired(nes, d)
    for dormant in (2, 3):  # entering epochs 4, 5
        nes, _ = pass_epoch(nes)
        assert (_dormant(nes), _expiry(nes, d)) == (dormant, activity)
        assert _actual_expiry(nes, d) == activity + dormant
    nes = _submit(nes, _param_change(2, 5))
    assert (_dormant(nes), _expiry(nes, d)) == (0, activity + 3)
    nes, _ = pass_epoch(nes)
    assert (_dormant(nes), _expiry(nes, d)) == (0, activity + 3)


def test_expiry_updates_are_correct_for_a_mixture_of_cases() -> None:
    """EpochSpec.hs:240-337 (``ppDRepActivity`` 4): drep1 updates its registration, drep2
    expires naturally and later votes, drep3 unregisters.
    """
    from vibe.cardano.ledger.eras.conway.governance.procedures import InfoAction

    a = 4
    nes = _drep_world(a, 3)
    d1, d2, d3 = drep(1), drep(2), drep(3)

    def off(k: int) -> int:
        return a + k

    def expiries(*ds: Any) -> list[int]:
        return [_expiry(nes, x) for x in ds]

    nes = _submit(nes, proposal(1, InfoAction(), epoch=0, lifetime=2))
    for _ in range(2):
        nes, _ = pass_epoch(nes)
        assert _dormant(nes) == 0 and expiries(d1, d2, d3) == [off(0)] * 3
    nes, _ = pass_epoch(nes)  # entering epoch 3: expired, still current and in the pulser
    assert _ids(nes)  # expectCurrentProposals
    pulser = _gov(nes).cgs_drep_pulsing_state  # expectPulserProposals: psProposals
    assert finish_pulsing_snapshot(pulser).ps_proposals
    assert _dormant(nes) == 1 and expiries(d1, d2, d3) == [off(0)] * 3
    nes, _ = pass_epoch(nes)  # entering epoch 4
    assert _dormant(nes) == 2 and expiries(d1, d2, d3) == [off(0)] * 3

    nes = _update_drep(nes, d1)  # 4 + 4 - 2
    assert _expiry(nes, d1) == off(2)
    dreps = dict(_vstate(nes).vs_dreps)
    del dreps[d3]  # unRegisterDRep drep3
    nes = with_ledger(nes, dreps=dreps)
    nes, _ = pass_epoch(nes)  # entering epoch 5
    assert _dormant(nes) == 3
    assert (_expiry(nes, d1), _actual_expiry(nes, d1)) == (off(2), off(5))
    assert (_expiry(nes, d2), _actual_expiry(nes, d2)) == (off(0), off(3))
    assert d3 not in _vstate(nes).vs_dreps  # expectDRepNotRegistered

    nes = _submit(nes, proposal(2, InfoAction(), epoch=5, lifetime=2))
    assert _dormant(nes) == 0 and expiries(d1, d2) == [off(5), off(3)]
    for _ in range(2):
        nes, _ = pass_epoch(nes)
        assert _dormant(nes) == 0 and expiries(d1, d2) == [off(5), off(3)]
    nes, _ = pass_epoch(nes)  # entering epoch 8
    assert _dormant(nes) == 1
    assert (_expiry(nes, d1), _actual_expiry(nes, d1)) == (off(5), off(6))
    assert (_expiry(nes, d2), _actual_expiry(nes, d2)) == (off(3), off(4))

    gai = proposal(3, InfoAction(), epoch=8, lifetime=2)
    nes = _submit(nes, gai)
    for _ in range(2):
        nes, _ = pass_epoch(nes)
        assert _dormant(nes) == 0
        assert [_expiry(nes, d1), _actual_expiry(nes, d1)] == [off(6), off(6)]
        assert [_expiry(nes, d2), _actual_expiry(nes, d2)] == [off(4), off(4)]

    nes = _vote(nes, _lookup(nes, gai.gas_id), d2)  # in epoch 10: 10 + 4 - 0
    nes, _ = pass_epoch(nes)
    assert _dormant(nes) == 1
    assert (_expiry(nes, d1), _actual_expiry(nes, d1)) == (off(6), off(7))
    assert (_expiry(nes, d2), _actual_expiry(nes, d2)) == (off(10), off(11))
    nes, _ = pass_epoch(nes)
    assert _dormant(nes) == 2
    assert (_expiry(nes, d1), _actual_expiry(nes, d1)) == (off(6), off(8))
    assert (_expiry(nes, d2), _actual_expiry(nes, d2)) == (off(10), off(12))
