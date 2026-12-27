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

``mk_forecast``, ``current_forecast`` and ``forecast_chain_checks`` are filled
in by plan module 3.11a (the ledger view at the ledger tip); ``future_forecast``
(TICKF) by m7.4.24.

Forward references (not on ``main`` yet; named in annotations only, never imported):
``ProtVer``, ``Globals`` (m7.4.0a ``ledger.core.base_types``); ``ChainChecksPParams``
(Haskell ``Cardano.Ledger.Chain``; defined once, by m7.4.0a, in
``ledger.eras.shelley.api.validation`` next to ``chain_checks``).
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


def mk_forecast(nes: NewEpochState) -> Forecast:
    """Read the forecast fields from a ``NewEpochState`` (``mkBabbageForecast``).

    ``nesPd`` and the current pparams' ``maxBHSize``, ``maxBBSize`` and
    ``protocolVersion`` (``curPParamsEpochStateL``).

    Haskell: Cardano.Ledger.Babbage.Forecast.mkBabbageForecast
    (vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Forecast.hs:54-64).
    """
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state

    pp = cur_pparams_epoch_state(nes.nes_es)
    return BabbageForecast(
        bf_pool_distr=nes.nes_pd,
        bf_max_block_header_size=pp.cpp_max_b_h_size,
        bf_max_block_body_size=pp.cpp_max_b_b_size,
        bf_protocol_version=pp.cpp_protocol_version,
    )


def current_forecast(nes: NewEpochState) -> Forecast:
    """The forecast for the slot of ``nes`` itself: ``mkForecast`` at ``Current``.

    Haskell: Cardano.Ledger.Shelley.API.Forecast.currentForecast
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Forecast.hs:80-82).
    """
    return mk_forecast(nes)


def future_forecast(globals_: Globals, slot: int, nes: NewEpochState) -> Forecast:
    """TICKF ``nes`` to ``slot``, then read the forecast. TICKF cannot fail.

    ``either (absurd . NE.head) (mkForecast @era @Future) $ runReader globals $
    applySTS @(EraRule "TICKF" era) (TRC ((), nes, slot))``: ``applySTS`` validates
    everything and discards the events; TICKF's ``PredicateFailure`` is ``Void``, so a
    failure is impossible (an ``AssertionError`` here). The rule is Conway's
    (``eras.conway.rules.tickf``); its boundary branch needs the typed
    ``ConwayGovState``.

    Haskell: Cardano.Ledger.Shelley.API.Forecast.futureForecast
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Forecast.hs:84-95);
    TICKF: Cardano.Ledger.Conway.Rules.Tickf
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Tickf.hs:20-66).
    """
    from vibe.cardano.ledger.eras.conway.rules.tickf import TICKF
    from vibe.cardano.ledger.small_steps import TRC, STSFailures, apply_sts

    out = apply_sts(TICKF, TRC((), nes, slot), globals_)
    if isinstance(out, STSFailures):  # PredicateFailure TICKF is Void
        raise AssertionError(f"TICKF failed: {out.failures!r}")
    return mk_forecast(out)


def forecast_chain_checks(forecast: Forecast) -> ChainChecksPParams:
    """The chain-check parameters carried by a forecast.

    Haskell: Cardano.Ledger.Shelley.API.Forecast.forecastChainChecks
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Forecast.hs:103-110).
    """
    from vibe.cardano.ledger.eras.shelley.api.validation import ChainChecksPParams

    return ChainChecksPParams(
        cc_max_b_h_size=forecast.bf_max_block_header_size,
        cc_max_b_b_size=forecast.bf_max_block_body_size,
        cc_protocol_version=forecast.bf_protocol_version,
    )
