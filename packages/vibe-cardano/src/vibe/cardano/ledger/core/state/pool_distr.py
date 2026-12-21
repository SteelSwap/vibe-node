"""Leader-election stake distribution: contract for ``Cardano.Ledger.State.PoolDistr``.

``PoolDistr`` is what consensus reads through the ledger view (``nesPd`` today, the
forecast's ``bfPoolDistr`` for future slots).

Haskell: Cardano.Ledger.State.PoolDistr
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/PoolDistr.hs).

Python representation: ``Map`` is ``Mapping``, ``StrictMaybe a`` is ``a | None``,
``Rational`` is ``fractions.Fraction``.

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``Coin``, ``CompactCoin`` (``CompactForm Coin``; m7.4.0a
``ledger.core.coin``); ``NonZero`` (m7.4.0a ``ledger.core.base_types``); ``KeyHash``,
``VRFVerKeyHash`` (m7.1.0 ``ledger.core.keys``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction

from vibe.cardano.ledger.core.state.stake_pool import BlsKey

__haskell_api__ = "Cardano.Ledger.State.PoolDistr"


@dataclass(frozen=True, slots=True)
class IndividualPoolStake:
    """One pool's relative stake, absolute stake, VRF key hash and optional BLS key.

    Encoded as a 3-element list, or 4 elements when the BLS key is present.

    Haskell: Cardano.Ledger.State.PoolDistr.IndividualPoolStake
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/PoolDistr.hs:65-79,
    codec :86-119).
    """

    individual_pool_stake: Fraction
    individual_total_pool_stake: CompactCoin
    individual_pool_stake_vrf: VRFVerKeyHash
    individual_pool_stake_bls: BlsKey | None


@dataclass(frozen=True, slots=True)
class PoolDistr:
    """Per-pool stake for leader election, plus the total active stake.

    Haskell: Cardano.Ledger.State.PoolDistr.PoolDistr
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/PoolDistr.hs:133-156).
    """

    un_pool_distr: Mapping[KeyHash, IndividualPoolStake]
    pd_total_active_stake: NonZero[Coin]
