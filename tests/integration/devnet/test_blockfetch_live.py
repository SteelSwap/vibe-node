"""Integration test: block-fetch from a real cardano-node.

VNODE-175 — These tests require proper multiplexer integration (M3.8 ChainDB)
because chain-sync and block-fetch run as separate miniprotocol channels
that must be demuxed by protocol ID. The raw bearer approach doesn't work
because the Haskell node interleaves responses.

For now, we verify block-fetch works with a dedicated connection (no chain-sync
on the same connection).
"""

from __future__ import annotations

import pytest

from vibe.cardano.network.blockfetch.codec import (
    BLOCK_FETCH_N2N_ID,
    MsgBatchDone,
    MsgBlock,
    MsgNoBlocks,
    MsgStartBatch,
    encode_request_range,
)
from vibe.cardano.network.blockfetch.codec import (
    decode_server_message as decode_blockfetch,
)
from vibe.cardano.network.chainsync import Point
from vibe.cardano.network.handshake.codec import (
    HANDSHAKE_PROTOCOL_ID,
    MsgAcceptVersion,
    build_version_table,
    decode_handshake_response,
    encode_propose_versions,
)
from vibe.core.multiplexer.bearer import connect
from vibe.core.multiplexer.segment import MuxSegment

pytestmark = pytest.mark.devnet


@pytest.mark.timeout(15)
async def test_blockfetch_handshake_and_request(devnet):
    """Verify we can handshake and send a block-fetch request without crashing.

    We request a range at a point the devnet chain does not contain, so the
    server may respond with NoBlocks; StartBatch is accepted too.
    Either response proves the protocol works.
    """
    bearer = await connect(devnet.host, devnet.port)

    # Handshake
    versions = build_version_table(devnet.magic)
    seg = MuxSegment(
        timestamp=0,
        protocol_id=HANDSHAKE_PROTOCOL_ID,
        is_initiator=True,
        payload=encode_propose_versions(versions),
    )
    await bearer.write_segment(seg)
    resp = await bearer.read_segment()
    hs = decode_handshake_response(resp.payload)
    assert isinstance(hs, MsgAcceptVersion)

    # Send a block-fetch request for a point that is not on the devnet chain.
    # The server should respond with either StartBatch or NoBlocks
    absent_point = Point(
        slot=0,
        hash=bytes(32),
    )

    await bearer.write_segment(
        MuxSegment(
            timestamp=0,
            protocol_id=BLOCK_FETCH_N2N_ID,
            is_initiator=True,
            payload=encode_request_range(absent_point, absent_point),
        )
    )

    resp = await bearer.read_segment()
    msg = decode_blockfetch(resp.payload)
    # Either StartBatch (has the block) or NoBlocks (invalid range)
    assert isinstance(msg, (MsgStartBatch, MsgNoBlocks))

    if isinstance(msg, MsgStartBatch):
        # Read blocks until BatchDone
        while True:
            resp = await bearer.read_segment()
            msg = decode_blockfetch(resp.payload)
            if isinstance(msg, MsgBlock):
                assert len(msg.block_cbor) > 0
            elif isinstance(msg, MsgBatchDone):
                break

    await bearer.close()
