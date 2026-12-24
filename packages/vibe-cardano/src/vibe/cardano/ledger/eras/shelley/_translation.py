"""The pre-Conway ``translateEra`` pieces every era shares (Allegra, Mary, Alonzo, Babbage).

Each of these eras keeps the cert state and instant stake as they are
(``ShelleyAccounts``, ``PState``, ``ShelleyInstantStake``: ``coerce``) and
translates the ``ShelleyGovState`` with the era's ``PParams`` upgrade
(:func:`vibe.cardano.ledger.eras.shelley.governance.translate_shelley_gov_state`).
A gov state the ``NewEpochState`` codec kept undecoded is typed first, with
the previous era's codec.

Haskell: the ``TranslateEra`` instances of
vendor/cardano-ledger/eras/{allegra,mary,alonzo,babbage}/impl/src/Cardano/Ledger/*/Translation.hs.

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.ledger.core.translation import (
    translate_epoch_state,
    translate_new_epoch_state,
    translate_utxo_state,
)
from vibe.cardano.ledger.eras.shelley.governance import (
    ShelleyGovState,
    decode_shelley_gov_state,
    translate_shelley_gov_state,
)
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__all__ = ["shelley_gov_state_of", "translate_pre_conway_new_epoch_state"]


def shelley_gov_state_of(gov: Any, era: str) -> ShelleyGovState:
    """The era's ``ShelleyGovState``: typed as given, or decoded from the codec's undecoded term."""
    if isinstance(gov, ShelleyGovState):
        return gov
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import UndecodedGovState

    if isinstance(gov, UndecodedGovState):
        return decode_shelley_gov_state(bytes(gov.raw), era)
    raise TypeError(f"a {era} GovState is a ShelleyGovState, got {type(gov).__name__}")


def translate_pre_conway_new_epoch_state(
    nes: NewEpochState,
    from_era: str,
    translate_pp: Callable[[Any], Any],
    translate_ppu: Callable[[Any], Any],
) -> NewEpochState:
    """``translateEra`` of a ``NewEpochState`` into Allegra, Mary, Alonzo or Babbage.

    ``from_era`` names the previous era (its gov-state codec); ``translate_pp``
    and ``translate_ppu`` are the era's ``TranslateEra PParams`` and the
    update's translation (``ProposedPPUpdates``).
    """

    def gov(g: Any) -> ShelleyGovState:
        return translate_shelley_gov_state(
            shelley_gov_state_of(g, from_era), translate_pp, translate_ppu
        )

    def same(x: Any) -> Any:
        return x

    return translate_new_epoch_state(
        nes,
        lambda es: translate_epoch_state(es, lambda us: translate_utxo_state(us, gov, same), same),
    )
