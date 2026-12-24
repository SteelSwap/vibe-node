"""Conway transition config and test-state injection: contract for ``Cardano.Ledger.Conway.Transition``.

Haskell builds the Conway ``TransitionConfig`` as a chain, one link per era, each
wrapping the previous era's config plus that era's genesis (``mkTransitionConfig``).
Allegra, Mary and Babbage have no genesis (``NoGenesis``), so their links are plain
wrappers; Alonzo adds the Alonzo genesis and Conway the Conway genesis. The
intermediate links live here, each citing its own Haskell module, because the
repair scope is Conway only and those era packages have no contract module.

Haskell: Cardano.Ledger.Conway.Transition
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Transition.hs); the
chain from Cardano.Ledger.{Allegra,Mary,Alonzo,Babbage}.Transition
(vendor/cardano-ledger/eras/<era>/impl/src/Cardano/Ledger/<Era>/Transition.hs).

Forward references (not on ``main`` yet; named in annotations only, never imported):
``ShelleyGenesis`` (m7.3.7 creates ``ledger.eras.shelley.genesis``),
``AlonzoGenesis`` (``ledger.eras.alonzo.genesis``) and ``ConwayGenesis``
(``ledger.eras.conway.genesis``), all created by m7.3.7 (plan §2.3 #10); ``HasFS``
(m7.2.0 ``storage.fs.api``); ``Network`` (m7.4.0a ``ledger.core.base_types``).
"""

# ruff: noqa: F821

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibe.cardano.ledger.eras.shelley.transition import ShelleyTransitionConfig

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__haskell_api__ = "Cardano.Ledger.Conway.Transition"


@dataclass(frozen=True, slots=True)
class AllegraTransitionConfig:
    """Allegra link of the chain (no Allegra genesis).

    Haskell: Cardano.Ledger.Allegra.Transition, ``TransitionConfig AllegraEra``
    (vendor/cardano-ledger/eras/allegra/impl/src/Cardano/Ledger/Allegra/Transition.hs:18-21).
    """

    atc_shelley_transition_config: ShelleyTransitionConfig

    @property
    def shelley_genesis(self) -> ShelleyGenesis:
        """``tcShelleyGenesisL``, through the previous era's config."""
        return self.atc_shelley_transition_config.shelley_genesis


@dataclass(frozen=True, slots=True)
class MaryTransitionConfig:
    """Mary link of the chain (no Mary genesis).

    Haskell: Cardano.Ledger.Mary.Transition, ``TransitionConfig MaryEra``
    (vendor/cardano-ledger/eras/mary/impl/src/Cardano/Ledger/Mary/Transition.hs:19-22).
    """

    mtc_allegra_transition_config: AllegraTransitionConfig

    @property
    def shelley_genesis(self) -> ShelleyGenesis:
        """``tcShelleyGenesisL``, through the previous era's config."""
        return self.mtc_allegra_transition_config.shelley_genesis


@dataclass(frozen=True, slots=True)
class AlonzoTransitionConfig:
    """Alonzo link of the chain: the Alonzo genesis and the Mary config.

    Haskell: Cardano.Ledger.Alonzo.Transition, ``TransitionConfig AlonzoEra``
    (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Transition.hs:41-45).
    """

    atc_alonzo_genesis: AlonzoGenesis
    atc_mary_transition_config: MaryTransitionConfig

    @property
    def shelley_genesis(self) -> ShelleyGenesis:
        """``tcShelleyGenesisL``, through the previous era's config."""
        return self.atc_mary_transition_config.shelley_genesis


@dataclass(frozen=True, slots=True)
class BabbageTransitionConfig:
    """Babbage link of the chain (no Babbage genesis).

    Haskell: Cardano.Ledger.Babbage.Transition, ``TransitionConfig BabbageEra``
    (vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Transition.hs:19-22).
    """

    btc_alonzo_transition_config: AlonzoTransitionConfig

    @property
    def shelley_genesis(self) -> ShelleyGenesis:
        """``tcShelleyGenesisL``, through the previous era's config."""
        return self.btc_alonzo_transition_config.shelley_genesis


@dataclass(frozen=True, slots=True)
class ConwayTransitionConfig:
    """Conway's transition config: the Conway genesis and the Babbage config.

    Haskell: Cardano.Ledger.Conway.Transition, ``TransitionConfig ConwayEra``
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Transition.hs:120-133).
    """

    ctc_conway_genesis: ConwayGenesis
    ctc_babbage_transition_config: BabbageTransitionConfig

    @property
    def shelley_genesis(self) -> ShelleyGenesis:
        """``tcShelleyGenesisL``, through the previous era's config."""
        return self.ctc_babbage_transition_config.shelley_genesis

    @property
    def alonzo_genesis(self) -> AlonzoGenesis:
        """``tcAlonzoGenesisL``, through the previous era's config."""
        return self.ctc_babbage_transition_config.btc_alonzo_transition_config.atc_alonzo_genesis


def mk_transition_config(
    shelley: ShelleyGenesis, alonzo: AlonzoGenesis, conway: ConwayGenesis
) -> ConwayTransitionConfig:
    """The Conway config from the three genesis files, by chaining ``mkTransitionConfig``.

    Haskell: ``mkTransitionConfig`` of each era: Shelley.Transition.mkShelleyTransitionConfig
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:375-377),
    Allegra (Allegra/Transition.hs:23), Mary (Mary/Transition.hs:24), Alonzo
    (Alonzo/Transition.hs:47), Babbage (Babbage/Transition.hs:24) and Conway
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Transition.hs:127).
    """
    return ConwayTransitionConfig(
        conway,
        BabbageTransitionConfig(
            AlonzoTransitionConfig(
                alonzo,
                MaryTransitionConfig(AllegraTransitionConfig(ShelleyTransitionConfig(shelley))),
            )
        ),
    )


def inject_into_test_state(
    has_fs: HasFS, tc: ConwayTransitionConfig, nes: NewEpochState
) -> NewEpochState:
    """Inject genesis test data into ``nes``: Alonzo extra cost models, initial funds,
    stake pools, stake credentials, DReps and delegations, then reset the stake
    distribution. Errors on mainnet.

    Haskell: Cardano.Ledger.Conway.Transition.conwayInjectIntoTestState (the Conway
    ``injectIntoTestState``), with Cardano.Ledger.Alonzo.Transition.alonzoInjectCostModels
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Transition.hs:156-185;
    vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Transition.hs:63-69).
    """
    from vibe.cardano.ledger.eras.conway._transition import inject_into_test_state as impl

    return impl(has_fs, tc, nes)


def inject_stake_credentials(
    network: Network, has_fs: HasFS, source: object, nes: NewEpochState
) -> NewEpochState:
    """Register genesis stake credentials as Conway accounts delegated to their pools.

    ``source`` is the resolved ``InjectionData (KeyHash Staking) (KeyHash StakePool)``
    (``vibe.cardano.ledger.eras.shelley.genesis``).

    Haskell: Cardano.Ledger.Conway.Transition.injectStakeCredentials
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Transition.hs:214-237).
    """
    from vibe.cardano.ledger.eras.conway._transition import inject_stake_credentials as impl

    return impl(network, has_fs, source, nes)


def inject_dreps_then_delegs(
    network: Network,
    has_fs: HasFS,
    dreps_source: object,
    delegs_source: object,
    nes: NewEpochState,
) -> NewEpochState:
    """Register genesis DReps, then apply genesis delegations through ``processDelegation``.

    Haskell: Cardano.Ledger.Conway.Transition.injectDRepsThenDelegs
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Transition.hs:94-118).
    """
    from vibe.cardano.ledger.eras.conway._transition import inject_dreps_then_delegs as impl

    return impl(network, has_fs, dreps_source, delegs_source, nes)
