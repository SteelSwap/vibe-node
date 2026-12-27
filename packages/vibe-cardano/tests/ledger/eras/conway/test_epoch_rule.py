"""Conway's EPOCH rule (M7.4.23a, VNODE-688): the helpers, the step order, the store path.

Haskell (cardano-ledger 8af7a3a9):
eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Epoch.hs (``Epoch.hs``):
``returnProposalDeposits`` :183-197, ``updateNumDormantEpochs`` :201-205,
``applyEnactedWithdrawals`` :213-246, ``epochTransition`` :248-376,
``updateCommitteeState`` :423-427.

The states are written by hand over the devnet genesis (``_boundary``): the gov state
is the typed one ``createInitialState`` builds, and the DRep pulser a ``DRComplete``
whose ratify state names what the previous boundary's RATIFY "enacted" and "expired",
so EPOCH's governance half runs without a RATIFY over proposals (M7.4.17). Each order
test fails on the obvious mutation, named in its docstring.

The last tests run EPOCH and NEWEPOCH on the frozen 11.2.4 epoch-boundary pre-states
(tests/conformance/vectors/ledger/epoch-boundary/), in memory and on the state store.
Each pre-state's own gov state is decoded typed (``decode_conway_gov_state``: the
credential leaf of m7.1.4 and the ``DRepState`` leaf, DRep.hs:178-199), so the vector's
own committee, pulser and parameters drive EPOCH; NEWEPOCH's result is compared with
Haskell's post-state byte for byte, the whole ``NewEpochState``. On the store the gov
state loads as a ``StoredPulserGovState``; the store tests run on its typed view
(``StoredPulserGovState.typed``, M7.4.3: its pulser's ``psDRepState`` stays the store's
map), and accounts, instant stake and snapshots stay store-backed. NEWEPOCH and TICK on
an untyped store-loaded state are ``test_stored_gov_state_view.py``'s.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.core_types import TxId
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import ProtVer, UnitInterval
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.state.cert_state import CommitteeHotCredential, CommitteeState
from vibe.cardano.ledger.core.state.governance import (
    DefinitePParamsUpdate,
    NoPParamsUpdate,
    PotentialPParamsUpdate,
)
from vibe.cardano.ledger.core.state.snapshots import SnapShots
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    DRComplete,
    DRPulsing,
    PulsingSnapshot,
    finish_pulsing_snapshot,
    set_fresh_drep_pulsing_state,
)
from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState, VotingStakePoolDistr
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    Constitution,
    GovActionId,
    InfoAction,
    ProposalProcedure,
    TreasuryWithdrawals,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    Proposals,
    empty_proposals,
    proposals_add_action,
)
from vibe.cardano.ledger.eras.conway.governance.state import (
    Committee,
    decode_conway_gov_state,
    encode_conway_gov_state,
)
from vibe.cardano.ledger.eras.conway.rules import epoch as epoch_mod
from vibe.cardano.ledger.eras.conway.rules.epoch import (
    EPOCH,
    EpochBoundaryRatifyState,
    GovInfoEvent,
    HardForkEvent,
    PoolReapEvent,
    SnapEvent,
    apply_enacted_withdrawals,
    epoch_transition,
    return_proposal_deposits,
    update_committee_state,
    update_num_dormant_epochs,
)
from vibe.cardano.ledger.eras.conway.rules.hard_fork import ConwayHardForkEvent
from vibe.cardano.ledger.eras.conway.rules.new_epoch import new_epoch_transition
from vibe.cardano.ledger.eras.conway.rules.ratify import ratify_transition
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState, VState
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.ledger_state import encode_new_epoch_state
from vibe.cardano.ledger.eras.shelley.rules.pool_reap import RetiredPools
from vibe.cardano.ledger.eras.shelley.rules.snap import StakeDistEvent
from vibe.cardano.ledger.small_steps import TRC, apply_sts_opts
from vibe.cardano.ledger.state_store.snapshots import StoredPulserGovState
from vibe.cardano.ledger.state_store.store import StateStore

from ..shelley._boundary import (
    OPTS,
    ROOT,
    account,
    base_nes,
    cred,
    globals_,
    kh,
    params,
    pool_state,
    vrf,
    with_ledger,
)

pytestmark = pytest.mark.unit

W64 = 2**64
KEY_DEPOSIT = 400_000
POOL_DEPOSIT = 500_000_000
DREP_DEPOSIT = 500_000_000
GOV_DEPOSIT = 100_000_000_000


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def gas(
    i: int, return_cred: Any, *, deposit: int = GOV_DEPOSIT, expires: int = 10, action: Any = None
) -> GovActionState:
    """A governance action state: id ``i``, deposit returned to ``return_cred``."""
    return GovActionState(
        GovActionId(TxId(bytes([i]) * 32), 0),
        {},
        {},
        {},
        ProposalProcedure(
            Coin(deposit),
            AccountAddress(0, AccountId(return_cred)),
            InfoAction() if action is None else action,
            Anchor("https://p", bytes(32)),
        ),
        0,
        expires,
    )


def proposals(*actions: GovActionState) -> Proposals:
    ps = empty_proposals()
    for a in actions:
        nxt = proposals_add_action(a, ps)
        assert nxt is not None
        ps = nxt
    return ps


def committee(members: dict[Any, int]) -> Committee:
    t = UnitInterval.bound_rational(Fraction(1, 2))
    assert t is not None
    return Committee(members, t)


def _gov(nes: Any) -> Any:
    return nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state


def completed(
    nes: Any,
    *,
    enacted: tuple[GovActionState, ...] = (),
    expired: frozenset[GovActionId] = frozenset(),
    **ens: Any,
) -> DRComplete:
    """A finished pulser whose ratify state enacted/expired these, with edited enact state."""
    rs = _gov(nes).cgs_drep_pulsing_state.ratify_state
    return DRComplete(
        PulsingSnapshot(),
        RatifyState(dataclasses.replace(rs.rs_enact_state, **ens), enacted, expired, False),
    )


def with_gov(nes: Any, **changes: Any) -> Any:
    return with_ledger(nes, gov=dataclasses.replace(_gov(nes), **changes))


def run(nes: Any, e: int | None = None) -> Any:
    """``epoch_transition`` into ``e`` (default: the next epoch); returns the epoch state."""
    return epoch_transition(globals_(), nes.nes_es, nes.nes_el + 1 if e is None else e)


def _ls(es: Any) -> Any:
    return es.es_l_state


def _accounts(es: Any) -> dict[Any, Any]:
    return dict(es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map)


def _treasury(es: Any) -> int:
    return es.es_chain_account_state.cas_treasury.un_coin


def _pulser(es: Any) -> Any:
    p = es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_drep_pulsing_state
    assert isinstance(p, DRPulsing)
    return p.pulser


def _world(**kw: Any) -> Any:
    """Credentials 10 (delegates to pool 1) and 11 registered, 12 not; pool 1 pays 10."""
    base: dict[str, Any] = dict(
        accounts={
            cred(10): account(5, kh(1), KEY_DEPOSIT),
            cred(11): account(0, None, KEY_DEPOSIT),
        },
        instant={cred(10): 1_000, cred(11): 2_000},
        pools={kh(1): pool_state(params(kh(1), vrf(1), cred(10)), POOL_DEPOSIT, [cred(10)])},
        vrfs={vrf(1): 1},
        deposited=2 * KEY_DEPOSIT + POOL_DEPOSIT,
        treasury=10_000_000_000_000,
    )
    base.update(kw)
    return with_ledger(base_nes(), **base)


# ---------------------------------------------------------------------------
# returnProposalDeposits (Epoch.hs:183-197)
# ---------------------------------------------------------------------------


def test_return_proposal_deposits_refunds_registered_and_collects_unclaimed() -> None:
    """A registered return account is refunded; an unregistered one's deposit is keyed by
    ``gasId`` in ``unclaimed``. Mutation guard: refunding regardless of registration.
    """
    nes = _world()
    accounts = nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts
    g1, g2, g3 = gas(1, cred(10), deposit=7), gas(2, cred(12), deposit=11), gas(3, cred(11))
    removed = {g.gas_id: g for g in (g3, g1, g2)}
    new, unclaimed = return_proposal_deposits(removed, accounts)
    assert unclaimed == {g2.gas_id: Coin(11)}
    m = new.accounts_map
    assert m[cred(10)].balance == CompactCoin(5 + 7)
    assert m[cred(11)].balance == CompactCoin(GOV_DEPOSIT)
    assert cred(12) not in m
    assert accounts.accounts_map[cred(10)].balance == CompactCoin(5)  # input unchanged


def test_return_proposal_deposits_add_up_per_account_and_wrap_word64() -> None:
    """Two refunds to one account add up as ``CompactCoin`` (``Word64`` ``<>``)."""
    nes = _world()
    accounts = nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts
    half = 2**63
    g1, g2 = gas(1, cred(10), deposit=half), gas(2, cred(10), deposit=half)
    new, unclaimed = return_proposal_deposits({g1.gas_id: g1, g2.gas_id: g2}, accounts)
    assert unclaimed == {}
    assert new.accounts_map[cred(10)].balance == CompactCoin((5 + 2 * half) % W64)


def test_return_proposal_deposits_without_refunds_keeps_the_accounts() -> None:
    nes = _world()
    accounts = nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts
    new, unclaimed = return_proposal_deposits({}, accounts)
    assert new is accounts and unclaimed == {}
    g = gas(1, cred(12), deposit=3)
    new, unclaimed = return_proposal_deposits({g.gas_id: g}, accounts)
    assert new is accounts and unclaimed == {g.gas_id: Coin(3)}


def test_return_proposal_deposits_compact_checks_only_the_refunds() -> None:
    """``addRefund`` runs ``compactCoinOrError (gasDeposit gas)`` (Epoch.hs:196), which
    errors on a deposit outside ``Word64``; the unclaimed branch stores the ``Coin`` as it
    is (:194). Mutation guard: the refund wrapped into a ``CompactCoin`` unchecked.
    """
    nes = _world()
    accounts = nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts
    refunded = gas(1, cred(10), deposit=W64)
    with pytest.raises(ValueError, match="Invalid ADA value"):
        return_proposal_deposits({refunded.gas_id: refunded}, accounts)
    unregistered = gas(2, cred(12), deposit=W64)
    new, unclaimed = return_proposal_deposits({unregistered.gas_id: unregistered}, accounts)
    assert new is accounts and unclaimed == {unregistered.gas_id: Coin(W64)}


# ---------------------------------------------------------------------------
# updateNumDormantEpochs (Epoch.hs:201-205)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expires", "dormant"),
    [(None, 4), (6, 4), (7, 3), (8, 3)],
    ids=["no-proposals", "expired-before", "expires-this-epoch", "live"],
)
def test_update_num_dormant_epochs(expires: int | None, dormant: int) -> None:
    """``null (OMap.filter ((e <=) . gasExpiresAfter))`` entering epoch 7: a proposal with
    ``gasExpiresAfter == 7`` can still be voted on, so the counter stays. Mutation guards:
    ``<`` for ``<=`` (the ``expires-this-epoch`` case), the comparison reversed.
    """
    ps = empty_proposals() if expires is None else proposals(gas(1, cred(10), expires=expires))
    vs = VState({}, CommitteeState({}), 3)
    assert update_num_dormant_epochs(7, ps, vs).vs_num_dormant_epochs == dormant
    assert vs.vs_num_dormant_epochs == 3


# ---------------------------------------------------------------------------
# applyEnactedWithdrawals (Epoch.hs:213-246)
# ---------------------------------------------------------------------------


def _enact_state(nes: Any, **ens: Any) -> Any:
    return dataclasses.replace(_gov(nes).cgs_drep_pulsing_state.ratify_state.rs_enact_state, **ens)


def test_apply_enacted_withdrawals_pays_registered_accounts_only() -> None:
    """Registered withdrawals leave the treasury for the balances; the unregistered one
    stays in the treasury; the enact state's withdrawals and treasury are reset.
    Mutation guard: ignoring registration.
    """
    nes = _world()
    es = nes.nes_es
    ens = _enact_state(
        nes,
        ens_withdrawals={cred(10): Coin(7), cred(11): Coin(13), cred(12): Coin(1_000)},
        ens_treasury=Coin(99),
    )
    cas, ds, ens2 = apply_enacted_withdrawals(
        es.es_chain_account_state, es.es_l_state.ls_cert_state.dstate, ens
    )
    assert cas.cas_treasury == es.es_chain_account_state.cas_treasury - Coin(20)
    assert cas.cas_reserves == es.es_chain_account_state.cas_reserves
    m = ds.ds_accounts.accounts_map
    assert (m[cred(10)].balance, m[cred(11)].balance) == (CompactCoin(12), CompactCoin(13))
    assert cred(12) not in m
    assert dict(ens2.ens_withdrawals) == {} and ens2.ens_treasury == Coin(0)
    assert ens2.ens_committee == ens.ens_committee
    assert ens2.ens_cur_pparams == ens.ens_cur_pparams


def test_apply_enacted_withdrawals_folds_as_word64() -> None:
    """``fromCompact (fold successfulWithdrawals)``: the ``CompactCoin`` sum wraps, so two
    withdrawals of 2^63 take nothing from the treasury (the balances wrap too).
    """
    nes = _world()
    es = nes.nes_es
    half = 2**63
    ens = _enact_state(nes, ens_withdrawals={cred(10): Coin(half), cred(11): Coin(half)})
    cas, ds, _ = apply_enacted_withdrawals(
        es.es_chain_account_state, es.es_l_state.ls_cert_state.dstate, ens
    )
    assert cas.cas_treasury == es.es_chain_account_state.cas_treasury
    assert ds.ds_accounts.accounts_map[cred(10)].balance == CompactCoin(5 + half)


def test_apply_enacted_withdrawals_with_nothing_to_pay_keeps_the_dstate() -> None:
    nes = _world()
    es = nes.nes_es
    ds0 = es.es_l_state.ls_cert_state.dstate
    cas, ds, ens2 = apply_enacted_withdrawals(
        es.es_chain_account_state, ds0, _enact_state(nes, ens_withdrawals={cred(12): Coin(5)})
    )
    assert ds is ds0 and cas == es.es_chain_account_state
    assert dict(ens2.ens_withdrawals) == {}


# ---------------------------------------------------------------------------
# updateCommitteeState (Epoch.hs:423-427)
# ---------------------------------------------------------------------------


def test_update_committee_state_keeps_members_including_expired_ones() -> None:
    """``Map.intersection creds members``: member 41 (expired at epoch 1) keeps its hot
    key; 42 is not a member and is dropped. Mutation guard: dropping expired members.
    """
    creds = {
        cred(40): CommitteeHotCredential(cred(140)),
        cred(41): CommitteeHotCredential(cred(141)),
        cred(42): CommitteeHotCredential(cred(142)),
    }
    cs = CommitteeState(creds)
    got = update_committee_state(committee({cred(40): 100, cred(41): 1}), cs)
    assert list(got.cs_committee_creds) == [cred(40), cred(41)]
    assert got.cs_committee_creds[cred(41)] == creds[cred(41)]
    assert update_committee_state(None, cs) == CommitteeState({})


# ---------------------------------------------------------------------------
# epochTransition (Epoch.hs:248-376): order and data flow
# ---------------------------------------------------------------------------


def test_snap_runs_before_pool_reap_and_the_pulser_gets_the_new_mark() -> None:
    """SNAP before POOLREAP (Epoch.hs:289-294): the mark has the retiring pool and not its
    refund. ``stakePoolDistr`` is the *new* mark's ``PoolDistr`` (:297), so the fresh
    pulser's voting distribution is that one (the old mark is empty here). Mutation
    guards: POOLREAP first; ``stakePoolDistr`` from the old snapshots.
    """
    nes = _world(retiring={kh(1): 1})
    es = run(nes, 1)
    mark = es.es_snapshots.ss_stake_mark.ms_snap_shot
    assert kh(1) in mark.ss_stake_pools_snap_shot
    assert mark.ss_active_stake.un_active_stake[cred(10)].swd_stake.un_non_zero == CompactCoin(
        1_000 + 5
    )
    assert _accounts(es)[cred(10)].balance == CompactCoin(5 + POOL_DEPOSIT)  # refunded after
    assert kh(1) not in _ls(es).ls_cert_state.pstate.ps_stake_pools
    pd = es.es_snapshots.ss_stake_mark_pool_distr
    assert nes.nes_es.es_snapshots.ss_stake_mark_pool_distr != pd
    p = _pulser(es)
    assert p.dp_voting_stake_pool_distr == VotingStakePoolDistr(
        {k: v.individual_total_pool_stake for k, v in pd.un_pool_distr.items()},
        pd.pd_total_active_stake,
    )
    assert p.dp_ratify is ratify_transition
    assert p.dp_current_epoch == 1


def test_governance_half_in_haskell_order() -> None:
    """One boundary through every governance step (Epoch.hs:296-376).

    The pulser enacted a treasury withdrawal action ``g1`` (deposit back to 11) paying
    7 to registered 10 and 1000 to unregistered 12, and expired ``g2`` (deposit back to
    unregistered 12); ``g3`` is still live. Checked: the withdrawal is paid after SNAP
    (the mark does not have it); only registered withdrawals leave the treasury; the
    enacted and expired actions leave the proposals and their deposits are refunded or
    sent to the treasury with the donation; the counter stays (``g3`` is live); the
    deposit pot is recomputed (account, pool and proposal deposits); the donation is
    cleared; the fresh pulser sees the post-donation treasury and the remaining
    proposals; the predicted future is a thunk. Mutation guards: withdrawals or refunds
    before SNAP, registration ignored, unclaimed or donation not added, ``deposited``
    or donation not reset.
    """
    donation = 3_000
    g1 = gas(1, cred(11), deposit=200, action=TreasuryWithdrawals({}, None))
    g2 = gas(2, cred(12), deposit=300, expires=0)
    g3 = gas(3, cred(10), deposit=400, expires=5)
    nes = _world(donation=donation, deposited=1)  # the pot is recomputed, not adjusted
    nes = with_gov(
        nes,
        cgs_proposals=proposals(g1, g2, g3),
        cgs_drep_pulsing_state=completed(
            nes,
            enacted=(g1,),
            expired=frozenset({g2.gas_id}),
            ens_withdrawals={cred(10): Coin(7), cred(12): Coin(1_000)},
        ),
    )
    t0 = _treasury(nes.nes_es)
    (es, failures), events = apply_sts_opts(EPOCH, OPTS, TRC((), nes.nes_es, 1), globals_())
    assert failures == ()
    # SNAP first: the mark has 10's balance before the withdrawal and the refunds.
    swd = es.es_snapshots.ss_stake_mark.ms_snap_shot.ss_active_stake.un_active_stake[cred(10)]
    assert swd.swd_stake.un_non_zero == CompactCoin(1_000 + 5)
    acc = _accounts(es)
    assert acc[cred(10)].balance == CompactCoin(5 + 7)
    assert acc[cred(11)].balance == CompactCoin(200)  # g1's deposit refunded
    assert _treasury(es) == t0 - 7 + donation + 300  # g2's deposit unclaimed
    us = _ls(es).ls_utxo_state
    gov = us.utxos_gov_state
    assert list(gov.cgs_proposals.p_props) == [g3.gas_id]
    assert us.utxos_donation == Coin(0)
    assert us.utxos_deposited == Coin(2 * KEY_DEPOSIT + POOL_DEPOSIT + 400)
    assert _ls(es).ls_cert_state.vstate.vs_num_dormant_epochs == 0  # g3 is live in epoch 1
    p = _pulser(es)
    assert p.dp_enact_state.ens_treasury == Coin(_treasury(es))
    assert dict(p.dp_enact_state.ens_withdrawals) == {}
    assert tuple(p.dp_proposals) == (g3,)
    assert dict(p.dp_proposal_deposits) == {cred(10): CompactCoin(400)}
    # predictFuturePParams left a thunk over the fresh pulser; forcing it runs RATIFY on
    # g3 (M7.4.17), which enacts nothing, so no parameter change is predicted.
    fut = gov.cgs_future_pparams
    assert isinstance(fut, PotentialPParamsUpdate) and not fut.is_evaluated
    assert fut.pparams is None
    # Events: SNAP's, POOLREAP's, then GovInfoEvent and EpochBoundaryRatifyState.
    assert [type(e) for e in events] == [
        SnapEvent,
        PoolReapEvent,
        GovInfoEvent,
        EpochBoundaryRatifyState,
    ]
    assert isinstance(events[0].event, StakeDistEvent)
    assert isinstance(events[1].event, RetiredPools)
    info = events[2]
    assert (info.enacted, info.removed_due_to_enactment, info.expired) == ((g1,), (), (g2,))
    assert dict(info.unclaimed) == {g2.gas_id: Coin(300)}
    assert events[3].ratify_state.rs_enacted == (g1,)


def test_an_expired_proposal_with_a_registered_return_account_is_refunded() -> None:
    g = gas(2, cred(11), deposit=300, expires=0)
    nes = _world()
    nes = with_gov(
        nes,
        cgs_proposals=proposals(g),
        cgs_drep_pulsing_state=completed(nes, expired=frozenset({g.gas_id})),
    )
    es = run(nes, 1)
    assert _accounts(es)[cred(11)].balance == CompactCoin(300)
    assert _treasury(es) == _treasury(nes.nes_es)
    assert dict(_ls(es).ls_utxo_state.utxos_gov_state.cgs_proposals.p_props) == {}
    assert _ls(es).ls_cert_state.vstate.vs_num_dormant_epochs == 1  # nothing left to vote on


def test_the_dormant_counter_reads_the_proposals_left_after_enactment() -> None:
    """``updateNumDormantEpochs eNo newProposals`` (Epoch.hs:345): an enacted action that
    could still have been voted on is gone, so the epoch counts as dormant. Mutation
    guard: the proposals before enactment.
    """
    g = gas(1, cred(11), deposit=200, expires=10, action=TreasuryWithdrawals({}, None))
    nes = _world(dormant=4)
    nes = with_gov(
        nes, cgs_proposals=proposals(g), cgs_drep_pulsing_state=completed(nes, enacted=(g,))
    )
    es = run(nes, 1)
    assert _ls(es).ls_cert_state.vstate.vs_num_dormant_epochs == 5


def test_committee_and_constitution_come_from_the_enact_state() -> None:
    """``cgsCommittee = ensCommittee`` and ``cgsConstitution = ensConstitution``
    (Epoch.hs:325-326); the hot keys are then cut to that committee's members (:347):
    40 (in both) and 41 (only in the enact state's committee, expired) keep theirs, 42
    (only in the old one) and 43 (never a member) lose theirs. Mutation guard: the old
    ``cgsCommittee``.
    """
    old = committee({cred(40): 100, cred(42): 100})
    new = committee({cred(40): 100, cred(41): 0})
    constitution = Constitution(Anchor("https://new", bytes([7]) * 32), None)
    hot = {cred(n): CommitteeHotCredential(cred(n + 100)) for n in (40, 41, 42, 43)}
    nes = _world(committee_creds=hot)
    nes = with_gov(
        nes,
        cgs_committee=old,
        cgs_drep_pulsing_state=completed(nes, ens_committee=new, ens_constitution=constitution),
    )
    es = run(nes, 1)
    gov = _ls(es).ls_utxo_state.utxos_gov_state
    assert gov.cgs_committee == new and gov.cgs_constitution == constitution
    creds = _ls(es).ls_cert_state.vstate.vs_committee_state.cs_committee_creds
    assert dict(creds) == {cred(40): hot[cred(40)], cred(41): hot[cred(41)]}
    assert _pulser(es).dp_committee_state.cs_committee_creds == creds


def test_no_committee_wipes_every_hot_key() -> None:
    hot = {cred(40): CommitteeHotCredential(cred(140))}
    nes = _world(committee_creds=hot)
    nes = with_gov(
        nes,
        cgs_committee=committee({cred(40): 100}),
        cgs_drep_pulsing_state=completed(nes, ens_committee=None),
    )
    es = run(nes, 1)
    assert _ls(es).ls_utxo_state.utxos_gov_state.cgs_committee is None
    assert dict(_ls(es).ls_cert_state.vstate.vs_committee_state.cs_committee_creds) == {}


def test_pparams_rotate_from_next_epoch_pparams_not_the_enact_state() -> None:
    """``cgsCurPParams = nextEpochPParams govState0`` (a definite update is adopted),
    ``cgsPrevPParams`` is the old ``cur``, the future is reset and then predicted
    (Epoch.hs:327-329; Governance.hs:496-497). Mutation guards: ``ensCurPParams`` as the
    new ``cur``; the old ``prev`` kept.
    """
    nes = _world()
    cur = _gov(nes).cgs_cur_pparams
    definite = dataclasses.replace(cur, cpp_key_deposit=CompactCoin(1))
    from_ens = dataclasses.replace(cur, cpp_key_deposit=CompactCoin(2))
    older = dataclasses.replace(cur, cpp_key_deposit=CompactCoin(3))
    nes = with_gov(
        nes,
        cgs_prev_pparams=older,
        cgs_future_pparams=DefinitePParamsUpdate(definite),
        cgs_drep_pulsing_state=completed(nes, ens_cur_pparams=from_ens),
    )
    es = run(nes, 1)
    gov = _ls(es).ls_utxo_state.utxos_gov_state
    assert gov.cgs_cur_pparams == definite
    assert gov.cgs_prev_pparams == cur
    fut = gov.cgs_future_pparams
    assert isinstance(fut, PotentialPParamsUpdate)
    assert not fut.is_evaluated  # predictFuturePParams' thunk, not EPOCH's plain Nothing
    assert fut.pparams is None  # nothing enacted by the fresh pulser's (empty) RATIFY
    # The fresh pulser's enact state is mkEnactState of the rotated gov state.
    ens = _pulser(es).dp_enact_state
    assert (ens.ens_cur_pparams, ens.ens_prev_pparams) == (definite, cur)


def _events(nes: Any, e: int = 1) -> tuple[Any, list[Any]]:
    (es, failures), events = apply_sts_opts(EPOCH, OPTS, TRC((), nes.nes_es, e), globals_())
    assert failures == ()
    return es, events


def test_a_protocol_version_change_runs_hardfork_after_the_rotation() -> None:
    """HARDFORK (Epoch.hs:371-375) runs after every other step, with the new ``cur``
    version as its signal, and its event comes last (``HardForkEvent``, :412-421). At
    major ``cur + 1`` = 11 it adds the pool's VRF key hash to the count already there
    (``oldPopulateVRFKeyHashes``): 1 -> 2. A minor-version change is a change too
    (``ProtVer`` equality) and runs it again. Mutation guards: the gate on the old
    ``prev``; HARDFORK before the rotation (its signal would be the old version).
    """
    nes = _world()
    cur = _gov(nes).cgs_cur_pparams
    pv = cur.cpp_protocol_version
    assert pv.major == 10
    bumped = _pv_shifted(cur, 11)
    es, events = _events(with_gov(nes, cgs_future_pparams=DefinitePParamsUpdate(bumped)))
    assert [type(e) for e in events] == [
        SnapEvent,
        PoolReapEvent,
        GovInfoEvent,
        EpochBoundaryRatifyState,
        HardForkEvent,
    ]
    assert events[-1].event == ConwayHardForkEvent(ProtVer(11, 0))
    gov = _ls(es).ls_utxo_state.utxos_gov_state
    assert (gov.cgs_cur_pparams, gov.cgs_prev_pparams) == (bumped, cur)
    vrfs = _ls(es).ls_cert_state.pstate.ps_vrf_key_hashes
    assert {k: v.un_non_zero for k, v in vrfs.items()} == {vrf(1): 2}
    minor = _pv_shifted(cur, pv.major, pv.minor + 1)
    es, events = _events(with_gov(nes, cgs_future_pparams=DefinitePParamsUpdate(minor)))
    assert events[-1] == HardForkEvent(ConwayHardForkEvent(ProtVer(pv.major, pv.minor + 1)))


def test_hardfork_runs_before_the_fresh_pulser_reads_the_drep_delegations() -> None:
    """At major 10 HARDFORK rebuilds the DReps' delegator sets (``updateDRepDelegations``)
    before ``setFreshDRepPulsingState`` (Epoch.hs:375-376), so the fresh pulser's copy
    of the DRep states has them. 10 delegates to DRep 20, whose set is empty; 11
    delegates to the unregistered DRep 21 and loses the delegation. Mutation guard:
    HARDFORK after the fresh pulser.
    """
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash

    d20 = DRepState(100, None, CompactCoin(DREP_DEPOSIT), frozenset())
    nes = _world(
        accounts={
            cred(10): account(5, kh(1), KEY_DEPOSIT, DRepKeyHash(kh(20))),
            cred(11): account(0, None, KEY_DEPOSIT, DRepKeyHash(kh(21))),
        },
        dreps={cred(20): d20},
        deposited=2 * KEY_DEPOSIT + POOL_DEPOSIT + DREP_DEPOSIT,
    )
    cur = _gov(nes).cgs_cur_pparams
    nes = with_gov(
        nes,
        cgs_cur_pparams=_pv_shifted(cur, 9),
        cgs_future_pparams=DefinitePParamsUpdate(_pv_shifted(cur, 10)),
    )
    es, events = _events(nes)
    assert events[-1] == HardForkEvent(ConwayHardForkEvent(ProtVer(10, 0)))
    want = dataclasses.replace(d20, drep_delegs=frozenset({cred(10)}))
    assert dict(_ls(es).ls_cert_state.vstate.vs_dreps) == {cred(20): want}
    assert _accounts(es)[cred(11)].drep_delegation is None
    assert dict(_pulser(es).dp_drep_state) == {cred(20): want}


def test_unclaimed_deposits_reach_the_treasury_as_an_integer_sum() -> None:
    """``casTreasuryL <>~ (donation <> fold unclaimed)`` (Epoch.hs:352-354): ``unclaimed``
    is a ``Map GovActionId Coin``, so its ``fold`` is an ``Integer`` sum. Two expired
    proposals with unregistered return accounts and deposits of 2^63 each add 2^64.
    Mutation guard: the sum wrapped as ``Word64``.
    """
    half = 2**63
    g1 = gas(1, cred(12), deposit=half, expires=0)
    g2 = gas(2, cred(12), deposit=half, expires=0)
    nes = _world(donation=5)
    nes = with_gov(
        nes,
        cgs_proposals=proposals(g1, g2),
        cgs_drep_pulsing_state=completed(nes, expired=frozenset({g1.gas_id, g2.gas_id})),
    )
    es = run(nes, 1)
    assert _treasury(es) == _treasury(nes.nes_es) + 5 + W64


def _pv_shifted(pp: Any, major: int, minor: int = 0) -> Any:
    return dataclasses.replace(pp, cpp_protocol_version=ProtVer(major, minor))


def test_the_boundary_after_a_hard_fork_does_not_run_hardfork_again() -> None:
    """After the rotation ``cur = nextEpochPParams gov0`` and ``prev = cur gov0``
    (Epoch.hs:327-328), and the gate (:371-375) compares those two: the old ``prev``
    plays no part. With ``prev`` still at the pre-fork major and no definite update, the
    boundary runs no HARDFORK, and ``prev`` and ``cur`` both end at the old ``cur``.
    Mutation guard: the gate comparing against the old ``prev``.
    """
    nes = _world()
    cur = _gov(nes).cgs_cur_pparams
    pv = cur.cpp_protocol_version
    nes = with_gov(
        nes,
        cgs_prev_pparams=_pv_shifted(cur, pv.major - 1),
        cgs_future_pparams=PotentialPParamsUpdate(None),
    )
    es, events = _events(nes)
    assert not any(isinstance(e, HardForkEvent) for e in events)
    gov = _ls(es).ls_utxo_state.utxos_gov_state
    assert gov.cgs_prev_pparams == cur and gov.cgs_cur_pparams == cur


def test_a_definite_update_keeping_the_version_does_not_run_hardfork() -> None:
    """A definite update that keeps ``cur``'s protocol version, with ``prev`` at another
    one: ``nextEpochPParams gov0`` and ``cur gov0`` share the version, so no HARDFORK; the
    update is adopted and ``prev`` is the old ``cur``.
    """
    nes = _world()
    cur = _gov(nes).cgs_cur_pparams
    pv = cur.cpp_protocol_version
    definite = dataclasses.replace(cur, cpp_key_deposit=CompactCoin(1))
    nes = with_gov(
        nes,
        cgs_prev_pparams=_pv_shifted(cur, pv.major - 1),
        cgs_future_pparams=DefinitePParamsUpdate(definite),
    )
    es, events = _events(nes)
    assert not any(isinstance(e, HardForkEvent) for e in events)
    gov = _ls(es).ls_utxo_state.utxos_gov_state
    assert gov.cgs_cur_pparams == definite and gov.cgs_prev_pparams == cur


class _RatifyBoom(Exception):
    """Raised by a RATIFY stand-in: shows when a pulser is finished."""


def test_set_fresh_drep_pulsing_state_ends_with_predict_future_pparams() -> None:
    """``setFreshDRepPulsingState`` sets ``predictFuturePParams`` of the gov state with the
    fresh pulser (Governance.hs:496-497): a potential update becomes a thunk over *that*
    pulser (reading it runs its RATIFY), and a definite one is kept. Mutation guard: the
    gov state left with its old future parameters.
    """

    def boom(*_a: Any) -> Any:
        raise _RatifyBoom

    nes = _world()
    es0 = nes.nes_es
    pd = es0.es_snapshots.ss_stake_mark_pool_distr
    es0 = with_gov(nes, cgs_future_pparams=PotentialPParamsUpdate(None)).nes_es
    es = set_fresh_drep_pulsing_state(1, pd, es0, globals_(), ratify=boom)
    fut = _ls(es).ls_utxo_state.utxos_gov_state.cgs_future_pparams
    assert isinstance(fut, PotentialPParamsUpdate) and not fut.is_evaluated
    with pytest.raises(_RatifyBoom):
        _ = fut.pparams
    definite = DefinitePParamsUpdate(_gov(nes).cgs_cur_pparams)
    es0 = with_gov(nes, cgs_future_pparams=definite).nes_es
    es = set_fresh_drep_pulsing_state(1, pd, es0, globals_(), ratify=boom)
    assert _ls(es).ls_utxo_state.utxos_gov_state.cgs_future_pparams is definite


def test_the_dormant_counter_counts_a_boundary_with_no_proposals() -> None:
    nes = _world(dormant=2)
    es = run(nes, 1)
    assert _ls(es).ls_cert_state.vstate.vs_num_dormant_epochs == 3


def test_the_deposit_pot_is_the_total_obligation() -> None:
    """``utxosDeposited .~ totalObligation certState2 govState1`` (Epoch.hs:357): account,
    pool, DRep and proposal deposits, whatever the pot held.
    """
    drep = DRepState(100, None, CompactCoin(DREP_DEPOSIT), frozenset())
    g = gas(5, cred(10), deposit=123, expires=9)
    nes = _world(deposited=999, dreps={cred(30): drep})
    nes = with_gov(nes, cgs_proposals=proposals(g))
    es = run(nes, 1)
    want = 2 * KEY_DEPOSIT + POOL_DEPOSIT + DREP_DEPOSIT + 123
    assert _ls(es).ls_utxo_state.utxos_deposited == Coin(want)


def _view(nes: Any) -> tuple[Any, ...]:
    """Every part EPOCH reads or replaces, copied out of its maps (compared by value;
    the test below also compares the whole state's bytes).
    """
    es = nes.nes_es
    ls = es.es_l_state
    us, cs = ls.ls_utxo_state, ls.ls_cert_state
    gov = us.utxos_gov_state
    ps, vs = cs.pstate, cs.vstate
    return (
        es.es_chain_account_state,
        es.es_snapshots,
        _accounts(es),
        dict(us.utxos_instant_stake.cis_credential_stake),
        (us.utxos_deposited, us.utxos_fees, us.utxos_donation),
        (dict(ps.ps_stake_pools), dict(ps.ps_retiring), dict(ps.ps_vrf_key_hashes)),
        (dict(vs.vs_dreps), dict(vs.vs_committee_state.cs_committee_creds)),
        vs.vs_num_dormant_epochs,
        dict(gov.cgs_proposals.p_props),
        (gov.cgs_committee, gov.cgs_constitution, gov.cgs_cur_pparams, gov.cgs_prev_pparams),
        gov.cgs_future_pparams,
        gov.cgs_drep_pulsing_state,
    )


def test_the_input_state_is_not_modified() -> None:
    g = gas(2, cred(12), deposit=300, expires=0)
    hot = {cred(42): CommitteeHotCredential(cred(142))}
    nes = _world(retiring={kh(1): 1}, donation=5, committee_creds=hot)
    nes = with_gov(
        nes,
        cgs_proposals=proposals(g),
        cgs_drep_pulsing_state=completed(
            nes, expired=frozenset({g.gas_id}), ens_withdrawals={cred(10): Coin(7)}
        ),
    )
    before, before_bytes = _view(nes), encode_new_epoch_state(nes)
    es = run(nes, 1)
    assert _view(nes) == before
    assert encode_new_epoch_state(nes) == before_bytes
    assert _view(dataclasses.replace(nes, nes_es=es)) != before


def test_untyped_gov_state_is_refused() -> None:
    nes = with_ledger(_world(), gov=object())
    with pytest.raises(TypeError, match="ConwayGovState"):
        run(nes, 1)


def test_the_result_encodes_with_the_empty_signal_ratify() -> None:
    """With no proposals left, encoding finishes the fresh pulser with RATIFY's base case
    (``ensTreasury = 0``, Ratify.hs:361) and the predicted future is ``Nothing``.
    """
    nes = _world(donation=5)
    es = run(nes, 1)
    out = dataclasses.replace(nes, nes_es=es, nes_el=1)
    assert encode_new_epoch_state(out)  # forces the pulser and the thunk
    gov = _ls(es).ls_utxo_state.utxos_gov_state
    assert gov.cgs_future_pparams.pparams is None
    assert _pulser(es).dp_enact_state.ens_treasury == Coin(_treasury(es))
    snap = finish_pulsing_snapshot(gov.cgs_drep_pulsing_state)
    assert dict(snap.ps_pool_distr) == {kh(1): CompactCoin(1_000 + 5)}


# ---------------------------------------------------------------------------
# The frozen 11.2.4 boundaries, in memory and on the store
# ---------------------------------------------------------------------------

VECTORS = ROOT / "tests/conformance/vectors/ledger/epoch-boundary"
META = json.loads((VECTORS / "meta.json").read_text()) if (VECTORS / "meta.json").exists() else {}
CASES = {c["name"]: c for c in META.get("cases", [])}
CONWAY = nes_codec.CONWAY


def _files(name: str) -> dict[str, bytes]:
    case = CASES[name]
    out = {f: (VECTORS / name / f).read_bytes() for f in case["sha256"]}
    for f, data in out.items():
        assert hashlib.sha256(data).hexdigest() == case["sha256"][f], f
    return out


def _typed(nes: Any) -> Any:
    """``nes`` with its own gov state decoded typed, from the bytes it holds.

    ``UndecodedGovState`` (the plain decode) holds them as ``raw``, decoded with
    ``with_typed_gov_state``'s decode (``DecCBOR (ConwayGovState era)``,
    Governance.hs:341-356, at Conway's version); the store's ``StoredPulserGovState``
    gives its typed view (M7.4.3), whose bytes are the ones ``encoded()`` writes.
    """
    gov = _gov(nes)
    if isinstance(gov, StoredPulserGovState):
        raw, typed = gov.encoded(), gov.typed()
    else:
        raw = gov.raw
        typed = decode_full(Version(9), "ConwayGovState", decode_conway_gov_state, raw)
    assert encode_conway_gov_state(typed) == raw
    return with_ledger(nes, gov=typed)


def _compare_with_haskell(es: Any, post: Any) -> None:
    want = post.nes_es
    assert es.es_snapshots == want.es_snapshots
    assert es.es_chain_account_state == want.es_chain_account_state
    us, want_us = _ls(es).ls_utxo_state, _ls(want).ls_utxo_state
    assert us.utxos_deposited == want_us.utxos_deposited
    assert us.utxos_fees == want_us.utxos_fees
    assert us.utxos_donation == want_us.utxos_donation
    assert _accounts(es) == _accounts(want)
    cs, want_cs = _ls(es).ls_cert_state, _ls(want).ls_cert_state
    assert cs.pstate == want_cs.pstate
    vs, want_vs = cs.vstate, want_cs.vstate
    assert dict(vs.vs_dreps) == dict(want_vs.vs_dreps)
    assert vs.vs_committee_state == want_vs.vs_committee_state
    assert vs.vs_num_dormant_epochs == want_vs.vs_num_dormant_epochs
    assert es.es_non_myopic == want.es_non_myopic
    # the gov state's bytes (proposals, committee, constitution, the rotated
    # parameters, the fresh pulser, forced as EncCBOR forces it, and the prediction)
    assert encode_conway_gov_state(_gov_es(es)) == encode_conway_gov_state(
        _gov_es(_typed(post).nes_es)
    )


def _gov_es(es: Any) -> Any:
    return es.es_l_state.ls_utxo_state.utxos_gov_state


@pytest.mark.parametrize("name", sorted(CASES))
def test_epoch_matches_haskell(name: str) -> None:
    """SNAP, POOLREAP, the pots, the deposit pot (recomputed), the accounts, the pool
    state, the VState (dormant counter 1 -> 2 etc.) and the gov state's bytes equal
    Haskell's post-states.
    """
    files = _files(name)
    pre = nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY)
    post = nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY)
    es = epoch_transition(globals_(), _typed(pre).nes_es, post.nes_el)
    _compare_with_haskell(es, post)


@pytest.mark.parametrize("name", sorted(CASES))
def test_new_epoch_gives_haskells_whole_state(name: str) -> None:
    """NEWEPOCH at ``succ eL`` (NewEpoch.hs:133-188) on the pre-state gives Haskell's
    post ``NewEpochState`` byte for byte: ``nesEL``, both ``BlocksMade``, ``nesRu``,
    ``nesPd`` (the pre-state's mark, #5014) and the whole epoch state.

    TICK's other steps change nothing here (Tick.hs:175-181): the prediction was
    solidified before the pre-state's slot (each pre-state's future is already
    ``NoPParamsUpdate``), no genesis delegation is due, and RUPD at the first slot
    of the epoch is too early (``nesRu`` stays ``SNothing``); m7.4.24's TICK runs
    them for real.
    """
    files = _files(name)
    pre = _typed(nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY))
    post = nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY)
    assert isinstance(_gov(pre).cgs_future_pparams, NoPParamsUpdate)
    assert pre.nes_ru is None and post.nes_ru is None
    out = new_epoch_transition(globals_(), pre, pre.nes_el + 1)
    assert out.nes_el == post.nes_el
    assert nes_codec.encode_new_epoch_state(out, CONWAY) == files["post.nes.cbor"]


@pytest.fixture
def bulk_spy(monkeypatch: Any) -> list[StateStore]:
    calls: list[StateStore] = []
    real = StateStore.bulk_section

    def spy(self: StateStore, body: Any) -> Any:
        calls.append(self)
        return real(self, body)

    monkeypatch.setattr(StateStore, "bulk_section", spy)
    return calls


@pytest.mark.parametrize("name", sorted(CASES))
def test_epoch_on_the_store_matches_memory_and_haskell(
    name: str, tmp_path: Path, bulk_spy: list[StateStore]
) -> None:
    """The same boundary with the accounts, instant stake and snapshots in a
    ``StateStore``: one ``bulk_section`` around the whole rule, its defer count back to
    0 afterwards, and the result equal to the in-memory one and to Haskell's.
    """
    files = _files(name)
    post = nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY)
    mem = epoch_transition(
        globals_(),
        _typed(nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY)).nes_es,
        post.nes_el,
    )
    with StateStore.open(tmp_path) as store:
        pre = _typed(nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY, store))
        es = epoch_transition(globals_(), pre.nes_es, post.nes_el)
        assert bulk_spy == [store]
        assert store._defer_release == 0
        _compare_with_haskell(es, post)
        assert es.es_snapshots == mem.es_snapshots
        assert _accounts(es) == _accounts(mem)
        got, want = (
            finish_pulsing_snapshot(DRPulsing(_pulser(es))),
            finish_pulsing_snapshot(DRPulsing(_pulser(mem))),
        )
        assert dict(got.ps_drep_distr) == dict(want.ps_drep_distr)
        assert dict(got.ps_pool_distr) == dict(want.ps_pool_distr)


def _a_store_case() -> str:
    if "chain-e1" not in CASES:
        pytest.skip("epoch-boundary vectors not recorded")
    return "chain-e1"


def test_a_raise_inside_the_rule_releases_the_bulk_section(
    tmp_path: Path, monkeypatch: Any, bulk_spy: list[StateStore]
) -> None:
    files = _files(_a_store_case())

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("injected")

    monkeypatch.setattr(epoch_mod, "set_fresh_drep_pulsing_state", boom)
    with StateStore.open(tmp_path) as store:
        pre = _typed(nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY, store))
        with pytest.raises(RuntimeError, match="injected"):
            epoch_transition(globals_(), pre.nes_es, pre.nes_el + 1)
        assert bulk_spy == [store]
        assert store._defer_release == 0


def test_a_hard_fork_on_the_store_matches_memory(
    tmp_path: Path, bulk_spy: list[StateStore]
) -> None:
    """A version-changing boundary (major 10 -> 11) on the store runs inside the one bulk
    section, and its pool state equals the in-memory run's.
    """
    files = _files(_a_store_case())

    def bump(nes: Any) -> Any:
        cur = _gov(nes).cgs_cur_pparams
        pv = cur.cpp_protocol_version
        return with_gov(
            nes, cgs_future_pparams=DefinitePParamsUpdate(_pv_shifted(cur, pv.major + 1))
        )

    mem = bump(_typed(nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY)))
    want = epoch_transition(globals_(), mem.nes_es, mem.nes_el + 1)
    with StateStore.open(tmp_path) as store:
        pre = bump(_typed(nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY, store)))
        es = epoch_transition(globals_(), pre.nes_es, pre.nes_el + 1)
        assert bulk_spy == [store] and store._defer_release == 0
        assert _ls(es).ls_cert_state.pstate == _ls(want).ls_cert_state.pstate
        assert _ls(es).ls_cert_state.pstate.ps_vrf_key_hashes  # populated at major 11


def test_the_vectors_are_present_and_not_vacuous() -> None:
    if not CASES:
        pytest.skip("epoch-boundary vectors not recorded")
    pre = nes_codec.decode_new_epoch_state(_files("chain-e1")["pre.nes.cbor"], CONWAY)
    post = nes_codec.decode_new_epoch_state(_files("chain-e1")["post.nes.cbor"], CONWAY)
    pre_vs, post_vs = _ls(pre.nes_es).ls_cert_state.vstate, _ls(post.nes_es).ls_cert_state.vstate
    assert (pre_vs.vs_num_dormant_epochs, post_vs.vs_num_dormant_epochs) == (1, 2)
    assert len(pre_vs.vs_dreps) == 3
    assert isinstance(post.nes_es.es_snapshots, SnapShots)
    # The deposit pot moves only through the recomputation in the reap case.
    reap_pre = nes_codec.decode_new_epoch_state(_files("chain-e1-reap")["pre.nes.cbor"], CONWAY)
    reap_post = nes_codec.decode_new_epoch_state(_files("chain-e1-reap")["post.nes.cbor"], CONWAY)
    dep = lambda n: _ls(n.nes_es).ls_utxo_state.utxos_deposited  # noqa: E731
    assert (dep(reap_pre), dep(reap_post)) == (Coin(1_004_200_000), Coin(4_200_000))
