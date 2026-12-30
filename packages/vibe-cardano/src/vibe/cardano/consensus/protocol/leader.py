"""The Praos leader check: ``checkIsLeader`` and ``checkLeaderNatValue``, exactly.

It mirrors (paths at the cardano-node 11.2.4 pins: ouroboros-consensus 5.5.0.0,
cardano-protocol 0.2.0.3, cardano-ledger-core 1.23.0.0, non-integral 1.0.0.0):

* ``checkIsLeader`` and ``meetsLeaderThreshold`` from
  ``Ouroboros.Consensus.Protocol.Praos`` (``P`` =
  vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs);
* ``BoundedNatural``, ``checkLeaderValue`` and ``checkLeaderNatValue`` from
  ``Cardano.Protocol.TPraos.BlockHeader`` (``BH`` =
  vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs);
* ``mkInputVRF`` and ``vrfLeaderValue`` from ``Cardano.Protocol.Praos.VRF``
  (``VRF`` = vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/VRF.hs);
* ``taylorExpCmp`` and ``CompareResult`` from ``Cardano.Ledger.NonIntegral`` (``NI`` =
  vendor/cardano-ledger/libs/non-integral/src/Cardano/Ledger/NonIntegral.hs);
* ``FixedPoint`` (``Digits34``) from ``Cardano.Ledger.BaseTypes`` (``BT`` =
  vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:266-276),
  with ``Data.Fixed``'s arithmetic for ``Fixed E34`` (base 4.18).

Plan §2.3 #11: ``ActiveSlotCoeff`` (with ``activeSlotLog``) is owned by m7.4.1
(``ledger.core.base_types``); this module owns only ``FixedPoint``,
``taylorExpCmp`` and the leader check. All arithmetic is exact (``Fraction``
and ``FixedPoint``), never ``float`` or ``Decimal``.

Verified against Haskell (tests/consensus/protocol/test_leader.py): the
frozen ``leader_value`` and ``check_is_leader`` tables answered by the 11.2.4
ledger oracle (infra/ledger-oracle ``LedgerOracle.Leader``), which runs
``checkLeaderNatValue`` and ``checkIsLeader`` themselves.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from fractions import Fraction

from vibe.cardano.consensus.protocol.praos import (
    PraosConfig,
    PraosIsLeader,
    PraosLedgerView,
    TickedPraosState,
)
from vibe.cardano.consensus.protocol.praos_common import PraosCanBeLeader
from vibe.cardano.core_types import KeyHash
from vibe.cardano.crypto.vrf import (
    CertifiedVRF,
    vrf_leader_value,
    vrf_output_to_nat,
    vrf_proof_to_hash,
    vrf_prove,
)
from vibe.cardano.ledger.core.base_types import ActiveSlotCoeff, Nonce, PositiveUnitInterval
from vibe.cardano.ledger.core.keys import hash_key

__haskell_api__ = "Cardano.Protocol.TPraos.BlockHeader"

__all__ = [
    "ABOVE",
    "BELOW",
    "FP_PRECISION",
    "BoundedNatural",
    "CompareResult",
    "FixedPoint",
    "MaxReached",
    "assert_bounded_natural",
    "check_is_leader",
    "check_leader_nat_value",
    "check_leader_value",
    "meets_leader_threshold",
    "mk_input_vrf",
    "taylor_exp_cmp",
]


# ---------------------------------------------------------------------------
# FixedPoint (Digits34)
# ---------------------------------------------------------------------------

FP_PRECISION = 10**34
"""The resolution of ``Digits34``: ``FixedPoint`` values are integers scaled by 10^34.

Haskell: ``data E34``, ``instance HasResolution E34`` (BT:266-271);
``fpPrecision = 10 ^ 34`` (BT:275-276).
"""


@dataclass(frozen=True, slots=True, order=True)
class FixedPoint:
    """A ``Data.Fixed`` number with 34 decimal digits: the value is ``raw / 10^34``.

    The operators are ``Data.Fixed``'s for ``Fixed E34`` (base 4.18,
    ``Data/Fixed.hs``): ``MkFixed a * MkFixed b = MkFixed (div (a * b) res)``,
    ``MkFixed a / MkFixed b = MkFixed (div (a * res) b)``,
    ``fromRational r = MkFixed (floor (r * res))`` and
    ``fromInteger i = MkFixed (i * res)``. ``div`` and ``floor`` round toward
    negative infinity, which is what Python's ``//`` does. ``+``, ``-``,
    ``negate`` and ``abs`` act on ``raw``.

    Haskell: ``type FixedPoint = Digits34``, ``type Digits34 = FP.Fixed E34`` (BT:271-273).
    """

    raw: int

    @classmethod
    def from_integer(cls, i: int) -> FixedPoint:
        """``fromInteger`` / ``fromIntegral``: exact.

        The leader check's use is ``recip_q`` in ``checkLeaderNatValue`` (BH:400-403).
        """
        return cls(i * FP_PRECISION)

    @classmethod
    def from_rational(cls, r: Fraction) -> FixedPoint:
        """``fromRational``: ``floor (r * 10^34)``.

        The leader check's uses are ``recip_q`` and ``x`` in ``checkLeaderNatValue``
        (BH:400-404).
        """
        return cls((r.numerator * FP_PRECISION) // r.denominator)

    def __add__(self, other: FixedPoint) -> FixedPoint:
        return FixedPoint(self.raw + other.raw)

    def __sub__(self, other: FixedPoint) -> FixedPoint:
        return FixedPoint(self.raw - other.raw)

    def __mul__(self, other: FixedPoint) -> FixedPoint:
        return FixedPoint((self.raw * other.raw) // FP_PRECISION)

    def __truediv__(self, other: FixedPoint) -> FixedPoint:
        if other.raw == 0:
            raise ZeroDivisionError("FixedPoint division by zero")
        return FixedPoint((self.raw * FP_PRECISION) // other.raw)

    def __neg__(self) -> FixedPoint:
        return FixedPoint(-self.raw)

    def __abs__(self) -> FixedPoint:
        return FixedPoint(abs(self.raw))


@dataclass(frozen=True, slots=True)
class BELOW:
    """The Taylor sum is certainly below the threshold.

    Haskell: constructor ``BELOW a Int`` of ``CompareResult`` (NI:12-16).
    """

    approximation: FixedPoint
    iterations: int


@dataclass(frozen=True, slots=True)
class ABOVE:
    """The Taylor sum is certainly at or above the threshold.

    Haskell: constructor ``ABOVE a Int`` of ``CompareResult`` (NI:12-16).
    """

    approximation: FixedPoint
    iterations: int


@dataclass(frozen=True, slots=True)
class MaxReached:
    """No decision within the iteration bound (1000).

    Haskell: constructor ``MaxReached Int`` of ``CompareResult`` (NI:12-16).
    """

    iterations: int


type CompareResult = BELOW | ABOVE | MaxReached
"""Haskell: ``data CompareResult a`` (NI:12-16)."""

_TAYLOR_MAX_N = 1000
"""``go 1000 0 x 1 1``: the iteration bound of ``taylorExpCmp`` (NI:199)."""


def taylor_exp_cmp(bound_x: FixedPoint, cmp: FixedPoint, x: FixedPoint) -> CompareResult:
    """Compare ``exp(x)`` with ``cmp`` by its Taylor series, stopping once the error bound decides.

    A line-by-line port of the ``go`` loop, guards in Haskell's order::

        go maxN n err acc divisor
          | maxN == n                 = MaxReached n
          | cmp >= acc' + errorTerm   = ABOVE acc' (n + 1)
          | cmp <  acc' - errorTerm   = BELOW acc' (n + 1)
          | otherwise                 = go maxN (n + 1) err' acc' divisor'
          where errorTerm = abs (err' * boundX); divisor' = divisor + 1
                err' = (err * x) / divisor'; acc' = acc + err

    The loop runs on the raw integers; every operation is the
    :class:`FixedPoint` one (``*`` then ``/``, each flooring).

    Haskell: ``taylorExpCmp`` (NI:196-209), at ``a = FixedPoint``.
    """
    res = FP_PRECISION
    bx, c, xr = bound_x.raw, cmp.raw, x.raw
    n, err, acc, divisor = 0, xr, res, res
    while True:
        if n == _TAYLOR_MAX_N:
            return MaxReached(n)
        acc_next = acc + err
        divisor_next = divisor + res
        err_next = ((err * xr) // res * res) // divisor_next
        error_term = abs((err_next * bx) // res)
        if c >= acc_next + error_term:
            return ABOVE(FixedPoint(acc_next), n + 1)
        if c < acc_next - error_term:
            return BELOW(FixedPoint(acc_next), n + 1)
        n, err, acc, divisor = n + 1, err_next, acc_next, divisor_next


# ---------------------------------------------------------------------------
# Leader value
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BoundedNatural:
    """A natural number with its upper bound (``bv_value <= bv_max_value``).

    Build it with :func:`assert_bounded_natural`.

    Haskell: ``data BoundedNatural = UnsafeBoundedNatural {bvMaxValue, bvValue}`` (BH:316-319).
    """

    bv_max_value: int
    bv_value: int


def assert_bounded_natural(max_val: int, val: int) -> BoundedNatural:
    """Build a ``BoundedNatural``; an out-of-range value is a programming error.

    Haskell: ``assertBoundedNatural`` (BH:323-332), which calls ``error``.

    Raises:
        ValueError: ``val > max_val`` (Haskell's ``error``), or a negative
            argument (impossible for Haskell's ``Natural``).
    """
    if val < 0 or max_val < 0:
        raise ValueError(f"BoundedNatural takes naturals, got {val} and {max_val}")
    if val > max_val:
        raise ValueError(f"{val} is greater than max value {max_val}")
    return BoundedNatural(max_val, val)


def check_leader_value(cert_vrf_output: bytes, sigma: Fraction, f: ActiveSlotCoeff) -> bool:
    """``checkLeaderNatValue`` on the VRF output read as a natural below ``2^(8 * size)``.

    Haskell: ``checkLeaderValue`` (BH:341-352): ``certNatMax = 2 ^ (8 *
    sizeOutputVRF certVRF)`` and ``getOutputVRFNatural`` (big-endian).
    """
    cert_nat_max = 2 ** (8 * len(cert_vrf_output))
    return check_leader_nat_value(
        assert_bounded_natural(cert_nat_max, vrf_output_to_nat(cert_vrf_output)), sigma, f
    )


_TAYLOR_BOUND = FixedPoint.from_integer(3)
"""``taylorExpCmp 3``: the error bound of the leader check (``checkLeaderNatValue``, BH:384-396)."""


def check_leader_nat_value(bn: BoundedNatural, sigma: Fraction, f: ActiveSlotCoeff) -> bool:
    """Is ``bn`` below the leader threshold for relative stake ``sigma``?

    ``p < 1 - (1 - f)^sigma`` with ``p = certNat / certNatMax``, decided as
    ``1/q < exp(-sigma * c)`` with ``q = 1 - p`` and ``c = ln (1 - f)``:

    * ``activeSlotVal f == maxBound`` (f = 1) always succeeds: ``ln 0`` is
      undefined and Haskell lets every VRF value lead;
    * otherwise ``taylorExpCmp 3 recip_q x`` with ``c = activeSlotLog f``,
      ``recip_q = fromRational (certNatMax % (certNatMax - certNat))`` (or
      ``fromIntegral certNatMax`` when the difference is 0) and
      ``x = -(fromRational sigma * c)`` (Haskell's unary minus binds looser
      than ``*``), all in ``FixedPoint``. ``BELOW`` leads; ``ABOVE`` and
      ``MaxReached`` do not.

    ``activeSlotLog f = fromIntegral (unActiveSlotLog f) / fpPrecision``
    (BT:761-762) is exactly the raw integer ``f.log`` as a ``FixedPoint``.

    Haskell: ``checkLeaderNatValue`` (BH:377-406).
    """
    if f.val == PositiveUnitInterval.max_bound():
        return True
    c = FixedPoint(f.log)
    cert_nat_max = bn.bv_max_value
    cert_nat = bn.bv_value
    d = cert_nat_max - cert_nat
    if d != 0:
        recip_q = FixedPoint.from_rational(Fraction(cert_nat_max, d))
    else:
        recip_q = FixedPoint.from_integer(cert_nat_max)
    x = -(FixedPoint.from_rational(sigma) * c)
    return isinstance(taylor_exp_cmp(_TAYLOR_BOUND, recip_q, x), BELOW)


def mk_input_vrf(slot: int, epoch_nonce: Nonce) -> bytes:
    """The VRF input: Blake2b-256 of ``word64BE slot`` followed by the nonce's 32 bytes
    (nothing for ``NeutralNonce``).

    Haskell: ``mkInputVRF`` (VRF:64-78); the result is the ``InputVRF`` hash,
    whose ``SignableRepresentation`` is its 32 bytes.
    """
    nonce = epoch_nonce.hash if epoch_nonce.hash is not None else b""
    return hashlib.blake2b(struct.pack(">Q", slot) + nonce, digest_size=32).digest()


_LEADER_VALUE_MAX = 2 ** (8 * 32)
"""``2 ^ (8 * hashSize (Proxy @HASH))`` with ``HASH = Blake2b_256`` (``vrfLeaderValue``, VRF:110-117)."""


def _vrf_leader_value(rho: CertifiedVRF) -> BoundedNatural:
    """``vrfLeaderValue``: Blake2b-256 of ``"L" <> output``, bounded by ``2^256`` (VRF:111-118)."""
    return assert_bounded_natural(
        _LEADER_VALUE_MAX, int.from_bytes(vrf_leader_value(rho.output), "big")
    )


def _eval_certified(input_vrf: bytes, sign_key_vrf: bytes) -> CertifiedVRF:
    """``evalCertified () input sk`` for ``PraosVRF``: the proof and the output it certifies.

    Haskell: ``Cardano.Crypto.VRF.Class.evalCertified`` (Class.hs:351-357), with
    ``evalVRF`` of ``PraosVRF`` (cardano-crypto-praos ``Cardano/Crypto/VRF/Praos.hs``:
    prove, then ``outputFromProof``).
    """
    proof = vrf_prove(sign_key_vrf, input_vrf)
    return CertifiedVRF(output=vrf_proof_to_hash(proof), proof=proof)


def meets_leader_threshold(
    cfg: PraosConfig, ledger_view: PraosLedgerView, pool: KeyHash, rho: CertifiedVRF
) -> bool:
    """``checkLeaderNatValue (vrfLeaderValue rho) sigma f``; a pool absent from the
    distribution has ``sigma = 0``.

    Haskell: ``meetsLeaderThreshold`` (P:541-561): ``r = maybe 0
    individualPoolStake (Map.lookup keyHash poolDistr)``, ``f = praosLeaderF``.
    """
    entry = ledger_view.plv_pool_distr.un_pool_distr.get(pool)
    sigma = entry.individual_pool_stake if entry is not None else Fraction(0)
    return check_leader_nat_value(_vrf_leader_value(rho), sigma, cfg.praos_params.praos_leader_f)


def check_is_leader(
    cfg: PraosConfig, can_be_leader: PraosCanBeLeader, slot: int, ticked: TickedPraosState
) -> PraosIsLeader | None:
    """Evaluate the VRF on ``mkInputVRF slot epoch_nonce`` and check the threshold.

    ``eta0`` is the ticked state's epoch nonce, the pool is
    ``hashKey praosCanBeLeaderColdVerKey`` and ``rho = evalCertified ()
    (mkInputVRF slot eta0) praosCanBeLeaderSignKeyVRF``; the node leads when
    :func:`meets_leader_threshold` holds, with ``PraosIsLeader rho``.

    Haskell: ``checkIsLeader`` of ``instance ConsensusProtocol (Praos c)`` (P:408-430).
    """
    eta0 = ticked.ticked_praos_state_chain_dep_state.praos_state_epoch_nonce
    vkh_cold = hash_key(can_be_leader.praos_can_be_leader_cold_ver_key)
    rho = _eval_certified(mk_input_vrf(slot, eta0), can_be_leader.praos_can_be_leader_sign_key_vrf)
    if meets_leader_threshold(cfg, ticked.ticked_praos_state_ledger_view, vkh_cold, rho):
        return PraosIsLeader(praos_is_leader_vrf_res=rho)
    return None
