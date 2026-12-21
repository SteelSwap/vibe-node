"""Ledger forecast for consensus: contract for ``Cardano.Ledger.Shelley.API.Forecast``.

Consensus (m7.3.0a ``consensus.forecast``, ``ledger_view_forecast_at``) reads the pool
distribution, the header/body size limits and the protocol version through a
``Forecast``: ``current_forecast`` from the current state, ``future_forecast`` after
ticking the state to a later slot with TICKF (which only crosses epoch boundaries and
never runs the reward pulser). Consensus bounds how far ahead it may ask.

For Conway the forecast record is ``BabbageForecast``
(Cardano.Ledger.Conway.Forecast, ``type Forecast t ConwayEra = BabbageForecast t
ConwayEra``). ``Forecast`` below is that record. The ``Timeline`` tag is a phantom type
in Haskell and does not change the record.

Haskell: Cardano.Ledger.Shelley.API.Forecast
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Forecast.hs).

Forward references (not on ``main`` yet; named in annotations only, never imported):
``ProtVer``, ``Globals`` (m7.4.0a ``ledger.core.base_types``).
"""

# ruff: noqa: F821

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibe.cardano.ledger.core.state.pool_distr import PoolDistr

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__haskell_api__ = "Cardano.Ledger.Shelley.API.Forecast"

_OWNER = "m7.4.24-tick-tickf-forecast"


class Timeline(enum.Enum):
    """Whether a forecast is for the current slot or a future one (a type-level tag).

    Haskell: Cardano.Ledger.Shelley.API.Forecast.Timeline
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Forecast.hs:53-54).
    """

    CURRENT = enum.auto()
    FUTURE = enum.auto()


@dataclass(frozen=True, slots=True)
class BabbageForecast:
    """The Babbage/Conway forecast: pool distribution, size limits, protocol version.

    Haskell: Cardano.Ledger.Babbage.Forecast.BabbageForecast
    (vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Forecast.hs:39-45),
    the Conway ``Forecast``
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Forecast.hs:20-26).
    """

    bf_pool_distr: PoolDistr
    bf_max_block_header_size: int
    bf_max_block_body_size: int
    bf_protocol_version: ProtVer


Forecast = BabbageForecast
"""The Conway era's ``Forecast t era``."""


@dataclass(frozen=True, slots=True)
class ChainChecksPParams:
    """The parameters the chain checks need (header/body size limits, protocol version).

    Haskell: Cardano.Ledger.Chain.ChainChecksPParams
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Chain.hs:32-38).
    """

    cc_max_bh_size: int
    cc_max_bb_size: int
    cc_protocol_version: ProtVer


def mk_forecast(nes: NewEpochState) -> Forecast:
    """Read the forecast fields from a ``NewEpochState`` (``mkBabbageForecast``).

    Haskell: Cardano.Ledger.Babbage.Forecast.mkBabbageForecast
    (vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Forecast.hs:54-64).
    """
    raise NotImplementedError(_OWNER)


def current_forecast(nes: NewEpochState) -> Forecast:
    """The forecast for the slot of ``nes`` itself.

    Haskell: Cardano.Ledger.Shelley.API.Forecast.currentForecast
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Forecast.hs:80-82).
    """
    raise NotImplementedError(_OWNER)


def future_forecast(globals_: Globals, slot: int, nes: NewEpochState) -> Forecast:
    """TICKF ``nes`` to ``slot``, then read the forecast. TICKF cannot fail.

    Haskell: Cardano.Ledger.Shelley.API.Forecast.futureForecast
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Forecast.hs:84-95);
    TICKF: Cardano.Ledger.Conway.Rules.Tickf
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Tickf.hs).
    """
    raise NotImplementedError(_OWNER)


def forecast_chain_checks(forecast: Forecast) -> ChainChecksPParams:
    """The chain-check parameters carried by a forecast.

    Haskell: Cardano.Ledger.Shelley.API.Forecast.forecastChainChecks
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Forecast.hs:103-110).
    """
    raise NotImplementedError(_OWNER)
