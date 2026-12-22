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

Forward references (contracts not on this PR's base; named in annotations only,
never imported until the branch is rebased onto them): ``WithOrigin`` (m7.7.0 ``network.block``);
``ShelleyLedgerState``, ``ShelleyLedgerConfig`` (plan module 3.12,
``consensus/shelley/ledger.py``).

Filled in by plan module 3.11 (``m7.3.11-ledger-view-forecast``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from vibe.cardano.consensus.protocol.praos import PraosLedgerView

__haskell_api__ = "Ouroboros.Consensus.Forecast"

_OWNER = "m7.3.11-ledger-view-forecast"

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


def map_forecast[A, B](f: Callable[[A], B], forecast: Forecast[A]) -> Forecast[B]:
    """Haskell: ``mapForecast`` (F:30-35)."""
    raise NotImplementedError(_OWNER)


def trivial_forecast(ledger_state: object) -> Forecast[None]:
    """``constantForecastOf () (getTipSlot x)``: a forecast of nothing.

    Haskell: ``trivialForecast`` (F:41-42).
    """
    raise NotImplementedError(_OWNER)


def constant_forecast_of[A](value: A, at: WithOrigin[int]) -> Forecast[A]:
    """Haskell: ``constantForecastOf = constantForecastInRange Nothing`` (F:48-49)."""
    raise NotImplementedError(_OWNER)


def constant_forecast_in_range[A](
    range_: int | None, value: A, at: WithOrigin[int]
) -> Forecast[A]:
    """Haskell: ``constantForecastInRange`` (F:55-76)."""
    raise NotImplementedError(_OWNER)


def cross_era_forecast_bound(
    current_tip: WithOrigin[int],
    transition_slot: int,
    current_lookahead: int,
    next_lookahead: int,
) -> int:
    """The exclusive forecast bound across an era transition.

    Haskell: ``crossEraForecastBound`` (F:174-200).
    """
    raise NotImplementedError(_OWNER)


def protocol_ledger_view(
    cfg: ShelleyLedgerConfig, ticked_state: ShelleyLedgerState
) -> PraosLedgerView:
    """The ledger view of a ticked Shelley-based state: ``nesPd`` and the size and version
    protocol parameters.

    Haskell: ``protocolLedgerView`` of ``class LedgerSupportsProtocol`` (LSP:29-32);
    the Praos instance (SSP:86-98).
    """
    raise NotImplementedError(_OWNER)


def ledger_view_forecast_at(
    cfg: ShelleyLedgerConfig, ledger_state: ShelleyLedgerState
) -> Forecast[PraosLedgerView]:
    """Forecast the Praos ledger view from a ledger state.

    ``for == at``: ``currentForecast``; ``for < succWithOrigin at + stabilityWindow``:
    ``futureForecast``; otherwise ``OutsideForecastRange``.

    Haskell: ``ledgerViewForecastAt`` of ``class LedgerSupportsProtocol`` (LSP:69-73);
    the Praos instance (SSP:100-127).
    """
    raise NotImplementedError(_OWNER)
