"""``AlonzoUtxoEvent``: the UTXO rule's events, which Conway's UTXO rule emits unchanged.

Haskell: ``data AlonzoUtxoEvent era``
(vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Rules/Utxo.hs:231-240);
Conway's ``type instance EraRuleEvent "UTXO" ConwayEra = Alonzo.AlonzoUtxoEvent ConwayEra``
(Conway/Rules/Utxo.hs:152). ``updateUTxOState`` (Babbage/Rules/Utxo.hs:464-500) emits
``TotalDeposits`` and ``TxUTxODiff`` for a phase-2-valid transaction; the UTXOS events
reach UTXO wrapped in ``UtxosEvent`` (``Embed (UTXOS era) (UTXO era)``,
Conway/Rules/Utxo.hs:302-310).

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = ["AlonzoUtxoEvent", "TotalDeposits", "TxUTxODiff", "UtxosEvent"]


@dataclass(frozen=True, slots=True)
class UtxosEvent:
    """``UtxosEvent (Event (EraRule "UTXOS" era))``: a UTXOS event, wrapped."""

    event: Any


@dataclass(frozen=True, slots=True)
class TotalDeposits:
    """``TotalDeposits (SafeHash EraIndependentTxBody) Coin``: the body hash and the
    deposit change (deposits minus refunds, may be negative) of a phase-2-valid tx.
    """

    tx_body_hash: Any
    deposit_change: Any


@dataclass(frozen=True, slots=True)
class TxUTxODiff:
    """``TxUTxODiff (UTxO era) (UTxO era)``: the UTxO consumed and the UTxO created."""

    consumed: Any
    created: Any


AlonzoUtxoEvent = UtxosEvent | TotalDeposits | TxUTxODiff
"""``data AlonzoUtxoEvent era`` (Alonzo/Rules/Utxo.hs:231-240)."""
