"""M7.4.14: ``Cardano.Ledger.Rewards`` -- ``Reward``, its non-structural ``Ord`` and CBOR.

Haskell: vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Rewards.hs
at cardano-ledger 8af7a3a9 (``Ord Reward`` :76-83, codecs :50-59 and :89-95).
"""

from __future__ import annotations

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.rewards import (
    Reward,
    RewardType,
    dec_reward,
    enc_reward,
    reward_ord,
    reward_set_from_list,
    reward_set_union,
)


def _kh(b: int) -> KeyHash:
    return KeyHash(bytes([b]) * 28)


LEAD_HI = Reward(RewardType.LEADER_REWARD, _kh(0x90), Coin(1))
MEM_LO = Reward(RewardType.MEMBER_REWARD, _kh(0x01), Coin(2))
MEM_HI = Reward(RewardType.MEMBER_REWARD, _kh(0x80), Coin(3))


def test_leader_rewards_sort_first_then_by_pool_and_the_amount_is_ignored() -> None:
    assert sorted([MEM_HI, LEAD_HI, MEM_LO], key=reward_ord) == [LEAD_HI, MEM_LO, MEM_HI]
    assert reward_ord(MEM_LO) == reward_ord(Reward(RewardType.MEMBER_REWARD, _kh(0x01), Coin(99)))
    assert MEM_LO != Reward(RewardType.MEMBER_REWARD, _kh(0x01), Coin(99))  # Eq is derived


def test_set_from_list_keeps_the_last_equal_element_and_union_is_left_biased() -> None:
    again = Reward(RewardType.MEMBER_REWARD, _kh(0x01), Coin(77))
    assert reward_set_from_list([MEM_LO, MEM_HI, again]) == (again, MEM_HI)
    assert reward_set_union((MEM_LO,), (again, LEAD_HI)) == (LEAD_HI, MEM_LO)


def _enc(r: Reward) -> bytes:
    e = Encoder(Version(9))
    enc_reward(e, r)
    return e.result()


def test_cbor_is_a_three_element_record() -> None:
    b = _enc(MEM_HI)
    assert b == bytes.fromhex("8300581c" + "80" * 28 + "03")
    assert decode_full(9, "Reward", dec_reward, b) == MEM_HI
    assert _enc(LEAD_HI)[1] == 0x01  # LeaderReward is word 1


def test_an_unknown_reward_type_is_invalid_key() -> None:
    b = bytes.fromhex("8302581c" + "80" * 28 + "03")
    with pytest.raises(DecoderError, match="not a valid key"):
        decode_full(9, "Reward", dec_reward, b)
