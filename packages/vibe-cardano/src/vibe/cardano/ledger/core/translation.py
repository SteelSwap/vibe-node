"""Cardano.Ledger.Core.Translation -- the shared shape of the ledger's ``translateEra``.

Each era's ``Translation`` module (``vibe.cardano.ledger.eras.<era>.translation``)
translates a ``NewEpochState`` of the previous era record by record:
``NewEpochState`` → ``EpochState`` → ``LedgerState`` → ``UTxOState`` and the
cert state. The records that only carry their fields across
(``nesEL``, ``nesBprev``, ``nesBcur``, ``nesRu``, ``nesPd``, the chain account
state, ``SnapShots``, ``NonMyopic``, the deposits, fees and donation) are the
same in every era; :func:`translate_new_epoch_state` rebuilds that shape and
calls the era's functions for the rest.

``upgradeTxOut`` is the identity on vibe's ``CompactTxOut``: an output is
held as its MemPack bytes, and every era's ``upgradeTxOut`` keeps the compact
constructor and its bytes (``TxOutCompact`` → ``TxOutCompact'`` from Mary to
Alonzo, the same constructors from Alonzo on, scripts through
``translateTimelock``, which keeps the memoized bytes; Shelley's
``CompactForm Coin`` and Mary's ada-only ``CompactValue`` pack alike).

Haskell: ``Cardano.Ledger.Core.Translation`` (``class TranslateEra``,
``translateEra'``;
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/Translation.hs)
and the per-era ``TranslateEra`` instances
(vendor/cardano-ledger/eras/{allegra,mary,alonzo,babbage,conway}/impl/src/Cardano/Ledger/*/Translation.hs).

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.tx_out import CompactTxOut
from vibe.cardano.ledger.eras.shelley.ledger_state import (
    EpochState,
    LedgerState,
    NewEpochState,
    UTxOState,
)

__all__ = [
    "translate_epoch_state",
    "translate_new_epoch_state",
    "translate_utxo",
    "translate_utxo_state",
    "upgrade_tx_out",
]


def upgrade_tx_out(txout: CompactTxOut) -> CompactTxOut:
    """``upgradeTxOut``: the same output (see the module docstring)."""
    return txout


def translate_utxo(utxo: UTxO) -> UTxO:
    """``TranslateEra era UTxO``: ``UTxO (upgradeTxOut <$> unUTxO utxo)``."""
    return utxo


def translate_utxo_state(
    us: UTxOState,
    translate_gov_state: Callable[[Any], Any],
    translate_instant_stake: Callable[[Any], Any],
) -> UTxOState:
    """``TranslateEra era UTxOState``: UTxO, gov state and instant stake translated, the rest kept."""
    return UTxOState(
        utxos_utxo=translate_utxo(us.utxos_utxo),
        utxos_deposited=us.utxos_deposited,
        utxos_fees=us.utxos_fees,
        utxos_gov_state=translate_gov_state(us.utxos_gov_state),
        utxos_instant_stake=translate_instant_stake(us.utxos_instant_stake),
        utxos_donation=us.utxos_donation,
    )


def translate_epoch_state(
    es: EpochState,
    translate_utxo_state_: Callable[[UTxOState], UTxOState],
    translate_cert_state: Callable[[Any], Any],
) -> EpochState:
    """``TranslateEra era EpochState``: the ``LedgerState`` translated; account state,
    ``SnapShots`` (``SnapShots {..}``) and ``NonMyopic`` kept.
    """
    ls = es.es_l_state
    return EpochState(
        es_chain_account_state=es.es_chain_account_state,
        es_l_state=LedgerState(
            ls_utxo_state=translate_utxo_state_(ls.ls_utxo_state),
            ls_cert_state=translate_cert_state(ls.ls_cert_state),
        ),
        es_snapshots=es.es_snapshots,
        es_non_myopic=es.es_non_myopic,
    )


def translate_new_epoch_state(
    nes: NewEpochState, translate_epoch_state_: Callable[[EpochState], EpochState]
) -> NewEpochState:
    """``TranslateEra era NewEpochState``: ``nesEs`` translated; ``stashedAVVMAddresses = ()``."""
    return replace(nes, nes_es=translate_epoch_state_(nes.nes_es), stashed_avvm_addresses=None)
