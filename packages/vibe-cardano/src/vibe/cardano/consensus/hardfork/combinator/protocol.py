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
in parts: ``update``/``reupdate`` (the header-era match, ``WrongEra``, and the
matched era's Praos call) by 3.13a (m7.3.13a-hfc-wrong-era); ``tick`` by
3.13b. The matched era's ``updateChainDepState`` is Praos's (its checks are
plan module 3.9's); the TPraos eras are DEFER-LOW (plan module 3.18) and
Byron's PBFT is DEFER-LOW. Header validation goes live only through plan
modules 6.9 and 7.13 (§4.4).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
    era_name,
)
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkChainDepState,
    HardForkState,
    TransitionInfo,
    match_era,
)
from vibe.cardano.consensus.hardfork.history.epoch_info import EpochInfo
from vibe.cardano.consensus.hardfork.history.summary import Shape
from vibe.cardano.consensus.ledger.query import MismatchEraInfo
from vibe.cardano.consensus.protocol import praos
from vibe.cardano.consensus.protocol.praos import HeaderView as ValidateView
from vibe.cardano.consensus.protocol.praos import (
    PraosConfig,
    PraosLedgerView,
    PraosState,
    PraosValidationErr,
    TickedPraosState,
)

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.Protocol"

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


_PRAOS_ERAS = frozenset({CardanoEra.BABBAGE, CardanoEra.CONWAY})


def _complete_consensus_config(era: CardanoEra, partial_cfg: Any, ei: EpochInfo) -> PraosConfig:
    """``completeConsensusConfig' ei`` of a Praos era: ``PraosConfig praosParams ei``.

    Haskell: ``HasPartialConsensusConfig (Praos c)`` (ouroboros-consensus-cardano
    Shelley/ShelleyHFC.hs:258-263). The TPraos eras (Shelley..Alonzo) are
    DEFER-LOW (plan module 3.18); Byron's PBFT is DEFER-LOW. Dijkstra is a
    Praos era in Haskell but is the upgrade track here: :class:`UnsupportedEra`.
    """
    if era in _PRAOS_ERAS:
        return PraosConfig(partial_cfg, ei)
    if era == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra("Dijkstra")
    if era == CardanoEra.BYRON:
        raise ByronBlockNotSupported("header (PBFT updateChainDepState)")
    raise NotImplementedError(
        f"TPraos {era.name} updateChainDepState lands in m7.3.18-tpraos-validation"
    )


def _wrong_era(view_era: CardanoEra, st: TickedHardForkChainDepState) -> MismatchEraInfo | None:
    """``State.match view chainDepState``: the header's era against the ticked state's.

    The ledger side is ``LedgerEraInfo . chainDepStateInfo . currentState``: the
    current era's ``singleEraName`` (Protocol.hs:419-423).
    """
    return match_era(int(view_era), st.per_era)


def _with_current(st: TickedHardForkChainDepState, new: PraosState) -> HardForkChainDepState:
    cur = st.per_era.current
    return HardForkState(st.per_era.past, Current(cur.current_start, new))


def update(
    cfg: HardForkConsensusConfig,
    view: tuple[CardanoEra, ValidateView],
    slot: int,
    st: TickedHardForkChainDepState,
) -> HardForkChainDepState:
    """``updateChainDepState``: validate a header's protocol fields in its era.

    ``view`` is the header's era and its validate view (``OneEraValidateView``).
    A header from another era than the ticked state's current one raises
    :class:`HardForkValidationErrWrongEra` (the header's era first, the
    state's second) before any era code runs. In the matched era the era's
    ``updateChainDepState`` runs with ``completeConsensusConfig'`` of its
    partial config and the ticked state's ``EpochInfo``; a
    :class:`~vibe.cardano.consensus.protocol.praos.PraosValidationErr` becomes
    :class:`HardForkValidationErrFromEra` (``injectValidationErr``).

    Haskell: ``update`` (Protocol.hs:319-346) and ``updateEra`` (Protocol.hs:348-370).
    """
    view_era, era_view = view
    mismatch = _wrong_era(view_era, st)
    if mismatch is not None:
        raise HardForkValidationErrWrongEra(mismatch)
    era_cfg = _complete_consensus_config(view_era, cfg.per_era[view_era], st.epoch_info)
    try:
        new = praos.update_chain_dep_state(
            era_cfg, era_view, slot, st.per_era.current.current_state
        )
    except PraosValidationErr as e:
        raise HardForkValidationErrFromEra(view_era, e) from e
    return _with_current(st, new)


def reupdate(
    cfg: HardForkConsensusConfig,
    view: tuple[CardanoEra, ValidateView],
    slot: int,
    st: TickedHardForkChainDepState,
) -> HardForkChainDepState:
    """``reupdateChainDepState``: re-apply a header known valid; never raises a verdict.

    A header from another era is a bug: Haskell calls ``error (show
    (HardForkValidationErrWrongEra ...))``, raised here as ``RuntimeError``
    with that error as its cause. In the matched era the era's
    ``reupdateChainDepState`` runs as in :func:`update`.

    Haskell: ``reupdate`` (Protocol.hs:372-398) and ``reupdateEra`` (Protocol.hs:400-413).
    """
    view_era, era_view = view
    mismatch = _wrong_era(view_era, st)
    if mismatch is not None:
        err = HardForkValidationErrWrongEra(mismatch)
        raise RuntimeError(
            f"reupdate: header of {era_name(int(view_era))} on a "
            f"{mismatch.ledger_era.single_era_name} chain-dep state: {err}"
        ) from err
    era_cfg = _complete_consensus_config(view_era, cfg.per_era[view_era], st.epoch_info)
    new = praos.reupdate_chain_dep_state(era_cfg, era_view, slot, st.per_era.current.current_state)
    return _with_current(st, new)
