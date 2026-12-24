"""Cardano.Ledger.Mary.Translation -- ``translateEra`` from Allegra to Mary.

Every record carries over: the parameters and updates by ``coerce``, the
outputs by ``upgradeTxOut`` (``injectCompact`` of the coin, the same bytes).

Haskell: vendor/cardano-ledger/eras/mary/impl/src/Cardano/Ledger/Mary/Translation.hs.

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from typing import Any

from vibe.cardano.ledger.eras.shelley._translation import translate_pre_conway_new_epoch_state
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__all__ = ["translate_new_epoch_state"]


def translate_new_epoch_state(nes: NewEpochState) -> NewEpochState:
    """``TranslateEra MaryEra NewEpochState``."""

    def same(x: Any) -> Any:
        return x

    return translate_pre_conway_new_epoch_state(nes, "Allegra", same, same)
