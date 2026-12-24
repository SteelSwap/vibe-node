"""``protocolInfoCardano``: the Cardano ``TopLevelConfig`` and the genesis ``ExtLedgerState``.

Haskell:

* ``Ouroboros.Consensus.Node.ProtocolInfo`` — ``ProtocolInfo { pInfoConfig,
  pInfoInitLedger }``
  (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/Node/ProtocolInfo.hs:35-40);
* ``Ouroboros.Consensus.Cardano.Node``
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/
  ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs) —
  ``protocolInfoCardano`` (:495-1052), its ``shape`` and ``ledgerConfig``
  (:793-822), ``mkPartialLedgerConfigShelley`` (:1077-1092),
  ``partialLedgerConfigForLastKnownEra`` (:1099-1106),
  ``seedInitialStakeSnapshots`` (:398-411).

The initial ledger state is the Byron genesis state at era 0, and the
initial ``HeaderState`` is ``genesisHeaderState`` of the initial
``HardForkChainDepState``; Shelley-and-later initial states come from
crossing the boundaries (``extendToSlot``, ``TestXHardForkAtEpoch 0``
skips Byron as on devnets).

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.16
(m7.3.16-cardano-initial-state); :func:`cardano_ledger_config` (the
``HardForkLedgerConfig`` half of ``protocolInfoCardano``) by plan module 3.12
(m7.3.12-hfc-telescope), which needs it for the summary.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    ERA_PROT_VER_LOW,
    CardanoProtocolParams,
    TriggerHardFork,
    TriggerHardForkNotDuringThisExecution,
    to_trigger_hard_fork,
)
from vibe.cardano.consensus.hardfork.combinator.state import HardForkLedgerConfig
from vibe.cardano.consensus.hardfork.history.summary import Shape
from vibe.cardano.consensus.ledger.extended import ExtLedgerState, TopLevelConfig
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState
from vibe.cardano.storage.fs.api import HasFS

__haskell_api__ = "Ouroboros.Consensus.Cardano.Node"

__all__ = [
    "ProtocolInfo",
    "cardano_ledger_config",
    "protocol_info_cardano",
    "seed_initial_stake_snapshots",
]


@dataclass(frozen=True, slots=True)
class ProtocolInfo:
    """Data required to run the protocol: the static config and the genesis ledger state.

    Haskell: ``ProtocolInfo { pInfoConfig :: TopLevelConfig b, pInfoInitLedger
    :: ExtLedgerState b ValuesMK }`` (Node/ProtocolInfo.hs:35-40).
    """

    pinfo_config: TopLevelConfig
    pinfo_init_ledger: ExtLedgerState[Any]


def cardano_ledger_config(params: CardanoProtocolParams) -> HardForkLedgerConfig:
    """The Cardano ``HardForkLedgerConfig``: the eight-era ``Shape`` and the partial configs.

    ``shape``: ``byronEraParams`` of the Byron genesis, then ``shelleyEraParams``
    of the Shelley genesis for Shelley..Dijkstra. ``per_era``: Byron's config
    with the trigger into Shelley; each Shelley-based era's
    ``mkPartialLedgerConfigShelley`` with its transition config and the trigger
    *into the next era* (``toTriggerHardFork``); Dijkstra, the last known era,
    with ``TriggerHardForkNotDuringThisExecution``
    (``partialLedgerConfigForLastKnownEra``). The ledger configs carry
    ``dummyEpochInfo`` (``completeLedgerConfig`` replaces it).

    vibe's transition config chain stops at Conway (no Dijkstra genesis), so
    Dijkstra's partial config reads the Conway link's Shelley genesis and has
    no translation context; nothing reads it (Dijkstra is ``UnsupportedEra``).

    Haskell: ``shape`` and ``ledgerConfig`` of ``protocolInfoCardano``
    (Node.hs:577-583, :654-822, :1077-1106).
    """
    from vibe.cardano.consensus.byron.ledger import ByronPartialLedgerConfig, byron_era_params
    from vibe.cardano.consensus.hardfork.history.epoch_info import dummy_epoch_info
    from vibe.cardano.consensus.shelley.ledger import (
        ShelleyPartialLedgerConfig,
        mk_shelley_ledger_config,
        shelley_era_params,
    )

    byron = params.byron_protocol_params.byron_genesis
    triggers = params.cardano_hard_fork_triggers
    tc_conway = params.cardano_ledger_transition_config
    tc_babbage = tc_conway.ctc_babbage_transition_config
    tc_alonzo = tc_babbage.btc_alonzo_transition_config
    tc_mary = tc_alonzo.atc_mary_transition_config
    tc_allegra = tc_mary.mtc_allegra_transition_config
    tc_shelley = tc_allegra.atc_shelley_transition_config
    genesis = tc_conway.shelley_genesis
    epoch_info = dummy_epoch_info()

    def trig(name: str) -> TriggerHardFork:
        return to_trigger_hard_fork(ERA_PROT_VER_LOW[name], getattr(triggers, name))

    # (era index, transition config, TranslationContext era, trigger out of the era)
    shelley_based = (
        (1, tc_shelley, None, trig("allegra")),
        (2, tc_allegra, None, trig("mary")),
        (3, tc_mary, None, trig("alonzo")),
        (4, tc_alonzo, tc_alonzo.atc_alonzo_genesis, trig("babbage")),
        (5, tc_babbage, None, trig("conway")),
        (6, tc_conway, tc_conway.ctc_conway_genesis, trig("dijkstra")),
        (7, tc_conway, None, TriggerHardForkNotDuringThisExecution()),
    )
    per_era: list[object] = [ByronPartialLedgerConfig(byron, trig("shelley"))]
    for era, tc, context, trigger in shelley_based:
        per_era.append(
            ShelleyPartialLedgerConfig(
                era, mk_shelley_ledger_config(tc.shelley_genesis, context, epoch_info), trigger
            )
        )
    shape = Shape(
        (byron_era_params(byron), *(shelley_era_params(genesis, era) for era in range(1, 8)))
    )
    return HardForkLedgerConfig(shape=shape, per_era=tuple(per_era))


def protocol_info_cardano(has_fs: HasFS, params: CardanoProtocolParams) -> ProtocolInfo:
    """``protocolInfoCardano``: the Cardano ``ProtocolInfo`` (block forging is plan system 10).

    ``has_fs`` is Haskell's ``SomeHasFS m`` argument: building the initial
    ledger state passes it to the ledger's ``injectIntoTestState``, which
    streams initial funds and staking from files the genesis refers to
    (Node.hs:930-945; cardano-ledger ``Shelley/Transition.hs:133``).

    Haskell: ``protocolInfoCardano`` (Node.hs:495-1052); only the
    ``ProtocolInfo`` half of its result. Mainnet allows one set of Shelley
    credentials (Node.hs:517-520).
    """
    raise NotImplementedError("protocol_info_cardano lands in m7.3.16-cardano-initial-state")


def seed_initial_stake_snapshots(
    max_key_age: int, trigger: TriggerHardFork, nes: NewEpochState
) -> NewEpochState:
    """Warm the stake snapshots when a test network forks into Shelley at epoch 0 or 1.

    Haskell: ``seedInitialStakeSnapshots`` (Node.hs:398-411).
    """
    raise NotImplementedError(
        "seed_initial_stake_snapshots lands in m7.3.16-cardano-initial-state"
    )
