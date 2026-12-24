"""Cardano.Ledger.Babbage.Translation -- ``translateEra`` from Alonzo to Babbage.

No translation context (``NoGenesis``): the parameters and proposed updates go
through ``upgradePParams ()`` / ``upgradePParamsUpdate ()``
(``upgradeBabbagePParams True``).

Haskell: vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Translation.hs.

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from vibe.cardano.ledger.eras.babbage.pparams import (
    upgrade_babbage_pparams,
    upgrade_babbage_pparams_update,
)
from vibe.cardano.ledger.eras.shelley._translation import translate_pre_conway_new_epoch_state
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__all__ = ["translate_new_epoch_state"]


def translate_new_epoch_state(nes: NewEpochState) -> NewEpochState:
    """``TranslateEra BabbageEra NewEpochState``."""
    return translate_pre_conway_new_epoch_state(
        nes, "Alonzo", upgrade_babbage_pparams, upgrade_babbage_pparams_update
    )
