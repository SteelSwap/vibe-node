"""Small types shared by the ImmutableDB implementation modules.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Types``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/Types.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Types.hs``).

The index cache's trace events (``TraceCacheEvent``, Types.hs:144-156) are
here; ``TraceEvent`` and ``TraceChunkValidation`` (Types.hs:112-142) arrive
with validation (M7.2.2), the module that emits them.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from vibe.cardano.network.block import ChainHash, PointOrOrigin

__all__ = [
    "EBB",
    "Block",
    "BlockOrEBB",
    "ChunkErrCorrupt",
    "ChunkErrHashMismatch",
    "ChunkErrRead",
    "ChunkFileError",
    "EpochNo",
    "TraceCacheEvent",
    "TraceCurrentChunkHit",
    "TracePastChunkEvict",
    "TracePastChunkHit",
    "TracePastChunkMiss",
    "TracePastChunksExpired",
    "ValidationPolicy",
    "WithBlockSize",
    "is_block_or_ebb",
]

type EpochNo = int
"""An epoch number: ``Cardano.Slotting.Slot.EpochNo``, a ``Word64`` newtype
from cardano-slotting (not vendored). The vendored pin re-exports it from
``Ouroboros.Consensus.Block.Abstract`` (Block/Abstract.hs:65, 76-77) and
``Impl/Types.hs`` uses it in ``EBB !EpochNo`` (Types.hs:38-41)."""


@dataclass(frozen=True, slots=True)
class Block:
    """A regular block, identified by its slot.

    Haskell: ``BlockOrEBB`` constructor ``Block !SlotNo`` (Types.hs:38-41).
    """

    slot: int


@dataclass(frozen=True, slots=True)
class EBB:
    """An epoch boundary block, identified by its epoch.

    Haskell: ``BlockOrEBB`` constructor ``EBB !EpochNo`` (Types.hs:38-41).
    """

    epoch: EpochNo


type BlockOrEBB = Block | EBB
"""Haskell: ``data BlockOrEBB = Block !SlotNo | EBB !EpochNo`` (Types.hs:38-41)."""


def is_block_or_ebb(block_or_ebb: BlockOrEBB) -> bool:
    """``True`` (``IsEBB``) for an EBB, ``False`` (``IsNotEBB``) for a block.

    Haskell: ``isBlockOrEBB`` (Types.hs:43-45).
    """
    return isinstance(block_or_ebb, EBB)


@dataclass(frozen=True, slots=True)
class WithBlockSize[A]:
    """A value together with the size in bytes of its block.

    Haskell: ``WithBlockSize{blockSize :: !Word32, withoutBlockSize :: !a}``
    (Types.hs:47-51).
    """

    block_size: int
    without_block_size: A


class ValidationPolicy(enum.Enum):
    """Which chunks :func:`~vibe.cardano.storage.immutable_db.impl.open_db`
    validates.

    Haskell: ``ValidationPolicy`` (Types.hs:66-85):

    * ``ValidateMostRecentChunk``: only the most recent chunk's chunk and
      index files; earlier files are not even checked for presence.
    * ``ValidateAllChunks``: every chunk from the first to the last on disk.
    """

    VALIDATE_MOST_RECENT_CHUNK = "ValidateMostRecentChunk"
    VALIDATE_ALL_CHUNKS = "ValidateAllChunks"


@dataclass(frozen=True, slots=True)
class ChunkErrRead:
    """A block in the chunk file could not be decoded.

    Haskell: ``ChunkFileError`` constructor ``ChunkErrRead ReadIncrementalErr``
    (Types.hs:93-95); ``error`` is the decoder failure.
    """

    error: Exception


@dataclass(frozen=True, slots=True)
class ChunkErrHashMismatch:
    """A block's previous hash is not the hash of the block before it.

    Haskell: ``ChunkFileError`` constructor ``ChunkErrHashMismatch``
    (Types.hs:96-102): the previous block's hash, then the block's prev-hash.
    """

    prev_block_hash: bytes
    prev_hash: ChainHash


@dataclass(frozen=True, slots=True)
class ChunkErrCorrupt:
    """The integrity check failed for the block at ``point``.

    Haskell: ``ChunkFileError`` constructor ``ChunkErrCorrupt (Point blk)``
    (Types.hs:103-105).
    """

    point: PointOrOrigin


type ChunkFileError = ChunkErrRead | ChunkErrHashMismatch | ChunkErrCorrupt
"""Why parsing a chunk file stopped. Haskell: ``ChunkFileError`` (Types.hs:93-106)."""


# ---------------------------------------------------------------------------
# Tracing the index cache (Types.hs:144-156)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TraceCurrentChunkHit:
    """A lookup in the current chunk, which is always cached.

    ``nb_past_chunks`` is the number of past chunks in the cache, as in every
    constructor. Haskell: ``TraceCurrentChunkHit ChunkNo Word32`` (Types.hs:147).
    """

    chunk: int
    nb_past_chunks: int


@dataclass(frozen=True, slots=True)
class TracePastChunkHit:
    """A lookup in a cached past chunk. Haskell: ``TracePastChunkHit`` (Types.hs:148)."""

    chunk: int
    nb_past_chunks: int


@dataclass(frozen=True, slots=True)
class TracePastChunkMiss:
    """A lookup in a past chunk that is not cached; its index files are
    loaded. Haskell: ``TracePastChunkMiss`` (Types.hs:149).
    """

    chunk: int
    nb_past_chunks: int


@dataclass(frozen=True, slots=True)
class TracePastChunkEvict:
    """The least recently used past chunk was evicted because the cache was
    full. Haskell: ``TracePastChunkEvict`` (Types.hs:150-152).
    """

    chunk: int
    nb_past_chunks: int


@dataclass(frozen=True, slots=True)
class TracePastChunksExpired:
    """Past chunks unused for ``expire_unused_after`` were dropped.

    Haskell: ``TracePastChunksExpired [ChunkNo] Word32`` (Types.hs:153-155).
    """

    chunks: tuple[int, ...]
    nb_past_chunks: int


type TraceCacheEvent = (
    TraceCurrentChunkHit
    | TracePastChunkHit
    | TracePastChunkMiss
    | TracePastChunkEvict
    | TracePastChunksExpired
)
"""Haskell: ``data TraceCacheEvent`` (Types.hs:144-156)."""
