"""Consensus's LocalTxMonitor server: answer a local client from an acquired mempool snapshot.

Haskell: ``Ouroboros.Consensus.MiniProtocol.LocalTxMonitor.Server``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/MiniProtocol/LocalTxMonitor/Server.hs, ouroboros-consensus
88ae3dbc, cardano-node 11.2.4): ``localTxMonitorServer`` (:21-95),
``isSameSnapshot`` (:97-106), ``mkMeasuresMap`` (:108-143) and the four
``MeasureName`` patterns (:145-155). The node builds it in ``mkHandlers``
(``hTxMonitorServer = localTxMonitorServer getMempool``,
ouroboros-consensus-diffusion Ouroboros/Consensus/Network/NodeToClient.hs:145-147)
and runs it with
:func:`vibe.cardano.network.node_to_client.local_tx_monitor.server.local_tx_monitor_server_peer`
(``aTxMonitorServer``, NodeToClient.hs:481-491).

* ``MsgAcquire`` reads the mempool's capacity and snapshot in one STM
  transaction; ``MsgAcquired`` carries ``snapshotSlotNo`` and the cursor
  starts at the whole ``snapshotTxs``.
* ``MsgNextTx`` pops the cursor (``txForgetValidated`` of the head);
  ``MsgHasTx`` and ``MsgGetSizes`` read the *acquired snapshot*, whatever the
  cursor; ``MsgGetMeasures`` sums the measures of the *remaining cursor*
  (Server.hs:75-84), with the snapshot's capacity.
* ``MsgAwaitAcquire`` blocks until the mempool's snapshot is not
  ``isSameSnapshot`` the acquired one (other tickets or another slot), then
  acquires it.

**The thread bridge (vibe-only).** In Haskell the server's own thread runs the
``atomically``. Here the server is a coroutine on the event loop, so each read
goes through m7.8.7c's
:func:`vibe.cardano.mempool.tx_submission.atomically_off_loop`: on the loop
when it need not wait, else in a thread of ``registry`` (the mempool state is
held by a writer, or ``AwaitAcquire``'s ``check`` retries). Cancelling the
coroutine (the connection going down) cancels that thread.

**Instances (vibe-only shape).** ``txForgetValidated`` and ``Measure.zero ::
TxMeasure blk`` come from the block's ``LedgerSupportsMempool``/``TxLimits``
instances, type classes in Haskell; here they are the ``instances`` argument
(:class:`LocalTxMonitorInstances`), the same dictionary the mempool was opened
with.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

from vibe.cardano.mempool.api import Mempool
from vibe.cardano.mempool.tx_submission import atomically_off_loop
from vibe.cardano.network.node_to_client.local_tx_monitor.server import (
    SendMsgAcquired,
    SendMsgReplyGetMeasures,
    SendMsgReplyGetSizes,
    SendMsgReplyHasTx,
    SendMsgReplyNextTx,
    ServerStAcquired,
    ServerStIdle,
)
from vibe.cardano.network.node_to_client.local_tx_monitor.type import (
    MeasureName,
    MempoolMeasures,
    MempoolSizeAndCapacity,
    SizeAndCapacity,
)
from vibe.core.resource_registry import ResourceRegistry
from vibe.core.stm import check

# Haskell: Ouroboros.Consensus.MiniProtocol.LocalTxMonitor.Server

__all__ = [
    "ACQUIRE_THREAD_LABEL",
    "AWAIT_ACQUIRE_THREAD_LABEL",
    "EX_UNITS_MEMORY",
    "EX_UNITS_STEPS",
    "LocalTxMonitorInstances",
    "REFERENCE_SCRIPTS_BYTES",
    "TRANSACTION_BYTES",
    "is_same_snapshot",
    "local_tx_monitor_server",
    "mk_measures_map",
]

#: The thread ``recvMsgAcquire``'s read waits in, when it must (module docstring);
#: Haskell labels the server's own thread ``LocalTxMonitorServer`` (NodeToClient.hs:486).
ACQUIRE_THREAD_LABEL = "LocalTxMonitorServer.acquire"
#: The thread ``recvMsgAwaitAcquire``'s read waits in (module docstring).
AWAIT_ACQUIRE_THREAD_LABEL = "LocalTxMonitorServer.awaitAcquire"

#: ``pattern TransactionBytes = MeasureName "transaction_bytes"`` (Server.hs:145-146).
TRANSACTION_BYTES = MeasureName("transaction_bytes")
#: ``pattern ExUnitsSteps = MeasureName "ex_units_steps"`` (Server.hs:148-149).
EX_UNITS_STEPS = MeasureName("ex_units_steps")
#: ``pattern ExUnitsMemory = MeasureName "ex_units_memory"`` (Server.hs:151-152).
EX_UNITS_MEMORY = MeasureName("ex_units_memory")
#: ``pattern ReferenceScriptsBytes = MeasureName "reference_scripts_bytes"`` (Server.hs:154-155).
REFERENCE_SCRIPTS_BYTES = MeasureName("reference_scripts_bytes")

_WORD32 = 1 << 32


class LocalTxMonitorInstances(Protocol):
    """The two class methods the server uses (module docstring).

    Haskell: ``txForgetValidated`` (``LedgerSupportsMempool``,
    SupportsMempool.hs:204) and ``Measure.zero`` of ``TxMeasure blk``.
    """

    def tx_forget_validated(self, vtx: Any) -> Any: ...
    def tx_measure_zero(self) -> Any: ...


def mk_measures_map(size: Any, capacity: Any) -> dict[MeasureName, SizeAndCapacity[int]]:
    """``mkMeasuresMap Proxy size capacity`` (Server.hs:108-143): every metric of ``size`` and of ``capacity``.

    The byte metrics are ``fromIntegral . unByteSize32``
    (``txMeasureMetricTxSizeBytes``, ``txMeasureMetricRefScriptsSizeBytes``),
    the ExUnits ones ``fromIntegral`` of the ``Natural``s
    (``txMeasureMetricExUnitsMemory``, ``txMeasureMetricExUnitsSteps``).
    """
    return {
        TRANSACTION_BYTES: SizeAndCapacity(
            size.tx_measure_metric_tx_size_bytes().un_byte_size32,
            capacity.tx_measure_metric_tx_size_bytes().un_byte_size32,
        ),
        EX_UNITS_MEMORY: SizeAndCapacity(
            size.tx_measure_metric_ex_units_memory(),
            capacity.tx_measure_metric_ex_units_memory(),
        ),
        EX_UNITS_STEPS: SizeAndCapacity(
            size.tx_measure_metric_ex_units_steps(),
            capacity.tx_measure_metric_ex_units_steps(),
        ),
        REFERENCE_SCRIPTS_BYTES: SizeAndCapacity(
            size.tx_measure_metric_ref_scripts_size_bytes().un_byte_size32,
            capacity.tx_measure_metric_ref_scripts_size_bytes().un_byte_size32,
        ),
    }


def is_same_snapshot(a: Any, b: Any) -> bool:
    """``isSameSnapshot`` (Server.hs:97-106): the same ticket numbers, in order, and the same slot.

    The capacity is not compared: a snapshot whose capacity alone changed is
    the same snapshot to this protocol.
    """
    return [tno for _, tno, _ in a.snapshot_txs] == [
        tno for _, tno, _ in b.snapshot_txs
    ] and a.snapshot_slot_no == b.snapshot_slot_no


async def local_tx_monitor_server(
    mempool: Mempool,
    registry: ResourceRegistry,
    instances: LocalTxMonitorInstances,
) -> ServerStIdle[Any, Any, int, None]:
    """``localTxMonitorServer mempool = LocalTxMonitorServer (pure serverStIdle)`` (Server.hs:21-29).

    The coroutine is the ``LocalTxMonitorServer``'s ``m (ServerStIdle ...)``;
    pass it unawaited to
    :func:`~vibe.cardano.network.node_to_client.local_tx_monitor.server.local_tx_monitor_server_peer`.
    ``registry`` is where a read that must wait runs (module docstring); it
    must be a registry the event loop's thread may fork in. ``instances``
    gives ``txForgetValidated`` and ``Measure.zero``.
    """

    def read_state(tx: Any) -> tuple[Any, Any]:
        # (,) <$> getCapacity mempool <*> getSnapshot mempool
        return mempool.get_capacity(tx), mempool.get_snapshot(tx)

    async def recv_msg_done() -> None:
        return None

    async def recv_msg_acquire() -> SendMsgAcquired[Any, Any, int, None]:
        # Server.hs:37-44.
        s = await atomically_off_loop(registry, ACQUIRE_THREAD_LABEL, read_state)
        return server_st_acquiring(s)

    server_st_idle: ServerStIdle[Any, Any, int, None] = ServerStIdle(
        recv_msg_acquire=recv_msg_acquire, recv_msg_done=recv_msg_done
    )

    def server_st_acquiring(s: tuple[Any, Any]) -> SendMsgAcquired[Any, Any, int, None]:
        # serverStAcquiring s@(_, snapshot) (Server.hs:46-50).
        _capacity, snapshot = s
        txs = tuple(snapshot.snapshot_txs)
        return SendMsgAcquired(snapshot.snapshot_slot_no, server_st_acquired(s, txs, 0))

    def server_st_acquired(
        s: tuple[Any, Any], txs: Sequence[tuple[Any, Any, Any]], at: int
    ) -> ServerStAcquired[Any, Any, int, None]:
        # serverStAcquired s@(capacity, snapshot) txs (Server.hs:52-95); the
        # cursor ``txs`` of Haskell is ``txs[at:]`` here.
        capacity, snapshot = s

        async def recv_msg_next_tx() -> SendMsgReplyNextTx[Any, Any, int, None]:
            if at >= len(txs):
                return SendMsgReplyNextTx(None, server_st_acquired(s, txs, at))
            vtx, _tno, _measure = txs[at]
            return SendMsgReplyNextTx(
                instances.tx_forget_validated(vtx), server_st_acquired(s, txs, at + 1)
            )

        async def recv_msg_has_tx(txid: Any) -> SendMsgReplyHasTx[Any, Any, int, None]:
            return SendMsgReplyHasTx(snapshot.snapshot_has_tx(txid), this)

        async def recv_msg_get_sizes() -> SendMsgReplyGetSizes[Any, Any, int, None]:
            size = snapshot.snapshot_mempool_size
            sizes = MempoolSizeAndCapacity(
                capacity_in_bytes=capacity.tx_measure_byte_size().un_byte_size32,
                size_in_bytes=size.ms_num_bytes.tx_measure_byte_size().un_byte_size32,
                number_of_txs=size.ms_num_txs,
            )
            return SendMsgReplyGetSizes(sizes, this)

        async def recv_msg_get_measures() -> SendMsgReplyGetMeasures[Any, Any, int, None]:
            txs_measures = instances.tx_measure_zero()
            for _vtx, _tno, m in txs[at:]:
                txs_measures = txs_measures.plus(m)
            measures = MempoolMeasures(
                tx_count=(len(txs) - at) % _WORD32,  # fromIntegral (length txs) :: Word32
                measures_map=mk_measures_map(txs_measures, capacity),
            )
            return SendMsgReplyGetMeasures(measures, this)

        async def recv_msg_await_acquire() -> SendMsgAcquired[Any, Any, int, None]:
            # Server.hs:85-92: one transaction, retried until the snapshot changes.
            def changed(tx: Any) -> tuple[Any, Any]:
                s2 = read_state(tx)
                check(not is_same_snapshot(snapshot, s2[1]))
                return s2

            s2 = await atomically_off_loop(registry, AWAIT_ACQUIRE_THREAD_LABEL, changed)
            return server_st_acquiring(s2)

        async def recv_msg_release() -> ServerStIdle[Any, Any, int, None]:
            return server_st_idle

        this: ServerStAcquired[Any, Any, int, None] = ServerStAcquired(
            recv_msg_next_tx=recv_msg_next_tx,
            recv_msg_has_tx=recv_msg_has_tx,
            recv_msg_get_sizes=recv_msg_get_sizes,
            recv_msg_get_measures=recv_msg_get_measures,
            recv_msg_await_acquire=recv_msg_await_acquire,
            recv_msg_release=recv_msg_release,
        )
        return this

    return server_st_idle
