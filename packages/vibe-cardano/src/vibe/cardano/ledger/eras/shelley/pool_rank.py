"""Pool-ranking data carried in the epoch state: ``NonMyopic`` and ``Likelihood``.

This module holds the types and their CBOR (m7.4.4) and the likelihood computations
the reward update stores in ``NonMyopic`` (m7.4.14): ``leaderProbability``,
``likelihood``, ``applyDecay`` and ``Likelihood``'s ``Semigroup``/``Monoid``/``Eq``.
The ranking that only the ``GetNonMyopicMemberRewards`` query reads (``percentile``,
``calcStakePoolDesirability``, ``getTopRankedPools``, ``nonMyopicStake``,
``calcNonMyopicMemberReward``) is not ported yet (docs/specs/gaps/ledger.md).

**Floating point, as Haskell.** Unlike the reward formulas these are ``Double``
(``leaderProbability``, the log-likelihood) and ``Float`` (``LogWeight``) in Haskell, and
the ledger state stores the ``Float``s (``NonMyopic``, the reward update's
``rewLikelihoods``). A Python ``float`` is a ``Double``; a ``Float`` is held as the
``float`` it converts to exactly, and every ``Float`` result is rounded to single
precision (``_f32``, GHC's ``double2Float``: round to nearest, ties to even). For
``+``, ``-`` and ``*`` of two singles, rounding the double result once more is the
correctly rounded single result (53 >= 2 * 24 + 2 bits), so the emulation is exact.
``log`` and ``**`` are the C library's, as GHC's ``logDouble``/``powerDouble`` are.

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/PoolRank.hs
at cardano-ledger 8af7a3a9 (``LogWeight`` :88-89, ``Likelihood`` :101-124,
``leaderProbability`` :126-132, ``samplePositions`` :134-135, ``likelihood`` :137-172,
``applyDecay`` :174-178, ``NonMyopic`` :231-258).
"""

from __future__ import annotations

import math
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_record_named,
    decode_seq,
    decode_vmap,
)
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.base_types import ActiveSlotCoeff, UnitInterval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.state_codec import Interns, dec_coin, dec_key_hash, enc_coin

__all__ = [
    "SAMPLE_POSITIONS",
    "Likelihood",
    "NonMyopic",
    "apply_decay",
    "dec_non_myopic",
    "enc_non_myopic",
    "float32_from_rational",
    "leader_probability",
    "likelihood",
    "likelihood_append",
    "likelihood_eq",
    "likelihood_mempty",
    "normalize_likelihood",
]

#: ``newtype Likelihood = Likelihood {unLikelihood :: StrictSeq LogWeight}``: the
#: single-precision log weights at the 100 sample positions (PoolRank.hs:101-103).
Likelihood = tuple[float, ...]


@dataclass(frozen=True, slots=True)
class NonMyopic:
    """Per-pool performance likelihoods (``StrictSeq LogWeight``, single floats) and the reward pot.

    Encoded ``[likelihoods, reward_pot]``; a likelihood is a list of ``Float``s
    (``encodeFloat``, CBOR single precision).
    """

    likelihoods_nm: Mapping[KeyHash, Sequence[float]]
    reward_pot_nm: Coin


def dec_non_myopic(d: VersionedDecoder, ix: Interns) -> NonMyopic:
    """``DecShareCBOR NonMyopic`` (PoolRank.hs:252-258): a ``VMap`` then a ``Coin``."""

    def body(d: VersionedDecoder) -> NonMyopic:
        lk = decode_vmap(
            d,
            lambda d: dec_key_hash(d, ix),
            lambda d: tuple(decode_seq(d, lambda d: d.decode_float())),
        )
        return NonMyopic(lk, dec_coin(d))

    return decode_record_named(d, "NonMyopic", lambda _n: 2, body)


def enc_non_myopic(e: Enc, n: NonMyopic) -> None:
    """``EncCBOR NonMyopic`` (PoolRank.hs:245-250)."""
    e.list_len(2)
    e.map_(
        n.likelihoods_nm,
        lambda e, k: e.bytes_(k),
        lambda e, xs: e.seq(xs, lambda e, x: e.float32(x)),
    )
    enc_coin(e, n.reward_pot_nm)


# ---------------------------------------------------------------------------
# Likelihoods (m7.4.14)
# ---------------------------------------------------------------------------

_WORD64 = 1 << 64


def _f32(x: float) -> float:
    """``realToFrac :: Double -> Float`` (``double2Float``): round to the nearest single.

    A finite double beyond the single range becomes an infinity, as in C; Python's
    ``struct`` raises there instead, so that case is caught.
    """
    try:
        return struct.unpack("<f", struct.pack("<f", x))[0]
    except OverflowError:
        return math.copysign(math.inf, x)


def _f32_neighbours(v: float) -> tuple[float, float]:
    bits = struct.unpack("<I", struct.pack("<f", v))[0]
    if v == 0.0:
        tiny = struct.unpack("<f", struct.pack("<I", 1))[0]
        return -tiny, tiny
    down = struct.unpack("<f", struct.pack("<I", bits - 1))[0]
    up = struct.unpack("<f", struct.pack("<I", bits + 1))[0]
    return (down, up) if v > 0 else (up, down)


def float32_from_rational(q: Fraction) -> float:
    """``fromRational :: Rational -> Float``: the single nearest ``q``, ties to even.

    A ``Float`` literal such as ``decayFactor = 0.9`` is this (``fromRational (9 % 10)``).
    Rounding ``q`` to a double first could round twice, so the neighbours of that
    candidate are compared with ``q`` exactly.
    """
    c = _f32(float(q))
    if math.isinf(c):
        return c
    best = c
    for v in (*_f32_neighbours(c), c):
        dv, db = abs(Fraction(v) - q), abs(Fraction(best) - q)
        even = struct.unpack("<I", struct.pack("<f", v))[0] % 2 == 0
        if dv < db or (dv == db and even):
            best = v
    return best


#: ``samplePositions = (\x -> (x + 0.5) / 100.0) <$> [0.0 .. 99.0]`` (PoolRank.hs:134-135).
SAMPLE_POSITIONS: tuple[float, ...] = tuple((x + 0.5) / 100.0 for x in map(float, range(100)))


def leader_probability(asc: ActiveSlotCoeff, relative_stake: Fraction, d: UnitInterval) -> float:
    """``leaderProbability`` (PoolRank.hs:126-132), in ``Double``.

    ``(1 - (1 - asc) ** s) * (1 - d')``: the chance the pool may lead a given slot,
    with every ``Rational`` converted by ``realToFrac`` (correctly rounded, as
    ``float(Fraction)`` is).
    """
    d_ = float(d.unbound_rational())
    a = float(asc.val.unbound_rational())
    s = float(relative_stake)
    return (1.0 - (1.0 - a) ** s) * (1.0 - d_)


def likelihood(blocks: int, t: float, slots_per_epoch: int) -> Likelihood:
    """``likelihood`` (PoolRank.hs:137-172): ``n * log x + m * log (1 - t * x)`` per sample.

    ``n`` is the blocks made and ``m`` the other slots of the epoch
    (``unEpochSize slotsPerEpoch - fromIntegral blocks``, a ``Word64`` subtraction);
    each sample is rounded to a ``Float``.
    """
    n = float(blocks)
    m = float((slots_per_epoch - blocks) % _WORD64)
    return tuple(_f32(n * math.log(x) + m * math.log(1.0 - t * x)) for x in SAMPLE_POSITIONS)


def apply_decay(decay: float, lk: Likelihood) -> Likelihood:
    """``applyDecay`` (PoolRank.hs:174-178): every log weight times ``decay``, in ``Float``."""
    return tuple(_f32(decay * f) for f in lk)


def normalize_likelihood(lk: Likelihood) -> Likelihood:
    """``normalizeLikelihood`` (PoolRank.hs:121-124): subtract the minimum, in ``Float``."""
    m = min(lk)
    return tuple(_f32(x - m) for x in lk)


def likelihood_append(x: Likelihood, y: Likelihood) -> Likelihood:
    """``Likelihood x <> Likelihood y`` (PoolRank.hs:110-112): pointwise sum, normalized.

    ``StrictSeq.zipWith`` stops at the shorter sequence.
    """
    return normalize_likelihood(tuple(_f32(a + b) for a, b in zip(x, y, strict=False)))


def likelihood_mempty() -> Likelihood:
    """``mempty`` (PoolRank.hs:114-115): one ``LogWeight 0`` per sample position."""
    return (0.0,) * len(SAMPLE_POSITIONS)


def likelihood_eq(x: Likelihood, y: Likelihood) -> bool:
    """``Eq Likelihood`` (PoolRank.hs:107-108): equal once both are normalized."""
    return normalize_likelihood(x) == normalize_likelihood(y)
