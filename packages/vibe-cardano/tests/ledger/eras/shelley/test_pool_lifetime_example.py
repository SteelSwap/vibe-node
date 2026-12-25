"""Transcription of the SNAP and POOLREAP steps of the Shelley ``PoolLifetime`` example.

Source: cardano-ledger 8af7a3a9
eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/Examples/PoolLifetime.hs
(``PL.hs``), the combinators ``newSnapshot`` and ``reapPool`` of
.../Examples/Combinators.hs, ``mkSnapShotFromStakePoolParams`` of
libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Core/Arbitrary.hs:772-800.

The example is a Shelley chain; its expected states are built with combinators, and
``testCHAINExample`` compares them with ``nesPd`` reset to ``def`` on both sides
(.../Examples/Chain.hs:54-62), so the example checks the snapshots and the reaping,
not ``nesPd``. Each boundary below starts from the state the example's blocks leave
(its balances, delegations, registrations, retirements and fee pot), written as a
Conway ledger state: Alice's pointer-address coins are her instant stake (in Shelley
a pointer resolves to her credential), and the reward update applied before SNAP is
in the balances. The hashes are test names, not the example's keys. Expected values
are the example's: ``snapEx3`` (PL.hs:375-387), ``snapEx5`` (:506-519), ``snapEx9``
(:764-777), ``snapEx12`` (:986-999), the fees of ``newSnapshot`` (:392, :541, :630,
:782, :1003) and ``reapPool Cast.aliceStakePoolParams`` (:1006).
"""

from __future__ import annotations

from fractions import Fraction

import pytest

from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.state.snapshots import (
    MarkSnapShot,
    SnapShot,
    calculate_pool_distr,
    empty_snap_shots,
    mk_go_snap_shot,
    mk_set_snap_shot,
    mk_snap_shot,
    mk_stake_pool_snap_shot,
)
from vibe.cardano.ledger.core.state.stake import ActiveStake, StakeWithDelegation
from vibe.cardano.ledger.core.state.stake_pool import mk_stake_pool_state

from ._boundary import account, base_nes, boundary, cred, kh, params, pool_state, vrf, with_ledger

pytestmark = pytest.mark.unit

# PL.hs constants
ALICE_INIT = 10_000_000_000_000_000  # :122-123
BOB_INIT = 1_000_000_000_000_000  # :125-126
KEY_DEPOSIT, POOL_DEPOSIT = 7, 250  # ppEx (Examples/Init.hs)
ALICE_EX1 = ALICE_INIT - 250 - 3 * 7 - 3  # :152-157
CARL_MIR = 110  # :159-160
FEE_TX1, FEE_TX2, FEE_TX4, FEE_TX10, FEE_TX11 = 3, 4, 5, 9, 2
ALICE_EX2_BASE = 5 * 1000 * 1000 * 1000 * 1000 * 1000  # :262-263
ALICE_EX2_PTR = ALICE_EX1 - (ALICE_EX2_BASE + FEE_TX2)  # :265-266
ALICE_EX4_BASE = ALICE_EX2_BASE - FEE_TX4  # :411-412
ALICE_RACNT8, BOB_RACNT8 = 11654787878, 1038545454  # :663-667
ALICE_EX11_PTR = ALICE_EX4_BASE - FEE_TX11  # :868-869
ALICE_RETIRE_EPOCH = 5  # :871-872

ALICE, BOB, CARL = cred(1), cred(2), cred(3)
ALICE_POOL, ALICE_VRF = kh(9), vrf(9)
# Cast.aliceStakePoolParams (Examples/Cast.hs): pledge 1, cost 5, margin 0.1,
# reward account Alice's, owner Alice's stake key.
ALICE_POOL_PARAMS = params(
    ALICE_POOL, ALICE_VRF, ALICE, pledge=1, cost=5, margin=Fraction(1, 10), owners=[kh(1)]
)


def _expected_snapshot(stakes: dict[object, int]) -> SnapShot:
    """``mkSnapShotFromStakePoolParams activeStake [aliceStakePoolParams]``: every
    credential delegates to Alice's pool; its delegators are the active-stake keys.
    """
    active = ActiveStake(
        {
            c: StakeWithDelegation(unsafe_non_zero(CompactCoin(v)), ALICE_POOL)
            for c, v in stakes.items()
        }
    )
    snap = mk_snap_shot(active, {})
    sps = mk_stake_pool_state(0, CompactCoin(0), frozenset(stakes), ALICE_POOL_PARAMS)
    spss = mk_stake_pool_snap_shot(active, snap.ss_total_active_stake, sps)
    return SnapShot(active, snap.ss_total_active_stake, {ALICE_POOL: spss})


SNAP_EX3 = {ALICE: ALICE_EX2_BASE + ALICE_EX2_PTR, BOB: BOB_INIT}
SNAP_EX5 = {ALICE: ALICE_EX4_BASE + ALICE_EX2_PTR, CARL: CARL_MIR, BOB: BOB_INIT}
SNAP_EX9 = {
    BOB: BOB_INIT + BOB_RACNT8,
    ALICE: ALICE_EX4_BASE + ALICE_EX2_PTR + ALICE_RACNT8,
    CARL: CARL_MIR,
}
SNAP_EX12 = {ALICE: ALICE_RACNT8 + ALICE_EX2_PTR + ALICE_EX11_PTR, CARL: CARL_MIR}


def _state(
    nes: object, *, accounts: dict, instant: dict, delegators: list, fees: int, **kw: object
) -> object:
    pools = {ALICE_POOL: pool_state(ALICE_POOL_PARAMS, POOL_DEPOSIT, delegators)}
    return with_ledger(
        nes, accounts=accounts, instant=instant, pools=pools, fees=fees,
        vrfs={ALICE_VRF: 1}, **kw,
    )  # fmt: skip


def _check_rotation(before: object, after: object, mark: dict, fee: int, epoch: int) -> None:
    """``newSnapshot snap fee`` (Combinators.hs): mark stamped with the epoch entered,
    ``ssStakeMarkPoolDistr = calculatePoolDistr snap``, old mark -> set, old set -> go.
    """
    ss0 = before.nes_es.es_snapshots  # type: ignore[attr-defined]
    ss = after.nes_es.es_snapshots  # type: ignore[attr-defined]
    want = _expected_snapshot(mark)
    assert ss.ss_stake_mark == MarkSnapShot(want, epoch, 0)
    assert ss.ss_stake_mark_pool_distr == calculate_pool_distr(want)
    assert ss.ss_stake_set == mk_set_snap_shot(ss0.ss_stake_mark, 0)
    assert ss.ss_stake_go == mk_go_snap_shot(ss0.ss_stake_set)
    assert ss.ss_fee == Coin(fee)


def test_pool_lifetime_snapshots_and_reap() -> None:
    reg = KEY_DEPOSIT
    nes0 = base_nes()
    assert nes0.nes_es.es_snapshots == empty_snap_shots()

    # Block 3 (slot 110, epoch 0 -> 1): "the first snapshot is created" (PL.hs:399-402).
    # Alice and Bob delegate (tx 2); Carl's MIR (110) is applied in NEWEPOCH before EPOCH.
    pre3 = _state(
        nes0,
        accounts={ALICE: account(0, ALICE_POOL, reg), BOB: account(0, ALICE_POOL, reg),
                  CARL: account(CARL_MIR, None, reg)},
        instant={ALICE: ALICE_EX2_BASE + ALICE_EX2_PTR, BOB: BOB_INIT},
        delegators=[ALICE, BOB], fees=FEE_TX1 + FEE_TX2,
    )  # fmt: skip
    st3, _ = boundary(pre3, 1)
    _check_rotation(pre3, st3, SNAP_EX3, FEE_TX1 + FEE_TX2, 1)
    s3 = st3.nes_es.es_snapshots.ss_stake_mark.ms_snap_shot.ss_stake_pools_snap_shot[ALICE_POOL]
    assert s3.spss_stake_ratio == Fraction(1)  # every active credential delegates to Alice
    assert s3.spss_self_delegated_owners == frozenset({kh(1)})
    assert s3.spss_self_delegated_owners_stake == Coin(ALICE_EX2_BASE + ALICE_EX2_PTR)

    # Block 5 (slot 220, epoch 1 -> 2): "nonempty pool distr" (PL.hs:550-555); Carl
    # delegated in tx 4 (fee 5).
    pre5 = _state(
        st3,
        accounts={ALICE: account(0, ALICE_POOL, reg), BOB: account(0, ALICE_POOL, reg),
                  CARL: account(CARL_MIR, ALICE_POOL, reg)},
        instant={ALICE: ALICE_EX4_BASE + ALICE_EX2_PTR, BOB: BOB_INIT},
        delegators=[ALICE, BOB, CARL], fees=FEE_TX4,
    )  # fmt: skip
    st5, _ = boundary(pre5, 2)
    _check_rotation(pre5, st5, SNAP_EX5, FEE_TX4, 2)
    # nesPd is the mark of the previous boundary (the example resets it before comparing)
    assert st5.nes_pd == calculate_pool_distr(_expected_snapshot(SNAP_EX3))

    # Block 7 (slot 310, epoch 2 -> 3): an empty block, the same stake, no fees (PL.hs:627-643).
    pre7 = _state(
        st5,
        accounts=dict(st5.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map),
        instant={ALICE: ALICE_EX4_BASE + ALICE_EX2_PTR, BOB: BOB_INIT},
        delegators=[ALICE, BOB, CARL], fees=0,
    )  # fmt: skip
    st7, _ = boundary(pre7, 3)
    _check_rotation(pre7, st7, SNAP_EX5, 0, 3)

    # Block 9 (slot 410, epoch 3 -> 4): the first non-trivial reward update is applied
    # before SNAP (PL.hs:779-794): Alice's and Bob's reward balances are in the mark.
    pre9 = _state(
        st7,
        accounts={ALICE: account(ALICE_RACNT8, ALICE_POOL, reg),
                  BOB: account(BOB_RACNT8, ALICE_POOL, reg),
                  CARL: account(CARL_MIR, ALICE_POOL, reg)},
        instant={ALICE: ALICE_EX4_BASE + ALICE_EX2_PTR, BOB: BOB_INIT},
        delegators=[ALICE, BOB, CARL], fees=0,
    )  # fmt: skip
    st9, _ = boundary(pre9, 4)
    _check_rotation(pre9, st9, SNAP_EX9, 0, 4)

    # Block 12 (slot 510, epoch 4 -> 5): Bob drained and deregistered (tx 10), Alice
    # moved her coins to a pointer address and staged her pool's retirement for epoch 5
    # (tx 11). The mark still has Alice's pool and delegations; then the pool is reaped
    # (PL.hs:1001-1014).
    deposited = 2 * reg + POOL_DEPOSIT
    pre12 = _state(
        st9,
        accounts={ALICE: account(ALICE_RACNT8, ALICE_POOL, reg),
                  CARL: account(CARL_MIR, ALICE_POOL, reg)},
        instant={ALICE: ALICE_EX2_PTR + ALICE_EX11_PTR},
        delegators=[ALICE, CARL], fees=FEE_TX10 + FEE_TX11,
        retiring={ALICE_POOL: ALICE_RETIRE_EPOCH}, deposited=deposited, treasury=17,
    )  # fmt: skip
    st12, _ = boundary(pre12, ALICE_RETIRE_EPOCH)
    _check_rotation(pre12, st12, SNAP_EX12, FEE_TX10 + FEE_TX11, ALICE_RETIRE_EPOCH)

    # reapPool aliceStakePoolParams (Combinators.hs): retiring, pool and VRF entry gone;
    # Alice's reward account is registered, so her balance gets the deposit; her pool's
    # delegations are cleared; the deposit pot drops by the pool deposit.
    ls = st12.nes_es.es_l_state
    ps = ls.ls_cert_state.pstate
    assert dict(ps.ps_retiring) == {} and dict(ps.ps_stake_pools) == {}
    assert dict(ps.ps_vrf_key_hashes) == {}
    acc = ls.ls_cert_state.dstate.ds_accounts.accounts_map
    assert acc[ALICE] == account(ALICE_RACNT8 + POOL_DEPOSIT, None, reg)
    assert acc[CARL] == account(CARL_MIR, None, reg)
    assert ls.ls_utxo_state.utxos_deposited == Coin(deposited - POOL_DEPOSIT)
    assert st12.nes_es.es_chain_account_state.cas_treasury == Coin(17)  # nothing unclaimed
