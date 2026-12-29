"""A mempool reader and writer that hold nothing: test doubles for the inbound side.

The inbound side needs ``TxSubmissionMempoolReader`` (``mempoolHasTx``) and
``TxSubmissionMempoolWriter`` (``txId``, ``mempoolAddTxs``). The node runs
consensus's ``getMempoolReader``/``getMempoolWriter`` over its mempool
(ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/
Consensus/NodeKernel.hs:576-640``; ``vibe.cardano.node.kernel_api``, wired by
m7.8.7c). These are for tests of the inbound side alone: the reader's
snapshot is always empty (so every announced txid is requested, as from an
empty mempool) and the writer takes no transaction (``mempoolAddTxs`` returns
no accepted and no rejected ids).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.serialization.gentx import GenTx, GenTxId, gentx_id

__all__ = ["DiscardingMempoolWriter", "EmptyMempoolReader", "EmptyMempoolSnapshot"]


@dataclass(frozen=True, slots=True)
class EmptyMempoolSnapshot:
    """A ``MempoolSnapshot`` with no transactions."""

    def mempool_tx_ids_after(self, idx: int) -> list[tuple[GenTxId, int, int]]:
        """No transactions after any index."""
        return []

    def mempool_lookup_tx(self, idx: int) -> GenTx | None:
        """No transaction at any index."""
        return None

    def mempool_has_tx(self, tx_id: GenTxId) -> bool:
        """No transaction is in the mempool."""
        return False


@dataclass(frozen=True, slots=True)
class EmptyMempoolReader:
    """A ``TxSubmissionMempoolReader`` of an always-empty mempool."""

    async def mempool_get_snapshot(self) -> EmptyMempoolSnapshot:
        """The empty snapshot."""
        return EmptyMempoolSnapshot()

    def mempool_get_snapshot_stm(self, tx: Any) -> EmptyMempoolSnapshot:
        """The empty snapshot, inside ``tx`` (``TxSubmissionMempoolReaderSTM``)."""
        return EmptyMempoolSnapshot()

    @property
    def mempool_zero_idx(self) -> int:
        """Index 0 (an attribute, as the record's ``mempoolZeroIdx :: idx`` field)."""
        return 0


@dataclass(frozen=True, slots=True)
class DiscardingMempoolWriter:
    """A ``TxSubmissionMempoolWriter`` that stores nothing."""

    def tx_id(self, tx: GenTx) -> GenTxId:
        """``txId``: the hard-fork ``GenTxId`` (``gentx_id``, HardFork/Combinator/Mempool.hs:567-573)."""
        return gentx_id(tx)

    async def mempool_add_txs(
        self, txs: list[GenTx]
    ) -> tuple[list[GenTxId], list[tuple[GenTxId, Any]]]:
        """Take none of ``txs``: nothing accepted, nothing rejected."""
        return [], []
