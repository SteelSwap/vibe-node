"""Genesis to initial ledger state: contract for ``Cardano.Ledger.Shelley.Transition``.

``EraTransition`` turns the genesis files into a ``TransitionConfig`` and an initial
``NewEpochState``. Each era's config wraps the previous era's config plus that era's
genesis (its ``TranslationContext``); the chain up to Conway is in
``ledger.eras.conway.transition``. The functions here are era-generic in Haskell and
take the Conway config in this port (Conway-only repair scope).

Initial funds, stake pools, stake credentials, DReps and delegations are injected only
on test networks (``injectIntoTestState``); on mainnet every injection is an error. In
11.2.4 the injection data may come from the genesis ``extraConfig`` and is read
through a ``HasFS`` (``resolveInjectionSource``, ``foldInjectionData``).

Haskell: Cardano.Ledger.Shelley.Transition
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs).

Forward references (not on ``main`` yet; named in annotations only, never imported):
``ShelleyGenesis`` (m7.3.7 creates ``ledger.eras.shelley.genesis``, plan §2.3 #10);
``Network`` (m7.4.0a ``ledger.core.base_types``); ``HasFS`` (m7.2.0
``storage.fs.api``); ``ConwayTransitionConfig`` (``ledger.eras.conway.transition``,
not imported to keep the import graph acyclic).
"""

# ruff: noqa: F821

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__haskell_api__ = "Cardano.Ledger.Shelley.Transition"


class TransitionConfig(Protocol):
    """An era's cumulative transition configuration (``TransitionConfig era``).

    Haskell: Cardano.Ledger.Shelley.Transition.EraTransition
    (``TransitionConfig``, ``mkTransitionConfig``, ``injectIntoTestState``,
    ``tcPreviousEraConfigL``, ``tcTranslationContextL``, ``tcShelleyGenesisL``,
    ``tcInitialPParamsG``)
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:95-216).
    """

    @property
    def shelley_genesis(self) -> ShelleyGenesis:
        """``tcShelleyGenesisL``: the Shelley genesis, found through the previous configs."""
        ...


@dataclass(frozen=True, slots=True)
class ShelleyTransitionConfig:
    """The Shelley era's transition config: just the Shelley genesis.

    Haskell: Cardano.Ledger.Shelley.Transition, ``TransitionConfig ShelleyEra``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:317-321).
    """

    stc_shelley_genesis: ShelleyGenesis

    @property
    def shelley_genesis(self) -> ShelleyGenesis:
        """``tcShelleyGenesisL`` (Transition.hs:340)."""
        return self.stc_shelley_genesis


def mk_shelley_transition_config(genesis: ShelleyGenesis) -> ShelleyTransitionConfig:
    """Constructor for the base Shelley config.

    Haskell: Cardano.Ledger.Shelley.Transition.mkShelleyTransitionConfig
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:375-377).
    """
    return ShelleyTransitionConfig(genesis)


def tc_network_id(tc: TransitionConfig) -> Network:
    """The network id from the Shelley genesis.

    Haskell: Cardano.Ledger.Shelley.Transition.tcNetworkIDG
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:232-233).
    """
    from vibe.cardano.ledger.eras.conway._transition import tc_network_id as impl

    return impl(tc)


def create_initial_state(tc: ConwayTransitionConfig) -> NewEpochState:
    """The initial ledger state from genesis, without any injected funds or staking.

    Errors on mainnet (``protectMainnet "InitialState"`` with ``const False``, so any
    mainnet config) and when the genesis protocol version is outside the era's bounds
    (``validateProtVerBounds``).

    Haskell: Cardano.Ledger.Shelley.Transition.createInitialState
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:404-467).
    """
    from vibe.cardano.ledger.eras.conway._transition import create_initial_state as impl

    return impl(tc)


def register_initial_funds(
    has_fs: HasFS, tc: ConwayTransitionConfig, nes: NewEpochState
) -> NewEpochState:
    """Add the genesis initial funds to the UTxO and take them from the reserves.

    Haskell: Cardano.Ledger.Shelley.Transition.registerInitialFunds
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:636-713).
    """
    from vibe.cardano.ledger.eras.conway._transition import register_initial_funds as impl

    return impl(has_fs, tc, nes)


def reset_stake_distribution(nes: NewEpochState) -> NewEpochState:
    """Recompute the snapshots and pool distribution after injection, so genesis pools can forge.

    Haskell: Cardano.Ledger.Shelley.Transition.resetStakeDistribution
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:594-614).
    """
    from vibe.cardano.ledger.eras.conway._transition import reset_stake_distribution as impl

    return impl(nes)


def inject_initial_funds_and_staking(
    has_fs: HasFS, tc: ConwayTransitionConfig, nes: NewEpochState
) -> NewEpochState:
    """Register initial funds, then stake pools, then stake credentials (Conway accounts).

    Haskell's version takes the credential injector as a parameter; the Conway one is
    ``Cardano.Ledger.Conway.Transition.injectStakeCredentials``.

    Haskell: Cardano.Ledger.Shelley.Transition.injectInitialFundsAndStaking
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:235-267).
    """
    from vibe.cardano.ledger.eras.conway._transition import (
        inject_initial_funds_and_staking as impl,
    )

    return impl(has_fs, tc, nes)
