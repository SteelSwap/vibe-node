"""Cardano.Ledger.Allegra.Translation -- ``translateEra`` from Shelley to Allegra.

The Shelley parameters and updates carry over unchanged (``coerce``). The
redeem (AVVM) outputs the Byron/Shelley translation stashed go back to the
reserves (``returnRedeemAddrsToReserves``): consensus passes them in as the
UTxO of the stowed state and deletes them from the ledger tables
(``translateLedgerStateShelleyToAllegraWrapper``,
:mod:`vibe.cardano.consensus.hardfork.cardano.can_hard_fork`). vibe holds no
Byron address type, so only an empty stash is supported (a Byron genesis
with no AVVM balances);
a non-empty one raises ``ByronUTxONotTranslated``.

Haskell: vendor/cardano-ledger/eras/allegra/impl/src/Cardano/Ledger/Allegra/Translation.hs
(``shelleyToAllegraAVVMsToDelete``, ``TranslateEra AllegraEra NewEpochState``);
``returnRedeemAddrsToReserves``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/NewEpochState.hs:126-145).

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.state_codec import UndecodedTerm
from vibe.cardano.ledger.eras.shelley._translation import translate_pre_conway_new_epoch_state
from vibe.cardano.ledger.eras.shelley.api.byron_translation import ByronUTxONotTranslated
from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState, NewEpochState

__all__ = [
    "return_redeem_addrs_to_reserves",
    "shelley_to_allegra_avvms_to_delete",
    "translate_new_epoch_state",
]

_EMPTY_MAP = b"\xa0"


def shelley_to_allegra_avvms_to_delete(nes: NewEpochState) -> UTxO:
    """``shelleyToAllegraAVVMsToDelete = stashedAVVMAddresses``.

    The stash is a ``UTxO`` (the Byron/Shelley translation's) or, decoded from
    disk, the undecoded ``UTxO ShelleyEra`` term (its ``TxOut`` CBOR is
    m7.1.8's); only the empty one is read.
    """
    stash = nes.stashed_avvm_addresses
    if isinstance(stash, UTxO):
        if stash.un_utxo:
            raise ByronUTxONotTranslated("the stashed AVVM addresses are not empty")
        return stash
    if isinstance(stash, UndecodedTerm) and bytes(stash.raw) == _EMPTY_MAP:
        return UTxO({})
    raise ByronUTxONotTranslated("the stashed AVVM addresses are not empty")


def return_redeem_addrs_to_reserves(es: EpochState) -> EpochState:
    """``returnRedeemAddrsToReserves``: move the redeem outputs' coin from the UTxO to the reserves.

    The UTxO is the stowed AVVM set (see the module docstring); with no
    output there is nothing to move. An output would need
    ``isBootstrapRedeemer`` of its Byron address (``ByronUTxONotTranslated``).
    """
    us = es.es_l_state.ls_utxo_state
    if us.utxos_utxo.un_utxo:
        raise ByronUTxONotTranslated("returnRedeemAddrsToReserves of a non-empty UTxO")
    return es


def translate_new_epoch_state(nes: NewEpochState) -> NewEpochState:
    """``TranslateEra AllegraEra NewEpochState``: ``nesEs = translateEra' ctxt
    (returnRedeemAddrsToReserves (nesEs nes))``, ``stashedAVVMAddresses = ()``.
    """

    def same(x: Any) -> Any:
        return x

    returned = replace(nes, nes_es=return_redeem_addrs_to_reserves(nes.nes_es))
    return translate_pre_conway_new_epoch_state(returned, "Shelley", same, same)
