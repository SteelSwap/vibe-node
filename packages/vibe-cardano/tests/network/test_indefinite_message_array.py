"""Every legacy codec rejects a message sent as an indefinite-length array.

Haskell's miniprotocol codecs read the message array with ``CBOR.decodeListLen``
(ouroboros-network ``ChainSync/Codec.hs:146``, ``BlockFetch/Codec.hs:112``,
``KeepAlive/Codec.hs:63``, ``LocalStateQuery/Codec.hs:149``,
``LocalTxMonitor/Codec.hs:121``, ``LocalTxSubmission/Codec.hs:150``,
``PeerSharing/Codec.hs:63``, ``TxSubmission2/Codec.hs:392`` and the handshake
codec), and cborg's ``decodeListLen`` fails on ``0x9f``. On ``main`` the legacy
codecs rejected it too, by accident: pycardano made cbor2pure return an indefinite
array as ``IndefiniteFrozenList``, which is not a ``list``. ``legacy_cbor`` returns
``IndefiniteArray``, a ``list`` subclass, so each guard now checks
``type(msg) is list``. (Peer sharing normalised an indefinite message to a list on
``main``; Haskell rejects it, and so does vibe now.)
"""

from __future__ import annotations

import asyncio
import importlib

import pytest

from vibe.cardano.network.handshake.codec import (
    build_n2c_version_table,
    build_version_table,
    encode_n2c_propose_versions,
    encode_propose_versions,
)
from vibe.cardano.network.handshake_protocol import (
    HandshakeError,
    run_handshake_server,
    run_handshake_server_n2c,
)

pytestmark = pytest.mark.unit

# (module, decoder, a valid definite-length message)
CODECS = [
    ("chainsync", "decode_client_message", "8100"),  # MsgRequestNext
    ("chainsync", "decode_server_message", "8101"),  # MsgAwaitReply
    ("keepalive", "decode_message", "820005"),  # MsgKeepAlive 5
    ("local_chainsync", "decode_n2c_server_message", "8101"),  # MsgAwaitReply
    ("local_statequery", "decode_message", "8105"),  # MsgRelease
    ("local_txmonitor", "decode_message", "8100"),  # MsgDone
    ("local_txsubmission", "decode_message", "8101"),  # MsgAcceptTx
    ("peersharing", "decode_message", "8102"),  # MsgDone
    ("blockfetch.codec", "decode_client_message", "8101"),  # MsgClientDone
    ("blockfetch.codec", "decode_server_message", "8103"),  # MsgNoBlocks
    ("txsubmission.codec", "decode_client_message", "8106"),  # MsgInit
    ("txsubmission.codec", "decode_server_message", "8400f40001"),  # MsgRequestTxIds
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


class _OneShotChannel:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self.sent: list[bytes] = []

    async def recv(self) -> bytes:
        return self._data

    async def send(self, data: bytes) -> None:
        self.sent.append(data)


@pytest.mark.parametrize("n2c", [False, True], ids=["n2n", "n2c"])
def test_handshake_server_rejects_indefinite_proposal(n2c: bool) -> None:
    magic = 2
    if n2c:
        definite = encode_n2c_propose_versions(build_n2c_version_table(magic))
        server = run_handshake_server_n2c
    else:
        definite = encode_propose_versions(build_version_table(magic))
        server = run_handshake_server
    # The definite proposal is accepted (the server sends MsgAcceptVersion).
    ok = _OneShotChannel(definite)
    asyncio.run(server(ok, magic))
    assert ok.sent
    bad = _OneShotChannel(_indefinite(definite))
    with pytest.raises(HandshakeError, match="Invalid MsgProposeVersions"):
        asyncio.run(server(bad, magic))
    assert bad.sent == []


def test_pipelined_block_fetch_drops_indefinite_msg_block() -> None:
    from vibe.cardano.network.blockfetch.codec import (
        encode_batch_done,
        encode_block,
        encode_start_batch,
    )
    from vibe.cardano.network.blockfetch_protocol import run_block_fetch_pipelined
    from vibe.cardano.network.chainsync import Point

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

        ranges: asyncio.Queue = asyncio.Queue()
        ranges.put_nowait((Point(slot=1, hash=b"\xaa" * 32), Point(slot=2, hash=b"\xbb" * 32)))
        stop = asyncio.Event()
        got: list[bytes] = []

        async def on_block(b: bytes) -> None:
            got.append(b)

        async def stop_soon() -> None:
            await asyncio.sleep(0.1)
            stop.set()

        stopper = asyncio.create_task(stop_soon())
        await run_block_fetch_pipelined(
            Channel(),
            range_queue=ranges,
            on_block_received=on_block,
            stop_event=stop,
            max_in_flight=1,
        )
        await stopper
        return got

    definite = encode_block(block)
    assert len(asyncio.run(run(definite))) == 1
    # Rejected before any block is handed on, and the failure is re-raised so
    # the connection is torn down, as Haskell's mux does (m7.7.3).
    from vibe.core.protocols.limits import DecoderFailure

    with pytest.raises(DecoderFailure):
        asyncio.run(run(_indefinite(definite)))
