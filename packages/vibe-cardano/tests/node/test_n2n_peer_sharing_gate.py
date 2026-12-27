"""NET-4: PeerSharing runs on an N2N connection only when the handshake
agreed ``PeerSharingEnabled``.

Haskell builds the PeerSharing initiator and responder from the agreed
version data (``peerSharing local <> remote``,
cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs:141), and its
initiator sends a request only when the peer-selection governor asks
(``peerSharingClient``, ouroboros-network lib/Ouroboros/Network/PeerSharing.hs
:112-133). A vibe-node that sent on protocol 10 after agreeing
``PeerSharingDisabled`` made the Haskell mux fail with
``UnknownMiniProtocol 10`` and tear the connection down.
"""

from __future__ import annotations

import asyncio
import socket
from typing import Any

import cbor2
import pytest

from vibe.cardano.network import peersharing_protocol
from vibe.cardano.network.blockfetch.codec import BLOCK_FETCH_N2N_ID
from vibe.cardano.network.chainsync import CHAIN_SYNC_N2N_ID
from vibe.cardano.network.handshake.codec import N2N_V14, N2N_V15
from vibe.cardano.network.keepalive import KEEP_ALIVE_PROTOCOL_ID
from vibe.cardano.network.peersharing import PEER_SHARING_PROTOCOL_ID
from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
from vibe.cardano.node.inbound_server import run_n2n_server
from vibe.cardano.node.miniprotocol_bundle import (
    launch_initiator_bundle,
    launch_responder_bundle,
)
from vibe.core.multiplexer import MiniProtocolChannel
from vibe.core.multiplexer.segment import MuxSegment, decode_segment, encode_segment

MAGIC = 2
_N2N_IDS = (
    CHAIN_SYNC_N2N_ID,
    BLOCK_FETCH_N2N_ID,
    TX_SUBMISSION_N2N_ID,
    KEEP_ALIVE_PROTOCOL_ID,
    PEER_SHARING_PROTOCOL_ID,
)


def _channels(is_initiator: bool) -> dict[int, MiniProtocolChannel]:
    return {p: MiniProtocolChannel(protocol_id=p, is_initiator=is_initiator) for p in _N2N_IDS}


@pytest.fixture
def peer_sharing_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every start of the peer-sharing client or server."""
    calls: list[str] = []

    async def _client(*_a: Any, **_k: Any) -> None:
        calls.append("client")

    async def _server(*_a: Any, stop_event: asyncio.Event, **_k: Any) -> None:
        # Wait like a real server: a clean return would be restarted.
        calls.append("server")
        await stop_event.wait()

    monkeypatch.setattr(peersharing_protocol, "run_peer_sharing_client", _client)
    monkeypatch.setattr(peersharing_protocol, "run_peer_sharing_server", _server)
    return calls


async def _run_bundles(peer_sharing: bool) -> None:
    stop = asyncio.Event()
    responders = _channels(False)
    # Responders start on demand (StartOnDemand, Network/Mux.hs:581-606): the
    # remote's request queued on the peer-sharing channel starts that run.
    request = cbor2.dumps([0, 10])  # MsgShareRequest 10
    responders[PEER_SHARING_PROTOCOL_ID].ingress.queue(request, 8 + len(request))
    tasks = await launch_responder_bundle(
        responders, None, None, stop, peer_info="t", peer_sharing=peer_sharing
    )
    tasks += await launch_initiator_bundle(_channels(True), stop, peer_info="t")
    await asyncio.sleep(0.05)
    stop.set()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_disabled_agreement_starts_no_peer_sharing(peer_sharing_calls: list[str]) -> None:
    await _run_bundles(peer_sharing=False)
    assert peer_sharing_calls == []


@pytest.mark.asyncio
async def test_enabled_agreement_starts_only_the_responder(peer_sharing_calls: list[str]) -> None:
    """With no governor there is nothing to ask for, so no client runs; the
    responder answers the remote's governor.
    """
    await _run_bundles(peer_sharing=True)
    assert peer_sharing_calls == ["server"]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _inbound_handshake(our_peer_sharing: bool, their_peer_sharing: int) -> list[Any]:
    """Propose V14/V15 to vibe's N2N listener and return the decoded reply."""
    port = _free_port()
    shutdown = asyncio.Event()
    server = asyncio.create_task(
        run_n2n_server(
            "127.0.0.1",
            port,
            MAGIC,
            None,
            None,
            shutdown,
            peer_sharing=our_peer_sharing,
        )
    )
    try:
        for _ in range(100):
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                break
            except OSError:
                await asyncio.sleep(0.02)
        else:
            raise AssertionError("listener did not come up")
        vd = [MAGIC, False, their_peer_sharing, False]
        propose = cbor2.dumps([0, {N2N_V14: vd, N2N_V15: vd}])
        writer.write(encode_segment(MuxSegment(0, 0, True, propose)))
        await writer.drain()
        header = await asyncio.wait_for(reader.readexactly(8), 5)
        length = int.from_bytes(header[6:8], "big")
        segment, _ = decode_segment(header + await reader.readexactly(length))
        assert segment.protocol_id == 0
        writer.close()
        return cbor2.loads(segment.payload)
    finally:
        shutdown.set()
        await asyncio.wait_for(server, 5)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ours", "theirs", "agreed"),
    [(True, 0, 0), (False, 1, 0), (True, 1, 1), (False, 0, 0)],
)
async def test_inbound_accept_carries_the_agreed_peer_sharing(
    ours: bool, theirs: int, agreed: int
) -> None:
    """A Haskell relay that proposes PeerSharingDisabled gets Disabled back,
    and a node configured with ``PeerSharing: false`` never accepts Enabled.
    """
    reply = await _inbound_handshake(ours, theirs)
    assert reply[0] == 1 and reply[1] == N2N_V15
    assert reply[2] == [MAGIC, False, agreed, False]
