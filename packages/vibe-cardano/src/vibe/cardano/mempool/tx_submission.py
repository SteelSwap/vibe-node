"""The mempool as TxSubmission sees it: ``getMempoolReader``, ``getMempoolWriter`` and the thread bridge (m7.8.7b).

Haskell: the "TxSubmission integration" section of ``Ouroboros.Consensus.NodeKernel``
(``vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel.hs``,
``NodeKernel.hs`` below; ouroboros-consensus 88ae3dbc, 5.5.0.0, cardano-node 11.2.4).
The record types are m7.7.0's (:mod:`vibe.cardano.network.txsubmission.mempool`).
``vibe.cardano.node.kernel_api.get_mempool_reader``/``get_mempool_writer``
return the two adapters built here.

**Generic.** Both adapters work for any block type: ``txId``,
``txForgetValidated`` and ``txWireSize`` come from the block's class
instances, which Python passes as one object (:class:`TxSubmissionInstances`;
the mock block's ``vibe.cardano.testing.mock_ledger.SimpleBlockMempool`` is
one, the Cardano instance of M7.8.9 will be another). Nothing here knows the
Cardano ``GenTxId``.

**The thread bridge (vibe-only).** In Haskell the TxSubmission inbound
thread runs ``addTxs`` itself: it waits in the mempool's FIFOs and on a full
mempool, and a ``killThread`` of that thread (the peer's connection going
down) unwinds ``withMVar`` and frees the FIFOs (``Mempool/Update.hs:81-110``).
vibe's inbound is an asyncio coroutine, and ``MempoolImpl.add_tx`` blocks its
thread. So :meth:`MempoolWriter.mempool_add_txs` runs the batch in a thread
forked in the caller's ``vibe.core.resource_registry.ResourceRegistry``
(:func:`call_in_registry_thread`) and awaits it without blocking the event
loop:

* the thread is *not linked*: an ``ExnMempoolTimeout`` (or any other
  exception) ends that one peer's inbound, as in Haskell, where it leaves the
  mini-protocol thread and the mux takes the connection down; it does not
  reach the registry's owner;
* cancelling the awaiting coroutine cancels the thread through the registry
  (``cancel_thread``, which throws ``AsyncCancelled`` into it) and waits for
  it to end, so the coroutine finishes only once the FIFOs are free; the
  wait runs on asyncio's default executor so the loop keeps running, and a
  second cancel does not cut it short;
* closing the registry cancels the thread too, as ``closeRegistry`` cancels
  every thread it owns (RR:1312-1359), and then *cancels* the awaiting
  coroutine: it ends with ``asyncio.CancelledError``, even if the thread was
  cancelled before its body ran. The worker's ``AsyncCancelled`` is a
  ``SystemExit``, which asyncio re-raises out of the event loop; it is never
  handed to the coroutine, so only that one inbound ends, as only the
  inbound thread ends in Haskell.

The registry must be one the event loop's thread may fork in (its owner, or
a thread it forked). ``AsyncCancelled`` lands at the worker's next Python
bytecode, so a blocked add (in a FIFO or on a full mempool) and a validation
in Python code both end at once; a long call into C code (a native hash, a
native script evaluator) runs to its end first. The state ``TMVar`` and the
FIFOs are brackets (``vibe.core.resource_registry.general_bracket``,
m7.8.7c), so the cancel frees them whichever bytecode it lands on.

**The reader waits off the event loop (m7.8.7c).** ``mempoolGetSnapshot`` is
``atomically (getSnapshot mempool)``, a ``readTMVar`` that waits while an add
or a sync holds the state. :meth:`MempoolReader.mempool_get_snapshot` is a
coroutine: it first tries the read on the loop without waiting (an
``orElse``-style transaction that answers "would wait" instead of
``retry``), which is the common case and costs no thread; if the state is
held, it runs the waiting ``atomically`` in a registry thread
(:func:`atomically_off_loop`, label :data:`READER_THREAD_LABEL`), so
other coroutines (keep-alive, chain-sync of other peers) keep running. The
node's LocalTxMonitor reads the mempool the same way
(``vibe.cardano.mempool.node_ledger``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from vibe.cardano.mempool.api import (
    Mempool,
    MempoolAddTxResult,
    MempoolTxAdded,
    MempoolTxRejected,
    TicketNo,
    add_txs,
    zero_ticket_no,
)
from vibe.core.resource_registry import AsyncCancelled, ResourceRegistry
from vibe.core.stm import BLOCKING, RetryTransaction, atomically

__haskell_module__ = "Ouroboros.Consensus.NodeKernel"

__all__ = [
    "BRIDGE_THREAD_LABEL",
    "READER_THREAD_LABEL",
    "MempoolReader",
    "MempoolReaderSnapshot",
    "MempoolWriter",
    "TxSubmissionInstances",
    "atomically_off_loop",
    "call_in_registry_thread",
    "partition_tx_ids",
]

#: The label of the thread :meth:`MempoolWriter.mempool_add_txs` forks per batch.
BRIDGE_THREAD_LABEL = "TxSubmission.mempoolAddTxs"

#: The label of the thread :meth:`MempoolReader.mempool_get_snapshot` forks when it must wait.
READER_THREAD_LABEL = "TxSubmission.mempoolGetSnapshot"

_WOULD_WAIT = object()


class TxSubmissionInstances(Protocol):
    """The block's class methods the two adapters use (the constraints of NodeKernel.hs:576-583, 611-618).

    * ``LedgerSupportsMempool``'s ``txForgetValidated`` (SupportsMempool.hs:204);
    * ``HasTxId (GenTx blk)``'s ``txId`` (SupportsMempool.hs:278-293);
    * ``TxLimits``'s ``txWireSize`` (SupportsMempool.hs:399-400), the size
      TxSubmission announces.
    """

    def tx_forget_validated(self, vtx: Any) -> Any: ...
    def tx_id(self, tx: Any) -> Any: ...
    def tx_wire_size(self, tx: Any) -> int: ...


# ---------------------------------------------------------------------------
# getMempoolReader (NodeKernel.hs:576-609)
# ---------------------------------------------------------------------------


class MempoolReaderSnapshot:
    """``convertSnapshot``: a mempool ``MempoolSnapshot`` as TxSubmission's (NodeKernel.hs:590-609).

    Implements ``vibe.cardano.network.txsubmission.mempool.MempoolSnapshot``
    with ``txid = GenTxId blk``, ``tx = Validated (GenTx blk)``, ``idx = TicketNo``.
    """

    __slots__ = ("_inst", "_snap")

    def __init__(self, inst: TxSubmissionInstances, snap: Any) -> None:
        self._inst = inst
        self._snap = snap

    def mempool_tx_ids_after(self, idx: TicketNo) -> list[tuple[Any, TicketNo, int]]:
        """``[(txId (txForgetValidated tx), idx', txWireSize (txForgetValidated tx)) | (tx, idx', _msr) <- snapshotTxsAfter idx]``.

        Haskell: NodeKernel.hs:600-606.
        """
        inst = self._inst
        out: list[tuple[Any, TicketNo, int]] = []
        for vtx, idx2, _msr in self._snap.snapshot_txs_after(idx):
            tx = inst.tx_forget_validated(vtx)
            out.append((inst.tx_id(tx), idx2, inst.tx_wire_size(tx)))
        return out

    def mempool_lookup_tx(self, idx: TicketNo) -> Any | None:
        """``mempoolLookupTx = snapshotLookupTx`` (NodeKernel.hs:607)."""
        return self._snap.snapshot_lookup_tx(idx)

    def mempool_has_tx(self, tx_id: Any) -> bool:
        """``mempoolHasTx = snapshotHasTx`` (NodeKernel.hs:608)."""
        return self._snap.snapshot_has_tx(tx_id)


class MempoolReader:
    """``getMempoolReader``: ``TxSubmissionMempoolReader (GenTxId blk) (Validated (GenTx blk)) TicketNo m``.

    Haskell: NodeKernel.hs:576-589. Implements
    ``vibe.cardano.network.txsubmission.mempool.TxSubmissionMempoolReader``.
    NodeToNode.hs maps ``txForgetValidated`` over it for both TxSubmission
    sides (``map_tx_submission_mempool_reader``, NodeToNode.hs:345, 373).
    ``registry`` is vibe-only: the registry a waiting read runs in (module
    docstring). Building the reader touches neither.
    """

    __slots__ = ("_inst", "_mempool", "_registry")

    def __init__(
        self, mempool: Mempool, inst: TxSubmissionInstances, registry: ResourceRegistry
    ) -> None:
        self._mempool = mempool
        self._inst = inst
        self._registry = registry

    @property
    def mempool_zero_idx(self) -> TicketNo:
        """``mempoolZeroIdx = zeroTicketNo`` (NodeKernel.hs:586)."""
        return zero_ticket_no

    async def mempool_get_snapshot(self) -> MempoolReaderSnapshot:
        """``mempoolGetSnapshot = convertSnapshot <$> getSnapshot mempool`` (NodeKernel.hs:587).

        Run in its own ``atomically``, as the inbound does (``Inbound/V1.hs:250``).
        It waits without bound while a writer holds the state, as Haskell's
        ``readTMVar`` does, but in a registry thread: the event loop keeps
        running (module docstring).
        """
        snap = await atomically_off_loop(
            self._registry, READER_THREAD_LABEL, self._mempool.get_snapshot
        )
        return MempoolReaderSnapshot(self._inst, snap)

    def mempool_get_snapshot_stm(self, tx: Any) -> MempoolReaderSnapshot:
        """The ``mempoolGetSnapshot`` STM action itself, inside the caller's transaction ``tx``.

        ``convertSnapshot <$> getSnapshot mempool`` (NodeKernel.hs:587); the
        same ``getSnapshot`` (``readTMVar``, so it retries while a writer
        holds the state, Init.hs:116). The outbound side composes it with its
        control message (``timeoutWithControlMessage``, m7.7.11a;
        ``vibe.cardano.network.txsubmission.mempool.TxSubmissionMempoolReaderSTM``).
        """
        return MempoolReaderSnapshot(self._inst, self._mempool.get_snapshot(tx))


# ---------------------------------------------------------------------------
# getMempoolWriter (NodeKernel.hs:611-634)
# ---------------------------------------------------------------------------


def partition_tx_ids(
    inst: TxSubmissionInstances, results: Sequence[MempoolAddTxResult]
) -> tuple[list[Any], list[tuple[Any, tuple[()]]]]:
    """``partitionTxIds = partitionEithers . map getTxId`` (NodeKernel.hs:626-634).

    ``MempoolTxAdded tx _`` is ``Left (txId (txForgetValidated tx))``;
    ``MempoolTxRejected tx _reason`` is ``Right (txId tx, ())``: the
    rejection reason is dropped (Haskell's error type is ``()``).
    """
    accepted: list[Any] = []
    rejected: list[tuple[Any, tuple[()]]] = []
    for r in results:
        if isinstance(r, MempoolTxAdded):
            accepted.append(inst.tx_id(inst.tx_forget_validated(r.validated)))
        elif isinstance(r, MempoolTxRejected):
            rejected.append((inst.tx_id(r.tx), ()))
        else:  # pragma: no cover - MempoolAddTxResult has two constructors
            raise TypeError(f"not a MempoolAddTxResult: {r!r}")
    return accepted, rejected


class MempoolWriter:
    """``getMempoolWriter``: ``TxSubmissionMempoolWriter (GenTxId blk) (GenTx blk) TicketNo m ()``.

    Haskell: NodeKernel.hs:611-624. Implements
    ``vibe.cardano.network.txsubmission.mempool.TxSubmissionMempoolWriter``.
    ``registry`` is vibe-only: the registry the bridge forks its threads in
    (module docstring).
    """

    __slots__ = ("_inst", "_mempool", "_registry")

    def __init__(
        self, mempool: Mempool, inst: TxSubmissionInstances, registry: ResourceRegistry
    ) -> None:
        self._mempool = mempool
        self._inst = inst
        self._registry = registry

    def tx_id(self, tx: Any) -> Any:
        """``Inbound.txId = txId`` (NodeKernel.hs:621)."""
        return self._inst.tx_id(tx)

    async def mempool_add_txs(
        self, txs: list[Any]
    ) -> tuple[list[Any], list[tuple[Any, tuple[()]]]]:
        """``mempoolAddTxs = \\txs -> partitionTxIds <$> addTxs mempool txs`` (NodeKernel.hs:622-623).

        ``addTxs`` adds one by one on behalf of a remote peer (``mapM (addTx
        mempool AddTxForRemotePeer)``, API.hs:354-360), in a registry thread
        (module docstring). An exception from an add (``ExnMempoolTimeout``
        past the hard limit, Update.hs:284-292) stops the batch and propagates;
        the txs added before it stay. ``mapM`` over no txs does nothing, so an
        empty batch forks no thread.
        """
        if not txs:
            return [], []
        mempool = self._mempool
        batch = list(txs)
        results = await call_in_registry_thread(
            self._registry, BRIDGE_THREAD_LABEL, lambda: add_txs(mempool, batch)
        )
        return partition_tx_ids(self._inst, results)


# ---------------------------------------------------------------------------
# The bridge (vibe-only)
# ---------------------------------------------------------------------------


async def atomically_off_loop[A](
    registry: ResourceRegistry, label: str, stm: Callable[[Any], A]
) -> A:
    """``atomically stm`` for a coroutine: on the event loop if it need not wait, else in a registry thread.

    The first attempt runs on the loop as ``stm `orElse` pure wouldWait``:
    a ``retry`` answers "would wait" instead of blocking the loop's thread.
    Only then is the waiting ``atomically`` (without bound, as Haskell's)
    run in a thread of ``registry`` (:func:`call_in_registry_thread`, so a
    cancel of the coroutine or a close of the registry ends it). ``stm``
    must not write before it can ``retry`` (the mempool's reads do not
    write at all), as ``orElse`` would roll such writes back and this does
    not. Vibe-only: the reason is the asyncio inbound (module docstring).
    """

    def without_waiting(tx: Any) -> Any:
        try:
            return stm(tx)
        except RetryTransaction:
            return _WOULD_WAIT

    value = atomically(without_waiting)
    if value is _WOULD_WAIT:
        value = await call_in_registry_thread(
            registry, label, lambda: atomically(stm, max_retries=BLOCKING)
        )
    return value


async def call_in_registry_thread[A](
    registry: ResourceRegistry, label: str, action: Callable[[], A]
) -> A:
    """Run blocking ``action`` in a thread of ``registry`` and await its result (vibe-only; module docstring).

    The thread is forked with ``fork_thread`` (not linked), so its exception
    is re-raised here only. The outcome reaches this coroutine as a
    ``waitThread`` would see it (``waitThread = wait . threadAsync``,
    RR:1289): only once the thread has ended in the registry's sense, its
    resource removed by ``body'``'s ``finally unregisterThread``
    (RR:1333-1337), so a coroutine that has the result sees
    ``count_resources()`` without the thread (``Thread.add_done_callback``,
    m7.8.11b). If the awaiting coroutine is cancelled, the thread is
    cancelled (``cancel_thread``, at most
    ``vibe.core.resource_registry.THREAD_CANCEL_GRACE_S``) before the
    ``CancelledError`` propagates; a further cancel during that wait does not
    cut it short.

    If the registry closes (or releases everything) first, the awaiting
    coroutine is *cancelled*: it ends with ``asyncio.CancelledError``. It never
    sees the worker's ``AsyncCancelled``, a ``SystemExit`` that asyncio would
    re-raise out of the event loop and so end every coroutine on it; in
    Haskell ``closeRegistry`` ends only the threads the registry owns
    (RR:1312-1359), here the one inbound that runs ``addTxs``
    (NodeKernel.hs:622-623). A thread cancelled before its body runs ends
    with ``AsyncCancelled`` as its outcome, which cancels the wait the same
    way. A resource allocated before the thread, whose release cancels the
    wait, still ends it if the thread outlives the cancel's grace:
    ``releaseAllBy`` cancels the threads first, then frees the other
    resources newest first, so that release comes only once the thread has
    ended or its grace has run out.
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future[A] = loop.create_future()

    def settle(ok: bool, value: Any) -> None:
        if done.done():
            return
        if ok:
            done.set_result(value)
        elif value is None or isinstance(value, AsyncCancelled):
            done.cancel()  # the registry ended the thread: this coroutine is cancelled
        else:
            done.set_exception(value)

    def post(ok: bool, value: Any) -> None:
        try:
            loop.call_soon_threadsafe(settle, ok, value)
        except RuntimeError:  # the loop is closed: nobody is waiting any more
            pass

    key, _ = registry.allocate(lambda _rid: None, lambda _r: post(False, None))
    try:
        thread = registry.fork_thread(label, action)

        def ended() -> None:  # in the ending thread, after unregisterThread
            try:
                value = thread.wait_thread()  # does not block: the thread has ended
            except BaseException as exc:  # the thread's outcome, handed to the coroutine
                post(False, exc)
            else:
                post(True, value)

        thread.add_done_callback(ended)
        try:
            return await done
        except asyncio.CancelledError:
            waiter = asyncio.ensure_future(asyncio.to_thread(thread.cancel_thread))
            while not waiter.done():
                try:
                    await asyncio.shield(waiter)
                except asyncio.CancelledError:
                    continue  # cancelled again: still wait for the thread to end
            raise
    finally:
        registry.release(key)
