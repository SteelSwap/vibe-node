"""Instant stake: the Haskell ``InstantStakeIncludesRewards`` property, transcribed.

Haskell: vendor/cardano-ledger/eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/UnitTests/InstantStakeTest.hs
(``instantStakeIncludesRewards``). Five accounts are registered and delegated, four of
them get UTxO entries; tom's outputs carry no staking reference, mary has none. The
active stake resolved from the instant stake must be each account's balance plus the
stake of its base-address outputs, with zero entries dropped. Haskell draws the coins
with QuickCheck; here Hypothesis draws them (zero allowed, as in Haskell).

The Haskell test runs ``snapShotFromInstantStake``, whose active stake is
``resolveInstantStake`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:619-631);
that is what this checks for ``ConwayInstantStake``.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import KeyHashObj, ScriptHashObj
from vibe.cardano.ledger.core.keys import KeyHash, ScriptHash
from vibe.cardano.ledger.core.state.account import add_to_balance_accounts
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.tx_in import TxIn
from vibe.cardano.ledger.core.tx_out import mk_tx_out
from vibe.cardano.ledger.eras.conway.state import (
    ConwayAccounts,
    ConwayAccountState,
    ConwayInstantStake,
)

_WORD = st.integers(min_value=0, max_value=2**40)


def _h(n: int) -> bytes:
    return bytes([n]) * 28


@settings(max_examples=50, deadline=None, derandomize=True)
@given(
    balances=st.lists(_WORD, min_size=5, max_size=5),
    coins=st.lists(_WORD, min_size=5, max_size=5),
)
def test_instant_stake_includes_rewards(balances: list[int], coins: list[int]) -> None:
    pool1, pool2 = KeyHash(_h(0xA1)), KeyHash(_h(0xA2))
    tom, john, ann, ron = (KeyHashObj(KeyHash(_h(i))) for i in (1, 2, 3, 4))
    mary = ScriptHashObj(ScriptHash(_h(5)))
    delegations = {tom: pool1, john: pool2, ann: pool2, ron: pool1, mary: pool2}
    accounts = ConwayAccounts(
        {
            c: ConwayAccountState(CompactCoin(0), CompactCoin(2), p, None)
            for c, p in delegations.items()
        }
    )
    tom_b, john_b, ann_b, ron_b, mary_b = balances
    accounts = add_to_balance_accounts(
        {c: CompactCoin(b) for c, b in zip(delegations, balances, strict=True)}, accounts
    )

    def base_addr(pay: int, stake: KeyHashObj) -> bytes:
        return bytes([0x00]) + _h(pay) + stake.key_hash  # key payment, key staking

    enterprise = bytes([0x60]) + _h(0x10)  # tom: StakeRefNull
    tom_c1, tom_c2, john_c, ann_c, ron_c = coins
    outs = [
        (enterprise, tom_c1),
        (enterprise, tom_c2),
        (base_addr(0x13, ann), ann_c),
        (base_addr(0x14, ron), ron_c),
        (base_addr(0x12, john), john_c),
    ]
    utxo = UTxO(
        {TxIn(bytes([i]) * 32, 0): mk_tx_out(a, c) for i, (a, c) in enumerate(outs)}  # type: ignore[arg-type]
    )
    empty = ConwayInstantStake({})
    stake = empty.add_instant_stake(utxo)
    assert dict(empty.instant_stake_credentials) == {}  # the pure update left it alone
    active = stake.resolve_instant_stake(accounts)
    computed = {
        c: s.swd_stake.un_non_zero.un_compact_coin for c, s in active.un_active_stake.items()
    }
    expected = {
        c: v
        for c, v in [
            (ann, ann_b + ann_c),
            (ron, ron_b + ron_c),
            (john, john_b + john_c),
            (tom, tom_b),
            (mary, mary_b),
        ]
        if v != 0
    }
    assert computed == expected
    # Spending every output again leaves no instant stake (keepOrDeleteCompact drops zeros).
    assert dict(stake.delete_instant_stake(utxo).instant_stake_credentials) == {}
