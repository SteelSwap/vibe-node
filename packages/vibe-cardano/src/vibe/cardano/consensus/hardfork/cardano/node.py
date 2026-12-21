"""``protocolInfoCardano``: the Cardano ``TopLevelConfig`` and the genesis ``ExtLedgerState``.

Haskell:

* ``Ouroboros.Consensus.Node.ProtocolInfo`` — ``ProtocolInfo { pInfoConfig,
  pInfoInitLedger }``
  (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/Node/ProtocolInfo.hs:35-40);
* ``Ouroboros.Consensus.Cardano.Node``
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/
  ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs) —
  ``protocolInfoCardano`` (:495-1052), ``seedInitialStakeSnapshots``
  (:398-411).

The initial ledger state is the Byron genesis state at era 0, and the
initial ``HeaderState`` is ``genesisHeaderState`` of the initial
``HardForkChainDepState``; Shelley-and-later initial states come from
crossing the boundaries (``extendToSlot``, ``TestXHardForkAtEpoch 0``
skips Byron as on devnets).

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.16
(m7.3.16-cardano-initial-state).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    CardanoProtocolParams,
    TriggerHardFork,
)
from vibe.cardano.consensus.ledger.extended import ExtLedgerState, TopLevelConfig
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__haskell_api__ = "Ouroboros.Consensus.Cardano.Node"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2); typing.Any until those merge.
type HasFS = Any  # vibe.cardano.storage.fs.api.HasFS (m7.2.0)

__all__ = [
    "ProtocolInfo",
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
