"""The Praos leader check: contract for ``checkIsLeader`` and ``checkLeaderNatValue``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a). It mirrors:

* ``checkIsLeader`` and ``meetsLeaderThreshold`` from
  ``Ouroboros.Consensus.Protocol.Praos`` (``P`` =
  vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs);
* ``BoundedNatural``, ``checkLeaderValue`` and ``checkLeaderNatValue`` from
  ``Cardano.Protocol.TPraos.BlockHeader`` (``BH`` =
  vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs);
* ``mkInputVRF`` from ``Cardano.Protocol.Praos.VRF`` (``VRF`` =
  vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/VRF.hs);
* ``taylorExpCmp`` and ``CompareResult`` from ``Cardano.Ledger.NonIntegral`` (``NI`` =
  vendor/cardano-ledger/libs/non-integral/src/Cardano/Ledger/NonIntegral.hs);
* ``FixedPoint`` (``Digits34``) from ``Cardano.Ledger.BaseTypes`` (``BT`` =
  vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:266-276).

Plan §2.3 #11: ``ActiveSlotCoeff`` (with ``activeSlotLog``) is owned by m7.4.0a
(``ledger.core.base_types``); this module owns only ``FixedPoint``,
``taylorExpCmp`` and the leader check. All arithmetic is exact (``Fraction``
and ``FixedPoint``), never ``float`` or ``Decimal``.

Forward references (contracts not on this PR's base; named in annotations only,
never imported until the branch is rebased onto them): ``ActiveSlotCoeff``, ``Nonce`` (m7.4.0a
``ledger.core.base_types``); ``KeyHash`` (m7.1.0 ``ledger.core.keys``);
``CertifiedVRF`` (m7.1.0 ``crypto.vrf``).

Filled in by plan module 3.6 (``m7.3.6-leader-value-check``), which also
deletes ``crypto/vrf.certified_nat_max_check`` and ``forge/leader.py``.
"""

# ruff: noqa: F821

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from vibe.cardano.consensus.protocol.praos import (
    PraosConfig,
    PraosIsLeader,
    PraosLedgerView,
    TickedPraosState,
)
from vibe.cardano.consensus.protocol.praos_common import PraosCanBeLeader

__haskell_api__ = "Cardano.Protocol.TPraos.BlockHeader"

_OWNER = "m7.3.6-leader-value-check"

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

    Arithmetic (``+``, ``-``, ``*``, ``/``, ``fromRational``) truncates exactly as
    ``Data.Fixed`` does for ``Fixed E34``; plan module 3.6 implements it.

    Haskell: ``type FixedPoint = Digits34``, ``type Digits34 = FP.Fixed E34`` (BT:271-273).
    """

    raw: int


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


def taylor_exp_cmp(bound_x: FixedPoint, cmp: FixedPoint, x: FixedPoint) -> CompareResult:
    """Compare ``exp(x)`` with ``cmp`` by its Taylor series, stopping once the error bound decides.

    Haskell: ``taylorExpCmp`` (NI:196-209), at ``a = FixedPoint``.
    """
    raise NotImplementedError(_OWNER)


# ---------------------------------------------------------------------------
# Leader value
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BoundedNatural:
    """A natural number with its upper bound (``bv_value <= bv_max_value``).

    Haskell: ``data BoundedNatural = UnsafeBoundedNatural {bvMaxValue, bvValue}`` (BH:316-319).
    """

    bv_max_value: int
    bv_value: int


def assert_bounded_natural(max_val: int, val: int) -> BoundedNatural:
    """Build a ``BoundedNatural``; an out-of-range value is a programming error.

    Haskell: ``assertBoundedNatural`` (BH:323-332).
    """
    raise NotImplementedError(_OWNER)


def check_leader_value(cert_vrf_output: bytes, sigma: Fraction, f: ActiveSlotCoeff) -> bool:
    """``checkLeaderNatValue`` on the VRF output read as a natural below ``2^(8 * size)``.

    Haskell: ``checkLeaderValue`` (BH:341-352).
    """
    raise NotImplementedError(_OWNER)


def check_leader_nat_value(bn: BoundedNatural, sigma: Fraction, f: ActiveSlotCoeff) -> bool:
    """Is ``bn`` below the leader threshold for relative stake ``sigma``?

    ``f == 1`` always succeeds. Otherwise ``taylorExpCmp 3 (1/q) (-sigma * c)``
    with ``c = activeSlotLog f``, ``x = -(fromRational sigma) * c`` and
    ``1/q = certNatMax / (certNatMax - certNat)`` (or ``certNatMax`` itself when
    ``certNat == certNatMax``), all in ``FixedPoint``: ``BELOW`` means leader;
    ``ABOVE`` and ``MaxReached`` do not.

    Haskell: ``checkLeaderNatValue`` (BH:377-406).
    """
    raise NotImplementedError(_OWNER)


def mk_input_vrf(slot: int, epoch_nonce: Nonce) -> bytes:
    """The VRF input: Blake2b-256 of ``word64BE slot`` followed by the nonce's 32 bytes
    (nothing for ``NeutralNonce``).

    Haskell: ``mkInputVRF`` (VRF:64-78).
    """
    raise NotImplementedError(_OWNER)


def meets_leader_threshold(
    cfg: PraosConfig, ledger_view: PraosLedgerView, pool: KeyHash, rho: CertifiedVRF
) -> bool:
    """``checkLeaderNatValue (vrfLeaderValue rho) sigma f``; a pool absent from the
    distribution has ``sigma = 0``.

    Haskell: ``meetsLeaderThreshold`` (P:541-561).
    """
    raise NotImplementedError(_OWNER)


def check_is_leader(
    cfg: PraosConfig, can_be_leader: PraosCanBeLeader, slot: int, ticked: TickedPraosState
) -> PraosIsLeader | None:
    """Evaluate the VRF on ``mkInputVRF slot epoch_nonce`` and check the threshold.

    Haskell: ``checkIsLeader`` of ``instance ConsensusProtocol (Praos c)`` (P:408-430).
    """
    raise NotImplementedError(_OWNER)
