"""Byron in the hard fork combinator: era parameters and the trigger out of Byron.

Haskell (ouroboros-consensus-cardano 11.2.4, paths relative to
``vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/``):

* ``Ledger/Ledger.hs``: ``byronEraParams`` (:326-336);
* ``Ledger/Conversions.hs``: ``fromByronEpochSlots`` (:47-48),
  ``fromByronSlotLength`` (:50-53), ``genesisSecurityParam`` (:74-78),
  ``genesisSlotLength`` (:89-92);
* ``ByronHFC.hs``: ``byronTransition`` (:161-208), the ``SingleEraBlock``
  instance's ``singleEraTransition`` (:244-253) and ``ByronPartialLedgerConfig``
  (:269-273).

The Byron ledger state and PBFT are DEFER-LOW (plan §7.3, m7.4.27): a Byron
ledger state decoded from disk is held as one undecoded term, so a
protocol-version trigger out of Byron (real Byron history, which the repair
does not sync) raises :class:`ByronLedgerNotDecoded` instead of reading the
update proposals. :class:`ByronLedgerState` holds only what the Byron/Shelley
translation reads (the tip and the UTxO; plan module 3.15): the state a node
builds from a Byron genesis, ``Ledger/Ledger.hs`` ``ByronLedgerState``
(:103-108) and ``getByronTip`` (:160-175).

Created by plan module 3.12 (m7.3.12-hfc-telescope).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.consensus.blockchain_time import slot_length_from_millisec
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    TriggerHardFork,
    TriggerHardForkAtEpoch,
    TriggerHardForkAtVersion,
    TriggerHardForkNotDuringThisExecution,
)
from vibe.cardano.consensus.hardfork.history.era_params import EraParams, StandardSafeZone
from vibe.cardano.consensus.hardfork.history.summary import Bound

__all__ = [
    "ByronLedgerNotDecoded",
    "ByronLedgerState",
    "ByronPartialLedgerConfig",
    "byron_era_params",
]


def byron_era_params(genesis: Any) -> EraParams:
    """``byronEraParams``: epochs of ``10k`` slots, the genesis slot length, safe zone ``2k``.

    ``genesis`` is the Byron genesis the node read
    (``vibe.cardano.node.protocol.byron.ByronGenesisData``): ``k`` is ``gdK``
    and ``slot_duration_ms`` the ``ppSlotDuration`` of its protocol parameters.
    ``configEpochSlots = kEpochSlots . configK`` is ``10 * k``.

    Haskell: ``byronEraParams`` (Ledger/Ledger.hs:326-336).
    """
    k = genesis.k
    if k == 0:
        # fromByronBlockCount: nonZeroOr k (error "Zero found ..."), Conversions.hs:44-45.
        raise ValueError("Zero found while trying to construct a NonZero")
    return EraParams(
        era_epoch_size=10 * k,
        era_slot_length=slot_length_from_millisec(genesis.slot_duration_ms),
        era_safe_zone=StandardSafeZone(2 * k),
        era_genesis_win=2 * k,
        era_peras_round_length=None,
    )


@dataclass(frozen=True, slots=True)
class ByronLedgerState:
    """``LedgerState ByronBlock``, reduced to what the Byron/Shelley translation reads.

    ``byron_ledger_tip_block_no`` is ``byronLedgerTipBlockNo`` (``None`` for
    ``Origin``); ``cvs_last_slot``, ``cvs_previous_hash`` (``None`` for
    ``Left genesisHash``) and ``cvs_utxo`` are the ``ChainValidationState``
    fields ``cvsLastSlot``, ``cvsPreviousHash`` and ``cvsUtxo`` (a Byron
    ``TxIn`` to a Byron ``CompactTxOut``, the genesis UTxO of
    ``vibe.cardano.ledger.eras.byron.chain.genesis_utxo``). The update and
    delegation state and ``byronLedgerTransition`` are not held (DEFER-LOW,
    m7.4.27); ``protocol_updates`` is what ``byronTransition`` reads of them,
    ``Byron.Inspect.protocolUpdates`` (Byron/Ledger/Inspect.hs): ``()`` for
    the genesis state (``initialChainValidationState`` registers no
    proposal), ``None`` when not known.

    Haskell: ``data instance LedgerState ByronBlock mk = ByronLedgerState
    { byronLedgerTipBlockNo, byronLedgerState, byronLedgerTransition }``.
    """

    byron_ledger_tip_block_no: int | None = None
    cvs_last_slot: int = 0
    cvs_previous_hash: bytes | None = None
    cvs_utxo: Mapping[Any, Any] = field(default_factory=dict)
    protocol_updates: tuple[Any, ...] | None = None

    def ledger_tip_point(self) -> tuple[int, bytes] | None:
        """``getByronTip``: ``GenesisPoint`` (``None``) on ``Left``, else the last slot and hash."""
        if self.cvs_previous_hash is None:
            return None
        return (self.cvs_last_slot, self.cvs_previous_hash)

    def ledger_tip_slot(self) -> int | None:
        """``ledgerTipSlot = pointSlot . ledgerTipPoint``."""
        point = self.ledger_tip_point()
        return None if point is None else point[0]


class ByronLedgerNotDecoded(NotImplementedError):
    """``byronTransition`` needs the Byron ledger's update state, which vibe does not decode.

    Raised only for a protocol-version trigger out of a Byron ledger state
    (Byron history; DEFER-LOW, m7.4.27). Not a validity verdict.
    """

    def __init__(self) -> None:
        super().__init__("byronTransition reads the Byron update state (Byron ledger, m7.4.27)")


@dataclass(frozen=True, slots=True)
class ByronPartialLedgerConfig:
    """Byron's ledger config inside the HFC, with the trigger into Shelley.

    ``byron_ledger_config`` is the Byron genesis config.

    Haskell: ``ByronPartialLedgerConfig { byronLedgerConfig, byronTriggerHardFork }``
    (ByronHFC.hs:269-273).
    """

    byron_ledger_config: Any
    byron_trigger_hard_fork: TriggerHardFork

    def single_era_transition(
        self, era_params: EraParams, era_start: Bound, st: Any
    ) -> int | None:
        """``singleEraTransition`` for Byron (ByronHFC.hs:244-253).

        ``NotDuringThisExecution`` → none; ``AtEpoch e`` → ``e``; ``AtVersion``
        → ``byronTransition`` (ByronHFC.hs:161-215), which reads the Byron
        update state's protocol updates: with none (the genesis state) there is
        no candidate, so no transition; an update state vibe does not hold is
        :class:`ByronLedgerNotDecoded`.
        """
        trigger = self.byron_trigger_hard_fork
        if isinstance(trigger, TriggerHardForkNotDuringThisExecution):
            return None
        if isinstance(trigger, TriggerHardForkAtEpoch):
            return trigger.epoch
        if isinstance(trigger, TriggerHardForkAtVersion):
            if isinstance(st, ByronLedgerState) and st.protocol_updates == ():
                return None  # takeAny . mapMaybe isTransitionToShelley $ []
            raise ByronLedgerNotDecoded()
        raise TypeError(f"not a TriggerHardFork: {trigger!r}")
