"""Small types shared by the VolatileDB implementation modules.

Mirrors ``Ouroboros.Consensus.Storage.VolatileDB.Impl.Types``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/VolatileDB/Impl/Types.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Types.hs``), plus
``ReadIncrementalErr`` from ``Ouroboros.Consensus.Util.CBOR``
(.../Ouroboros/Consensus/Util/CBOR.hs, cited as ``CBOR.hs``), which the
parser's errors carry.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Protocol

from vibe.cardano.network.block import ChainHash
from vibe.cardano.storage.fs.api import FsPath
from vibe.cardano.storage.volatile_db.api import BlockInfo

__all__ = [
    "BlockAlreadyHere",
    "BlockCorruptedErr",
    "BlockOffset",
    "BlockReadErr",
    "BlockSize",
    "BlockValidationPolicy",
    "BlocksPerFile",
    "DBAlreadyClosed",
    "DBClosed",
    "DuplicatedBlock",
    "FileId",
    "InternalBlockInfo",
    "InvalidFileNames",
    "ParseError",
    "ReadFailed",
    "ReadIncrementalErr",
    "ReverseIndex",
    "SuccessorsIndex",
    "TraceEvent",
    "TrailingBytes",
    "Truncate",
    "VolatileDbCodec",
    "mk_blocks_per_file",
]

# ---------------------------------------------------------------------------
# Blocks per file (Types.hs:41-55)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BlocksPerFile:
    """The maximum number of blocks to store per file, a ``Word32``.

    Haskell: ``newtype BlocksPerFile = BlocksPerFile {unBlocksPerFile ::
    Word32}`` (Types.hs:45-47). Build it with :func:`mk_blocks_per_file`.
    """

    un_blocks_per_file: int


def mk_blocks_per_file(n: int) -> BlocksPerFile:
    """Haskell: ``mkBlocksPerFile`` (Types.hs:49-55): ``0`` is an ``error``,
    here a ``ValueError``.
    """
    if n == 0:
        raise ValueError("BlocksPerFile must be positive")
    if not 0 < n <= 0xFFFFFFFF:
        raise ValueError(f"BlocksPerFile is a Word32, got {n}")
    return BlocksPerFile(n)


# ---------------------------------------------------------------------------
# Block validation policy (Types.hs:57-66)
# ---------------------------------------------------------------------------


class BlockValidationPolicy(enum.Enum):
    """Whether the parser checks each block with the integrity check while
    opening the DB.

    Haskell: ``data BlockValidationPolicy = NoValidation | ValidateAll``
    (Types.hs:61-66).
    """

    NO_VALIDATION = "NoValidation"
    VALIDATE_ALL = "ValidateAll"


# ---------------------------------------------------------------------------
# Incremental-read errors (CBOR.hs:181-186)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReadFailed:
    """The bytes could not be deserialised; ``error`` is the decoder's
    ``DecoderError`` (an end of input included).

    Haskell: ``ReadIncrementalErr`` constructor ``ReadFailed DecoderError``
    (CBOR.hs:181-183).
    """

    error: Exception


@dataclass(frozen=True, slots=True)
class TrailingBytes:
    """Deserialisation succeeded but bytes were left over.

    Haskell: ``ReadIncrementalErr`` constructor ``TrailingBytes ByteString``
    (CBOR.hs:184-185). ``withStreamIncrementalOffsets``, which the
    VolatileDB parser uses, never produces it (it reads the next block from
    the leftover bytes instead).
    """

    trailing: bytes


type ReadIncrementalErr = ReadFailed | TrailingBytes
"""Haskell: ``data ReadIncrementalErr`` (CBOR.hs:181-186)."""


# ---------------------------------------------------------------------------
# Parse error (Types.hs:68-90)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BlockReadErr:
    """A block could not be parsed (Types.hs:78-79)."""

    error: ReadIncrementalErr


@dataclass(frozen=True, slots=True)
class BlockCorruptedErr:
    """A block failed the integrity check (Types.hs:80-82)."""

    hash: bytes


@dataclass(frozen=True, slots=True)
class DuplicatedBlock:
    """A block with this hash occurred twice: first in ``first_file``, again
    in ``second_file`` (the two can be the same file) (Types.hs:83-87).
    """

    hash: bytes
    first_file: FsPath
    second_file: FsPath


type ParseError = BlockReadErr | BlockCorruptedErr | DuplicatedBlock
"""Why opening the DB truncated a file. Recovered from, never raised.

Haskell: ``data ParseError blk`` (Types.hs:72-90). Not the
``UnexpectedFailure`` constructor of the same name
(:class:`vibe.cardano.storage.volatile_db.api.ParseError`), which a read
raises.
"""


# ---------------------------------------------------------------------------
# Tracing (Types.hs:92-102)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DBAlreadyClosed:
    """``close_db`` on a DB that was already closed (Types.hs:97)."""


@dataclass(frozen=True, slots=True)
class BlockAlreadyHere:
    """``put_block`` of a block that is already stored (Types.hs:98)."""

    hash: bytes


@dataclass(frozen=True, slots=True)
class Truncate:
    """Opening the DB truncated ``path`` to ``offset`` because of ``error``
    (Types.hs:99).
    """

    error: ParseError
    path: FsPath
    offset: int


@dataclass(frozen=True, slots=True)
class InvalidFileNames:
    """Files in the DB directory whose names have no file id (Types.hs:100)."""

    paths: tuple[FsPath, ...]


@dataclass(frozen=True, slots=True)
class DBClosed:
    """The DB was closed (Types.hs:101)."""


type TraceEvent = DBAlreadyClosed | BlockAlreadyHere | Truncate | InvalidFileNames | DBClosed
"""Haskell: ``data TraceEvent blk`` (Types.hs:96-102)."""


# ---------------------------------------------------------------------------
# Internal indices (Types.hs:104-134)
# ---------------------------------------------------------------------------

type FileId = int
"""The number in a file name: ``blocks-42.dat`` has file id 42.

Haskell: ``type FileId = Int`` (Types.hs:108-110).
"""

type BlockSize = int
"""A block's size in bytes, a ``Word32``. Haskell: ``newtype BlockSize``
(Types.hs:119-120)."""

type BlockOffset = int
"""Where a block starts in its file, a ``Word64``. Haskell: ``newtype
BlockOffset`` (Types.hs:122-124)."""


@dataclass(frozen=True, slots=True)
class InternalBlockInfo:
    """Everything the DB keeps in memory for one block: where it is and its
    :class:`~vibe.cardano.storage.volatile_db.api.BlockInfo`. No block bytes.

    Haskell: ``data InternalBlockInfo blk`` (Types.hs:126-134).

    Attributes:
        file: The file holding the block (``ibiFile``); one shared
            :class:`~vibe.cardano.storage.fs.api.FsPath` per file.
        block_offset: The block's offset in that file (``ibiBlockOffset``).
        block_size: The block's size in bytes (``ibiBlockSize``).
        block_info: The block's seven fields (``ibiBlockInfo``).
        nested_ctxt: What the header decoder needs to know about the block
            (``ibiNestedCtxt``, the ``SomeSecond (NestedCtxt Header) blk``).
    """

    file: FsPath
    block_offset: BlockOffset
    block_size: BlockSize
    block_info: BlockInfo
    nested_ctxt: object


type ReverseIndex = dict[bytes, InternalBlockInfo]
"""Header hash to :class:`InternalBlockInfo`.

Haskell: ``type ReverseIndex blk = Map (HeaderHash blk) (InternalBlockInfo
blk)`` (Types.hs:112-113).
"""

type SuccessorsIndex = dict[ChainHash, frozenset[bytes]]
"""Predecessor to the hashes of its stored successors.

Haskell: ``type SuccessorsIndex blk = Map (ChainHash blk) (Set (HeaderHash
blk))`` (Types.hs:115-117).
"""


# ---------------------------------------------------------------------------
# The block codec (Impl.hs:191-198)
# ---------------------------------------------------------------------------


class VolatileDbCodec[Blk, Hdr](Protocol):
    """The block serialisation and header accessors the VolatileDB needs,
    passed as a value (Haskell selects them as class instances by ``blk``
    and ``CodecConfig blk``).

    Haskell: ``VolatileDbSerialiseConstraints`` (Impl.hs:191-198):
    ``EncodeDisk blk blk``, ``DecodeDisk blk``, ``DecodeDiskDep (NestedCtxt
    Header) blk``, ``HasNestedContent Header blk`` and ``HasBinaryBlockInfo
    blk``; plus ``GetPrevHash blk`` and ``HasHeader blk`` from ``openDB``'s
    context (Impl.hs:200-208), which ``extractBlockInfo`` reads
    (Impl/Parser.hs:113-128).
    """

    def encode_disk(self, blk: Blk) -> bytes:
        """The bytes appended to the file (``encodeDisk``)."""
        ...

    def decode_disk(self, raw: bytes) -> Blk:
        """Decode exactly one block (``decodeDisk``). Raises a
        :class:`~vibe.cardano.binary.decoding.DecoderError`;
        ``DecoderErrorLeftover`` for trailing bytes.
        """
        ...

    def decode_disk_dep(self, ctxt: object, raw_header: bytes) -> Hdr:
        """Decode a header sliced out of a block (``decodeDiskDep``), with the
        errors of :meth:`decode_disk`.
        """
        ...

    def get_nested_ctxt(self, blk: Blk) -> object:
        """``case unnest (getHeader blk) of DepPair ctxt _ -> SomeSecond ctxt``
        (Impl.hs:427-428, Impl/Parser.hs:98-99).
        """
        ...

    def get_binary_block_info(self, blk: Blk) -> tuple[int, int]:
        """``(header_offset, header_size)`` of the header in the disk bytes
        (``getBinaryBlockInfo``; the tuple shape of
        :func:`vibe.cardano.serialization.cardano_block.binary_block_info`).
        """
        ...

    def block_hash(self, blk: Blk) -> bytes:
        """``blockHash`` (``HasHeader``)."""
        ...

    def block_slot(self, blk: Blk) -> int:
        """``blockSlot`` (``HasHeader``)."""
        ...

    def block_no(self, blk: Blk) -> int:
        """``blockNo`` (``HasHeader``)."""
        ...

    def block_prev_hash(self, blk: Blk) -> ChainHash:
        """``blockPrevHash`` (``GetPrevHash``)."""
        ...

    def block_to_is_ebb(self, blk: Blk) -> bool:
        """``blockToIsEBB``: true for a Byron epoch boundary block."""
        ...
