"""Hard fork dispatch of the ledger: tick across eras, apply a block in its own era, ``WrongEra``.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Ledger``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/Combinator/Ledger.hs): ``HardForkLedgerError``
(:125-130), ``TickedHardForkLedgerState`` (:156-161), the ``IsLedger``
instance whose ``applyChainTickLedgerResult`` extends the telescope and ticks
the current era (:165-209, ``tickOne`` :216-238), the ``ApplyBlock``
instance that matches the block's era against the ledger's and raises
``HardForkLedgerErrorWrongEra`` on a mismatch (:244-284, ``apply`` :298-314),
``hardForkSummary`` (:326-331), ``HardForkEnvelopeErr`` (:385-390) and the
``ValidateEnvelope`` instance's ``additionalEnvelopeChecks`` (:392-440).

Errors carry the era they came from. ``MismatchEraInfo`` (the two eras of a
``WrongEra``) is the N2C contract's type, because it is also a query result
(rework plan §2.2, S8a row).

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.13
in parts: the block-era match and ``WrongEra`` of ``apply``/``reapply`` by
3.13a (m7.3.13a-hfc-wrong-era); the tick (``applyChainTickLedgerResult``,
``tickOne``), the HFC ``protocolLedgerView`` (Ledger.hs:448-473) and the
per-era dispatch by 3.13b (m7.3.13b-ext-ledger-tick-apply); the HFC
``ledgerViewForecastAt`` within the current era (Ledger.hs:475-620) by M7.6.9d,
for the forge's ``getLedgerView``;
``hard_fork_summary`` by 3.12; ``additional_envelope_checks`` by 3.8a
(m7.3.8a-header-validation), whose per-era step (``distribTopLevelConfig`` and
the Shelley ``envelopeChecks``) is plan module 3.8b.

**Per-era dispatch.** Haskell picks each era's ``IsLedger``/``ApplyBlock``
instance by type. Here :func:`era_ledger` returns the :class:`EraLedger` of an
era: the era's real ledger from ``_REAL_ERA_LEDGERS``. Plan module 4.25
registers Conway's ``ShelleyBlock`` instance there
(:data:`vibe.cardano.consensus.shelley.ledger.CONWAY_LEDGER`, the real TICK,
BBODY and LEDGERS rules), on first use so that this contract imports no
implementation; Shelley to Babbage raise ``NotImplementedError`` (their rules
are DEFER-LOW, rework plan "Pre-Conway full STS sets"), Byron
``ByronBlockNotSupported`` (DEFER-LOW). Tests may install other era ledgers for
the duration of a ``with`` block (:func:`with_era_ledgers`), such as the
envelope-only fake of :mod:`vibe.cardano.testing.fakes.era_ledger`; no module
under ``src`` outside ``vibe.cardano.testing`` does. Nothing on the live path
calls this dispatch before checkpoint C2 (wiring is M7.6.9 / M7.7.12).
The ledger view of the Praos eras is :func:`vibe.cardano.consensus.forecast.protocol_ledger_view`
(plan module 3.11a); the TPraos eras' is plan module 3.18 (DEFER-LOW).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkLedgerConfig,
    HardForkLedgerState,
    HardForkState,
    TransitionInfo,
    epoch_info_ledger,
    epoch_info_precomputed_transition_info,
    extend_to_slot,
    match_era,
    most_recent_transition_info,
)
from vibe.cardano.consensus.hardfork.history.epoch_info import EpochInfo
from vibe.cardano.consensus.hardfork.history.summary import Summary
from vibe.cardano.consensus.ledger.extended import ComputeLedgerEvents, LedgerResult
from vibe.cardano.consensus.ledger.query import MismatchEraInfo
from vibe.cardano.ledger.small_steps import VALIDATE_ALL, ValidateNone, ValidationPolicy
from vibe.cardano.serialization.cardano_block import CardanoBlock

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.Ledger"

# --- Consumed types -----------------------------------------------------------
# ``TickedShelleyLedgerState`` is defined in the implementation module
# vibe.cardano.consensus.shelley.ledger (m7.3.12); a contract may not import it
# at import time, so it is named here as ``Any``.
type TickedShelleyLedgerState = Any

__all__ = [
    "EraLedger",
    "HardForkEnvelopeErr",
    "HardForkEnvelopeErrFromEra",
    "HardForkEnvelopeErrWrongEra",
    "HardForkLedgerError",
    "HardForkLedgerErrorFromEra",
    "HardForkLedgerErrorWrongEra",
    "OneEraLedgerEvent",
    "TickedHardForkLedgerState",
    "additional_envelope_checks",
    "apply_block_ledger_result",
    "apply_block_ledger_result_with_validation",
    "apply_chain_tick",
    "era_ledger",
    "hard_fork_summary",
    "ledger_view_forecast_at",
    "protocol_ledger_view",
    "reapply_block_ledger_result",
    "with_era_ledgers",
]


class HardForkLedgerError(Exception):
    """``LedgerErr`` of the hard fork block: an era's own error, or a wrong-era block.

    Haskell: ``data HardForkLedgerError xs = HardForkLedgerErrorFromEra
    (OneEraLedgerError xs) | HardForkLedgerErrorWrongEra (MismatchEraInfo xs)``
    (Ledger.hs:125-130).
    """


class HardForkLedgerErrorFromEra(HardForkLedgerError):
    """The ledger rules of ``era`` rejected the block; ``error`` is that era's predicate failure.

    Haskell: ``HardForkLedgerErrorFromEra (OneEraLedgerError xs)`` (Ledger.hs:126-127).
    """

    def __init__(self, era: CardanoEra, error: object) -> None:
        super().__init__(f"HardForkLedgerErrorFromEra {era.name}: {error!r}")
        self.era = era
        self.error = error


class HardForkLedgerErrorWrongEra(HardForkLedgerError):
    """The block is from a different era than the (ticked) ledger state.

    Haskell: ``HardForkLedgerErrorWrongEra (MismatchEraInfo xs)`` (Ledger.hs:128-129),
    raised by ``applyBlockLedgerResultWithValidation`` (Ledger.hs:251-267).
    """

    def __init__(self, mismatch: MismatchEraInfo) -> None:
        super().__init__(f"HardForkLedgerErrorWrongEra {mismatch!r}")
        self.mismatch = mismatch


class HardForkEnvelopeErr(Exception):
    """``OtherHeaderEnvelopeError`` of the hard fork block.

    Haskell: ``data HardForkEnvelopeErr xs = HardForkEnvelopeErrFromEra
    (OneEraEnvelopeErr xs) | HardForkEnvelopeErrWrongEra (MismatchEraInfo xs)``
    (Ledger.hs:385-390).
    """


class HardForkEnvelopeErrFromEra(HardForkEnvelopeErr):
    """An era's own envelope check failed (Shelley: ``ObsoleteNode``, size checks).

    Haskell: ``HardForkEnvelopeErrFromEra (OneEraEnvelopeErr xs)`` (Ledger.hs:386-387).
    """

    def __init__(self, era: CardanoEra, error: object) -> None:
        super().__init__(f"HardForkEnvelopeErrFromEra {era.name}: {error!r}")
        self.era = era
        self.error = error


class HardForkEnvelopeErrWrongEra(HardForkEnvelopeErr):
    """A header from a different era than the ledger view.

    Haskell: ``HardForkEnvelopeErrWrongEra (MismatchEraInfo xs)`` (Ledger.hs:388-389).
    """

    def __init__(self, mismatch: MismatchEraInfo) -> None:
        super().__init__(f"HardForkEnvelopeErrWrongEra {mismatch!r}")
        self.mismatch = mismatch


@dataclass(frozen=True, slots=True)
class TickedHardForkLedgerState:
    """A ledger state ticked to a slot, with what it knows about the next transition.

    ``transition`` is derived from the *extended* unticked state
    (``mostRecentTransitionInfo``), as Haskell's ``applyChainTickLedgerResult`` does
    (Ledger.hs:168-207).

    Haskell: ``TickedHardForkLedgerState { tickedHardForkLedgerStateTransition,
    tickedHardForkLedgerStatePerEra }`` (Ledger.hs:156-161).
    """

    transition: TransitionInfo
    per_era: HardForkState[TickedShelleyLedgerState]


def hard_fork_summary(cfg: HardForkLedgerConfig, st: HardForkLedgerState) -> Summary:
    """``hardForkSummary`` for the hard fork block: ``reconstructSummaryLedger``.

    Haskell: ``HasHardForkHistory (HardForkBlock xs)`` (Ledger.hs:326-331).
    Implemented by plan module 3.12 (m7.3.12-hfc-telescope).
    """
    from vibe.cardano.consensus.hardfork.combinator.state import reconstruct_summary_ledger

    return reconstruct_summary_ledger(cfg, st)


@dataclass(frozen=True, slots=True)
class OneEraLedgerEvent:
    """A ledger event of one era: ``AuxLedgerEvent (HardForkBlock xs) = OneEraLedgerEvent xs``.

    Haskell: ``newtype OneEraLedgerEvent xs = OneEraLedgerEvent (NS WrapLedgerEvent xs)``
    (AcrossEras.hs:206), built by ``injectLedgerEvent`` (Ledger.hs:919-924).
    """

    era: CardanoEra
    event: Any


def _inject_events(era: CardanoEra, res: LedgerResult[Any]) -> Sequence[OneEraLedgerEvent]:
    """``embedLedgerResult (injectLedgerEvent index)``: tag each event with its era."""
    return tuple(OneEraLedgerEvent(era, ev) for ev in res.lr_events)


class EraLedger(Protocol):
    """One era's ``IsLedger LedgerState blk`` and ``ApplyBlock LedgerState blk`` instance.

    ``cfg`` is the era's *complete* ledger config (``completeLedgerConfig' ei``
    of its partial one). ``apply_block_ledger_result_with_validation`` returns
    a :class:`LedgerResult` (the ``Right``) or the era's ``LedgerErr`` value
    (the ``Left``), as the ledger's ``apply_block_either`` does.

    Haskell: ``applyChainTickLedgerResult`` (Ledger/Basics.hs ``IsLedger``) and
    ``applyBlockLedgerResultWithValidation`` (Ledger/Abstract.hs ``ApplyBlock``);
    the Shelley-based instances are ouroboros-consensus-cardano
    Shelley/Ledger/Ledger.hs:538-627, ported as
    :class:`vibe.cardano.consensus.shelley.ledger.ShelleyEraLedger` (plan module 4.25).
    """

    def apply_chain_tick_ledger_result(
        self, evs: ComputeLedgerEvents, cfg: Any, slot: int, st: Any
    ) -> LedgerResult[Any]: ...

    def apply_block_ledger_result_with_validation(
        self,
        policy: ValidationPolicy,
        evs: ComputeLedgerEvents,
        cfg: Any,
        blk: CardanoBlock,
        st: Any,
    ) -> LedgerResult[Any] | object: ...


_ERA_LEDGER_OVERRIDES: ContextVar[Mapping[CardanoEra, EraLedger]] = ContextVar(
    "_ERA_LEDGER_OVERRIDES", default={}
)
"""Era ledgers installed by :func:`with_era_ledgers` (tests only), per context."""

_REAL_ERA_LEDGERS: dict[CardanoEra, EraLedger] = {}
"""The era ledgers of ``main``: Conway's ``ShelleyBlock`` instance (plan module 4.25),
filled on first use by :func:`_register_real_era_ledgers`."""

_PRE_CONWAY_OWNER = "pre-Conway ledger rules, DEFER-LOW (rework plan: Pre-Conway full STS sets)"


def _register_real_era_ledgers() -> None:
    """Register the era ledgers whose rules exist: Conway's (m7.4.25)."""
    if _REAL_ERA_LEDGERS:
        return
    from vibe.cardano.consensus.shelley.ledger import CONWAY_LEDGER

    _REAL_ERA_LEDGERS[CardanoEra.CONWAY] = CONWAY_LEDGER


@contextmanager
def with_era_ledgers(ledgers: Mapping[CardanoEra, EraLedger]) -> Iterator[None]:
    """Use ``ledgers`` for their eras inside the ``with`` block (this context only).

    For tests: a fake era ledger reaches the HFC only through here, never
    through a live path (plan §2.4). A ``ContextVar``, so a concurrent task or
    thread keeps its own dispatch.
    """
    token = _ERA_LEDGER_OVERRIDES.set({**_ERA_LEDGER_OVERRIDES.get(), **ledgers})
    try:
        yield
    finally:
        _ERA_LEDGER_OVERRIDES.reset(token)


def era_ledger(era: CardanoEra) -> EraLedger:
    """The :class:`EraLedger` of ``era``: an installed one, else the real one.

    Conway: :data:`vibe.cardano.consensus.shelley.ledger.CONWAY_LEDGER`. Byron's
    ledger is DEFER-LOW (``ByronBlockNotSupported``); Shelley to Babbage have no
    ported rules and raise ``NotImplementedError`` naming that (DEFER-LOW).
    """
    found = _ERA_LEDGER_OVERRIDES.get().get(era)
    if found is not None:
        return found
    _register_real_era_ledgers()
    found = _REAL_ERA_LEDGERS.get(era)
    if found is not None:
        return found
    if era == CardanoEra.BYRON:
        raise ByronBlockNotSupported("ledger (Byron applyChainTick/applyBlockLedgerResult)")
    raise NotImplementedError(
        f"the {era.name} ledger (IsLedger/ApplyBlock of ShelleyBlock): {_PRE_CONWAY_OWNER}"
    )


def _complete_ledger_config(partial_cfg: Any, ei: EpochInfo) -> Any:
    from vibe.cardano.consensus.hardfork.combinator.basics import complete_ledger_config

    return complete_ledger_config(partial_cfg, ei)


def _tick_one(
    ei: EpochInfo,
    slot: int,
    evs: ComputeLedgerEvents,
    era: CardanoEra,
    partial_cfg: Any,
    st: Any,
) -> LedgerResult[Any]:
    """``tickOne``: the era's ``applyChainTickLedgerResult`` with its completed config.

    Ledger-table diffs (``prependDiffs``, ``forgetLedgerTables``) are the
    LedgerDB's concern (plan module 6.3).

    Haskell: ``tickOne`` (Ledger.hs:216-238).
    """
    res = era_ledger(era).apply_chain_tick_ledger_result(
        evs, _complete_ledger_config(partial_cfg, ei), slot, st
    )
    return LedgerResult(_inject_events(era, res), res.lr_result)


def apply_chain_tick(
    evs: ComputeLedgerEvents, cfg: HardForkLedgerConfig, slot: int, st: HardForkLedgerState
) -> LedgerResult[TickedHardForkLedgerState]:
    """``applyChainTickLedgerResult``: ``extendToSlot``, then tick the current era.

    The telescope first crosses every boundary at or before ``slot``
    (:func:`~vibe.cardano.consensus.hardfork.combinator.state.extend_to_slot`),
    then the (new) current era is ticked with its config completed by the
    ``EpochInfo`` of the **unextended** state (``epochInfoLedger cfg st``),
    exactly as Haskell binds ``ei``. The ``TransitionInfo`` bundled with the
    ticked state is ``mostRecentTransitionInfo`` of the **extended** state
    (Ledger.hs:177-205 explains why). Events are tagged with the era.

    Haskell: ``IsLedger LedgerState (HardForkBlock xs)``
    ``applyChainTickLedgerResult`` (Ledger.hs:168-209) and ``tickOne``
    (Ledger.hs:216-238).
    """
    ei = epoch_info_ledger(cfg, st)
    extended = extend_to_slot(cfg, slot, st)
    era = era_of_index(len(extended.past))
    cur = extended.current
    res = _tick_one(ei, slot, evs, era, cfg.per_era[era], cur.current_state)
    return LedgerResult(
        res.lr_events,
        TickedHardForkLedgerState(
            transition=most_recent_transition_info(cfg, extended),
            per_era=HardForkState(extended.past, Current(cur.current_start, res.lr_result)),
        ),
    )


_PRAOS_ERAS = frozenset({CardanoEra.BABBAGE, CardanoEra.CONWAY})


def _era_protocol_ledger_view(era: CardanoEra, cfg: Any, st: Any) -> Any:
    """The era's ``protocolLedgerView``; ``cfg`` is its completed ledger config.

    Babbage and Conway: the Praos instance (plan module 3.11a). Shelley to
    Alonzo: the TPraos instance (plan module 3.18, DEFER-LOW). Byron: DEFER-LOW.
    """
    if era in _PRAOS_ERAS:
        from vibe.cardano.consensus.forecast import protocol_ledger_view as praos_view

        return praos_view(cfg, st)
    if era == CardanoEra.BYRON:
        raise ByronBlockNotSupported("ledger view (Byron protocolLedgerView)")
    raise NotImplementedError(
        f"TPraos protocolLedgerView of {era.name} lands in m7.3.18-tpraos-validation"
    )


def protocol_ledger_view(cfg: HardForkLedgerConfig, st: TickedHardForkLedgerState) -> Any:
    """The hard fork ``protocolLedgerView``: the current era's view, with the transition.

    A ``HardForkLedgerView`` whose telescope has the ticked state's past
    bounds and, as its current state, the era's ``protocolLedgerView`` under
    the era config completed with ``epochInfoPrecomputedTransitionInfo`` of
    the ticked telescope and its transition.

    Haskell: ``LedgerSupportsProtocol (HardForkBlock xs)``, ``protocolLedgerView``
    (Ledger.hs:448-473).
    """
    from vibe.cardano.consensus.hardfork.combinator.protocol import HardForkLedgerView

    per_era = st.per_era
    era = era_of_index(len(per_era.past))
    ei = epoch_info_precomputed_transition_info(cfg.shape, st.transition, per_era)
    view = _era_protocol_ledger_view(
        era, _complete_ledger_config(cfg.per_era[era], ei), per_era.current.current_state
    )
    return HardForkLedgerView(
        st.transition, HardForkState(per_era.past, Current(per_era.current.current_start, view))
    )


def _era_ledger_view_forecast_at(era: CardanoEra, cfg: Any, st: Any) -> Any:
    """The era's ``ledgerViewForecastAt``; ``cfg`` is its completed ledger config.

    Babbage and Conway: the Praos instance
    (:func:`vibe.cardano.consensus.forecast.ledger_view_forecast_at`, plan module
    3.11a). Shelley to Alonzo: the TPraos instance (plan module 3.18, DEFER-LOW).
    Byron: DEFER-LOW.
    """
    if era in _PRAOS_ERAS:
        from vibe.cardano.consensus.forecast import ledger_view_forecast_at as praos_forecast

        return praos_forecast(cfg, st)
    if era == CardanoEra.BYRON:
        raise ByronBlockNotSupported("ledger view forecast (Byron ledgerViewForecastAt)")
    raise NotImplementedError(
        f"TPraos ledgerViewForecastAt of {era.name} lands in m7.3.18-tpraos-validation"
    )


def ledger_view_forecast_at(cfg: HardForkLedgerConfig, st: HardForkLedgerState) -> Any:
    """The hard fork ``ledgerViewForecastAt``: the current era's forecast, with its transition.

    ``forecastOne`` of the current era: the era's ``ledgerViewForecastAt``
    under its config completed with ``epochInfoLedger cfg st``, annotated with
    the era's tip (``annForecastTip``) and the era's end when
    ``singleEraTransition'`` knows it (``annForecastEnd = mkUpperBound params
    start <$> ...``). ``mkHardForkForecast`` then gives, for a slot ``sno``
    (``oneForecast``):

    * no known end: ``TransitionUnknown tip`` over the era's view at ``sno``
      (``endUnknown``);
    * a known end after ``sno``: ``TransitionKnown (boundEpoch end)``
      (``beforeKnownEnd``);
    * ``sno`` at or after a known end of the last era the code knows:
      ``OutsideForecastRange {at, boundSlot end, sno}``.

    The past eras are the state's own (``shiftView``). An era's own forecast
    raises its ``OutsideForecastRange`` past its ``maxFor``.

    Not ported: the forecast across a known era end into the next era
    (``afterKnownEnd`` over ``crossEraForecastWith``, the ``CrossEraForecaster``
    of ``hardForkEraTranslation``) raises ``NotImplementedError`` (plan module
    3.18; gap entry "the forge loop's ledger view is the forecast from the
    ledger state at bcPrevPoint", docs/specs/gaps/consensus.md).

    Haskell: ``LedgerSupportsProtocol (HardForkBlock xs)``, ``ledgerViewForecastAt``
    (Ledger.hs:475-520), ``mkHardForkForecast`` and ``oneForecast``
    (Ledger.hs:534-620).
    """
    from vibe.cardano.consensus.forecast import Forecast, OutsideForecastRange
    from vibe.cardano.consensus.hardfork.combinator.protocol import HardForkLedgerView
    from vibe.cardano.consensus.hardfork.combinator.state import (
        TransitionKnown,
        TransitionUnknown,
        _ledger_tip_slot,
        _single_era_transition,
    )
    from vibe.cardano.consensus.hardfork.history.summary import mk_upper_bound

    ei = epoch_info_ledger(cfg, st)
    i = len(st.past)
    era = era_of_index(i)
    cur = st.current
    start = cur.current_start
    params = cfg.shape.eras[i]
    era_forecast = _era_ledger_view_forecast_at(
        era, _complete_ledger_config(cfg.per_era[i], ei), cur.current_state
    )
    tip = _ledger_tip_slot(cur.current_state)
    end_epoch = _single_era_transition(cfg, i, cur)
    end = None if end_epoch is None else mk_upper_bound(params, start, end_epoch)
    last_known_era = i + 1 >= len(cfg.shape.eras)

    def view_of(transition: TransitionInfo, view: Any) -> HardForkLedgerView:
        return HardForkLedgerView(transition, HardForkState(st.past, Current(start, view)))

    def forecast_for(sno: int) -> HardForkLedgerView:
        if end is None:
            return view_of(TransitionUnknown(tip), era_forecast.forecast_for(sno))
        if sno < end.bound_slot:
            return view_of(TransitionKnown(end.bound_epoch), era_forecast.forecast_for(sno))
        if last_known_era:
            raise OutsideForecastRange(
                outside_forecast_at=era_forecast.forecast_at,
                outside_forecast_max_for=end.bound_slot,
                outside_forecast_for=sno,
            )
        raise NotImplementedError(
            f"forecast of slot {sno} across the {era.name} era's end at slot "
            f"{end.bound_slot} (crossEraForecast): plan module 3.18"
        )

    return Forecast(era_forecast.forecast_at, forecast_for)


def _era_apply_block_ledger_result_with_validation(
    policy: ValidationPolicy,
    evs: ComputeLedgerEvents,
    era: CardanoEra,
    partial_cfg: Any,
    ei: EpochInfo,
    blk: CardanoBlock,
    st: Any,
) -> LedgerResult[Any] | object:
    """The matched era's ``applyBlockLedgerResultWithValidation doValidate opts cfg block st``.

    ``cfg`` is ``completeLedgerConfig'' ei`` of the era's partial config
    (``distribLedgerConfig``). ``Except`` is a return value here, as in the
    ledger's ``apply_block_either``: a :class:`LedgerResult` is the ``Right``
    (the era's new ledger state, its events tagged with the era), anything
    else is the era's ``LedgerErr``. The era's instance is :func:`era_ledger`'s
    (Conway: plan module 4.25; Shelley to Babbage and Byron: DEFER-LOW).

    Haskell: ``apply`` (Ledger.hs:298-314).
    """
    res = era_ledger(era).apply_block_ledger_result_with_validation(
        policy, evs, _complete_ledger_config(partial_cfg, ei), blk, st
    )
    if not isinstance(res, LedgerResult):
        return res
    return LedgerResult(_inject_events(era, res), res.lr_result)


def apply_block_ledger_result_with_validation(
    policy: ValidationPolicy,
    evs: ComputeLedgerEvents,
    cfg: HardForkLedgerConfig,
    blk: CardanoBlock,
    st: TickedHardForkLedgerState,
) -> LedgerResult[HardForkLedgerState]:
    """``applyBlockLedgerResultWithValidation``: ``match`` the block's era, then ``apply``.

    A block from another era than the ticked state's current one raises
    :class:`HardForkLedgerErrorWrongEra` (the block's era first, the
    ledger's second), before any era code runs; ``applyChainTick`` has
    already crossed into the next era if the block's slot is in it. In the
    matched era the era's own rules run with its config completed by
    ``epochInfoPrecomputedTransitionInfo``, and their ``LedgerErr`` becomes
    :class:`HardForkLedgerErrorFromEra` (``injectLedgerError``). The result is
    the telescope with the era's new state as its current one.

    Haskell: ``applyBlockLedgerResultWithValidation`` (Ledger.hs:251-274) and
    ``apply`` (Ledger.hs:298-314).
    """
    per_era = st.per_era
    mismatch = match_era(blk.era_index, per_era)
    if mismatch is not None:
        raise HardForkLedgerErrorWrongEra(mismatch)
    era = era_of_index(blk.era_index)
    ei = epoch_info_precomputed_transition_info(cfg.shape, st.transition, per_era)
    res = _era_apply_block_ledger_result_with_validation(
        policy, evs, era, cfg.per_era[era], ei, blk, per_era.current.current_state
    )
    if not isinstance(res, LedgerResult):
        raise HardForkLedgerErrorFromEra(era, res)
    return LedgerResult(
        res.lr_events,
        HardForkState(per_era.past, Current(per_era.current.current_start, res.lr_result)),
    )


def apply_block_ledger_result(
    evs: ComputeLedgerEvents,
    cfg: HardForkLedgerConfig,
    blk: CardanoBlock,
    st: TickedHardForkLedgerState,
) -> LedgerResult[HardForkLedgerState]:
    """``applyBlockLedgerResult``: apply ``blk`` with its era's ledger rules, ``ValidateAll``.

    Raises :class:`HardForkLedgerErrorWrongEra` when the block's era differs
    from the ticked state's current era, and :class:`HardForkLedgerErrorFromEra`
    when the era's rules reject it.

    Haskell: ``applyBlockLedgerResult = defaultApplyBlockLedgerResult``
    (Ledger.hs:276; Ledger/Abstract.hs:151-159).
    """
    return apply_block_ledger_result_with_validation(VALIDATE_ALL, evs, cfg, blk, st)


def reapply_block_ledger_result(
    evs: ComputeLedgerEvents,
    cfg: HardForkLedgerConfig,
    blk: CardanoBlock,
    st: TickedHardForkLedgerState,
) -> LedgerResult[HardForkLedgerState]:
    """``reapplyBlockLedgerResult``: re-apply a block already known valid; never a verdict.

    :func:`apply_block_ledger_result_with_validation` under ``ValidateNone``.
    Any ``Left`` (a wrong-era block or an era error) is a bug: Haskell calls
    ``error "reapplyBlockLedgerResult: can't be from other era"``, raised here
    as ``RuntimeError``.

    Haskell: ``reapplyBlockLedgerResult = defaultReapplyBlockLedgerResult (const
    (error ...))`` (Ledger.hs:278-284; Ledger/Abstract.hs:161-171).
    """
    try:
        return apply_block_ledger_result_with_validation(ValidateNone(), evs, cfg, blk, st)
    except HardForkLedgerError as e:
        raise RuntimeError("reapplyBlockLedgerResult: can't be from other era") from e


def _era_envelope_checks(tlc: Any, ledger_view: Any, era: CardanoEra, hdr: Any, view: Any) -> None:
    """``additionalEnvelopeChecks cfg (unwrapLedgerView view) hdr`` in the header's era.

    ``cfg`` is the era's item of ``distribTopLevelConfig ei tlc``, with ``ei``
    the ``EpochInfo`` the ledger view implies
    (``epochInfoPrecomputedTransitionInfo`` of the ledger config's shape, the
    view's transition and its telescope). For a Shelley-based era this is
    the Praos ``envelopeChecks`` (plan module 3.8b).

    Haskell: the ``ei``, ``cfgs`` and ``aux`` bindings of ``additionalEnvelopeChecks``
    (Ledger.hs:405-428).
    """
    from vibe.cardano.consensus.hardfork.combinator.basics import distrib_top_level_config
    from vibe.cardano.consensus.hardfork.combinator.state import (
        epoch_info_precomputed_transition_info,
    )

    ei = epoch_info_precomputed_transition_info(
        tlc.ledger.shape, ledger_view.transition, ledger_view.per_era
    )
    cfg = distrib_top_level_config(ei, tlc)[era]
    hdr.additional_envelope_checks(cfg, view)


def additional_envelope_checks(tlc: Any, ledger_view: Any, hdr: Any) -> None:
    """The hard fork block's ``additionalEnvelopeChecks``: the header's era must be the
    ledger view's current era, then that era's own checks.

    ``ledger_view`` is a ``HardForkLedgerView``; ``hdr`` a ``HardForkHeader``
    (:mod:`vibe.cardano.consensus.hardfork.combinator.block`). An era mismatch
    raises :class:`HardForkEnvelopeErrWrongEra` with the header's era first and
    the ledger view's second (``Match.bihcmap singleEraInfo ledgerViewInfo``);
    an era's own failure is wrapped in :class:`HardForkEnvelopeErrFromEra`.

    Haskell: ``additionalEnvelopeChecks`` of ``ValidateEnvelope (HardForkBlock xs)``
    (Ledger.hs:392-440).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import era_of_index
    from vibe.cardano.consensus.hardfork.combinator.state import match_era

    per_era = ledger_view.per_era
    mismatch = match_era(hdr.era_index, per_era)
    if mismatch is not None:
        raise HardForkEnvelopeErrWrongEra(mismatch)
    era = era_of_index(hdr.era_index)
    era_header = hdr.header
    try:
        _era_envelope_checks(tlc, ledger_view, era, era_header, per_era.current.current_state)
    except type(era_header).other_header_envelope_error() as e:
        raise HardForkEnvelopeErrFromEra(era, e) from e
