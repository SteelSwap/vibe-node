"""A simple in-memory mempool: Haskell's ``Ouroboros.Network.TxSubmission.Mempool.Simple``.

Haskell: ouroboros-network f4bf3dd0 (2.1.1.0),
``ouroboros-network/lib/Ouroboros/Network/TxSubmission/Mempool/Simple.hs``
(``Simple.hs`` below). The network library ships it in its main library
(``ouroboros-network.cabal:265``); its tests run ``txSubmissionOutbound``
over it, and so do ours (``tests/network/test_txsubmission_outbound.py``)
and the replay of the Haskell-computed outbound vectors
(``tests/conformance/network/test_txsubmission_outbound_vectors.py``). The
node itself reads its own mempool (``vibe.cardano.mempool.tx_submission``).

The mempool is one ``TVar`` (``vibe.core.stm.TVar``) holding an immutable
:class:`MempoolSeq`; a writer replaces the value in a transaction, as
Haskell's tests ``modifyTVar`` it. Ported: ``MempoolSeq``, ``WithIndex``,
``empty``, ``new``, ``read`` and ``getReader`` (Simple.hs:45-125). Not
ported: ``getWriter``/``getWriterWithCtx`` (Simple.hs:141-248), which only
the V2 inbound's tests use.
"""

# Haskell module: Ouroboros.Network.TxSubmission.Mempool.Simple

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from vibe.core.stm import TVar, atomically

__all__ = [
    "Mempool",
    "MempoolSeq",
    "SimpleMempoolReader",
    "SimpleMempoolSnapshot",
    "WithIndex",
    "empty",
    "get_reader",
    "new",
    "read",
]

TxId = TypeVar("TxId")
Tx = TypeVar("Tx")


@dataclass(frozen=True, slots=True)
class WithIndex(Generic[Tx]):
    """``WithIndex { getIdx :: !Integer, getTx :: !tx }`` (Simple.hs:45-46)."""

    get_idx: int
    get_tx: Tx


@dataclass(frozen=True, slots=True)
class MempoolSeq(Generic[TxId, Tx]):
    """``MempoolSeq`` (Simple.hs:48-57).

    ``mempool_set`` caches the txids, ``mempool_seq`` holds every tx with its
    index, ``next_idx`` is larger than the index of the last element.
    """

    mempool_set: frozenset[TxId]
    mempool_seq: tuple[WithIndex[Tx], ...]
    next_idx: int


@dataclass(frozen=True, slots=True)
class Mempool(Generic[TxId, Tx]):
    """``newtype Mempool m txid tx = Mempool (StrictTVar m (MempoolSeq txid tx))`` (Simple.hs:61)."""

    var: TVar


def empty() -> Mempool[Any, Any]:
    """``empty``: no txs, ``nextIdx = -1`` (Simple.hs:64-65).

    As in Haskell, a tx added at ``nextIdx`` of an ``empty`` mempool gets
    index ``-1``, which ``mempoolTxIdsAfter mempoolZeroIdx`` (``> -1``) does
    not list; ``new get_tx_id []`` starts at ``0``.
    """
    return Mempool(TVar(MempoolSeq(frozenset(), (), -1)))


def new(get_tx_id: Callable[[Tx], TxId], txs: Sequence[Tx]) -> Mempool[TxId, Tx]:
    """``new getTxId txs``: indices ``0 .. n-1``, ``nextIdx = n`` (Simple.hs:68-82)."""
    seq = tuple(WithIndex(i, tx) for i, tx in enumerate(txs))
    return Mempool(TVar(MempoolSeq(frozenset(get_tx_id(tx) for tx in txs), seq, len(seq))))


def read(mempool: Mempool[TxId, Tx]) -> list[Tx]:
    """``read``: the txs, in order (``readTVarIO``, Simple.hs:85-86)."""
    ms: MempoolSeq[TxId, Tx] = atomically(lambda tx: tx.read(mempool.var))
    return [w.get_tx for w in ms.mempool_seq]


@dataclass(frozen=True, slots=True)
class SimpleMempoolSnapshot(Generic[TxId, Tx]):
    """``getSnapshot`` of one ``MempoolSeq`` (Simple.hs:107-125); a ``MempoolSnapshot``."""

    get_tx_id: Callable[[Tx], TxId]
    get_tx_size: Callable[[Tx], int]
    ms: MempoolSeq[TxId, Tx]

    def mempool_tx_ids_after(self, idx: int) -> list[tuple[TxId, int, int]]:
        """Every entry whose index is ``> idx``, in sequence order (Simple.hs:111-120)."""
        return [
            (self.get_tx_id(w.get_tx), w.get_idx, self.get_tx_size(w.get_tx))
            for w in self.ms.mempool_seq
            if w.get_idx > idx
        ]

    def mempool_lookup_tx(self, idx: int) -> Tx | None:
        """The first entry with index ``idx`` (``find``, Simple.hs:121-122)."""
        for w in self.ms.mempool_seq:
            if w.get_idx == idx:
                return w.get_tx
        return None

    def mempool_has_tx(self, tx_id: TxId) -> bool:
        """``txid `Set.member` mempoolSet`` (Simple.hs:123-124)."""
        return tx_id in self.ms.mempool_set


@dataclass(frozen=True, slots=True)
class SimpleMempoolReader(Generic[TxId, Tx]):
    """``getReader getTxId getTxSize mempool`` (Simple.hs:89-105).

    A ``TxSubmissionMempoolReaderSTM``: the STM action and the coroutine read
    the same ``TVar``. Reading a ``TVar`` never retries, so the coroutine
    runs on the event loop.
    """

    get_tx_id: Callable[[Tx], TxId]
    get_tx_size: Callable[[Tx], int]
    mempool: Mempool[TxId, Tx]

    @property
    def mempool_zero_idx(self) -> int:
        """``mempoolZeroIdx = -1``: ``mempoolTxIdsAfter (-1)`` lists every tx (Simple.hs:98-101)."""
        return -1

    def mempool_get_snapshot_stm(self, tx: Any) -> SimpleMempoolSnapshot[TxId, Tx]:
        """``mempoolGetSnapshot = getSnapshot <$> readTVar mempool`` (Simple.hs:104-105), inside ``tx``."""
        return SimpleMempoolSnapshot(self.get_tx_id, self.get_tx_size, tx.read(self.mempool.var))

    async def mempool_get_snapshot(self) -> SimpleMempoolSnapshot[TxId, Tx]:
        """``atomically mempoolGetSnapshot``."""
        return atomically(self.mempool_get_snapshot_stm)


def get_reader(
    get_tx_id: Callable[[Tx], TxId],
    get_tx_size: Callable[[Tx], int],
    mempool: Mempool[TxId, Tx],
) -> SimpleMempoolReader[TxId, Tx]:
    """``getReader`` (Simple.hs:89-105)."""
    return SimpleMempoolReader(get_tx_id, get_tx_size, mempool)
