"""Block-Fetch miniprotocol -- typed protocol FSM, limits and codec.

Implements the block-fetch miniprotocol as a typed state machine following
the Ouroboros typed-protocols pattern. The protocol has four states:

    BFIdle      -- Client has agency (can RequestRange or ClientDone)
    BFBusy      -- Server has agency (responds with StartBatch or NoBlocks)
    BFStreaming  -- Server has agency (sends Block... then BatchDone)
    BFDone      -- Nobody has agency (terminal)

Size limits per state (``byteLimitsBlockFetch``, BlockFetch/Codec.hs:34-45):
    BFIdle      -> 65535 bytes   (smallByteLimit)
    BFBusy      -> 65535 bytes   (smallByteLimit)
    BFStreaming  -> 2500000 bytes (largeByteLimit)

Time limits per state (``timeLimitsBlockFetch``, BlockFetch/Codec.hs:47-68):
    BFIdle      -> None (waitForever)
    BFBusy      -> 60 seconds (longWait)
    BFStreaming  -> 60 seconds (longWait)

The peers enforce them, as consensus's ``aBlockFetchClient`` and
``aBlockFetchServer`` run block-fetch under them
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToNode.hs:885-933).

The client is :mod:`vibe.cardano.network.blockfetch_client` and the server
:mod:`vibe.cardano.network.blockfetch_server`. The M7.7.12c cutover deleted
this module's legacy client, pipelined fetch loop and server.

Haskell reference:
    Ouroboros/Network/Protocol/BlockFetch/Type.hs (BlockFetch protocol type)
    Ouroboros/Network/Protocol/BlockFetch/Codec.hs  (codecBlockFetch)

Spec reference:
    Ouroboros network spec, Section 3.3 "Block Fetch Mini-Protocol"
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Callable, Generator
from typing import Any

from vibe.cardano.network.block_prefix import decode_point
from vibe.cardano.network.blockfetch.codec import (
    MsgBatchDone,
    MsgBlock,
    MsgClientDone,
    MsgNoBlocks,
    MsgRequestRange,
    MsgStartBatch,
    decode_client_message,
    decode_server_message,
    encode_batch_done,
    encode_block,
    encode_client_done,
    encode_no_blocks,
    encode_request_range,
    encode_start_batch,
)
from vibe.cardano.network.chainsync import (
    PointOrOrigin,
)
from vibe.core.protocols.agency import (
    Agency,
    Message,
    Protocol,
    ProtocolError,
)
from vibe.core.protocols.cbor_framing import CborHead
from vibe.core.protocols.cbor_prefix import decode_list_len, decode_word, fail, skip
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import (
    LARGE_BYTE_LIMIT,
    LONG_WAIT,
    SMALL_BYTE_LIMIT,
    WAIT_FOREVER,
    ProtocolSizeLimits,
    ProtocolTimeLimits,
)

__all__ = [
    "BlockFetchState",
    "BlockFetchProtocol",
    "BlockFetchCodec",
    # Re-export message wrappers for convenience
    "BfMsgRequestRange",
    "BfMsgClientDone",
    "BfMsgStartBatch",
    "BfMsgNoBlocks",
    "BfMsgBlock",
    "BfMsgBatchDone",
    # Size and time limits
    "BLOCK_FETCH_SIZE_LIMITS",
    "BLOCK_FETCH_TIME_LIMITS",
    "block_fetch_prefix_check",
    "byte_limits_block_fetch",
    "time_limits_block_fetch",
]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Protocol states
# ---------------------------------------------------------------------------


class BlockFetchState(enum.Enum):
    """States of the block-fetch miniprotocol state machine.

    Haskell reference: BlockFetch type, with constructors
        BFIdle, BFBusy, BFStreaming, BFDone.
    """

    BFIdle = "bf_idle"
    BFBusy = "bf_busy"
    BFStreaming = "bf_streaming"
    BFDone = "bf_done"


# ---------------------------------------------------------------------------
# Size and time limits (Haskell BlockFetch/Codec.hs; the state is the token)
# ---------------------------------------------------------------------------

#: ``byteLimitsBlockFetch``'s ``stateToLimit``
#: (vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs:34-45).
BLOCK_FETCH_SIZE_LIMITS: dict[BlockFetchState, int] = {
    BlockFetchState.BFIdle: SMALL_BYTE_LIMIT,
    BlockFetchState.BFBusy: SMALL_BYTE_LIMIT,
    BlockFetchState.BFStreaming: LARGE_BYTE_LIMIT,
}

#: ``timeLimitsBlockFetch``'s ``stateToLimit`` (BlockFetch/Codec.hs:47-68).
#: ``None`` is ``waitForever``.
BLOCK_FETCH_TIME_LIMITS: dict[BlockFetchState, float | None] = {
    BlockFetchState.BFIdle: WAIT_FOREVER,
    BlockFetchState.BFBusy: LONG_WAIT,
    BlockFetchState.BFStreaming: LONG_WAIT,
}


def _not_active_state(state: object) -> Any:
    # Haskell's ``notActiveState``: limits are never asked for BFDone.
    raise ProtocolError(f"block-fetch: no limit in the inactive state {state!r}")


def byte_limits_block_fetch(data_size: Callable[[bytes], int] = len) -> ProtocolSizeLimits:
    """``byteLimitsBlockFetch size`` (BlockFetch/Codec.hs:34-45).

    Consensus applies it with ``size = BSL.length``
    (ouroboros-consensus ``Network/NodeToNode.hs:740-756``).
    """

    def state_to_limit(state: object) -> int:
        try:
            return BLOCK_FETCH_SIZE_LIMITS[state]  # type: ignore[index]
        except KeyError:
            return _not_active_state(state)

    return ProtocolSizeLimits(size_limit_for_state=state_to_limit, data_size=data_size)


def time_limits_block_fetch() -> ProtocolTimeLimits:
    """``timeLimitsBlockFetch`` (BlockFetch/Codec.hs:47-68)."""

    def state_to_limit(state: object) -> float | None:
        try:
            return BLOCK_FETCH_TIME_LIMITS[state]  # type: ignore[index]
        except KeyError:
            return _not_active_state(state)

    return ProtocolTimeLimits(time_limit_for_state=state_to_limit)


# ---------------------------------------------------------------------------
# Typed messages (Message wrappers with state transitions)
# ---------------------------------------------------------------------------


class BfMsgRequestRange(Message[BlockFetchState]):
    """Client -> Server: request blocks in range.

    Transition: BFIdle -> BFBusy
    """

    __slots__ = ("inner",)

    def __init__(self, point_from: PointOrOrigin, point_to: PointOrOrigin) -> None:
        super().__init__(
            from_state=BlockFetchState.BFIdle,
            to_state=BlockFetchState.BFBusy,
        )
        self.inner = MsgRequestRange(point_from=point_from, point_to=point_to)

    @property
    def point_from(self) -> PointOrOrigin:
        return self.inner.point_from

    @property
    def point_to(self) -> PointOrOrigin:
        return self.inner.point_to


class BfMsgClientDone(Message[BlockFetchState]):
    """Client -> Server: terminate the protocol.

    Transition: BFIdle -> BFDone
    """

    __slots__ = ("inner",)

    def __init__(self) -> None:
        super().__init__(
            from_state=BlockFetchState.BFIdle,
            to_state=BlockFetchState.BFDone,
        )
        self.inner = MsgClientDone()


class BfMsgStartBatch(Message[BlockFetchState]):
    """Server -> Client: server will stream blocks.

    Transition: BFBusy -> BFStreaming
    """

    __slots__ = ("inner",)

    def __init__(self) -> None:
        super().__init__(
            from_state=BlockFetchState.BFBusy,
            to_state=BlockFetchState.BFStreaming,
        )
        self.inner = MsgStartBatch()


class BfMsgNoBlocks(Message[BlockFetchState]):
    """Server -> Client: no blocks in the requested range.

    Transition: BFBusy -> BFIdle
    """

    __slots__ = ("inner",)

    def __init__(self) -> None:
        super().__init__(
            from_state=BlockFetchState.BFBusy,
            to_state=BlockFetchState.BFIdle,
        )
        self.inner = MsgNoBlocks()


class BfMsgBlock(Message[BlockFetchState]):
    """Server -> Client: a single block in the batch.

    Transition: BFStreaming -> BFStreaming (self-loop)
    """

    __slots__ = ("inner",)

    def __init__(self, block_cbor: bytes) -> None:
        super().__init__(
            from_state=BlockFetchState.BFStreaming,
            to_state=BlockFetchState.BFStreaming,
        )
        self.inner = MsgBlock(block_cbor=block_cbor)

    @property
    def block_cbor(self) -> bytes:
        return self.inner.block_cbor


class BfMsgBatchDone(Message[BlockFetchState]):
    """Server -> Client: all blocks in the batch have been sent.

    Transition: BFStreaming -> BFIdle
    """

    __slots__ = ("inner",)

    def __init__(self) -> None:
        super().__init__(
            from_state=BlockFetchState.BFStreaming,
            to_state=BlockFetchState.BFIdle,
        )
        self.inner = MsgBatchDone()


# ---------------------------------------------------------------------------
# Protocol definition
# ---------------------------------------------------------------------------

# Pre-computed frozen sets for valid_messages.
_IDLE_MESSAGES: frozenset[type[Message[BlockFetchState]]] = frozenset(
    {BfMsgRequestRange, BfMsgClientDone}
)
_BUSY_MESSAGES: frozenset[type[Message[BlockFetchState]]] = frozenset(
    {BfMsgStartBatch, BfMsgNoBlocks}
)
_STREAMING_MESSAGES: frozenset[type[Message[BlockFetchState]]] = frozenset(
    {BfMsgBlock, BfMsgBatchDone}
)
_DONE_MESSAGES: frozenset[type[Message[BlockFetchState]]] = frozenset()


class BlockFetchProtocol(Protocol[BlockFetchState]):
    """Block-fetch miniprotocol state machine definition.

    Agency map:
        BFIdle      -> Client (Initiator sends)
        BFBusy      -> Server (Responder sends)
        BFStreaming  -> Server (Responder sends)
        BFDone      -> Nobody (terminal)

    Haskell reference:
        instance Protocol (BlockFetch block point) where
            type ClientHasAgency st = st ~ 'BFIdle
            type ServerHasAgency st = ...  (BFBusy or BFStreaming)
            type NobodyHasAgency st = st ~ 'BFDone
    """

    _AGENCY_MAP = {
        BlockFetchState.BFIdle: Agency.Client,
        BlockFetchState.BFBusy: Agency.Server,
        BlockFetchState.BFStreaming: Agency.Server,
        BlockFetchState.BFDone: Agency.Nobody,
    }

    _VALID_MESSAGES = {
        BlockFetchState.BFIdle: _IDLE_MESSAGES,
        BlockFetchState.BFBusy: _BUSY_MESSAGES,
        BlockFetchState.BFStreaming: _STREAMING_MESSAGES,
        BlockFetchState.BFDone: _DONE_MESSAGES,
    }

    def initial_state(self) -> BlockFetchState:
        return BlockFetchState.BFIdle

    def agency(self, state: BlockFetchState) -> Agency:
        try:
            return self._AGENCY_MAP[state]
        except KeyError:
            raise ProtocolError(f"Unknown block-fetch state: {state!r}")

    def valid_messages(self, state: BlockFetchState) -> frozenset[type[Message[BlockFetchState]]]:
        try:
            return self._VALID_MESSAGES[state]
        except KeyError:
            raise ProtocolError(f"Unknown block-fetch state: {state!r}")


# ---------------------------------------------------------------------------
# Codec
# ---------------------------------------------------------------------------


def _block_fetch_decode(state: BlockFetchState) -> Generator[None, CborHead]:
    """``codecBlockFetch``'s ``decode stok`` as a prefix check.

    Haskell: ouroboros-network f4bf3dd0,
    ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs:107-137``:
    ``decodeListLen``, ``decodeWord``, then ``case (stok, key, len)``; every
    other combination ``fail``s ("unexpected key"). The block decoder is the
    consensus ``decodeNodeToNode`` and is passed over.
    """
    n = decode_list_len((yield))
    key = decode_word((yield))
    S = BlockFetchState
    if state is S.BFIdle and (key, n) == (0, 3):  # MsgRequestRange
        yield from decode_point((yield))
        yield from decode_point((yield))
        return
    if state is S.BFIdle and (key, n) == (1, 1):
        return  # MsgClientDone
    if state is S.BFBusy and (key, n) in ((2, 1), (3, 1)):
        return  # MsgStartBatch, MsgNoBlocks
    if state is S.BFStreaming and (key, n) == (4, 2):  # MsgBlock
        yield from skip((yield))
        return
    if state is S.BFStreaming and (key, n) == (5, 1):
        return  # MsgBatchDone
    fail(f"codecBlockFetch ({state.name}) unexpected key ({key}, {n})")


def block_fetch_prefix_check(state: object) -> Generator[None, CborHead] | None:
    """The prefix check for a block-fetch message awaited in ``state``.

    ``None`` for ``BFDone`` (never awaited: ``notActiveState``).
    """
    if not isinstance(state, BlockFetchState) or state is BlockFetchState.BFDone:
        return None
    return _block_fetch_decode(state)


class BlockFetchCodec:
    """CBOR codec for block-fetch miniprotocol messages.

    Wraps the encode/decode functions from blockfetch.py, translating
    between typed Message wrappers (BfMsg*) and raw CBOR bytes.

    Implements the Codec protocol (structural typing), and
    :meth:`prefix_check`, so the runner fails a wrong token as soon as it
    arrives (Haskell's incremental ``codecBlockFetch`` decoder).
    """

    @staticmethod
    def prefix_check(state: object) -> Generator[None, CborHead] | None:
        """:func:`block_fetch_prefix_check`."""
        return block_fetch_prefix_check(state)

    def encode(self, message: Message[BlockFetchState]) -> bytes:
        """Encode a typed block-fetch message to CBOR bytes."""
        if isinstance(message, BfMsgRequestRange):
            return encode_request_range(message.point_from, message.point_to)
        elif isinstance(message, BfMsgClientDone):
            return encode_client_done()
        elif isinstance(message, BfMsgStartBatch):
            return encode_start_batch()
        elif isinstance(message, BfMsgNoBlocks):
            return encode_no_blocks()
        elif isinstance(message, BfMsgBlock):
            return encode_block(message.block_cbor)
        elif isinstance(message, BfMsgBatchDone):
            return encode_batch_done()
        else:
            raise CodecError(f"Unknown block-fetch message type: {type(message).__name__}")

    def decode(self, data: bytes) -> Message[BlockFetchState]:
        """Decode CBOR bytes into a typed block-fetch message.

        Tries server-side decode first, then client-side.
        """
        try:
            return self._decode_server(data)
        except ValueError:
            pass
        try:
            return self._decode_client(data)
        except ValueError:
            pass
        raise CodecError(f"Failed to decode block-fetch message ({len(data)} bytes)")

    def _decode_server(self, data: bytes) -> Message[BlockFetchState]:
        """Decode a server-to-client message."""
        msg = decode_server_message(data)

        if isinstance(msg, MsgStartBatch):
            return BfMsgStartBatch()
        elif isinstance(msg, MsgNoBlocks):
            return BfMsgNoBlocks()
        elif isinstance(msg, MsgBlock):
            return BfMsgBlock(block_cbor=msg.block_cbor)
        elif isinstance(msg, MsgBatchDone):
            return BfMsgBatchDone()
        else:
            raise ValueError(f"Unexpected server message: {type(msg).__name__}")

    def _decode_client(self, data: bytes) -> Message[BlockFetchState]:
        """Decode a client-to-server message."""
        msg = decode_client_message(data)

        if isinstance(msg, MsgRequestRange):
            return BfMsgRequestRange(point_from=msg.point_from, point_to=msg.point_to)
        elif isinstance(msg, MsgClientDone):
            return BfMsgClientDone()
        else:
            raise ValueError(f"Unexpected client message: {type(msg).__name__}")
