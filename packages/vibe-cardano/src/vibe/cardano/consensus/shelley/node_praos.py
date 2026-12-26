"""The Praos ``BlockForging`` record of a Shelley-based era.

Implementation module (M7.8.15a). Haskell module:
``Ouroboros.Consensus.Shelley.Node.Praos`` (ouroboros-consensus-cardano
5.5.0.0, ``NP`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/
shelley/Ouroboros/Consensus/Shelley/Node/Praos.hs at 88ae3dbc):
``praosBlockForging`` (NP:41-57) and ``praosSharedBlockForging`` (NP:59-92).

``forgeBlock = forgeShelleyBlock hotKey canBeLeader`` (NP:89) is injected: the
forge loop passes :func:`vibe.cardano.forge.block.forge_block`, the interim
adapter over m7.8.8a's ``forgeShelleyBlock``
(:func:`vibe.cardano.forge.block.forge_shelley_block`), in the era of the
interim ticked ledger state. m7.8.8a's per-era records
(:class:`vibe.cardano.forge.block.ShelleyBasedBlockForging`, which the hard fork
record of :mod:`vibe.cardano.consensus.hardfork.combinator.forging` holds)
bind ``forgeShelleyBlock`` directly; this record stays until the forge port
(m7.8.15) drives the hard fork record.

vibe-node forges in the Conway era only, so the record is Conway's
(``L.eraName @ConwayEra`` is ``"Conway"``); the hard fork combinator's record,
whose ``forgeLabel`` is ``"Cardano"`` (``hardForkBlockForging (const
"Cardano")``, ouroboros-consensus-cardano Cardano/Node.hs:996), is not ported:
the node uses this record directly (gap entry "Forging — TraceForgeEvent is
logged through stdlib logging").
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.protocol.hotkey import HotKey, KESInfo
from vibe.cardano.consensus.protocol.praos import (
    PraosCannotForge,
    PraosParams,
    praos_check_can_forge,
)
from vibe.cardano.consensus.protocol.praos_common import PraosCanBeLeader
from vibe.cardano.forge.api import (
    ForgeBlockArgs,
    ForgeStateUpdateInfo,
    forge_state_update_info_from_update_info,
)
from vibe.cardano.node.protocol.shelley import ShelleyLeaderCredentials

__all__ = [
    "CONWAY_ERA_NAME",
    "PraosBlockForging",
    "praos_block_forging",
    "praos_shared_block_forging",
]

#: ``L.eraName @ConwayEra`` (cardano-ledger ``Cardano.Ledger.Api.Era``).
CONWAY_ERA_NAME = "Conway"

#: ``forgeShelleyBlock hotKey canBeLeader``: ``(hot_key, can_be_leader, args) -> blk``.
type ForgeShelleyBlock = Callable[[HotKey, PraosCanBeLeader, ForgeBlockArgs], Any]


@dataclass(frozen=True, slots=True)
class PraosBlockForging:
    """``BlockForging m (ShelleyBlock (Praos c) era)`` as ``praosSharedBlockForging`` builds it.

    Fields follow the Haskell record (NP:79-91); ``hot_key``, ``slot_to_period``
    and ``forge_shelley_block`` are the values it closes over.
    """

    forge_label: str
    can_be_leader: PraosCanBeLeader
    hot_key: HotKey
    slot_to_period: Callable[[int], int]
    forge_shelley_block: ForgeShelleyBlock

    def update_forge_state(self, cfg: Any, slot: int, _ticked: Any) -> ForgeStateUpdateInfo:
        """``\\_ curSlot _ -> forgeStateUpdateInfoFromUpdateInfo <$> HotKey.evolve
        hotKey (slotToPeriod curSlot)`` (NP:82-84).
        """
        return forge_state_update_info_from_update_info(
            self.hot_key.evolve(self.slot_to_period(slot))
        )

    def check_can_forge(
        self, cfg: Any, slot: int, _ticked: Any, _is_leader: Any, info: KESInfo
    ) -> PraosCannotForge | None:
        """``\\cfg curSlot _ _ -> praosCheckCanForge (configConsensus cfg) curSlot``
        (NP:85-88): partially applied, so its last argument, the ``KESInfo``, is the
        ``ForgeStateInfo`` ``checkShouldForge`` passes (``info``).
        """
        return praos_check_can_forge(cfg.protocol, slot, info)

    def forge_block(self, args: ForgeBlockArgs) -> Any:
        """``forgeShelleyBlock hotKey canBeLeader`` (NP:89)."""
        return self.forge_shelley_block(self.hot_key, self.can_be_leader, args)

    def finalize(self) -> None:
        """``HotKey.finalize hotKey`` (NP:90)."""
        self.hot_key.finalize()


def praos_shared_block_forging(
    hot_key: HotKey,
    slot_to_period: Callable[[int], int],
    credentials: ShelleyLeaderCredentials,
    forge_shelley_block: ForgeShelleyBlock,
    *,
    era_name: str = CONWAY_ERA_NAME,
) -> PraosBlockForging:
    """``praosSharedBlockForging hotKey slotToPeriod credentials`` (NP:59-92).

    ``forgeLabel = label <> "_" <> eraName`` and ``canBeLeader`` from the
    credentials (NP:73-81).
    """
    return PraosBlockForging(
        forge_label=f"{credentials.label}_{era_name}",
        can_be_leader=credentials.can_be_leader,
        hot_key=hot_key,
        slot_to_period=slot_to_period,
        forge_shelley_block=forge_shelley_block,
    )


def praos_block_forging(
    praos_params: PraosParams,
    hot_key: HotKey,
    credentials: ShelleyLeaderCredentials,
    forge_shelley_block: ForgeShelleyBlock,
) -> PraosBlockForging:
    """``praosBlockForging praosParams hotKey credentials`` (NP:41-57).

    ``slotToPeriod (SlotNo slot) = KESPeriod (slot `div` praosSlotsPerKESPeriod)``
    (NP:54-57; the same as ``blockForgingShelleyBased``'s, Cardano/Node.hs:1012-1017).
    """
    spkp = praos_params.praos_slots_per_kes_period

    def slot_to_period(slot: int) -> int:
        return slot // spkp

    return praos_shared_block_forging(hot_key, slot_to_period, credentials, forge_shelley_block)
