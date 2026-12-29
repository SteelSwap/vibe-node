"""N2N responder runs are jobs of the connection's mux, with push-back (M7.7.4d, VNODE-460).

Haskell (ouroboros-network f4bf3dd0): the inbound governor runs each
responder with ``runResponder`` (framework
``Ouroboros/Network/InboundGovernor.hs:793-827``), ``runMiniProtocol`` on the
connection's mux (``network-mux/src/Network/Mux.hs:1048-1060``), whose
``miniProtocolJob`` (Mux.hs:321-396) runs in the job pool that ``run`` closes
when the mux ends (Mux.hs:244-290). The responder returns
``runPeerWithLimits``'s ``(a, Maybe trailing)``
(``Ouroboros/Network/Driver/Limits.hs:400-425``); at a clean end the job
pushes ``trailing`` back to the front of the ingress queue
(``pushBackIngressQueue``, ``Network/Mux/Types.hs:400-405``). On ``Right ()``
the governor starts the responder again with ``runResponder``
(InboundGovernor.hs:793-827), so the restarted run reads those bytes first. A run that throws fails the mux
(``JobResult``'s ``MiniProtocolException``, Mux.hs:830-838).

Peer sharing's ``82 02 00``: ``codecPeerSharing.decodeMsg`` reads
``MsgDone`` from ``82 02`` whatever list length was declared
(``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:62-70``),
so ``00`` is the driver's trailing input. Haskell pushes it back, the
restarted responder's ``decodeListLen`` fails on it, and the connection
closes. Before M7.7.4d vibe dropped the ``00`` and kept the connection open.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable
from typing import Any

import cbor2
import pytest

from vibe.cardano.network.node_to_node import (
    KEEP_ALIVE_MINI_PROTOCOL_NUM,
    PEER_SHARING_MINI_PROTOCOL_NUM,
    node_to_node_protocols,
    register_node_to_node_protocols,
)
from vibe.cardano.node.miniprotocol_bundle import launch_responder_bundle
from vibe.core.multiplexer import MiniProtocolStatus, Multiplexer
from vibe.core.multiplexer.segment import MuxSegment
from vibe.core.protocols.limits import DecoderFailure

KA = KEEP_ALIVE_MINI_PROTOCOL_NUM
PS = PEER_SHARING_MINI_PROTOCOL_NUM

#: The most event-loop turns ``_settle`` waits: the paths here (bearer, mux,
#: keep-alive and peer-sharing servers) are in-memory, with no thread, so they
#: finish in a fixed number of turns however loaded the machine is (the M7.7.2b
#: rule for mux tests).
SETTLE_TURNS = 1000


async def _settle[T](aw: Awaitable[T], turns: int = SETTLE_TURNS) -> T:
    """Await ``aw``; fail if it is not done within ``turns`` event-loop turns."""
    fut = asyncio.ensure_future(aw)
    for _ in range(turns):
        if fut.done():
            return fut.result()
        await asyncio.sleep(0)
    if fut.done():
        return fut.result()
    fut.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await fut
    raise AssertionError(f"not done within {turns} event-loop turns")


class _Bearer:
    """In-memory bearer: SDUs injected from the peer, SDUs written recorded."""

    def __init__(self) -> None:
        self._reads: asyncio.Queue[MuxSegment | None] = asyncio.Queue()
        self.written: asyncio.Queue[MuxSegment] = asyncio.Queue()
        self.closed = False

    def inject(self, num: int, payload: bytes) -> None:
        """An SDU from the peer's initiator."""
        self._reads.put_nowait(MuxSegment(0, num, True, payload))

    async def read_segment(self) -> MuxSegment:
        item = await self._reads.get()
        if item is None:
            raise ConnectionError("peer closed")
        return item

    async def write_many(self, segments: list[MuxSegment]) -> None:
        for s in segments:
            self.written.put_nowait(s)

    async def close(self) -> None:
        self.closed = True
        self._reads.put_nowait(None)


async def _connection() -> tuple[_Bearer, Multiplexer, dict[int, Any], asyncio.Event, list, Any]:
    """An inbound connection as ``run_n2n_server`` builds it, peer sharing agreed."""
    bearer = _Bearer()
    mux = Multiplexer(bearer, is_initiator=False)
    _init, resp = register_node_to_node_protocols(
        mux, node_to_node_protocols(peer_sharing=True), outbound=False, duplex=False
    )
    stop = asyncio.Event()
    failed = asyncio.Event()

    class _Peers:
        def get_peers(self, amount: int) -> list:
            return []

    tasks = await launch_responder_bundle(
        resp,
        None,
        None,
        stop,
        peer_info="t",
        peer_registry=_Peers(),
        peer_sharing=True,
        failed=failed,
    )
    mux_task = asyncio.create_task(mux.run())
    return bearer, mux, resp, failed, tasks, (stop, mux_task)


async def _teardown(mux: Multiplexer, tasks: list, extra: Any) -> None:
    stop, mux_task = extra
    stop.set()
    await mux.close()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, mux_task, return_exceptions=True)


async def _reply(bearer: _Bearer, num: int) -> bytes:
    seg = await _settle(bearer.written.get())
    assert seg.protocol_id == num and not seg.is_initiator
    return seg.payload


async def test_peer_sharing_done_then_garbage_fails_the_connection_as_haskell() -> None:
    """``82 02 00``: ``MsgDone``, then ``00`` pushed back; the restarted run fails the mux."""
    bearer, mux, resp, failed, tasks, extra = await _connection()
    mux_task = extra[1]
    try:
        bearer.inject(PS, bytes.fromhex("820200"))
        with pytest.raises(DecoderFailure):
            await _settle(asyncio.shield(mux_task))
        assert bearer.closed
        await _settle(failed.wait())
    finally:
        await _teardown(mux, tasks, extra)


async def test_peer_sharing_request_after_done_in_one_sdu_is_answered() -> None:
    """``82 02`` then ``82 00 05``: the restarted run answers the pushed-back request."""
    bearer, mux, resp, failed, tasks, extra = await _connection()
    try:
        bearer.inject(PS, bytes.fromhex("8202" + "820005"))
        assert cbor2.loads(await _reply(bearer, PS)) == [1, []]  # MsgSharePeers []
        assert not failed.is_set() and not extra[1].done()
    finally:
        await _teardown(mux, tasks, extra)


async def test_keep_alive_ping_after_done_in_one_sdu_is_answered() -> None:
    """Item framing too: the driver's trailing bytes after ``MsgDone`` start the next run."""
    bearer, mux, resp, failed, tasks, extra = await _connection()
    try:
        bearer.inject(KA, cbor2.dumps([2]) + cbor2.dumps([0, 7]))
        assert cbor2.loads(await _reply(bearer, KA)) == [1, 7]
        assert not failed.is_set()
    finally:
        await _teardown(mux, tasks, extra)


async def test_closing_the_mux_cancels_the_responder_runs() -> None:
    """The mux owns the runs: ``closeJobPool`` cancels a run mid-protocol (``Control/Concurrent/JobPool.hs:105-115``)."""
    bearer, mux, resp, failed, tasks, extra = await _connection()
    try:
        bearer.inject(KA, cbor2.dumps([0, 1]))
        assert cbor2.loads(await _reply(bearer, KA)) == [1, 1]
        assert resp[KA].status is MiniProtocolStatus.RUNNING  # waiting for the next ping
        await mux.close()
        await _settle(asyncio.gather(*tasks, return_exceptions=True))
        assert not failed.is_set()  # a shutdown is not a mini-protocol failure
    finally:
        await _teardown(mux, tasks, extra)
