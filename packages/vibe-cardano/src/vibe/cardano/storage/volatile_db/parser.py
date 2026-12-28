"""Parsing a ``blocks-N.dat`` file when the VolatileDB opens.

Mirrors ``Ouroboros.Consensus.Storage.VolatileDB.Impl.Parser``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/VolatileDB/Impl/Parser.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Parser.hs``) and the
incremental reader it runs on, ``withStreamIncrementalOffsets``
(.../Ouroboros/Consensus/Util/CBOR.hs:233-313, cited as ``CBOR.hs``).

A file is a plain concatenation of CBOR-encoded blocks with no header,
index or checksum. The parser reads it front to back in chunks of
``defaultChunkSize`` bytes, decodes one block at a time and stops at the
first block that fails to decode (a torn last block included) or, under
``ValidateAll``, fails the integrity check. It returns what it accepted and
the offset to truncate the file to. Only one block's bytes (plus one read
chunk) are in memory at any time, and none survive the parse.

Decoding is split in two steps where Haskell's ``decodeDisk`` does one: the
token reader finds the extent of the next well-formed CBOR data item
(RFC 8949, :meth:`vibe.cardano.binary.reader.CborReader.skip_well_formed`),
then the codec's ``decode_disk`` decodes exactly those bytes with Haskell's
decoder. A block Haskell's decoder refuses fails in one of the two steps, at
the block's offset, so the truncation point is the same. The framing applies
none of cborg ``decodeTerm``'s rules: ``decodeTerm`` refuses a Plutus bignum
over a chunked byte string that the era decoder reads (VNODE-763).
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from dataclasses import dataclass

from vibe.cardano.binary.decoding import DecoderError, DecoderErrorDeserialiseFailure
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.storage.fs.api import FsPath, Handle, HasFS, ReadMode, with_file
from vibe.cardano.storage.volatile_db.api import BlockInfo
from vibe.cardano.storage.volatile_db.types import (
    BlockCorruptedErr,
    BlockOffset,
    BlockReadErr,
    BlockSize,
    BlockValidationPolicy,
    ParseError,
    ReadFailed,
    ReadIncrementalErr,
    VolatileDbCodec,
)

__all__ = [
    "DEFAULT_CHUNK_SIZE",
    "ParsedBlockInfo",
    "extract_block_info",
    "parse_block_file",
    "with_stream_incremental_offsets",
]

DEFAULT_CHUNK_SIZE = 32 * 1024 - 16
"""Bytes per read: bytestring's ``defaultChunkSize`` (32 KiB minus the
16-byte heap-object overhead on 64-bit GHC), used by CBOR.hs:283."""

_END_OF_INPUT = "end of input"


@dataclass(frozen=True, slots=True)
class ParsedBlockInfo:
    """What the parser returns for one block: no block bytes.

    Haskell: ``data ParsedBlockInfo blk`` (Parser.hs:34-46), whose strict
    fields exist so that the block itself is not retained.
    """

    block_offset: BlockOffset
    block_size: BlockSize
    block_info: BlockInfo
    nested_ctxt: object


def extract_block_info[Blk](codec: VolatileDbCodec[Blk, object], blk: Blk) -> BlockInfo:
    """The seven :class:`~vibe.cardano.storage.volatile_db.api.BlockInfo`
    fields of ``blk``.

    Haskell: ``extractBlockInfo`` (Parser.hs:113-128).
    """
    header_offset, header_size = codec.get_binary_block_info(blk)
    return BlockInfo(
        hash=codec.block_hash(blk),
        slot_no=codec.block_slot(blk),
        block_no=codec.block_no(blk),
        prev_hash=codec.block_prev_hash(blk),
        is_ebb=codec.block_to_is_ebb(blk),
        header_offset=header_offset,
        header_size=header_size,
    )


type _Stream[A] = Generator[tuple[int, int, A], None, tuple[ReadIncrementalErr, int] | None]


def _stream_items[H, A](
    has_fs: HasFS[H], h: Handle[H], decode: Callable[[bytes], A], file_size: int
) -> _Stream[A]:
    """Yield ``(offset, size, value)`` for each data item; return the error
    and the offset of the item that failed, or ``None`` at the end of the file.

    Haskell: the ``go`` loop of ``withStreamIncrementalOffsets``
    (CBOR.hs:252-308).
    """
    if file_size == 0:
        # An empty file gives "end of input" at once (CBOR.hs:255-258).
        return None
    buf = b""
    pos = 0
    offset = 0
    while True:
        # CBOR.R.Partial: feed unconsumed bytes, then more of the file.
        while True:
            r = CborReader(buf, pos)
            try:
                r.skip_well_formed()
            except DecoderErrorDeserialiseFailure as e:
                if e.message == _END_OF_INPUT:
                    chunk = has_fs.h_get_some(h, DEFAULT_CHUNK_SIZE)
                    if chunk:
                        buf = buf[pos:] + chunk
                        pos = 0
                        continue
                # CBOR.R.Fail (CBOR.hs:306): ReadFailed at the item's offset.
                return ReadFailed(DecoderErrorDeserialiseFailure("", e.offset, e.message)), offset
            break
        end = r.offset()
        size = end - pos
        try:
            value = decode(buf[pos:end])
        except DecoderError as e:
            # ``mkA aBytes`` failed (CBOR.hs:297-299).
            return ReadFailed(e), offset
        yield offset, size, value
        offset += size
        pos = end
        if pos == len(buf) and offset == file_size:
            # No leftover and at the end of the file: stop (CBOR.hs:302-305).
            return None


def with_stream_incremental_offsets[H, A, R](
    has_fs: HasFS[H],
    decode: Callable[[bytes], A],
    fp: FsPath,
    k: Callable[[_Stream[A]], R],
) -> R:
    """Open ``fp`` read-only and pass ``k`` the stream of its items: a
    generator of ``(offset, size, value)`` whose return value is the error
    and offset that stopped it, or ``None`` at a clean end of file.

    Haskell: ``withStreamIncrementalOffsets`` (CBOR.hs:245-308).
    """
    with with_file(has_fs, fp, ReadMode()) as h:
        return k(_stream_items(has_fs, h, decode, has_fs.h_get_size(h)))


def parse_block_file[H, Blk](
    codec: VolatileDbCodec[Blk, object],
    has_fs: HasFS[H],
    is_not_corrupt: Callable[[Blk], bool],
    validation_policy: BlockValidationPolicy,
    fs_path: FsPath,
) -> tuple[list[ParsedBlockInfo], tuple[ParseError, BlockOffset] | None]:
    """The blocks of ``fs_path`` up to the first one that fails to decode or,
    under ``ValidateAll``, fails ``is_not_corrupt``; and that failure with the
    offset to truncate the file to (``None`` if the whole file parsed).

    Haskell: ``parseBlockFile`` (Parser.hs:48-107).
    """
    no_validation = validation_policy is BlockValidationPolicy.NO_VALIDATION

    def check_entries(
        stream: _Stream[Blk],
    ) -> tuple[list[ParsedBlockInfo], tuple[ParseError, BlockOffset] | None]:
        parsed: list[ParsedBlockInfo] = []
        while True:
            try:
                offset, size, blk = next(stream)
            except StopIteration as stop:
                err = stop.value
                return parsed, (None if err is None else (BlockReadErr(err[0]), err[1]))
            if no_validation or is_not_corrupt(blk):
                parsed.append(
                    ParsedBlockInfo(
                        block_offset=offset,
                        block_size=size,
                        block_info=extract_block_info(codec, blk),
                        nested_ctxt=codec.get_nested_ctxt(blk),
                    )
                )
            else:
                # The block was invalid (Parser.hs:102-107).
                return parsed, (BlockCorruptedErr(codec.block_hash(blk)), offset)

    return with_stream_incremental_offsets(has_fs, codec.decode_disk, fs_path, check_entries)
