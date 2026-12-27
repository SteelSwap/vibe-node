"""What TxSubmission needs from the mempool: the reader and writer records.

Contract module (M7 rework plan §2.2 and §2.3 row 20, owner m7.7.0). The N2N
tx-submission outbound side (m7.7.11) reads the mempool through
:class:`TxSubmissionMempoolReader`; the inbound side (m7.7.6) adds txs through
:class:`TxSubmissionMempoolWriter`. The mempool session builds both
(``Ouroboros.Consensus.NodeKernel.getMempoolReader``/``getMempoolWriter``,
m7.8.7). For Cardano, ``txid`` is ``GenTxId``, ``tx`` is ``GenTx`` and
``idx`` is the mempool's ``TicketNo``.

Haskell:

* ``Ouroboros.Network.TxSubmission.Mempool.Reader``
  (vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/TxSubmission/Mempool/Reader.hs)
* ``TxSubmissionMempoolWriter`` from
  ``Ouroboros.Network.TxSubmission.Inbound.V2.Types``, re-exported by
  ``Ouroboros.Network.TxSubmission.Inbound.V1`` (the 11.2.4 default inbound)
  (vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/TxSubmission/Inbound/V2/Types.hs).

``m x`` actions are coroutines. ``mempoolGetSnapshot`` is an ``STM`` read
that the inbound runs in its own ``atomically``, and that read waits while a
mempool writer holds the state, so it is a coroutine too (m7.8.7c): an
implementation waits off the event loop. The snapshot's own methods are pure.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any, Generic, Protocol, TypeVar, runtime_checkable

__haskell_api__ = "Ouroboros.Network.TxSubmission.Mempool.Reader"

__all__ = [
    "MempoolSnapshot",
    "TxSubmissionMempoolReader",
    "TxSubmissionMempoolReaderSTM",
    "TxSubmissionMempoolWriter",
    "map_mempool_snapshot",
    "map_tx_submission_mempool_reader",
]

TxId = TypeVar("TxId")
Tx = TypeVar("Tx")
Tx2 = TypeVar("Tx2")
Idx = TypeVar("Idx")
Err = TypeVar("Err")


class MempoolSnapshot(Protocol[TxId, Tx, Idx]):
    """A pure snapshot of the mempool contents.

    ``idx`` is a mempool-local sequence number: ``mempool_tx_ids_after``
    gives the txs added after a known index, and ``mempool_lookup_tx`` may
    return ``None`` for an index seen in an earlier snapshot whose tx has
    since been removed.

    Haskell: ``MempoolSnapshot`` record (Reader.hs:39-58).
    """

    def mempool_tx_ids_after(self, idx: Idx) -> list[tuple[TxId, Idx, int]]:
        """``mempoolTxIdsAfter``: ``(txid, idx, SizeInBytes)`` of every later tx."""
        ...

    def mempool_lookup_tx(self, idx: Idx) -> Tx | None:
        """``mempoolLookupTx``."""
        ...

    def mempool_has_tx(self, tx_id: TxId) -> bool:
        """``mempoolHasTx``."""
        ...


class TxSubmissionMempoolReader(Protocol[TxId, Tx, Idx]):
    """Read access to the mempool for tx submission.

    Haskell: ``TxSubmissionMempoolReader txid tx idx m`` record (Reader.hs:11-27).
    """

    async def mempool_get_snapshot(self) -> MempoolSnapshot[TxId, Tx, Idx]:
        """``atomically mempoolGetSnapshot``: an atomic snapshot of the contents.

        May wait (while the mempool's state is held), without blocking the
        event loop.
        """
        ...

    @property
    def mempool_zero_idx(self) -> Idx:
        """``mempoolZeroIdx``: ``mempool_tx_ids_after`` of it lists every tx."""
        ...


@runtime_checkable
class TxSubmissionMempoolReaderSTM(TxSubmissionMempoolReader[TxId, Tx, Idx], Protocol):
    """A reader that also gives ``mempoolGetSnapshot`` as an STM action (vibe-only, m7.7.11a).

    Haskell's field ``mempoolGetSnapshot :: STM m (MempoolSnapshot txid tx
    idx)`` (Reader.hs:19-22) is one STM action that callers compose: the
    outbound side runs it inside ``timeoutWithControlMessage``'s
    transaction, so its blocking ``MsgRequestTxIds`` waits for the mempool
    and for ``Terminate`` at once (Outbound.hs:164-169). The record above
    gives the field as a coroutine (``atomically mempoolGetSnapshot``) and
    keeps exactly Haskell's two members, so this sub-Protocol adds the
    action itself. Readers the outbound is given implement it
    (``vibe.cardano.mempool.tx_submission.MempoolReader``, the mapped reader
    below, ``null_mempool.EmptyMempoolReader``,
    ``simple_mempool.SimpleMempoolReader``). ``tx`` is a
    ``vibe.core.stm.Transaction``, typed ``Any`` so this contract imports
    only the standard library.
    """

    def mempool_get_snapshot_stm(self, tx: Any) -> MempoolSnapshot[TxId, Tx, Idx]:
        """The ``mempoolGetSnapshot`` STM action, run inside the caller's transaction ``tx``.

        It may ``retry`` (the node's mempool waits while a writer holds the
        state) and never writes.
        """
        ...


@dataclasses.dataclass(frozen=True, slots=True)
class _MappedMempoolSnapshot(Generic[TxId, Tx, Tx2, Idx]):
    """``snap { mempoolLookupTx = fmap f . mempoolLookupTx snap }``."""

    f: Callable[[Tx], Tx2]
    snap: MempoolSnapshot[TxId, Tx, Idx]

    def mempool_tx_ids_after(self, idx: Idx) -> list[tuple[TxId, Idx, int]]:
        return self.snap.mempool_tx_ids_after(idx)

    def mempool_lookup_tx(self, idx: Idx) -> Tx2 | None:
        tx = self.snap.mempool_lookup_tx(idx)
        return None if tx is None else self.f(tx)

    def mempool_has_tx(self, tx_id: TxId) -> bool:
        return self.snap.mempool_has_tx(tx_id)


def map_mempool_snapshot(
    f: Callable[[Tx], Tx2], snap: MempoolSnapshot[TxId, Tx, Idx]
) -> MempoolSnapshot[TxId, Tx2, Idx]:
    """Map ``f`` over the txs a snapshot returns; ids, indices and sizes are kept.

    Haskell: ``mapMempoolSnapshot`` (Reader.hs:60-67), which replaces only
    ``mempoolLookupTx``.
    """
    return _MappedMempoolSnapshot(f, snap)


@dataclasses.dataclass(frozen=True, slots=True)
class _MappedMempoolReader(Generic[TxId, Tx, Tx2, Idx]):
    """``rdr { mempoolGetSnapshot = mapMempoolSnapshot f <$> mempoolGetSnapshot rdr }``."""

    f: Callable[[Tx], Tx2]
    rdr: TxSubmissionMempoolReader[TxId, Tx, Idx]

    async def mempool_get_snapshot(self) -> MempoolSnapshot[TxId, Tx2, Idx]:
        return map_mempool_snapshot(self.f, await self.rdr.mempool_get_snapshot())

    def mempool_get_snapshot_stm(self, tx: Any) -> MempoolSnapshot[TxId, Tx2, Idx]:
        """``mapMempoolSnapshot f <$> mempoolGetSnapshot rdr`` inside ``tx``.

        Needs a :class:`TxSubmissionMempoolReaderSTM` underneath.
        """
        return map_mempool_snapshot(self.f, self.rdr.mempool_get_snapshot_stm(tx))  # type: ignore[attr-defined]

    @property
    def mempool_zero_idx(self) -> Idx:
        return self.rdr.mempool_zero_idx


def map_tx_submission_mempool_reader(
    f: Callable[[Tx], Tx2], rdr: TxSubmissionMempoolReader[TxId, Tx, Idx]
) -> TxSubmissionMempoolReader[TxId, Tx2, Idx]:
    """Map ``f`` over every snapshot the reader takes.

    Consensus uses it to hand the outbound side ``txForgetValidated``
    (``Ouroboros.Consensus.Network.NodeToNode``).

    Haskell: ``mapTxSubmissionMempoolReader`` (Reader.hs:29-37).
    """
    return _MappedMempoolReader(f, rdr)


class TxSubmissionMempoolWriter(Protocol[TxId, Tx, Err]):
    """Write access to the mempool for tx submission inbound.

    Haskell: ``TxSubmissionMempoolWriter txid tx idx m err`` record
    (Inbound/V2/Types.hs:773-795). The phantom ``idx`` parameter is dropped.
    """

    def tx_id(self, tx: Tx) -> TxId:
        """``txId``: used to check a received tx matches the txid announced for it."""
        ...

    async def mempool_add_txs(self, txs: list[Tx]) -> tuple[list[TxId], list[tuple[TxId, Err]]]:
        """``mempoolAddTxs``: add in order; each tx is accepted or rejected on its own.

        Returns the ids of the accepted txs, and each rejected tx's id with
        its error. Waits while the mempool is full, as ``addTx`` does.
        """
        ...
