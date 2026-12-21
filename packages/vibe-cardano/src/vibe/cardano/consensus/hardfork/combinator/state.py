"""The ``HardForkState`` telescope: past eras' bounds plus the current era's state.

Haskell (paths relative to
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``):

* ``HardFork/Combinator/State/Types.hs`` — ``HardForkState`` (:84-87),
  ``Current`` (:90-94), ``Past`` (:97-101), ``Translate`` (:124-126),
  ``TransitionInfo`` (:223-244);
* ``HardFork/Combinator/State.hs`` — ``getTip`` (:62-68),
  ``mostRecentTransitionInfo`` (:119-144), ``reconstructSummaryLedger``
  (:146-155), ``epochInfoLedger`` (:161-168), ``extendToSlot`` (:187-337);
* ``HardFork/Combinator/Serialisation/Common.hs`` — ``encodeTelescope``
  (:375-395) and ``decodeTelescope`` (:397-411).

The same telescope holds the ledger state (``HardForkLedgerState``: per-era
``ShelleyLedgerState`` wrapping the ledger's ``NewEpochState``) and the
protocol state (``HardForkChainDepState``: per-era ``PraosState``, with
TPraos/PBFT states only for past eras). The current era is
``CardanoEra(len(past))``. On disk the telescope is a CBOR list of
``len(past) + 1`` entries: each past era as ``[start, end]`` bounds and the
current era as ``[start, state]`` (the ``ExtLedgerState_*`` goldens:
Byron 1 entry … Conway 7).

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.12
(m7.3.12-hfc-telescope); era translations: 3.15.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_of_index
from vibe.cardano.consensus.hardfork.history.epoch_info import EpochInfo
from vibe.cardano.consensus.hardfork.history.summary import Bound, Shape, Summary

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.State"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2); typing.Any until those merge.
type PraosState = Any  # vibe.cardano.consensus.protocol.praos.PraosState (m7.3.0a)
type ShelleyLedgerState = Any  # vibe.cardano.consensus.shelley.ledger (m7.3.12)

__all__ = [
    "Current",
    "HardForkLedgerConfig",
    "HardForkChainDepState",
    "HardForkLedgerState",
    "HardForkState",
    "Past",
    "TRANSITION_IMPOSSIBLE",
    "TransitionImpossible",
    "TransitionInfo",
    "TransitionKnown",
    "TransitionUnknown",
    "Translate",
    "decode_telescope",
    "encode_telescope",
    "epoch_info_ledger",
    "extend_to_slot",
    "most_recent_transition_info",
    "reconstruct_summary_ledger",
]


@dataclass(frozen=True, slots=True)
class HardForkLedgerConfig:
    """Ledger configuration of the hard fork block: the era shape and each era's config.

    ``per_era`` holds one partial ledger config per era of ``shape`` (Byron's,
    then the Shelley-based eras' ``ShelleyPartialLedgerConfig``), in
    ``CardanoEra`` order.

    Haskell: ``HardForkLedgerConfig { hardForkLedgerConfigShape,
    hardForkLedgerConfigPerEra }`` (HardFork/Combinator/Basics.hs:202-206) and
    ``PerEraLedgerConfig`` (HardFork/Combinator/AcrossEras.hs:168).
    """

    shape: Shape
    per_era: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class Past:
    """A finished era: where it started and where it ended.

    Haskell: ``Past { pastStart, pastEnd }`` (State/Types.hs:97-101).
    """

    past_start: Bound
    past_end: Bound


@dataclass(frozen=True, slots=True)
class Current[T]:
    """The current era: where it started and its state.

    Haskell: ``Current { currentStart, currentState }`` (State/Types.hs:90-94).
    """

    current_start: Bound
    current_state: T


@dataclass(frozen=True, slots=True)
class HardForkState[T]:
    """Telescope of :class:`Past` eras and the :class:`Current` one.

    ``past[i]`` is era ``i``; the current era is ``CardanoEra(len(past))``.

    Haskell: ``newtype HardForkState f xs = HardForkState (Telescope (K Past) (Current f) xs)``
    (State/Types.hs:84-87).
    """

    past: tuple[Past, ...]
    current: Current[T]

    @property
    def era(self) -> CardanoEra:
        """The current era; raises ``UnsupportedEra`` for a Dijkstra telescope."""
        return era_of_index(len(self.past))


type HardForkLedgerState = HardForkState[ShelleyLedgerState]
"""``LedgerState (HardForkBlock (CardanoEras c))``: the telescope of per-era ledger states.

Haskell: ``newtype instance LedgerState (HardForkBlock xs) mk = HardForkLedgerState
{ hardForkLedgerStatePerEra :: HardForkState (Flip LedgerState mk) xs }``
(HardFork/Combinator/Basics.hs:138-140). Past Byron is reached only through era
translation (plan module 3.15); live Byron ledgers are DEFER-LOW.
"""

type HardForkChainDepState = HardForkState[PraosState]
"""``ChainDepState (HardForkProtocol xs)``: the telescope of per-era protocol states."""


@dataclass(frozen=True, slots=True)
class TransitionUnknown:
    """No transition known yet; ``ledger_tip`` is the tip slot (``None`` = Origin).

    Haskell: ``TransitionUnknown !(WithOrigin SlotNo)`` (State/Types.hs:223-244).
    """

    ledger_tip: int | None


@dataclass(frozen=True, slots=True)
class TransitionKnown:
    """The transition to the next era happens at the start of ``epoch``.

    Haskell: ``TransitionKnown !EpochNo`` (State/Types.hs:223-244).
    """

    epoch: int


@dataclass(frozen=True, slots=True)
class TransitionImpossible:
    """No transition can happen (final era, or an era not yet begun while forecasting).

    Haskell: ``TransitionImpossible`` (State/Types.hs:223-244).
    """


TRANSITION_IMPOSSIBLE = TransitionImpossible()

type TransitionInfo = TransitionUnknown | TransitionKnown | TransitionImpossible
"""Haskell ``TransitionInfo`` (State/Types.hs:223-244)."""


@dataclass(frozen=True, slots=True)
class Translate[X, Y]:
    """Translate a per-era value across an era boundary, given the new era's first epoch.

    Haskell: ``newtype Translate f x y = Translate { translateWith :: EpochNo -> f x -> f y }``
    (State/Types.hs:124-126). Filled per boundary by plan module 3.15.
    """

    translate_with: Callable[[int, X], Y]


def most_recent_transition_info(
    cfg: HardForkLedgerConfig, st: HardForkLedgerState
) -> TransitionInfo:
    """``mostRecentTransitionInfo``: what the current era knows about its end.

    Calls the era's ``singleEraTransition`` (Shelley eras: ``shelleyTransition``,
    the next era's major version adopted at least ``k`` blocks deep).

    Haskell: ``mostRecentTransitionInfo`` (State.hs:119-144).
    """
    raise NotImplementedError("most_recent_transition_info lands in m7.3.12-hfc-telescope")


def reconstruct_summary_ledger(cfg: HardForkLedgerConfig, st: HardForkLedgerState) -> Summary:
    """``reconstructSummaryLedger``: the ``Summary`` a ledger state implies.

    Past eras from their bounds; the current era ends at a known transition,
    or a safe zone after the tip. This is ``hardForkSummary`` for Cardano.

    Haskell: ``reconstructSummaryLedger`` (State.hs:146-155).
    """
    raise NotImplementedError("reconstruct_summary_ledger lands in m7.3.12-hfc-telescope")


def epoch_info_ledger(cfg: HardForkLedgerConfig, st: HardForkLedgerState) -> EpochInfo:
    """``epochInfoLedger = summaryToEpochInfo . reconstructSummaryLedger`` (State.hs:161-168).

    A snapshot only, with a limited range: do not store it.
    """
    raise NotImplementedError("epoch_info_ledger lands in m7.3.12-hfc-telescope")


def extend_to_slot(
    cfg: HardForkLedgerConfig, slot: int, st: HardForkLedgerState
) -> HardForkLedgerState:
    """``extendToSlot``: cross every era boundary that lies at or before ``slot``.

    Each crossed boundary turns the current era into a :class:`Past` and
    translates its state into the next era (plan module 3.15's translations;
    until they land, crossing raises a typed error). Ledger-table diffs of the
    translation are the LedgerDB's concern (plan module 6.3).

    Haskell: ``extendToSlot`` (State.hs:187-337).
    """
    raise NotImplementedError("extend_to_slot lands in m7.3.12-hfc-telescope")


def encode_telescope[T](
    encode_current: Callable[[CardanoEra, T], bytes], st: HardForkState[T]
) -> bytes:
    """``encodeTelescope``: ``[past_0, …, past_{n-1}, current]`` with ``Past`` as ``[start, end]``.

    ``encode_current`` encodes the current era's state (the part after the
    start bound) for the given era.

    Haskell: ``encodeTelescope`` (HardFork/Combinator/Serialisation/Common.hs:375-395).
    """
    raise NotImplementedError("encode_telescope lands in m7.3.12-hfc-telescope")


def decode_telescope[T](
    decode_current: Callable[[CardanoEra, bytes], T], data: bytes
) -> HardForkState[T]:
    """``decodeTelescope``: the inverse of :func:`encode_telescope`.

    A list of 8 entries (a Dijkstra current era) raises ``UnsupportedEra``.

    Haskell: ``decodeTelescope`` (HardFork/Combinator/Serialisation/Common.hs:397-411).
    """
    raise NotImplementedError("decode_telescope lands in m7.3.12-hfc-telescope")
