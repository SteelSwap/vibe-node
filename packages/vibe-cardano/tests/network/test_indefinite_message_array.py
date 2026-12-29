"""Every legacy codec rejects a message sent as an indefinite-length array.

Haskell's miniprotocol codecs read the message array with ``CBOR.decodeListLen``
(ouroboros-network ``ChainSync/Codec.hs:146``, ``BlockFetch/Codec.hs:112``,
``KeepAlive/Codec.hs:63``, ``PeerSharing/Codec.hs:63`` and the handshake codec;
TxSubmission2's is tested with its codec in test_txsubmission.py,
LocalTxMonitor's (``Codec.hs:121``) with its server in
n2c/test_local_tx_monitor_server.py, LocalStateQuery's (``Codec.hs:149``) with
the M7 codec's prefix checks in node_to_client/test_n2c_codec_prefix.py, and
LocalTxSubmission's (``Codec.hs:150``) with its wiring in
n2c/test_local_tx_submission_wiring.py), and cborg's ``decodeListLen`` fails on ``0x9f``. On ``main`` the legacy
codecs rejected it too, by accident: pycardano made cbor2pure return an indefinite
array as ``IndefiniteFrozenList``, which is not a ``list``. ``legacy_cbor`` returns
``IndefiniteArray``, a ``list`` subclass, so each guard now checks
``type(msg) is list``. (Peer sharing normalised an indefinite message to a list on
``main``; Haskell rejects it, and so does vibe now.) The last two tests run
the node's own paths: the bearer N2N handshake server and the M7 block-fetch
client's driver.
"""

from __future__ import annotations

import asyncio
import importlib

import pytest

from vibe.cardano.network.handshake import api as hs_api
from vibe.cardano.network.handshake import server as hs_server
from vibe.cardano.network.handshake.client import handshake_client_proposal
from vibe.cardano.network.handshake.codec import encode_handshake_message
from vibe.cardano.network.handshake.node_to_node_version import (
    node_to_node_version_codec,
    node_to_node_version_data_codec,
)
from vibe.cardano.network.handshake.node_to_node_versions import node_to_node_versions

pytestmark = pytest.mark.unit

# (module, decoder, a valid definite-length message)
CODECS = [
    ("chainsync", "decode_client_message", "8100"),  # MsgRequestNext
    ("chainsync", "decode_server_message", "8101"),  # MsgAwaitReply
    ("keepalive", "decode_message", "820005"),  # MsgKeepAlive 5
    ("local_chainsync", "decode_n2c_server_message", "8101"),  # MsgAwaitReply
    ("peersharing", "decode_message", "8102"),  # MsgDone
    ("blockfetch.codec", "decode_client_message", "8101"),  # MsgClientDone
    ("blockfetch.codec", "decode_server_message", "8103"),  # MsgNoBlocks
    ("handshake.codec", "decode_handshake_response", "82028200810e"),  # MsgRefuse
]


def _indefinite(definite: bytes) -> bytes:
    # Every message above has fewer than 24 elements: a one-byte 0x8n head.
    assert 0x80 <= definite[0] <= 0x97
    return b"\x9f" + definite[1:] + b"\xff"


@pytest.mark.parametrize(("module", "func", "hex_msg"), CODECS, ids=lambda x: str(x))
def test_codec_rejects_indefinite_message_array(module: str, func: str, hex_msg: str) -> None:
    decode = getattr(importlib.import_module(f"vibe.cardano.network.{module}"), func)
    definite = bytes.fromhex(hex_msg)
    decode(definite)  # the definite form is a valid message
    # The legacy cbor2 guards name ``IndefiniteArray``; the cborg-token codecs
    # (keep-alive, peer sharing) fail in ``decodeListLen`` itself.
    with pytest.raises(ValueError, match="IndefiniteArray|expected list len"):
        decode(_indefinite(definite))


def test_chainsync_example_from_review() -> None:
    from vibe.cardano.network import chainsync

    with pytest.raises(ValueError):
        chainsync.decode_client_message(bytes.fromhex("9f00ff"))


def test_handshake_server_rejects_indefinite_proposal() -> None:
    """The N2N handshake server reads ``MsgProposeVersions`` with ``decodeListLen``
    (``codecHandshake``, ouroboros-network
    ``framework/lib/Ouroboros/Network/Protocol/Handshake/Codec.hs:108-192``): an
    indefinite proposal is a decoder failure and no reply is written
    (``runHandshakeServer``, Handshake.hs:238-277, the bearer handshake the
    node's listener runs).
    """
    # N2N only: the N2C server's answer to an indefinite proposal is checked
    # against a live 11.2.4 node (the ``indefinite-list`` row of
    # tests/conformance/vectors/network/n2c_handshake.jsonl).
    magic = 2
    versions = node_to_node_versions(magic, lambda _v, agreed: agreed)
    definite = encode_handshake_message(
        node_to_node_version_codec,
        handshake_client_proposal(node_to_node_version_data_codec, versions),
    )
    # The definite proposal is accepted (the server writes MsgAcceptVersion).
    ok = hs_server.run_n2n_handshake_server(definite, versions)
    assert isinstance(ok.outcome, hs_api.HandshakeNegotiationResult)
    assert ok.reply is not None
    bad = hs_server.run_n2n_handshake_server(_indefinite(definite), versions)
    assert isinstance(bad.outcome, hs_server.DecodeFailure)
    assert bad.reply is None


def test_block_fetch_client_rejects_indefinite_msg_block() -> None:
    """``codecBlockFetch`` reads ``MsgBlock`` with ``decodeListLen``
    (``BlockFetch/Codec.hs:74-137``): the M7 client's driver fails an indefinite
    one with ``DecoderFailure`` in BFStreaming, before the block is handed on,
    and the failure ends the client (and so the connection, as Haskell's mux
    does).
    """
    from datetime import UTC, datetime

    from vibe.cardano.network.anchored_fragment import AnchoredFragment, AnchorGenesis
    from vibe.cardano.network.block import HeaderFields, Point
    from vibe.cardano.network.blockfetch.codec import (
        encode_batch_done,
        encode_block,
        encode_start_batch,
    )
    from vibe.cardano.network.blockfetch_client import block_fetch_client
    from vibe.cardano.network.blockfetch_client_state import (
        AcknowledgedFetchRequest,
        FetchClientContext,
        FetchClientPolicy,
        FetchRequest,
        add_new_fetch_request,
        new_fetch_client_state_vars,
    )
    from vibe.cardano.network.blockfetch_protocol import BlockFetchState
    from vibe.cardano.network.chainsync_client import ControlMessage
    from vibe.cardano.network.peer_gsv import GSV, PeerGSV
    from vibe.cardano.serialization.cardano_block import decode_serialised
    from vibe.core.protocols.limits import DecoderFailure

    class Hdr:
        def get_header_fields(self) -> HeaderFields:
            return HeaderFields(slot=1, block_no=1, hash=b"\xaa" * 32)

    class Blk:
        def __init__(self, data: bytes) -> None:
            self.data = data

        def get_header_fields(self) -> HeaderFields:
            return Hdr().get_header_fields()

    block = b"\xde\xad" * 50

    async def run(msg_block: bytes) -> list[bytes]:
        queue: asyncio.Queue[bytes] = asyncio.Queue()
        for m in (encode_start_batch(), msg_block, encode_batch_done()):
            queue.put_nowait(m)

        class Channel:
            async def send(self, data: bytes) -> None:
                pass

            async def recv(self) -> bytes:
                return await queue.get()

        got: list[bytes] = []
        ctrl = [ControlMessage.CONTINUE]

        def tracer(e: object) -> None:
            if isinstance(e, AcknowledgedFetchRequest):
                ctrl[0] = ControlMessage.TERMINATE

        async def add(_p: Point, b: Blk) -> None:
            got.append(b.data)

        policy = FetchClientPolicy(
            block_fetch_size=lambda _h: 1_000,
            block_matches_header=lambda _h, b: b,
            add_fetched_block=add,
            header_forge_utc_time=lambda _h: datetime(2026, 1, 1, tzinfo=UTC),
        )
        vars_ = new_fetch_client_state_vars()
        gsv = PeerGSV(0, GSV(10**10, 2 * 10**6, 0), GSV(10**10, 2 * 10**6, 0))
        req = FetchRequest((AnchoredFragment.from_oldest_first(AnchorGenesis(), [Hdr()]),))
        add_new_fetch_request(tracer, policy.block_fetch_size, req, gsv, vars_)
        await asyncio.wait_for(
            block_fetch_client(
                FetchClientContext(policy=policy, state_vars=vars_, tracer=tracer),
                Channel(),
                control_message=lambda: ctrl[0],
                read_block=lambda d: Blk(decode_serialised(d)),
            ),
            5,
        )
        return got

    definite = encode_block(block)
    assert asyncio.run(run(definite)) == [block]
    with pytest.raises(DecoderFailure) as info:
        asyncio.run(run(_indefinite(definite)))
    assert info.value.state is BlockFetchState.BFStreaming
