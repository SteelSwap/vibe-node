"""Ledger-view forecasting: contract for ``Ouroboros.Consensus.Forecast`` and ``LedgerSupportsProtocol``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a). ChainSync
validates a peer's headers ahead of our ledger tip with a **forecast** of the
ledger view: exact at the tip, and up to (but excluding)
``succWithOrigin at + stabilityWindow``, beyond which forecasting raises
``OutsideForecastRange`` and ChainSync waits.

Haskell sources (cardano-node 11.2.4):

* ``F`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Forecast.hs;
* ``LSP`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/SupportsProtocol.hs;
* ``SSP`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/SupportsProtocol.hs.

Python representation: ``Forecast a`` is a record holding a function; here a
frozen dataclass whose ``forecast_for`` returns the value or raises
:class:`OutsideForecastRange` (``Except OutsideForecastRange a``). The ledger's
own forecast (``SL.currentForecast`` / ``SL.futureForecast``) is a different
type, owned by m7.4.0b.

``protocol_ledger_view`` and ``ledger_view_forecast_at`` are the
``LedgerSupportsProtocol (ShelleyBlock (Praos c) era)`` instance (SSP:79-127),
the instance of the Babbage and Conway eras. The TPraos instance (Shelley to
Alonzo, SSP:39-77) needs ``forecastToTPraosLedgerView`` and the TPraos ledger
view's decentralisation, extra entropy and genesis delegates, which come with
TPraos validation (plan module 3.18, DEFER-LOW). The HFC instance
(``mkHardForkForecast``, ``oneForecast``) is the HFC ledger's (plan module 3.13).

``ShelleyLedgerState``, ``TickedShelleyLedgerState`` and ``ShelleyLedgerConfig``
(``consensus/shelley/ledger.py``, plan module 3.12) are named as ``Any``: that
module is not a contract, so this one may not import it, even for type
checking.

Filled in by plan module 3.11, in two parts: 3.11a (this code: the forecast
type and its bounds, ``protocolLedgerView`` and the ledger view at the tip)
and 3.11b (the ledger view of a later slot, through the ledger's TICKF
``futureForecast``, m7.4.24, and the pool distribution it installs, m7.4.13).
Every row of Haskell's frozen ``ledger_view_forecast`` and ``protocol_ledger_view``
answers is checked in ``tests/conformance/consensus/test_ledger_view_forecast_vectors.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.protocol.praos import PraosLedgerView, forecast_to_praos_ledger_view
from vibe.cardano.network.block import ORIGIN, Origin, WithOrigin

__haskell_api__ = "Ouroboros.Consensus.Forecast"

# --- Consumed types -----------------------------------------------------------
# Defined in the implementation module vibe.cardano.consensus.shelley.ledger
# (m7.3.12); a contract may not import it, even under TYPE_CHECKING.
type ShelleyLedgerConfig = Any
type ShelleyLedgerState = Any
type TickedShelleyLedgerState = Any

__all__ = [
    "Forecast",
    "OutsideForecastRange",
    "constant_forecast_in_range",
    "constant_forecast_of",
    "cross_era_forecast_bound",
    "ledger_view_forecast_at",
    "map_forecast",
    "protocol_ledger_view",
    "trivial_forecast",
]


@dataclass(frozen=True, slots=True)
class Forecast[A]:
    """A forecast of a value from a ledger state at ``forecast_at``.

    Haskell: ``data Forecast a = Forecast {forecastAt, forecastFor}`` (F:24-28).

    Attributes:
        forecast_at: ``forecastAt``: the slot of the ledger state.
        forecast_for: ``forecastFor``: precondition ``NotOrigin s >= forecast_at``;
            raises :class:`OutsideForecastRange` beyond the forecast range.
    """

    forecast_at: WithOrigin[int]
    forecast_for: Callable[[int], A]


@dataclass(eq=True)
class OutsideForecastRange(Exception):
    """The slot is outside the forecast range.

    Haskell: ``data OutsideForecastRange`` (F:78-89).

    Attributes:
        outside_forecast_at: ``outsideForecastAt``: the slot of the ledger state.
        outside_forecast_max_for: ``outsideForecastMaxFor``: the exclusive upper bound.
        outside_forecast_for: ``outsideForecastFor``: the requested slot.
    """

    outside_forecast_at: WithOrigin[int]
    outside_forecast_max_for: int
    outside_forecast_for: int


def _succ_with_origin(at: WithOrigin[int]) -> int:
    """``succWithOrigin``: ``Origin`` is 0, ``At s`` is ``s + 1``."""
    return 0 if isinstance(at, Origin) else at + 1


def _not_origin_ge(slot: int, at: WithOrigin[int]) -> bool:
    """``NotOrigin slot >= at``: every slot is above ``Origin``."""
    return isinstance(at, Origin) or slot >= at


def _ledger_tip_slot(ledger_state: object) -> WithOrigin[int]:
    """``ledgerTipSlot`` / ``getTipSlot`` as a ``WithOrigin``: ``None`` is ``Origin``."""
    slot = ledger_state.ledger_tip_slot()  # type: ignore[attr-defined]
    return ORIGIN if slot is None else slot


def map_forecast[A, B](f: Callable[[A], B], forecast: Forecast[A]) -> Forecast[B]:
    """Apply ``f`` to every forecast value; the forecast's slot is unchanged.

    Haskell: ``mapForecast`` (F:30-35).
    """
    inner = forecast.forecast_for
    return Forecast(forecast.forecast_at, lambda for_: f(inner(for_)))


def trivial_forecast(ledger_state: object) -> Forecast[None]:
    """``constantForecastOf () (getTipSlot x)``: a forecast of nothing.

    ``ledger_state`` is anything with ``ledger_tip_slot()`` (``GetTip``).

    Haskell: ``trivialForecast`` (F:41-42).
    """
    return constant_forecast_of(None, _ledger_tip_slot(ledger_state))


def constant_forecast_of[A](value: A, at: WithOrigin[int]) -> Forecast[A]:
    """Haskell: ``constantForecastOf = constantForecastInRange Nothing`` (F:48-49)."""
    return constant_forecast_in_range(None, value, at)


def constant_forecast_in_range[A](
    range_: int | None, value: A, at: WithOrigin[int]
) -> Forecast[A]:
    """A forecast of one value, unbounded or up to ``succWithOrigin at + range``.

    A slot before ``at`` breaks the precondition: Haskell calls ``error``,
    this raises ``AssertionError``.

    Haskell: ``constantForecastInRange`` (F:55-76).
    """

    def unbounded(for_: int) -> A:
        if _not_origin_ge(for_, at):
            return value
        raise AssertionError("constantForecastOf: precondition violated")

    if range_ is None:
        return Forecast(at, unbounded)
    max_for = _succ_with_origin(at) + range_

    def bounded(for_: int) -> A:
        if for_ >= max_for:
            raise OutsideForecastRange(at, max_for, for_)
        return unbounded(for_)

    return Forecast(at, bounded)


def cross_era_forecast_bound(
    current_tip: WithOrigin[int],
    transition_slot: int,
    current_lookahead: int,
    next_lookahead: int,
) -> int:
    """The exclusive forecast bound across an era transition.

    The earliest slot at which a block can change the ledger: the next block
    of this era (``currentLookahead`` after the slot after the tip), if the
    tip is still before the transition, or the first block of the next era
    (``nextLookahead`` after the transition), whichever is earlier.

    Haskell: ``crossEraForecastBound`` (F:174-200).
    """
    tip_succ = _succ_with_origin(current_tip)
    bound_from_next_era = next_lookahead + transition_slot
    if tip_succ < transition_slot:
        return min(bound_from_next_era, current_lookahead + tip_succ)
    return bound_from_next_era


def protocol_ledger_view(
    cfg: ShelleyLedgerConfig, ticked_state: TickedShelleyLedgerState
) -> PraosLedgerView:
    """The ledger view of a ticked Shelley-based state: ``nesPd`` and the size and version
    protocol parameters.

    Read directly from the ticked ``NewEpochState``: ``plvPoolDistr = nesPd``,
    and ``ppMaxBBSizeL``, ``ppMaxBHSizeL`` and ``ppProtocolVersionL`` of
    ``getPParams nes``. The protocol version is the **ledger's**, not a
    header's. ``cfg`` is unused, as in Haskell.

    Haskell: ``protocolLedgerView`` of ``class LedgerSupportsProtocol`` (LSP:29-32);
    the Praos instance (SSP:86-98).
    """
    from vibe.cardano.consensus.shelley.ledger import get_pparams

    nes = ticked_state.ticked_shelley_ledger_state
    pp = get_pparams(nes)
    return PraosLedgerView(
        plv_pool_distr=nes.nes_pd,
        plv_max_header_size=pp.cpp_max_b_h_size,
        plv_max_body_size=pp.cpp_max_b_b_size,
        plv_protocol_version=pp.cpp_protocol_version,
    )


def ledger_view_forecast_at(
    cfg: ShelleyLedgerConfig, ledger_state: ShelleyLedgerState
) -> Forecast[PraosLedgerView]:
    """Forecast the Praos ledger view from a ledger state.

    ``at`` is the ledger tip's slot and ``maxFor = stabilityWindow +
    succWithOrigin at`` the exclusive upper bound. ``NotOrigin for == at``
    gives ``forecastToPraosLedgerView (currentForecast nes)``; ``for < maxFor``
    gives ``forecastToPraosLedgerView (futureForecast globals for nes)``;
    otherwise ``OutsideForecastRange {at, maxFor, for}``. The branches are
    tested in this order, so ``for`` below ``at`` takes the future branch, as
    in Haskell (the caller's precondition is ``NotOrigin for >= at``).

    The future branch runs the ledger's TICKF (``future_forecast``, m7.4.24),
    which reads ``cfg``'s ``Globals.epoch_info``: ``cfg`` must be the era config
    completed with the HFC summary's ``EpochInfo`` (``completeLedgerConfig'``, as
    the hard-fork ``ledgerViewForecastAt`` does, HardFork/Combinator/Ledger.hs:475-520).
    The partial config's ``dummyEpochInfo`` raises ``RuntimeError`` there.

    Haskell: ``ledgerViewForecastAt`` of ``class LedgerSupportsProtocol`` (LSP:69-73);
    the Praos instance (SSP:100-127).
    """
    from vibe.cardano.ledger.eras.shelley.api.forecast import (
        current_forecast,
        future_forecast,
    )

    nes = ledger_state.shelley_ledger_state
    globals_ = cfg.shelley_ledger_globals
    at = _ledger_tip_slot(ledger_state)
    max_for = globals_.stability_window + _succ_with_origin(at)

    def forecast_for(for_: int) -> PraosLedgerView:
        if not isinstance(at, Origin) and for_ == at:
            return forecast_to_praos_ledger_view(current_forecast(nes))
        if for_ < max_for:
            return forecast_to_praos_ledger_view(future_forecast(globals_, for_, nes))
        raise OutsideForecastRange(
            outside_forecast_at=at,
            outside_forecast_max_for=max_for,
            outside_forecast_for=for_,
        )

    return Forecast(at, forecast_for)
