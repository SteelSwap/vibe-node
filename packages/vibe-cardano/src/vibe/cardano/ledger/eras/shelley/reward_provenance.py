"""The reward calculation's provenance: ``Cardano.Ledger.Shelley.RewardProvenance`` (m7.8.13b).

``RewardProvenance`` is the result of the ``GetRewardProvenance`` state query
(``encodeShelleyResult``: ``LC.toEraCBOR @era``). This module holds the three
records and their ``EncCBOR``/``DecCBOR``; computing a provenance
(``getRewardProvenance``) is the LSQ answer's, not this module's.

Every codec is the ``Coders`` record form: ``Rec C !> To f1 ... !> To fn`` is a
definite array of ``n`` fields (``encodeListLen n``), ``RecD C <! From ...`` its
decoder (``decodeRecordNamed "RecD" (const n)``, so a definite array of exactly
``n`` fields). The field codecs are the ``EncCBOR``/``DecCBOR`` instances of
cardano-ledger-binary at the enclosing version: ``Natural`` and ``Integer`` are
``encodeInteger`` (``decodeNatural``/``decodeInteger``), ``Rational`` is ``[n, d]``
(tag 30 from version 9), ``Word64`` ``encodeWord64``, ``Double`` ``encodeDouble``
(always 8 bytes), ``Coin`` ``encodeInteger``/``decodeWord64``, ``Map`` ascending keys.

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/RewardProvenance.hs
at cardano-ledger 8af7a3a9 (``RewardProvenancePool`` :31-57, ``Desirability``
:74-78, ``RewardProvenance`` :96-137, the codecs :236-313); the primitive
instances in libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/EncCBOR.hs:145-191.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction

from vibe.cardano.binary.decoder import VersionedDecoder, decode_map, decode_rational, decode_rec_d
from vibe.cardano.binary.encoder import Encoder, encode_map, encode_rational
from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.base_types import BlocksMade
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.stake_pool import StakePoolParams
from vibe.cardano.ledger.core.state_codec import (
    dec_blocks_made,
    dec_coin,
    dec_key_hash,
    dec_stake_pool_params,
    enc_blocks_made,
    enc_bytes,
    enc_coin,
    enc_stake_pool_params,
)
from vibe.cardano.ledger.eras.shelley.api.wallet import enc_double

__all__ = [
    "Desirability",
    "RewardProvenance",
    "RewardProvenancePool",
    "dec_desirability",
    "dec_reward_provenance",
    "dec_reward_provenance_pool",
    "enc_desirability",
    "enc_reward_provenance",
    "enc_reward_provenance_pool",
]

D = VersionedDecoder


@dataclass(frozen=True, slots=True)
class RewardProvenancePool:
    """``data RewardProvenancePool`` (RewardProvenance.hs:31-57), fields in Haskell's order."""

    pool_blocks_p: int  # Natural
    sigma_p: Fraction
    sigma_a_p: Fraction
    owner_stake_p: Coin
    stake_pool_params_p: StakePoolParams
    pledge_ratio_p: Fraction
    max_p_p: Coin
    app_perf_p: Fraction
    pool_r_p: Coin
    l_reward_p: Coin


@dataclass(frozen=True, slots=True)
class Desirability:
    """``data Desirability`` (RewardProvenance.hs:74-78): two Haskell ``Double``s."""

    desirability_score: float
    hit_rate_estimate: float


@dataclass(frozen=True, slots=True)
class RewardProvenance:
    """``data RewardProvenance`` (RewardProvenance.hs:96-137), fields in Haskell's order."""

    spe: int  # Word64
    blocks: BlocksMade
    max_ll: Coin
    delta_r1: Coin
    delta_r2: Coin
    r: Coin
    total_stake: Coin
    blocks_count: int  # Integer
    d: Fraction
    exp_blocks: int  # Integer
    eta: Fraction
    r_pot: Coin
    delta_t1: Coin
    active_stake: Coin
    pools: Mapping[KeyHash, RewardProvenancePool]
    desirabilities: Mapping[KeyHash, Desirability]


def _natural(x: int) -> int:
    if x < 0:
        raise ValueError(f"{x} is not a Natural")
    return x


def enc_desirability(e: Encoder, x: Desirability) -> None:
    """``EncCBOR Desirability``: ``Rec Desirability !> To p1 !> To p2`` (RewardProvenance.hs:236-238)."""
    e.encode_list_len(2)
    enc_double(e, x.desirability_score)
    enc_double(e, x.hit_rate_estimate)


def dec_desirability(d: D) -> Desirability:
    """``DecCBOR Desirability``: ``RecD Desirability <! From <! From`` (RewardProvenance.hs:240-241)."""
    return decode_rec_d(d, 2, lambda d: Desirability(d.decode_double(), d.decode_double()))


def enc_reward_provenance_pool(e: Encoder, p: RewardProvenancePool) -> None:
    """``EncCBOR RewardProvenancePool``: ten ``To`` fields (RewardProvenance.hs:243-256)."""
    e.encode_list_len(10)
    e.encode_integer(_natural(p.pool_blocks_p))
    encode_rational(e, p.sigma_p)
    encode_rational(e, p.sigma_a_p)
    enc_coin(e, p.owner_stake_p)
    enc_stake_pool_params(e, p.stake_pool_params_p)
    encode_rational(e, p.pledge_ratio_p)
    enc_coin(e, p.max_p_p)
    encode_rational(e, p.app_perf_p)
    enc_coin(e, p.pool_r_p)
    enc_coin(e, p.l_reward_p)


def dec_reward_provenance_pool(d: D) -> RewardProvenancePool:
    """``DecCBOR RewardProvenancePool``: ``RecD`` of ten ``From`` fields (RewardProvenance.hs:258-271)."""

    def body(d: D) -> RewardProvenancePool:
        return RewardProvenancePool(
            d.decode_natural(),
            decode_rational(d),
            decode_rational(d),
            dec_coin(d),
            dec_stake_pool_params(d),
            decode_rational(d),
            dec_coin(d),
            decode_rational(d),
            dec_coin(d),
            dec_coin(d),
        )

    return decode_rec_d(d, 10, body)


def enc_reward_provenance(e: Encoder, p: RewardProvenance) -> None:
    """``EncCBOR RewardProvenance``: sixteen ``To`` fields (RewardProvenance.hs:273-292)."""
    e.encode_list_len(16)
    e.encode_word(p.spe)
    enc_blocks_made(e, p.blocks)
    for c in (p.max_ll, p.delta_r1, p.delta_r2, p.r, p.total_stake):
        enc_coin(e, c)
    e.encode_integer(p.blocks_count)
    encode_rational(e, p.d)
    e.encode_integer(p.exp_blocks)
    encode_rational(e, p.eta)
    for c in (p.r_pot, p.delta_t1, p.active_stake):
        enc_coin(e, c)
    encode_map(e, enc_bytes, enc_reward_provenance_pool, p.pools)
    encode_map(e, enc_bytes, enc_desirability, p.desirabilities)


def dec_reward_provenance(d: D) -> RewardProvenance:
    """``DecCBOR RewardProvenance``: ``RecD`` of sixteen ``From`` fields (RewardProvenance.hs:294-313)."""

    def body(d: D) -> RewardProvenance:
        spe = d.decode_word64()
        blocks = dec_blocks_made(d)
        max_ll, delta_r1, delta_r2, r, total = (dec_coin(d) for _ in range(5))
        blocks_count = d.decode_integer()
        dd = decode_rational(d)
        exp_blocks = d.decode_integer()
        eta = decode_rational(d)
        r_pot, delta_t1, active = (dec_coin(d) for _ in range(3))
        pools = decode_map(d, dec_key_hash, dec_reward_provenance_pool)
        desirabilities = decode_map(d, dec_key_hash, dec_desirability)
        return RewardProvenance(
            spe,
            blocks,
            max_ll,
            delta_r1,
            delta_r2,
            r,
            total,
            blocks_count,
            dd,
            exp_blocks,
            eta,
            r_pot,
            delta_t1,
            active,
            pools,
            desirabilities,
        )

    return decode_rec_d(d, 16, body)
