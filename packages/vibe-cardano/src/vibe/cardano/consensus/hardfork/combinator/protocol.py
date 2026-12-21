"""Hard fork dispatch of the consensus protocol: tick, update and reupdate per era, ``WrongEra``.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Protocol``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/Combinator/Protocol.hs): ``HardForkChainDepState``
(:110), ``TickedHardForkChainDepState`` (:189-195), ``tick`` (:198-240,
aligning the protocol telescope with the ledger view's and translating the
state across a boundary), ``check`` (:259-306), ``HardForkValidationErr``
(:312-317), ``update`` (:319-370) and ``reupdate`` (:372-413);
``HardForkLedgerView`` is ``Protocol/LedgerView.hs:30-39``.

Per era the Praos functions of the Praos/header lane are called
(``tick_chain_dep_state``, ``update_chain_dep_state``,
``reupdate_chain_dep_state`` in ``vibe.cardano.consensus.protocol.praos``,
m7.3.0a).

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.13
(m7.3.13-hfc-apply-ext-ledger). Header validation goes live only through
plan modules 6.9 and 7.13 (§4.4).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator.state import (
    HardForkChainDepState,
    HardForkState,
    TransitionInfo,
)
from vibe.cardano.consensus.hardfork.history.epoch_info import EpochInfo
from vibe.cardano.consensus.hardfork.history.summary import Shape

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.Protocol"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2); typing.Any until those merge.
type MismatchEraInfo = Any  # vibe.cardano.consensus.ledger.query.MismatchEraInfo (m7.8.0a)
type PraosLedgerView = Any  # vibe.cardano.consensus.protocol.praos (m7.3.0a)
type TickedPraosState = Any  # vibe.cardano.consensus.protocol.praos (m7.3.0a)
type ValidateView = Any  # Praos HeaderView of a Cardano header (m7.3.0a)

__all__ = [
    "HardForkConsensusConfig",
    "HardForkLedgerView",
    "HardForkValidationErr",
    "HardForkValidationErrFromEra",
    "HardForkValidationErrWrongEra",
    "TickedHardForkChainDepState",
    "reupdate",
    "tick",
    "update",
]


@dataclass(frozen=True, slots=True)
class HardForkConsensusConfig:
    """Consensus configuration of the hard fork protocol.

    ``k`` is the security parameter shared by all eras; ``per_era`` holds each
    era's partial consensus config (``PraosConfig`` without its ``EpochInfo``
    for the Praos eras), in ``CardanoEra`` order.

    Haskell: ``HardForkConsensusConfig { hardForkConsensusConfigK,
    hardForkConsensusConfigShape, hardForkConsensusConfigPerEra }``
    (HardFork/Combinator/Basics.hs:156-169). ``k`` cannot change at a hard fork.
    """

    k: int
    shape: Shape
    per_era: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class HardForkLedgerView:
    """The ledger view for header validation, with the transition knowledge it came with.

    Haskell: ``HardForkLedgerView_ { hardForkLedgerViewTransition,
    hardForkLedgerViewPerEra }`` (Protocol/LedgerView.hs:30-39).
    """

    transition: TransitionInfo
    per_era: HardForkState[PraosLedgerView]


@dataclass(frozen=True, slots=True)
class TickedHardForkChainDepState:
    """The protocol telescope ticked to a slot, with the ``EpochInfo`` used to tick it.

    Haskell: ``TickedHardForkChainDepState { tickedHardForkChainDepStatePerEra,
    tickedHardForkChainDepStateEpochInfo }`` (Protocol.hs:189-195).
    """

    per_era: HardForkState[TickedPraosState]
    epoch_info: EpochInfo


class HardForkValidationErr(Exception):
    """Protocol validation error of the hard fork block.

    Haskell: ``data HardForkValidationErr xs = HardForkValidationErrFromEra
    (OneEraValidationErr xs) | HardForkValidationErrWrongEra (MismatchEraInfo xs)``
    (Protocol.hs:312-317).
    """


class HardForkValidationErrFromEra(HardForkValidationErr):
    """The era's protocol rejected the header (Praos: a ``PraosValidationErr``).

    Haskell: ``HardForkValidationErrFromEra (OneEraValidationErr xs)`` (Protocol.hs:313-314).
    """

    def __init__(self, era: CardanoEra, error: object) -> None:
        super().__init__(f"HardForkValidationErrFromEra {era.name}: {error!r}")
        self.era = era
        self.error = error


class HardForkValidationErrWrongEra(HardForkValidationErr):
    """A header from a different era than the ticked protocol state.

    Haskell: ``HardForkValidationErrWrongEra (MismatchEraInfo xs)`` (Protocol.hs:315-316).
    """

    def __init__(self, mismatch: MismatchEraInfo) -> None:
        super().__init__(f"HardForkValidationErrWrongEra {mismatch!r}")
        self.mismatch = mismatch


def tick(
    cfg: HardForkConsensusConfig,
    ledger_view: HardForkLedgerView,
    slot: int,
    st: HardForkChainDepState,
) -> TickedHardForkChainDepState:
    """``tickChainDepState`` of the hard fork protocol.

    Aligns the protocol telescope with the ledger view's (translating the
    state across any boundary the ledger crossed), then ticks the current era.

    Haskell: ``tick`` (Protocol.hs:198-240).
    """
    raise NotImplementedError("tick lands in m7.3.13-hfc-apply-ext-ledger")


def update(
    cfg: HardForkConsensusConfig,
    view: tuple[CardanoEra, ValidateView],
    slot: int,
    st: TickedHardForkChainDepState,
) -> HardForkChainDepState:
    """``updateChainDepState``: validate a header's protocol fields in its era.

    ``view`` is the header's era and its validate view (``OneEraValidateView``).
    Raises :class:`HardForkValidationErrWrongEra` on an era mismatch and
    :class:`HardForkValidationErrFromEra` when the era's protocol rejects.

    Haskell: ``update`` and ``updateEra`` (Protocol.hs:319-370).
    """
    raise NotImplementedError("update lands in m7.3.13-hfc-apply-ext-ledger")


def reupdate(
    cfg: HardForkConsensusConfig,
    view: tuple[CardanoEra, ValidateView],
    slot: int,
    st: TickedHardForkChainDepState,
) -> HardForkChainDepState:
    """``reupdateChainDepState``: re-apply a header known valid; never raises a verdict.

    Haskell: ``reupdate`` and ``reupdateEra`` (Protocol.hs:372-413).
    """
    raise NotImplementedError("reupdate lands in m7.3.13-hfc-apply-ext-ledger")
