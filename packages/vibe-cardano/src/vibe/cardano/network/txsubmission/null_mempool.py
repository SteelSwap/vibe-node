"""A mempool reader and writer that hold nothing, for the inbound side until the mempool lands.

The inbound side needs ``TxSubmissionMempoolReader`` (``mempoolHasTx``) and
``TxSubmissionMempoolWriter`` (``txId``, ``mempoolAddTxs``). The real ones are
consensus's ``getMempoolReader``/``getMempoolWriter`` over the validating
mempool (ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/
Consensus/NodeKernel.hs:576-640``), plan modules M7.8.7 and M7.8.9. Until then the inbound
side runs against these: the reader's snapshot is always empty (so every
announced txid is requested, as from an empty mempool) and the writer takes
no transaction (``mempoolAddTxs`` returns no accepted and no rejected ids).
Transactions received over node-to-node therefore do not enter the node's
mempool; node-to-client local tx-submission is unaffected. This is a
recorded gap (``docs/specs/gaps/miniprotocols_n2n.md``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.network.txsubmission.cardano_codec import WireGenTx, WireGenTxId

__all__ = ["DiscardingMempoolWriter", "EmptyMempoolReader", "EmptyMempoolSnapshot"]


@dataclass(frozen=True, slots=True)
class EmptyMempoolSnapshot:
    """A ``MempoolSnapshot`` with no transactions."""

    def mempool_tx_ids_after(self, idx: int) -> list[tuple[WireGenTxId, int, int]]:
        """No transactions after any index."""
        return []

    def mempool_lookup_tx(self, idx: int) -> WireGenTx | None:
        """No transaction at any index."""
        return None

    def mempool_has_tx(self, tx_id: WireGenTxId) -> bool:
        """No transaction is in the mempool."""
        return False


@dataclass(frozen=True, slots=True)
class EmptyMempoolReader:
    """A ``TxSubmissionMempoolReader`` of an always-empty mempool."""

    def mempool_get_snapshot(self) -> EmptyMempoolSnapshot:
        """The empty snapshot."""
        return EmptyMempoolSnapshot()

    def mempool_zero_idx(self) -> int:
        """Index 0."""
        return 0


@dataclass(frozen=True, slots=True)
class DiscardingMempoolWriter:
    """A ``TxSubmissionMempoolWriter`` that stores nothing."""

    def tx_id(self, tx: WireGenTx) -> WireGenTxId:
        """``txId``: the id decoded with the transaction."""
        return tx.tx_id

    async def mempool_add_txs(
        self, txs: list[WireGenTx]
    ) -> tuple[list[WireGenTxId], list[tuple[WireGenTxId, Any]]]:
        """Take none of ``txs``: nothing accepted, nothing rejected."""
        return [], []
