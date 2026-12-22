"""Small types shared by the ImmutableDB implementation modules.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Types``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/Types.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Types.hs``).

The trace events are here too: the DB's (``TraceEvent``, Types.hs:112-129),
validation's (``TraceChunkValidation``, Types.hs:131-142) and the index
cache's (``TraceCacheEvent``, Types.hs:144-156).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from vibe.cardano.network.block import ChainHash, Origin, PointOrOrigin

__all__ = [
    "EBB",
    "Block",
    "BlockOrEBB",
    "ChunkErrCorrupt",
    "ChunkErrHashMismatch",
    "ChunkErrRead",
    "ChunkFileDoesntFit",
    "ChunkFileError",
    "ChunkValidationEvent",
    "DBAlreadyClosed",
    "DBClosed",
    "DeletingAfter",
    "EpochNo",
    "InvalidChunkFile",
    "InvalidPrimaryIndex",
    "InvalidSecondaryIndex",
    "Migrating",
    "MissingChunkFile",
    "MissingPrimaryIndex",
    "MissingSecondaryIndex",
    "NoValidLastLocation",
    "RewritePrimaryIndex",
    "RewriteSecondaryIndex",
    "StartedValidatingChunk",
    "TraceCacheEvent",
    "TraceChunkValidation",
    "TraceCurrentChunkHit",
    "TracePastChunkEvict",
    "TracePastChunkHit",
    "TracePastChunkMiss",
    "TracePastChunksExpired",
    "TraceEvent",
    "ValidatedChunk",
    "ValidatedLastLocation",
    "ValidationPolicy",
    "WithCacheEvent",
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


# ---------------------------------------------------------------------------
# Tracing validation (Types.hs:131-142)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StartedValidatingChunk:
    """Validation of ``chunk`` started; ``validate_to`` is the most recent
    chunk on disk. Haskell: ``StartedValidatingChunk ChunkNo validateTo`` (Types.hs:132).
    """

    chunk: int
    validate_to: int


@dataclass(frozen=True, slots=True)
class ValidatedChunk:
    """``chunk`` is validated; ``validate_to`` is the most recent chunk on disk.

    Haskell: ``ValidatedChunk ChunkNo validateTo`` (Types.hs:133).
    """

    chunk: int
    validate_to: int


@dataclass(frozen=True, slots=True)
class MissingChunkFile:
    """Haskell: ``MissingChunkFile ChunkNo`` (Types.hs:134)."""

    chunk: int


@dataclass(frozen=True, slots=True)
class InvalidChunkFile:
    """Parsing the chunk file stopped at ``error``; the file is truncated
    there. Haskell: ``InvalidChunkFile ChunkNo (ChunkFileError blk)`` (Types.hs:135).
    """

    chunk: int
    error: ChunkFileError


@dataclass(frozen=True, slots=True)
class MissingPrimaryIndex:
    """Haskell: ``MissingPrimaryIndex ChunkNo`` (Types.hs:136)."""

    chunk: int


@dataclass(frozen=True, slots=True)
class MissingSecondaryIndex:
    """Haskell: ``MissingSecondaryIndex ChunkNo`` (Types.hs:137)."""

    chunk: int


@dataclass(frozen=True, slots=True)
class InvalidPrimaryIndex:
    """Haskell: ``InvalidPrimaryIndex ChunkNo`` (Types.hs:138)."""

    chunk: int


@dataclass(frozen=True, slots=True)
class InvalidSecondaryIndex:
    """Haskell: ``InvalidSecondaryIndex ChunkNo`` (Types.hs:139)."""

    chunk: int


@dataclass(frozen=True, slots=True)
class RewritePrimaryIndex:
    """Haskell: ``RewritePrimaryIndex ChunkNo`` (Types.hs:140)."""

    chunk: int


@dataclass(frozen=True, slots=True)
class RewriteSecondaryIndex:
    """Haskell: ``RewriteSecondaryIndex ChunkNo`` (Types.hs:141)."""

    chunk: int


type TraceChunkValidation = (
    StartedValidatingChunk
    | ValidatedChunk
    | MissingChunkFile
    | InvalidChunkFile
    | MissingPrimaryIndex
    | MissingSecondaryIndex
    | InvalidPrimaryIndex
    | InvalidSecondaryIndex
    | RewritePrimaryIndex
    | RewriteSecondaryIndex
)
"""Haskell: ``data TraceChunkValidation blk validateTo`` (Types.hs:131-142),
with ``validateTo = ChunkNo`` as in ``ChunkValidationEvent``."""


# ---------------------------------------------------------------------------
# Tracing the DB (Types.hs:112-129)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NoValidLastLocation:
    """Validation found no valid block: the DB opens empty.

    Haskell: ``NoValidLastLocation`` (Types.hs:113).
    """


@dataclass(frozen=True, slots=True)
class ValidatedLastLocation:
    """Validation found ``tip`` in ``chunk``. Haskell: ``ValidatedLastLocation
    ChunkNo (Tip blk)`` (Types.hs:114); ``tip`` is an :class:`~.api.Tip`.
    """

    chunk: int
    tip: object


@dataclass(frozen=True, slots=True)
class ChunkValidationEvent:
    """Haskell: ``ChunkValidationEvent (TraceChunkValidation blk ChunkNo)`` (Types.hs:115-116)."""

    event: TraceChunkValidation


@dataclass(frozen=True, slots=True)
class ChunkFileDoesntFit:
    """The first block of a chunk does not point back to the last block of the
    chunk before it: ``expected`` is that block's hash, ``actual`` the first
    block's previous hash.

    Haskell: ``ChunkFileDoesntFit (ChainHash blk) (ChainHash blk)`` (Types.hs:117-119).
    """

    expected: ChainHash
    actual: ChainHash


@dataclass(frozen=True, slots=True)
class Migrating:
    """Haskell: ``Migrating Text`` (Types.hs:120-121)."""

    text: str


@dataclass(frozen=True, slots=True)
class DeletingAfter:
    """Haskell: ``DeletingAfter (WithOrigin (Tip blk))`` (Types.hs:122-123)."""

    tip: object | Origin


@dataclass(frozen=True, slots=True)
class DBAlreadyClosed:
    """Haskell: ``DBAlreadyClosed`` (Types.hs:124-125)."""


@dataclass(frozen=True, slots=True)
class DBClosed:
    """Haskell: ``DBClosed`` (Types.hs:126)."""


@dataclass(frozen=True, slots=True)
class WithCacheEvent:
    """An index cache event, as the DB traces it.

    Haskell: the ``TraceEvent`` constructor ``TraceCacheEvent !TraceCacheEvent``
    (Types.hs:127-128), renamed here because :data:`TraceCacheEvent` names the
    cache events' own type.
    """

    event: TraceCacheEvent


type TraceEvent = (
    NoValidLastLocation
    | ValidatedLastLocation
    | ChunkValidationEvent
    | ChunkFileDoesntFit
    | Migrating
    | DeletingAfter
    | DBAlreadyClosed
    | DBClosed
    | WithCacheEvent
)
"""Haskell: ``data TraceEvent blk`` (Types.hs:112-129)."""
