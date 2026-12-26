"""The local (node-to-client) chain-sync server: full blocks from a ChainDB follower.

Haskell (paths under vendor/, the 11.2.4 pins: ouroboros-consensus 88ae3dbc,
ouroboros-network f4bf3dd0):

* ``Ouroboros.Consensus.MiniProtocol.ChainSync.Server.chainSyncBlockServerFollower``
  (ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs:54-59):
  :func:`chain_sync_block_server_follower`.
* ``cChainSyncCodec`` of ``Ouroboros.Consensus.Network.NodeToClient.defaultCodecs``
  (ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToClient.hs:199-208):
  the six arguments ``codecChainSync`` is given, :data:`N2C_CHAIN_SYNC_CODEC_ARGS`.
* ``aChainSyncServer`` of ``mkApps`` (NodeToClient.hs:438-453):
  :func:`a_chain_sync_server`.

What a client sees, all of it decided by the follower (Server.hs:99-166 maps
each follower answer to one message):

* The first ``MsgRequestNext`` of a connection is ``MsgRollBackward`` to
  genesis: a new follower is ``FollowerInit``, which is ``RollBackTo
  GenesisPoint`` (Impl/Follower.hs:105, :245-246, :482-486).
* ``MsgFindIntersect`` is ``followerForward``: the first offered point on the
  current chain gives ``MsgIntersectFound`` and makes the next instruction a
  rollback to it; no point on the chain gives ``MsgIntersectNotFound`` and the
  follower does not move (Impl/Follower.hs:444-525).
* Every ``MsgRollForward`` carries ``tag 24`` of the block's stored bytes,
  exactly as the ChainDB holds them. The block is never decoded: Byron blocks
  go out as stored too (NodeToClient.hs:178-181), and the client decodes them.
* At the tip ``followerInstruction`` is ``Nothing``: the server sends
  ``MsgAwaitReply`` and then whatever ``followerInstructionBlocking`` gives. A
  fork switch gives one ``MsgRollBackward`` to the intersection, then the new
  blocks.

Not here yet (m7.7.7 owns them, and this module must not grow a second copy):
``chainSyncServerForFollower`` and ``chainSyncServerPeer`` (the server state
machine), the state-directed ``codecChainSync`` and therefore
``chainSyncBlocksServer`` (Server.hs:81-89), which is
``chainSyncServerForFollower tracer (getCurrentTip chainDB) flr``. m7.8.14b
composes them with this module and puts the result in the N2C bundle in place
of the pre-M7 ``network/local_chainsync_protocol.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, NamedTuple

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.network.block import (
    PointOrOrigin,
    Tip,
    encode_point,
    encode_tip,
    read_point,
    read_tip,
)
from vibe.cardano.serialization.cardano_block import decode_serialised, encode_serialised
from vibe.cardano.storage.chain_db.api import ChainDB, WithPoint, get_serialised_block_with_point
from vibe.cardano.storage.chain_db.follower import ChainType, Follower
from vibe.core.resource_registry import ResourceRegistry, with_registry

__all__ = [
    "N2C_CHAIN_SYNC_CODEC_ARGS",
    "ChainSyncCodecArgs",
    "a_chain_sync_server",
    "chain_sync_block_server_follower",
    "decode_serialised_block",
    "encode_serialised_block",
]

#: ``labelThisThread "LocalChainSyncServer"`` (NodeToClient.hs:443).
THREAD_LABEL = "LocalChainSyncServer"


# ---------------------------------------------------------------------------
# chainSyncBlockServerFollower (Server.hs:54-59)
# ---------------------------------------------------------------------------


async def chain_sync_block_server_follower(
    chain_db: ChainDB[Any, Any], registry: ResourceRegistry
) -> Follower[WithPoint[bytes]]:
    """A follower of the selected chain yielding each block's stored bytes with its point.

    Always ``SelectedChain``: N2C clients never see a tentative (pipelined)
    header, unlike the N2N header server, which takes the chain type.

    Haskell: ``chainSyncBlockServerFollower chainDB registry = ChainDB.newFollower
    chainDB registry ChainDB.SelectedChain getSerialisedBlockWithPoint``
    (Server.hs:54-59).
    """
    return await chain_db.new_follower(
        registry, ChainType.SelectedChain, get_serialised_block_with_point()
    )


# ---------------------------------------------------------------------------
# The N2C codecChainSync arguments (NodeToClient.hs:199-208)
# ---------------------------------------------------------------------------


def encode_serialised_block(block: bytes) -> bytes:
    """The ``MsgRollForward`` payload: ``tag 24`` around the block's stored bytes.

    ``block`` is ``Serialised blk``, the bytes ``GetRawBlock`` read (the HFC
    disk encoding, ``[era index, era block]``). They are written unchanged
    inside the tag, whatever the era.

    Haskell: ``enc = encodeNodeToClient ccfg version`` at ``Serialised
    (HardForkBlock xs)``, which is ``Serialise.encode``
    (HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:351-356), the
    ``Serialise (Serialised a)`` instance: ``encodeTag 24 <> encodeBytes``
    (ouroboros-network/api/lib/Ouroboros/Network/Block.hs:495-499).
    """
    return encode_serialised(block)


def decode_serialised_block(d: Decoder) -> bytes:
    """Inverse of :func:`encode_serialised_block`: the bytes inside ``tag 24``, not decoded.

    Haskell: ``dec = decodeNodeToClient ccfg version`` at ``Serialised
    (HardForkBlock xs)``, ``Serialise.decode`` (SerialiseNodeToClient.hs:351-356;
    Block.hs:501-504). Only a node-side decoder: a client decodes the block
    itself (``ClientCodecs``, NodeToClient.hs:167-168).
    """
    return decode_serialised(d)


class ChainSyncCodecArgs(NamedTuple):
    """The six arguments of ``codecChainSync``, in Haskell's order.

    Haskell: ``codecChainSync encodeHeader decodeHeader encodePoint decodePoint
    encodeTip decodeTip``
    (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs:79-98).
    Each encoder returns the bytes of one CBOR term and each decoder reads one
    from a cborg-rules :class:`~vibe.cardano.binary.decoding.Decoder`, as for
    the other N2C codecs (:mod:`vibe.cardano.network.node_to_client._cbor_codec`).
    """

    encode_header: Callable[[bytes], bytes]
    decode_header: Callable[[Decoder], bytes]
    encode_point: Callable[[PointOrOrigin], bytes]
    decode_point: Callable[[Decoder], PointOrOrigin]
    encode_tip: Callable[[Tip], bytes]
    decode_tip: Callable[[Decoder], Tip]


N2C_CHAIN_SYNC_CODEC_ARGS = ChainSyncCodecArgs(
    encode_header=encode_serialised_block,
    decode_header=decode_serialised_block,
    encode_point=encode_point,
    decode_point=read_point,
    encode_tip=encode_tip,
    decode_tip=read_tip,
)
"""``cChainSyncCodec = codecChainSync enc dec (encodePoint (encodeRawHash p))
(decodePoint (decodeRawHash p)) (encodeTip (encodeRawHash p)) (decodeTip
(decodeRawHash p))`` (NodeToClient.hs:201-208).

The payload is ``Serialised blk`` (``DefaultCodecs``, NodeToClient.hs:165-166).
Points and tips carry the raw 32-byte Cardano hash: ``encodeRawHash`` is the
plain byte string and ``decodeRawHash`` requires the hash size
(:func:`~vibe.cardano.network.block.read_header_hash`). ``defaultCodecs``
ignores both versions for chain-sync (NodeToClient.hs:183-185), so this is one
value for every negotiated version.
"""


# ---------------------------------------------------------------------------
# aChainSyncServer (NodeToClient.hs:438-453)
# ---------------------------------------------------------------------------


async def a_chain_sync_server[R](
    chain_db: ChainDB[Any, Any], run_peer: Callable[[Follower[WithPoint[bytes]]], Awaitable[R]]
) -> R:
    """Run one local chain-sync connection with its own follower, closed on every exit.

    ``run_peer`` is the rest of ``aChainSyncServer``: ``runPeer tracer
    cChainSyncCodec channel . chainSyncServerPeer . hChainSyncServer``, the
    server over the follower (m7.8.14b builds it from m7.7.7's server). The
    follower is opened in a private registry and ``follower_close`` runs when
    ``run_peer`` returns, raises or is cancelled, so a connection never
    leaves a follower registered in the ChainDB.

    Haskell: ``aChainSyncServer them channel = do labelThisThread
    "LocalChainSyncServer"; bracketWithPrivateRegistry
    (chainSyncBlockServerFollower (getChainDB kernel)) ChainDB.followerClose
    $ \\flr -> runPeer ... $ chainSyncServerPeer $ hChainSyncServer flr``
    (NodeToClient.hs:438-453). ``bracketWithPrivateRegistry newA closeA body``
    (resource-registry 0.4.0.0, ``Control.ResourceRegistry``, not vendored) is
    ``withRegistry $ \\r -> do (_, a) <- allocate r (\\_ -> newA r) closeA;
    body a``. Here the release is a ``finally`` inside the registry's block:
    ``follower_close`` is a coroutine, and the registry releases with plain
    calls. Opening the follower makes no ``await`` that suspends, so it cannot
    be cancelled half way, as ``allocate`` runs ``newA`` masked.
    """
    task = asyncio.current_task()
    if task is not None:
        task.set_name(THREAD_LABEL)
    with with_registry() as registry:
        flr = await chain_sync_block_server_follower(chain_db, registry)
        try:
            return await run_peer(flr)
        finally:
            await flr.follower_close()
