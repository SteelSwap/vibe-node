"""``Cardano.Ledger.Rewards``: the reward record a stake credential receives (M7.4.14).

A reward is a member reward (a credential delegated to a pool) or a leader reward (the
pool's reward account), with the pool it came from and its amount. The reward update
holds them as ``Map (Credential Staking) (Set Reward)``.

**Ord is not structural.** Haskell's ``Ord Reward`` (Rewards.hs:76-83) ignores the
amount: leader rewards sort before member rewards, then by pool id. ``Eq`` is derived
(amount included), but a ``Set Reward`` is built with ``Ord``, so two rewards of the
same type from the same pool are one set element. ``RewardSet`` is that set: a tuple
in ascending ``Ord`` order with at most one element per ``(type, pool)``, built with
``Data.Set``'s replacement rules (:func:`reward_set_from_list`, :func:`reward_set_union`).
The pre-Allegra filter takes its minimum (``Set.deleteFindMin``, Shelley
``filterRewards``), which is why the order matters.

Haskell: Cardano.Ledger.Rewards
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Rewards.hs at
cardano-ledger 8af7a3a9: ``RewardType`` :41-59, ``Reward`` :68-95).
"""

from __future__ import annotations

import enum
from collections.abc import Iterable
from dataclasses import dataclass

from vibe.cardano.binary.coders import invalid_key
from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_collection,
    decode_rec_d,
    decode_set,
    decode_set_like_enforce_no_duplicates,
)
from vibe.cardano.binary.encoder import Encoder, encode_set
from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.coin import Coin

__all__ = [
    "Reward",
    "RewardSet",
    "RewardType",
    "dec_reward",
    "dec_reward_set",
    "dec_reward_type",
    "enc_reward",
    "enc_reward_set",
    "enc_reward_type",
    "reward_ord",
    "reward_set_from_list",
    "reward_set_union",
]


class RewardType(enum.IntEnum):
    """``data RewardType = MemberReward | LeaderReward`` (Rewards.hs:41-42).

    The value is the CBOR word (``encodeWord 0`` / ``encodeWord 1``, :50-52).
    """

    MEMBER_REWARD = 0
    LEADER_REWARD = 1


@dataclass(frozen=True, slots=True)
class Reward:
    """``Reward {rewardType, rewardPool, rewardAmount}`` (Rewards.hs:68-73).

    ``==`` is Haskell's derived ``Eq`` (all three fields). Order with
    :func:`reward_ord`, never with ``<``: Haskell's ``Ord`` is not structural.
    """

    reward_type: RewardType
    reward_pool: KeyHash
    reward_amount: Coin


def reward_ord(r: Reward) -> tuple[int, bytes]:
    """The sort key of Haskell's ``Ord Reward`` (Rewards.hs:80-83).

    ``compare Member Leader = GT``, ``compare Leader Member = LT``, otherwise compare
    the pools; the amount is never compared. Pool ids compare as bytes (``KeyHash``
    ``Ord``, see ``BlocksMade``).
    """
    return (0 if r.reward_type is RewardType.LEADER_REWARD else 1, r.reward_pool)


#: ``Set Reward``: ascending :func:`reward_ord`, one element per key.
RewardSet = tuple[Reward, ...]


def reward_set_from_list(rs: Iterable[Reward]) -> RewardSet:
    """``Set.fromList``: a later element replaces an earlier one with an equal key.

    ``fromList`` folds ``insert``, and ``insert`` replaces an element equal under
    ``Ord`` with the new one (containers ``Data.Set.Internal.insert``).
    """
    by_key: dict[tuple[int, bytes], Reward] = {}
    for r in rs:
        by_key[reward_ord(r)] = r
    return tuple(by_key[k] for k in sorted(by_key))


def reward_set_union(left: RewardSet, right: RewardSet) -> RewardSet:
    """``Set.union``: left-biased, an element of ``left`` wins over an equal one of ``right``."""
    by_key = {reward_ord(r): r for r in right}
    by_key.update((reward_ord(r), r) for r in left)
    return tuple(by_key[k] for k in sorted(by_key))


def enc_reward_type(e: Encoder, t: RewardType) -> None:
    """``EncCBOR RewardType``: ``encodeWord 0`` / ``encodeWord 1`` (Rewards.hs:50-52)."""
    e.encode_word(int(t))


def dec_reward_type(d: VersionedDecoder) -> RewardType:
    """``DecCBOR RewardType``: ``decodeWord``, any other word is ``invalidKey`` (:54-59)."""
    w = d.decode_word()
    if w == 0:
        return RewardType.MEMBER_REWARD
    if w == 1:
        return RewardType.LEADER_REWARD
    invalid_key(w, "RewardType")


def enc_reward(e: Encoder, r: Reward) -> None:
    """``encode $ Rec Reward !> To rt !> To pool !> To c``: a 3-element list (:89-91)."""
    e.encode_list_len(3)
    enc_reward_type(e, r.reward_type)
    e.encode_bytes(r.reward_pool)
    e.encode_integer(r.reward_amount.un_coin)


def dec_reward(d: VersionedDecoder) -> Reward:
    """``decode $ RecD Reward <! From <! From <! From`` (:93-95)."""

    def body(d: VersionedDecoder) -> Reward:
        t = dec_reward_type(d)
        pool = KeyHash(d.decode_fixed_sized(28))
        return Reward(t, pool, Coin(d.decode_word64()))

    return decode_rec_d(d, 3, body)


def enc_reward_set(e: Encoder, rs: RewardSet) -> None:
    """``EncCBOR (Set Reward)``: ``encodeSet`` in ascending :func:`reward_ord`.

    Tag 258 from version 9 (``encode_set``, Encoder.hs ``encodeSet``).
    """
    encode_set(e, enc_reward, rs, key=reward_ord)


def _finalize_reward_set(items: list[Reward]) -> tuple[int, RewardSet]:
    s = reward_set_from_list(items)
    return len(s), s


def dec_reward_set(d: VersionedDecoder) -> RewardSet:
    """``DecCBOR (Set Reward)``: ``decodeSet`` under Haskell's ``Ord Reward``.

    Two rewards of the same type from the same pool are equal elements whatever
    their amounts (:func:`reward_ord`), so the generic ``decode_set``, which
    compares whole values, would keep both. Per version, as ``decodeSet``
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/
    Decoding/Decoder.hs:942-965):

    * ``>= 9``: optional tag 258; an equal pair fails "Final number of elements";
    * ``2 .. 8``: ``Set.fromList``, the later of an equal pair wins;
    * ``< 2``: tag 258, strictly ascending in ``Ord Reward``.
    """
    v = d.version
    if v >= 9:
        return decode_set_like_enforce_no_duplicates(d, dec_reward, _finalize_reward_set)
    if v >= 2:
        return reward_set_from_list(
            decode_collection(d, lambda d: d.decode_list_len_or_indef(), dec_reward)
        )
    return tuple(sorted(decode_set(d, dec_reward, key=reward_ord), key=reward_ord))
