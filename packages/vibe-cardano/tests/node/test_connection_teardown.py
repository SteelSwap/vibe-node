"""A mini-protocol that fails ends the whole connection, as Haskell's mux does.

Haskell: the mux monitor (ouroboros-network f4bf3dd0,
``network-mux/src/Network/Mux.hs:607-621``) treats a mini-protocol that
returns as a clean exit (``TraceCleanExit``) and keeps the connection; one
that throws (``MiniProtocolException``) sets the mux ``Failed`` and rethrows,
so the connection closes. The driver throws ``DecoderFailure``,
``ExceededSizeLimit`` and ``ExceededTimeLimit`` out of the mini-protocol
(``framework/lib/Ouroboros/Network/Driver/Limits.hs:139-141``); consensus
runs the N2N apps directly under ``runPeerWithLimits*``
(ouroboros-consensus 88ae3dbc,
``Ouroboros/Consensus/Network/NodeToNode.hs:835-971``); the inbound governor
restarts only a responder that returned ``Right ()``
(``InboundGovernor.hs:433-475``).

Before m7.7.3's fix, vibe logged the failure and ended only that
mini-protocol: the bearer, keep-alive and the other protocols ran on, and a
chain-sync client that timed out left the node with a live connection and
no chain-sync.
"""

from __future__ import annotations

import asyncio

import pytest

from vibe.cardano.network import chainsync_protocol as csp
from vibe.cardano.network.chainsync import ORIGIN, Point, Tip, encode_intersect_found
from vibe.cardano.network.keepalive import KEEP_ALIVE_PROTOCOL_ID
from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
from vibe.cardano.node import inbound_server, peer_manager
from vibe.cardano.node.miniprotocol_bundle import (
    launch_initiator_bundle,
    launch_responder_bundle,
    run_miniprotocol,
)
from vibe.core.multiplexer import MiniProtocolChannel, MuxClosedError
from vibe.core.protocols.limits import (
    LARGE_BYTE_LIMIT,
    DecoderFailure,
    ExceededSizeLimit,
    ExceededTimeLimit,
)

pytestmark = pytest.mark.unit

TIP = Tip(point=Point(slot=10, hash=b"\x11" * 32), block_number=5)
GEN_TX_ID = bytes.fromhex("82065820") + bytes(range(32))  # GenTxId_Conway golden shape


def _feed(ch: MiniProtocolChannel, data: bytes) -> None:
    """Queue bytes on the channel's ingress as the demuxer does, one SDU."""
    ch.ingress.queue(data, ch.ingress.length + 8 + len(data))


async def _raise(exc: BaseException) -> None:
    raise exc


async def _ok() -> None:
    return None


@pytest.mark.parametrize(
    "exc",
    [ExceededSizeLimit("st"), ExceededTimeLimit("st"), DecoderFailure("st", "x"), ValueError()],
    ids=lambda e: type(e).__name__,
)
async def test_a_failing_miniprotocol_fails_the_connection(exc) -> None:
    failed = asyncio.Event()
    await run_miniprotocol(_raise(exc), "p", "peer", role="Responder", failed=failed)
    assert failed.is_set()


@pytest.mark.parametrize(
    "coro",
    [
        lambda: _ok(),
        lambda: _raise(MuxClosedError("closed")),
        lambda: _raise(asyncio.CancelledError()),
    ],
    ids=["clean exit", "channel closed", "cancelled"],
)
async def test_a_clean_or_closing_exit_does_not(coro) -> None:
    """``TraceCleanExit``, or the connection is already ending."""
    failed = asyncio.Event()
    await run_miniprotocol(coro(), "p", "peer", role="Initiator", failed=failed)
    assert not failed.is_set()


async def test_chain_sync_client_timeout_fails_the_connection(monkeypatch) -> None:
    """The chain-sync client's 10 s StNext StCanAwait limit, as peer_manager runs it."""
    monkeypatch.setattr(csp, "SHORT_WAIT", 0.05)
    ch = MiniProtocolChannel(protocol_id=2, is_initiator=True)
    _feed(ch, encode_intersect_found(ORIGIN, TIP))

    async def _noop(*_a) -> None:
        pass

    failed = asyncio.Event()
    run = csp.run_chain_sync(ch, [ORIGIN], _noop, _noop)
    await asyncio.wait_for(
        run_miniprotocol(run, "chain-sync", "peer", role="Initiator", failed=failed), 5
    )
    assert failed.is_set()


def _channels(is_initiator: bool) -> dict[int, MiniProtocolChannel]:
    return {
        p: MiniProtocolChannel(protocol_id=p, is_initiator=is_initiator)
        for p in (KEEP_ALIVE_PROTOCOL_ID, TX_SUBMISSION_N2N_ID)
    }


async def _cancel(tasks: list) -> None:
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def test_responder_size_limit_fails_the_connection() -> None:
    """MsgReplyTxIds growing past largeByteLimit in StTxIds StBlocking."""
    channels = _channels(is_initiator=False)
    ts = channels[TX_SUBMISSION_N2N_ID]
    _feed(ts, b"\x81\x06")  # MsgInit
    entry = b"\x82" + GEN_TX_ID + b"\x18\x64"
    grow = b"\x82\x01\x9f" + entry * (LARGE_BYTE_LIMIT // len(entry) + 1)
    for i in range(0, len(grow), 12288):
        _feed(ts, grow[i : i + 12288])
    failed = asyncio.Event()
    tasks = await launch_responder_bundle(
        channels,
        None,
        object(),
        asyncio.Event(),
        peer_info="t",
        failed=failed,
        tx_submission_init_delay=None,
    )
    try:
        await asyncio.wait_for(failed.wait(), 5)
    finally:
        await _cancel(tasks)


async def test_initiator_decoder_failure_fails_the_connection() -> None:
    """A wrong key in tx-submission StIdle (waitForever) fails at once."""
    channels = _channels(is_initiator=True)
    _feed(channels[TX_SUBMISSION_N2N_ID], b"\x82\x05")
    failed = asyncio.Event()
    tasks = await launch_initiator_bundle(channels, asyncio.Event(), peer_info="t", failed=failed)
    try:
        await asyncio.wait_for(failed.wait(), 5)
    finally:
        await _cancel(tasks)


async def test_inbound_connection_ends_when_a_miniprotocol_fails() -> None:
    """``inbound_server`` stops waiting on the mux and tears the connection down."""
    mux_task = asyncio.create_task(asyncio.sleep(3600))
    failed = asyncio.Event()
    waiter = asyncio.create_task(
        inbound_server._wait_mux_or_shutdown(mux_task, asyncio.Event(), failed)
    )
    await asyncio.sleep(0)
    assert not waiter.done()
    failed.set()
    await asyncio.wait_for(waiter, 2)
    mux_task.cancel()


async def test_outbound_connection_ends_when_a_miniprotocol_fails() -> None:
    """``peer_manager``'s loop stops waiting on the mux; it then disconnects
    and reconnects with its backoff.
    """
    mux_task = asyncio.create_task(asyncio.sleep(3600))
    failed = asyncio.Event()
    waiter = asyncio.create_task(peer_manager._wait_mux_or_failure(mux_task, failed))
    await asyncio.sleep(0)
    assert not waiter.done()
    failed.set()
    assert await asyncio.wait_for(waiter, 2) is False
    mux_task.cancel()


async def test_outbound_mux_end_is_still_seen() -> None:
    async def _mux() -> None:
        raise MuxClosedError("bearer closed")

    with pytest.raises(MuxClosedError):
        await peer_manager._wait_mux_or_failure(asyncio.create_task(_mux()), asyncio.Event())
