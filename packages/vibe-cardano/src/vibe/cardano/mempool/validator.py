"""Mempool transaction validator: CBOR decode only, until the ledger rules land.

Implements the TxValidator protocol required by the Mempool. It decodes the
raw CBOR into a pycardano Transaction and rejects bytes that do not decode;
it applies no ledger rules. The previous era dispatch through
``hfc.validate_block`` returned no errors in every production configuration
(the node never passed typed protocol parameters) and was deleted in
m7.4.1. Haskell's ``applyTx`` (MEMPOOL → LEDGER) arrives with m7.4.21 and is
wired into the mempool at the validation cutover (rework plan §4.4).

Haskell reference:
    Ouroboros.Consensus.Ledger.SupportsMempool (applyTx, reapplyTx)
    Ouroboros.Consensus.Mempool.Impl.Pure (pureValidateAndApplyTx)
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


class LedgerTxValidator:
    """Transaction validator for the Mempool's TxValidator protocol.

    Decodes CBOR bytes into a pycardano Transaction; no ledger rules run
    (see the module docstring).

    Args:
        ledger_db: The LedgerDB instance (UTxO state), kept for the
            snapshot/restore hooks.

    Haskell ref:
        Ouroboros.Consensus.Ledger.SupportsMempool.txForgetValidated
        Ouroboros.Consensus.Mempool.Impl.Pure.pureValidateAndApplyTx
    """

    __slots__ = ("_ledger_db",)

    def __init__(self, ledger_db: Any) -> None:
        self._ledger_db = ledger_db

    def validate_tx(self, tx_cbor: bytes, current_slot: int) -> list[str]:
        """Decode a CBOR transaction; return decode errors (empty = accepted).

        Args:
            tx_cbor: Raw CBOR-encoded transaction bytes.
            current_slot: Current slot number (unused until the ledger rules land).

        Returns:
            List of error strings. Empty list means the bytes decoded.
        """
        try:
            from pycardano import Transaction

            Transaction.from_cbor(tx_cbor)
        except Exception as exc:
            return [f"CBOR decode error: {exc}"]
        return []

    def apply_tx(self, tx_cbor: bytes, current_slot: int) -> None:
        """Apply a validated transaction to the cached ledger state.

        For the mempool, this is a no-op -- we don't speculatively
        update the UTxO set. The real application happens when the
        block containing this transaction is added to ChainDB.

        Haskell ref:
            Ouroboros.Consensus.Ledger.SupportsMempool.reapplyTx
            In the Haskell node, applyTx updates a ticked ledger state.
            We defer that to block application for now.
        """
        pass

    def snapshot_state(self) -> Any:
        """Return current state snapshot (unused for now).

        When speculative UTxO tracking is implemented, this will
        capture the cached ledger state for rollback during
        re-validation.
        """
        return None

    def restore_state(self, state: Any) -> None:
        """Restore state from snapshot (unused for now)."""
        pass
