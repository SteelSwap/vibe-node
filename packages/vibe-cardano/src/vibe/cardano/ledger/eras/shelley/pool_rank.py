"""Pool-ranking data carried in the epoch state: ``NonMyopic`` and ``Likelihood``.

This module holds the types and their CBOR (m7.4.4), the likelihood computations
the reward update stores in ``NonMyopic`` (m7.4.14): ``leaderProbability``,
``likelihood``, ``applyDecay`` and ``Likelihood``'s ``Semigroup``/``Monoid``/``Eq``,
and the ranking only the ``GetNonMyopicMemberRewards`` query reads (m7.4.20):
``posteriorDistribution``, ``normalize``, ``percentile``, ``percentile'``,
``calcStakePoolDesirability``, ``getTopRankedPools``, ``nonMyopicStake`` and
``calcNonMyopicMemberReward`` (used by ``eras.shelley.api.wallet``).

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
``applyDecay`` :174-178, ``posteriorDistribution``/``normalize``/``percentile``/
``percentile'``/``reimannSum`` :180-218, ``NonMyopic`` :231-258,
``calcStakePoolDesirability`` :270-301, ``getTopRankedPools`` :316-340,
``nonMyopicStake`` :387-400, ``calcNonMyopicMemberReward`` :410-430).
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
from vibe.cardano.binary.encoder import Encoder, encode_map, encode_seq
from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.base_types import ActiveSlotCoeff, UnitInterval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state_codec import Interns, dec_coin, dec_key_hash, enc_coin

__all__ = [
    "SAMPLE_POSITIONS",
    "Histogram",
    "Likelihood",
    "NonMyopic",
    "PerformanceEstimate",
    "apply_decay",
    "calc_non_myopic_member_reward",
    "calc_stake_pool_desirability",
    "dec_non_myopic",
    "enc_non_myopic",
    "float32_from_rational",
    "get_top_ranked_pools",
    "leader_probability",
    "likelihood",
    "likelihood_append",
    "likelihood_eq",
    "likelihood_mempty",
    "non_myopic_stake",
    "normalize_histogram",
    "normalize_likelihood",
    "percentile",
    "percentile_",
    "posterior_distribution",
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


def enc_non_myopic(e: Encoder, n: NonMyopic) -> None:
    """``EncCBOR NonMyopic`` (PoolRank.hs:245-250)."""
    e.encode_list_len(2)
    encode_map(
        e,
        lambda e, k: e.encode_bytes(k),
        lambda e, xs: encode_seq(e, lambda e, x: e.encode_float(x), xs),
        n.likelihoods_nm,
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
    """``normalizeLikelihood`` (PoolRank.hs:121-124): subtract the minimum, in ``Float``.

    Empty stays empty: the ``fmap`` over an empty sequence never evaluates ``minimum``.
    """
    if not lk:
        return ()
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


# ---------------------------------------------------------------------------
# Query-side ranking (m7.4.20): read only by ``GetNonMyopicMemberRewards``
# ---------------------------------------------------------------------------

#: ``newtype PerformanceEstimate = PerformanceEstimate {unPerformanceEstimate :: Double}``
#: (PoolRank.hs:222-223); held as the ``float``.
PerformanceEstimate = float

#: ``newtype Histogram = Histogram {unHistogram :: StrictSeq LogWeight}`` (PoolRank.hs:98-99).
Histogram = tuple[float, ...]


def _to_log_weight(d: float) -> float:
    """``toLogWeight d = LogWeight (realToFrac $ log d)`` (PoolRank.hs:92-93)."""
    return _f32(math.log(d))


def _from_log_weight(lw: float) -> float:
    """``fromLogWeight (LogWeight l) = exp (realToFrac l)`` (PoolRank.hs:95-96)."""
    return math.exp(lw)


def _reimann_sum(width: float, heights: Sequence[float]) -> float:
    """``reimannSum width heights = sum $ fmap (width *) heights`` (PoolRank.hs:217-218).

    ``sum`` is ``foldMap' Sum``, a strict left fold from 0 (base-4.18), so the
    additions run in sequence order, as here.
    """
    total = 0.0
    for h in heights:
        total += width * h
    return total


def normalize_histogram(values: Histogram) -> Histogram:
    """``normalize`` (PoolRank.hs:186-193): shift so the maximum is 0, then by the log area.

    The shifts are ``Float`` subtractions; the area is a ``Double`` Riemann sum of the
    exponentials with width 0.01.

    An empty histogram stays empty: Haskell's result is an ``fmap`` over the (strict, but
    empty) sequence, so neither ``maximum`` nor the area is ever evaluated. ``percentile``
    of an empty likelihood is therefore 1, not an error.
    """
    if not values:
        return ()
    m = max(values)
    shifted = tuple(_f32(x - m) for x in values)
    log_area = _to_log_weight(_reimann_sum(0.01, [_from_log_weight(x) for x in shifted]))
    return tuple(_f32(x - log_area) for x in shifted)


def posterior_distribution(points: Histogram, likelihoods: Likelihood) -> Histogram:
    """``posteriorDistribution`` (PoolRank.hs:180-184): ``Float`` pointwise sum, normalized.

    ``StrictSeq.zipWith`` stops at the shorter sequence.
    """
    return normalize_histogram(
        tuple(_f32(a + b) for a, b in zip(points, likelihoods, strict=False))
    )


def percentile(p: float, prior: Histogram, likelihoods: Likelihood) -> PerformanceEstimate:
    """``percentile`` (PoolRank.hs:197-207): the first sample position whose CDF exceeds ``p``.

    The CDF is ``scanl (+) 0`` of the exponentials of the posterior (a ``Double`` running
    sum starting at 0), zipped with the 100 sample positions, so position ``i`` carries the
    sum of the first ``i`` weights (not scaled by the width, as in Haskell). ``1`` when no
    entry exceeds ``p``.
    """
    values = posterior_distribution(prior, likelihoods)
    cdf = [0.0]
    for w in values:
        cdf.append(cdf[-1] + _from_log_weight(w))
    for x, fx in zip(SAMPLE_POSITIONS, cdf, strict=False):
        if fx > p:
            return x
    return 1.0


def _log_beta(n: float, m: float, x: float) -> float:
    """``logBeta n m x = LogWeight . realToFrac $ (n - 1) * log x + (m - 1) * log (1 - x)``."""
    return _f32((n - 1.0) * math.log(x) + (m - 1.0) * math.log(1.0 - x))


#: The prior of ``percentile'``: ``normalize . Histogram $ logBeta 40 1 <$> samplePositions``
#: (PoolRank.hs:211-215).
_BETA_PRIOR: Histogram = normalize_histogram(
    tuple(_log_beta(40.0, 1.0, x) for x in SAMPLE_POSITIONS)
)


def percentile_(likelihoods: Likelihood) -> PerformanceEstimate:
    """``percentile' = percentile 0.5 h`` with the Beta(40, 1) prior (PoolRank.hs:209-215)."""
    return percentile(0.5, _BETA_PRIOR, likelihoods)


def calc_stake_pool_desirability(
    total_stake: Coin,
    a0: object,
    n_opt: int,
    r: Coin,
    pool_cost: Coin,
    pool_margin: UnitInterval,
    pledge: Coin,
    pe: PerformanceEstimate,
) -> float:
    """``calcStakePoolDesirability`` (PoolRank.hs:270-301): ``f~`` of the delegation spec §5.6.1.

    In ``Double``: ``fTilde = p * fromRational (r * (z0 + min s z0 * a0)) / fromRational (1 + a0)``
    with ``s = pledge % max 1 totalStake`` and ``z0 = 1 % nOpt`` (``n_opt`` is the
    ``NonZero Word16``'s value, so at least 1); 0 when ``fTilde <= cost``, else
    ``(fTilde - cost) * (1 - margin)``. ``fromRational`` and ``fromIntegral`` are correctly
    rounded, as ``float(Fraction)`` and ``float(int)`` are.
    """
    a = a0.unbound_rational()  # type: ignore[attr-defined]
    z0 = Fraction(1, n_opt)
    s = Fraction(pledge.un_coin, max(1, total_stake.un_coin))
    f_tilde_numer = pe * float(Fraction(r.un_coin) * (z0 + min(s, z0) * a))
    f_tilde_denom = float(1 + a)
    f_tilde = f_tilde_numer / f_tilde_denom
    cost = float(pool_cost.un_coin)
    margin = float(pool_margin.unbound_rational())
    if f_tilde <= cost:
        return 0.0
    return (f_tilde - cost) * (1.0 - margin)


def get_top_ranked_pools(
    r_pot: Coin,
    total_stake: Coin,
    pp: object,
    pools_with_performance: Mapping[KeyHash, tuple[PerformanceEstimate, object]],
) -> frozenset[KeyHash]:
    """``getTopRankedPools`` (PoolRank.hs:316-340): the ``nOpt`` most desirable pools.

    ``pp`` is a ``ConwayPParams`` (``ppA0L``, ``ppNOptL``). The rankings are built in
    ascending pool-id order (``Map.toList``) and sorted descending by desirability with a
    stable sort (``sortBy (flip compare `on` snd)``), so ties keep pool-id order; Python's
    ``sorted(..., reverse=True)`` is stable in the same way. ``take`` reads ``nOpt`` as is
    (0 gives no pools); the desirability reads it with ``nonZeroOr 1``.
    """
    n_opt = pp.cpp_n_opt  # type: ignore[attr-defined]
    a0 = pp.cpp_a0  # type: ignore[attr-defined]
    nz = n_opt if n_opt != 0 else 1
    rankings = [
        (
            pool_id,
            calc_stake_pool_desirability(
                total_stake, a0, nz, r_pot, spss.spss_cost, spss.spss_margin, spss.spss_pledge, ap
            ),
        )
        for pool_id, (ap, spss) in sorted(
            pools_with_performance.items(), key=lambda kv: bytes(kv[0])
        )
    ]
    ranked = sorted(rankings, key=lambda pr: pr[1], reverse=True)
    return frozenset(pool_id for pool_id, _ in ranked[:n_opt])


def non_myopic_stake(
    pp: object,
    s: Fraction,
    sigma: Fraction,
    t: Fraction,
    kh: KeyHash,
    top_pools: frozenset[KeyHash],
) -> Fraction:
    """``nonMyopicStake`` (PoolRank.hs:387-400): spec §5.6.2.

    ``max (sigma + t) z0`` for a top pool, else ``s + t``, with ``z0 = 1 % nOpt`` (0 read
    as 1).
    """
    n_opt = pp.cpp_n_opt  # type: ignore[attr-defined]
    z0 = Fraction(1, n_opt if n_opt != 0 else 1)
    if kh in top_pools:
        return max(sigma + t, z0)
    return s + t


def calc_non_myopic_member_reward(
    pp: object,
    r_pot: Coin,
    pool_id: KeyHash,
    cost: Coin,
    margin: UnitInterval,
    s: Fraction,
    sigma: Fraction,
    t: Fraction,
    top_pools: frozenset[KeyHash],
    pe: PerformanceEstimate,
) -> Coin:
    """``calcNonMyopicMemberReward`` (PoolRank.hs:410-430): spec §5.6.4 equation (3).

    ``f = maxPool pp rPot nm s`` (m7.4.14's exact ``maxPool``), ``fHat = floor (p *
    fromRational f)`` in ``Double``, then ``calcStakePoolMemberReward (Coin fHat) cost
    margin t nm``.
    """
    from vibe.cardano.ledger.core.state.snapshots import max_pool
    from vibe.cardano.ledger.eras.shelley.rewards import (
        RewardPParams,
        StakeShare,
        calc_stake_pool_member_reward,
    )

    nm = non_myopic_stake(pp, s, sigma, t, pool_id, top_pools)
    f = max_pool(RewardPParams.of_conway(pp), r_pot, nm, s)  # type: ignore[arg-type]
    f_hat = math.floor(pe * float(f.un_coin))
    return calc_stake_pool_member_reward(Coin(f_hat), cost, margin, StakeShare(t), StakeShare(nm))
