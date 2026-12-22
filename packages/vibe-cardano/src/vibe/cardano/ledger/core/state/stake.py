"""Stake and the instant-stake class: contract for ``Cardano.Ledger.State.Stake``.

Haskell: Cardano.Ledger.State.Stake
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs).

Python representation: ``Map``/``VMap`` are ``Mapping``. The Conway ``InstantStake``
record (``ConwayInstantStake``) is m7.4.4's, in ``ledger.eras.conway.state.stake``.

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``Coin``, ``CompactCoin`` (``CompactForm Coin``; m7.4.0a
``ledger.core.coin``); ``NonZero`` (m7.4.0a ``ledger.core.base_types``); ``KeyHash``
(m7.1.0 ``ledger.core.keys``); ``Credential`` (m7.1.0 ``ledger.core.credential``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.account import Accounts
    from vibe.cardano.ledger.core.state.utxo import UTxO

__haskell_api__ = "Cardano.Ledger.State.Stake"


@dataclass(frozen=True, slots=True)
class Stake:
    """Stake per staking credential.

    Haskell: Cardano.Ledger.State.Stake.Stake
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:75-78).
    """

    un_stake: Mapping[Credential, CompactCoin]


@dataclass(frozen=True, slots=True)
class StakeWithDelegation:
    """A credential's non-zero stake and the pool it delegates to.

    Haskell: Cardano.Ledger.State.Stake.StakeWithDelegation
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:104-108).
    """

    swd_stake: NonZero[CompactCoin]
    swd_delegation: KeyHash


@dataclass(frozen=True, slots=True)
class ActiveStake:
    """Stake of the registered credentials that delegate to a pool.

    Haskell: Cardano.Ledger.State.Stake.ActiveStake
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:146-149).
    """

    un_active_stake: Mapping[Credential, StakeWithDelegation]


class InstantStake(Protocol):
    """The era's instant stake (``InstantStake era``) with its ``EraStake`` operations.

    Haskell: Cardano.Ledger.State.Stake.EraStake
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:169-206).
    """

    @property
    def instant_stake_credentials(self) -> Mapping[Credential, CompactCoin]:
        """``instantStakeCredentialsL`` (Stake.hs:191)."""
        ...

    def add_instant_stake(self, utxo: UTxO) -> InstantStake:
        """Add the stake of newly created outputs (``addInstantStake``, Stake.hs:193-195)."""
        ...

    def delete_instant_stake(self, utxo: UTxO) -> InstantStake:
        """Remove the stake of spent outputs (``deleteInstantStake``, Stake.hs:197-199)."""
        ...

    def resolve_instant_stake(self, accounts: Accounts) -> ActiveStake:
        """Resolve registrations and delegations (``resolveInstantStake``, Stake.hs:203-206)."""
        ...


def sum_all_stake(stake: Stake) -> Coin:
    """Total of all stake.

    Haskell: Cardano.Ledger.State.Stake.sumAllStake
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:91-93).
    """
    from vibe.cardano.ledger.core.coin import Coin

    return Coin(sum(c.un_compact_coin for c in stake.un_stake.values()))


def sum_all_active_stake(active_stake: ActiveStake) -> NonZero[Coin]:
    """Total active stake, defaulting to 1 when there is none.

    Haskell: Cardano.Ledger.State.Stake.sumAllActiveStake
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:157-160).
    """
    from vibe.cardano.ledger.core.state_codec import sum_all_active_stake as impl

    return impl(active_stake)
