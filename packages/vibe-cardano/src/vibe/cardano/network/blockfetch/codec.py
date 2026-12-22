"""Block-Fetch miniprotocol CBOR message codec.

Implements encode/decode for the block-fetch miniprotocol (N2N protocol ID 3).
The on-wire format follows the Haskell reference implementation in
ouroboros-network ``codecBlockFetch``.

Wire format summary (CBOR arrays):

    MsgRequestRange  [0, point_from, point_to]
    MsgClientDone    [1]
    MsgStartBatch    [2]
    MsgNoBlocks      [3]
    MsgBlock         [4, block_cbor]
    MsgBatchDone     [5]

Point encoding reuses the chain-sync Point type:
    Origin      -> CBOR list of length 0  (``[]``)
    BlockPoint  -> CBOR list of length 2  (``[slot, hash]``)

Spec reference: ouroboros-network, Network.Protocol.BlockFetch.Codec
Haskell source: ouroboros-network/ouroboros-network-protocols/src/
                Ouroboros/Network/Protocol/BlockFetch/Codec.hs
"""

from __future__ import annotations

import dataclasses
from typing import Union

from vibe.cardano.network.chainsync import (
    PointOrOrigin,
    _decode_point,
    _encode_point,
)
from vibe.cardano.serialization import legacy_cbor

# ---------------------------------------------------------------------------
# Message ID constants -- index 0 of the CBOR array
# ---------------------------------------------------------------------------

MSG_REQUEST_RANGE: int = 0
MSG_CLIENT_DONE: int = 1
MSG_START_BATCH: int = 2
MSG_NO_BLOCKS: int = 3
MSG_BLOCK: int = 4
MSG_BATCH_DONE: int = 5

# Miniprotocol number
BLOCK_FETCH_N2N_ID: int = 3


# ---------------------------------------------------------------------------
# Message dataclasses
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True, slots=True)
class MsgRequestRange:
    """Client -> Server: request blocks in the given range.

    Attributes:
    ----------
    point_from : PointOrOrigin
        Start of the range (inclusive).
    point_to : PointOrOrigin
        End of the range (inclusive).
    """

    point_from: PointOrOrigin
    point_to: PointOrOrigin
    msg_id: int = dataclasses.field(default=MSG_REQUEST_RANGE, init=False)


@dataclasses.dataclass(frozen=True, slots=True)
class MsgClientDone:
    """Client -> Server: client is done, terminate the protocol."""

    msg_id: int = dataclasses.field(default=MSG_CLIENT_DONE, init=False)


@dataclasses.dataclass(frozen=True, slots=True)
class MsgStartBatch:
    """Server -> Client: server will stream blocks for the requested range."""

    msg_id: int = dataclasses.field(default=MSG_START_BATCH, init=False)


@dataclasses.dataclass(frozen=True, slots=True)
class MsgNoBlocks:
    """Server -> Client: server has no blocks in the requested range."""

    msg_id: int = dataclasses.field(default=MSG_NO_BLOCKS, init=False)


@dataclasses.dataclass(frozen=True, slots=True)
class MsgBlock:
    """Server -> Client: a single block in the batch.

    Attributes:
    ----------
    block_cbor : bytes
        CBOR-encoded block body bytes.  We keep it as opaque bytes at
        the codec layer; higher layers decode the block.
    """

    block_cbor: bytes
    msg_id: int = dataclasses.field(default=MSG_BLOCK, init=False)


@dataclasses.dataclass(frozen=True, slots=True)
class MsgBatchDone:
    """Server -> Client: all blocks in the batch have been sent."""

    msg_id: int = dataclasses.field(default=MSG_BATCH_DONE, init=False)


#: Union of all server-to-client message types.
ServerMessage = Union[MsgStartBatch, MsgNoBlocks, MsgBlock, MsgBatchDone]

#: Union of all client-to-server message types.
ClientMessage = Union[MsgRequestRange, MsgClientDone]


# ---------------------------------------------------------------------------
# Encode -- client messages
# ---------------------------------------------------------------------------


def encode_request_range(point_from: PointOrOrigin, point_to: PointOrOrigin) -> bytes:
    """Encode MsgRequestRange: ``[0, point_from, point_to]``.

    Returns CBOR bytes ready for the multiplexer.
    """
    return legacy_cbor.dumps(
        [MSG_REQUEST_RANGE, _encode_point(point_from), _encode_point(point_to)]
    )


def encode_client_done() -> bytes:
    """Encode MsgClientDone: ``[1]``.

    Returns CBOR bytes ready for the multiplexer.
    """
    return legacy_cbor.dumps([MSG_CLIENT_DONE])


# ---------------------------------------------------------------------------
# Encode -- server messages
# ---------------------------------------------------------------------------


def encode_start_batch() -> bytes:
    """Encode MsgStartBatch: ``[2]``."""
    return legacy_cbor.dumps([MSG_START_BATCH])


def encode_no_blocks() -> bytes:
    """Encode MsgNoBlocks: ``[3]``."""
    return legacy_cbor.dumps([MSG_NO_BLOCKS])


def encode_block(block_cbor: bytes) -> bytes:
    """Encode MsgBlock: ``[4, Tag24(ByteString(block_bytes))]``.

    Builds the wire bytes directly without CBOR library overhead.
    The format is fixed: array(2) + uint(4) + Tag(24) + bstr(block).

    Haskell ref: cBlockFetchCodecSerialised uses Serialise instance
    for Serialised which encodes as Tag 24 + byte string.
    """
    n = len(block_cbor)
    # CBOR byte string length prefix
    if n < 24:
        bstr_hdr = bytes([0x40 | n])
    elif n < 256:
        bstr_hdr = bytes([0x58, n])
    elif n < 65536:
        bstr_hdr = bytes([0x59, n >> 8, n & 0xFF])
    else:
        bstr_hdr = bytes([0x5A, (n >> 24) & 0xFF, (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF])
    # array(2) + uint(4) + Tag(24) + bstr header + block bytes
    return b"\x82\x04\xd8\x18" + bstr_hdr + block_cbor


def encode_batch_done() -> bytes:
    """Encode MsgBatchDone: ``[5]``."""
    return legacy_cbor.dumps([MSG_BATCH_DONE])


# ---------------------------------------------------------------------------
# Decode -- server-to-client messages
# ---------------------------------------------------------------------------


def decode_server_message(cbor_bytes: bytes) -> ServerMessage:
    """Decode a server-to-client block-fetch message from CBOR bytes.

    Parameters
    ----------
    cbor_bytes : bytes
        Raw CBOR payload (one complete message).

    Returns:
    -------
    ServerMessage
        One of: MsgStartBatch, MsgNoBlocks, MsgBlock, MsgBatchDone.

    Raises:
    ------
    ValueError
        If the message ID is unknown or the payload structure is invalid.
    """
    msg = legacy_cbor.loads(cbor_bytes)

    # A definite-length array only: Haskell reads the message with decodeListLen,
    # which fails on an indefinite one (0x9f), and IndefiniteArray subclasses list.
    if type(msg) is not list or len(msg) < 1:
        raise ValueError(f"Expected CBOR list, got {type(msg).__name__}")

    msg_id = msg[0]

    if msg_id == MSG_START_BATCH:
        if len(msg) != 1:
            raise ValueError(f"MsgStartBatch: expected 1 element, got {len(msg)}")
        return MsgStartBatch()

    elif msg_id == MSG_NO_BLOCKS:
        if len(msg) != 1:
            raise ValueError(f"MsgNoBlocks: expected 1 element, got {len(msg)}")
        return MsgNoBlocks()

    elif msg_id == MSG_BLOCK:
        if len(msg) != 2:
            raise ValueError(f"MsgBlock: expected 2 elements, got {len(msg)}")
        block_data = msg[1]
        # Unwrap CBOR-in-CBOR Tag 24 — the block bytes are inside the tag
        if hasattr(block_data, "tag") and block_data.tag == 24:
            block_cbor = (
                block_data.value
                if isinstance(block_data.value, bytes)
                else bytes(block_data.value)
            )
            return MsgBlock(block_cbor=block_cbor)
        if isinstance(block_data, bytes):
            block_cbor = block_data
        elif isinstance(block_data, memoryview):
            block_cbor = bytes(block_data)
        else:
            # Block body was decoded into a Python object (e.g. CBORTag).
            # Instead of re-encoding with legacy_cbor.dumps (which mangles
            # indefinite-length CBOR and breaks hash computation), slice
            # the original wire bytes to preserve the exact encoding.
            # Haskell ref: BlockFetchSerialised — raw bytes, no re-encode.
            import io as _io

            fp = _io.BytesIO(cbor_bytes)
            # Skip array header
            additional = cbor_bytes[0] & 0x1F
            if additional < 24:
                fp.seek(1)
            elif additional == 24:
                fp.seek(2)
            else:
                # Indefinite or large — fall back to re-encode
                block_cbor = legacy_cbor.dumps(block_data)
                return MsgBlock(block_cbor=block_cbor)
            # Skip element [0] (msg_id) by decoding it
            legacy_cbor.load(fp)
            block_start = fp.tell()
            # Skip element [1] (block body) to find its extent
            legacy_cbor.load(fp)
            block_end = fp.tell()
            block_cbor = cbor_bytes[block_start:block_end]
        return MsgBlock(block_cbor=block_cbor)

    elif msg_id == MSG_BATCH_DONE:
        if len(msg) != 1:
            raise ValueError(f"MsgBatchDone: expected 1 element, got {len(msg)}")
        return MsgBatchDone()

    else:
        raise ValueError(f"Unknown server message ID: {msg_id}")


# ---------------------------------------------------------------------------
# Decode -- client-to-server messages
# ---------------------------------------------------------------------------


def decode_client_message(cbor_bytes: bytes) -> ClientMessage:
    """Decode a client-to-server block-fetch message from CBOR bytes.

    Returns:
    -------
    ClientMessage
        One of: MsgRequestRange, MsgClientDone.

    Raises:
    ------
    ValueError
        If the message ID is unknown or the payload structure is invalid.
    """
    msg = legacy_cbor.loads(cbor_bytes)

    # A definite-length array only: Haskell reads the message with decodeListLen,
    # which fails on an indefinite one (0x9f), and IndefiniteArray subclasses list.
    if type(msg) is not list or len(msg) < 1:
        raise ValueError(f"Expected CBOR list, got {type(msg).__name__}")

    msg_id = msg[0]

    if msg_id == MSG_REQUEST_RANGE:
        if len(msg) != 3:
            raise ValueError(f"MsgRequestRange: expected 3 elements, got {len(msg)}")
        point_from = _decode_point(msg[1])
        point_to = _decode_point(msg[2])
        return MsgRequestRange(point_from=point_from, point_to=point_to)

    elif msg_id == MSG_CLIENT_DONE:
        if len(msg) != 1:
            raise ValueError(f"MsgClientDone: expected 1 element, got {len(msg)}")
        return MsgClientDone()

    else:
        raise ValueError(f"Unknown client message ID: {msg_id}")
