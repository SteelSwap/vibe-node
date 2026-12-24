"""Cardano.Ledger.Alonzo.Translation -- ``translateEra`` from Mary to Alonzo.

The translation context is the Alonzo genesis: ``translateEra
(AlonzoGenesisWrapper upgradeArgs _) = upgradePParams upgradeArgs`` for the
current, previous and future parameters; each proposed update is upgraded
with ``def`` (no Alonzo field set).

Haskell: vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Translation.hs.

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from typing import Any

from vibe.cardano.ledger.eras.alonzo.pparams import (
    upgrade_alonzo_pparams,
    upgrade_alonzo_pparams_update,
)
from vibe.cardano.ledger.eras.shelley._translation import translate_pre_conway_new_epoch_state
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__all__ = ["translate_new_epoch_state"]


def translate_new_epoch_state(ctx: Any, nes: NewEpochState) -> NewEpochState:
    """``TranslateEra AlonzoEra NewEpochState``; ``ctx`` is the ``AlonzoGenesis``."""
    return translate_pre_conway_new_epoch_state(
        nes,
        "Mary",
        lambda pp: upgrade_alonzo_pparams(ctx, pp),
        upgrade_alonzo_pparams_update,
    )
