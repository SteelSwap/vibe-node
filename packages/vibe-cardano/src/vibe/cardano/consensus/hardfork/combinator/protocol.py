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
matched era's Praos call) by 3.13a (m7.3.13a-hfc-wrong-era); ``tick`` (with
``State.align`` and ``translateConsensus``) by 3.13b
(m7.3.13b-ext-ledger-tick-apply). The matched era's ``updateChainDepState`` is Praos's (its checks are
plan module 3.9's); the TPraos eras are DEFER-LOW (plan module 3.18) and
Byron's PBFT is DEFER-LOW. Header validation is live on the ChainDB/LedgerDB
apply path since plan module 6.9 (M7.6.9d, the ExtLedgerState apply in
``consensus/ledger/extended.py``); only plan module 7.13 is left (§4.4): the
chain-sync client's header checks; until then its ``HeaderChecks`` are
M7.7.12d's slot-time stand-in (``cardano_slot_time_header_checks``), which
validates nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
    era_name,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkChainDepState,
    HardForkState,
    Past,
    TransitionInfo,
    Translate,
    epoch_info_precomputed_transition_info,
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
    "align",
    "check",
    "consensus_translations",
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


def consensus_translations(cfg: HardForkConsensusConfig) -> tuple[Translate[Any, Any], ...]:
    """``translateConsensus``: the ``ChainDepState`` translation of each era boundary.

    Cardano's ``translateChainDepState hardForkEraTranslation``
    (:func:`~vibe.cardano.consensus.hardfork.cardano.can_hard_fork.cardano_chain_dep_state_translations`,
    plan module 3.15): Byron to Shelley needs Shelley's ``tpraosInitialNonce``,
    read from the Shelley partial consensus config only when that boundary
    is crossed (the TPraos partial config is plan module 3.18's; a config
    without it raises ``NotImplementedError`` naming 3.18). Every other
    boundary up to Conway needs no config; into Dijkstra raises
    ``UnsupportedEra`` (D1).

    Haskell: ``translateConsensus`` (Protocol.hs:425-436); the Cardano table,
    ``hardForkEraTranslation``'s ``translateChainDepState`` (ouroboros-consensus-cardano
    Cardano/CanHardFork.hs:139-167).
    """
    from vibe.cardano.consensus.hardfork.cardano.can_hard_fork import (
        cardano_chain_dep_state_translations,
        translate_chain_dep_state_byron_to_shelley,
    )

    def byron_to_shelley(_epoch: int, st: Any) -> Any:
        nonce = getattr(cfg.per_era[CardanoEra.SHELLEY], "tpraos_initial_nonce", None)
        if nonce is None:
            raise NotImplementedError(
                "tpraosInitialNonce of the Shelley TPraos config lands in m7.3.18-tpraos-validation"
            )
        return translate_chain_dep_state_byron_to_shelley(nonce, st)

    def into_dijkstra(_epoch: int, _st: Any) -> Any:
        raise UnsupportedEra("Dijkstra")

    # Boundaries 1 -> 2 .. 5 -> 6 need no config; the Byron entry (0 -> 1) and
    # Conway -> Dijkstra are replaced above.
    across = cardano_chain_dep_state_translations(None)[1 : CardanoEra.CONWAY]  # type: ignore[arg-type]
    return (Translate(byron_to_shelley), *across, Translate(into_dijkstra))[
        : len(cfg.shape.eras) - 1
    ]


def align[W, S](
    translations: Sequence[Translate[Any, Any]],
    align_with: HardForkState[W],
    to_align: HardForkState[S],
) -> HardForkState[S]:
    """``State.align``: move ``to_align`` forward to ``align_with``'s current era.

    For each era ``to_align`` is behind, its current era becomes a
    :class:`Past` from its own start to the end ``align_with`` records for
    that era, and its state is translated into the next era at that end's
    epoch (``newCurrent``). Eras both have finished keep ``to_align``'s
    bounds. ``to_align`` ahead of ``align_with`` violates the precondition
    (the consensus state is never ahead of the ledger state, which is ticked
    first): Haskell's ``error``, here ``RuntimeError``. The update of the
    current states (``updTip``) is the caller's.

    Haskell: ``align`` and ``newCurrent`` (HardFork/Combinator/State/Infra.hs:133-188),
    over ``Telescope.alignExtend`` (sop-extras ``Data.SOP.Telescope``).
    """
    target = len(align_with.past)
    if len(to_align.past) > target:
        raise RuntimeError(
            "align: precondition violated: the chain-dependent state is in a later "
            f"era ({len(to_align.past)}) than the ledger view ({target})"
        )
    past = list(to_align.past)
    cur: Current[Any] = to_align.current
    while len(past) < target:
        i = len(past)
        end = align_with.past[i].past_end
        past.append(Past(cur.current_start, end))
        cur = Current(end, translations[i].translate_with(end.bound_epoch, cur.current_state))
    if len(past) == len(to_align.past):
        return to_align
    return HardForkState(tuple(past), cur)


def _tick_one(era: CardanoEra, cfg: Any, ledger_view: Any, slot: int, st: Any) -> Any:
    """The era's ``tickChainDepState`` with its completed consensus config (``tickOne``).

    Praos (Babbage, Conway): :func:`~vibe.cardano.consensus.protocol.praos.tick_chain_dep_state`.
    TPraos (Shelley to Alonzo) is plan module 3.18 and Byron's PBFT is
    DEFER-LOW, both raised by :func:`_complete_consensus_config`.
    """
    return praos.tick_chain_dep_state(cfg, ledger_view, slot, st)


def tick(
    cfg: HardForkConsensusConfig,
    ledger_view: HardForkLedgerView,
    slot: int,
    st: HardForkChainDepState,
    translations: Sequence[Translate[Any, Any]] | None = None,
) -> TickedHardForkChainDepState:
    """``tickChainDepState`` of the hard fork protocol.

    The ``EpochInfo`` is ``epochInfoPrecomputedTransitionInfo`` of the
    consensus config's shape and the ledger view's transition and telescope.
    The protocol telescope is aligned with the ledger view's
    (:func:`align`, translating the state across every boundary the ledger
    crossed, with :func:`consensus_translations` unless ``translations`` is
    given); then the current era is ticked with its consensus config
    completed by that ``EpochInfo`` and the ledger view's current state.

    Haskell: ``tick`` (Protocol.hs:198-240).
    """
    ei = epoch_info_precomputed_transition_info(
        cfg.shape, ledger_view.transition, ledger_view.per_era
    )
    table = consensus_translations(cfg) if translations is None else translations
    aligned = align(table, ledger_view.per_era, st)
    era = era_of_index(len(aligned.past))
    era_cfg = _complete_consensus_config(era, cfg.per_era[era], ei)
    cur = aligned.current
    ticked = _tick_one(
        era, era_cfg, ledger_view.per_era.current.current_state, slot, cur.current_state
    )
    return TickedHardForkChainDepState(
        HardForkState(aligned.past, Current(cur.current_start, ticked)), ei
    )


_PRAOS_ERAS = frozenset({CardanoEra.BABBAGE, CardanoEra.CONWAY})


def _complete_consensus_config(era: CardanoEra, partial_cfg: Any, ei: EpochInfo) -> PraosConfig:
    """``completeConsensusConfig' ei`` of a Praos era: ``PraosConfig praosParams ei``.

    Haskell: ``HasPartialConsensusConfig (Praos c)`` (ouroboros-consensus-cardano
    Shelley/ShelleyHFC.hs:258-263). The TPraos eras (Shelley..Alonzo) are
    DEFER-LOW (plan module 3.18); Byron's PBFT is DEFER-LOW. Dijkstra is a
    Praos era in Haskell but is the upgrade track here: :class:`UnsupportedEra`.

    Not Haskell's single ``completeConsensusConfig``: the TPraos instance
    (ShelleyHFC.hs:265-270) is ported in
    :func:`vibe.cardano.consensus.hardfork.combinator.basics.complete_consensus_config`
    (M7.8.8b), which ``distrib_top_level_config`` uses (forging, queries). This copy
    keeps raising for TPraos on purpose: it guards ``tick``, ``check``,
    ``update`` and ``reupdate``, whose TPraos ``tickChainDepState``,
    ``checkIsLeader`` dispatch and ``updateChainDepState`` are not wired.
    M7.3.18 replaces it with the ``basics`` port when it wires all four.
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


def check(
    cfg: HardForkConsensusConfig,
    can_be_leader: Any,
    slot: int,
    st: TickedHardForkChainDepState,
) -> Any | None:
    """``checkIsLeader`` of the hard fork protocol: the current era's, in that era.

    The era's ``checkIsLeader`` runs with ``completeConsensusConfig'`` of its
    partial config and the ticked state's ``EpochInfo``, on the current era's
    ticked state. ``can_be_leader`` is the node's credential for every era
    that has one: Cardano gives one ``PraosCanBeLeader`` to all the Praos eras
    (``blockForgingShelleyBased``, ouroboros-consensus-cardano
    Cardano/Node.hs:1009-1040), so Haskell's per-era ``OptNP`` of credentials
    is that one value here. The result is the era's ``IsLeader``
    (``PraosIsLeader``), without the ``OneEraIsLeader`` injection: the era is
    the ticked state's (the postcondition of ``check``). A TPraos or Byron era
    raises (plan module 3.18; DEFER-LOW). Haskell runs the era's own
    ``checkIsLeader``: for Shelley..Alonzo the TPraos one (TPraos.hs:318-370),
    ported as :func:`vibe.cardano.consensus.protocol.tpraos.tpraos_check_is_leader`
    (M7.8.8b) but not dispatched here yet; M7.3.18 routes a TPraos era to it.

    Haskell: ``check`` (Protocol.hs:258-306).
    """
    era = era_of_index(len(st.per_era.past))
    era_cfg = _complete_consensus_config(era, cfg.per_era[era], st.epoch_info)
    from vibe.cardano.consensus.protocol.leader import check_is_leader

    return check_is_leader(era_cfg, can_be_leader, slot, st.per_era.current.current_state)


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
