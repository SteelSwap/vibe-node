"""Parsing a chunk file during validation: decode every block, check it
against the CRC its secondary entry expects (or its integrity, when there is
no CRC or it differs), and check that the blocks' hashes line up.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Parser``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/Parser.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Parser.hs``), and the
part of ``Ouroboros.Consensus.Util.CBOR.withStreamIncrementalOffsets``
(``Util/CBOR.hs:245-310``) it runs on: the file is split into blocks by the
codec's incremental decoder, and a failure is reported at the offset where
the failing block starts.

Haskell streams the file through the decoder in 32 KiB reads. Here the file
is ``mmap``\\ ped read-only on the real file system (read into bytes on any
other ``HasFS``), so only the block being decoded is copied onto the heap;
the mapping is closed before :func:`parse_chunk_file` returns, so the caller
can truncate the file.
"""

from __future__ import annotations

import mmap
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.network.block import BlockHash, ChainHash, Point
from vibe.cardano.storage.fs.api import FsPath, HasFS, ReadMode, h_get_all, with_file
from vibe.cardano.storage.fs.io import HandleOS
from vibe.cardano.storage.immutable_db.secondary import Entry
from vibe.cardano.storage.immutable_db.types import (
    EBB,
    Block,
    ChunkErrCorrupt,
    ChunkErrHashMismatch,
    ChunkErrRead,
    ChunkFileError,
)

__all__ = ["BlockSummary", "ParsedChunk", "parse_chunk_file"]


@dataclass(frozen=True, slots=True)
class BlockSummary:
    """What the parser keeps of a block: its secondary entry (as validation
    would write it), its block number and its slot. The block itself is not
    kept.

    Haskell: ``BlockSummary{summaryEntry, summaryBlockNo, summarySlotNo}``
    (Parser.hs:38-47).
    """

    entry: Entry
    block_no: int
    slot_no: int


type ParsedChunk = tuple[list[tuple[BlockSummary, ChainHash]], tuple[ChunkFileError, int] | None]
"""The valid blocks, each with its previous hash, and, if parsing stopped
early, why and the offset where the last valid block ends (truncating the
file there removes everything after it).

Haskell: the stream ``Stream (Of (BlockSummary blk, ChainHash blk)) m (Maybe
(ChunkFileError blk, Word64))`` of ``parseChunkFile`` (Parser.hs:88-93),
collected by ``validateChunk``'s ``S.toList`` (Validation.hs:410-418)."""


def _open_chunk_file[H](has_fs: HasFS[H], path: FsPath) -> bytes | mmap.mmap:
    """The whole file: a read-only ``mmap`` (no descriptor kept) on the real
    file system, else its bytes. Same approach as the index cache's
    ``_map_file`` (technology decision A4).
    """
    with with_file(has_fs, path, ReadMode()) as h:
        size = has_fs.h_get_size(h)
        raw = h.handle_raw
        if isinstance(raw, HandleOS) and size > 0:
            with raw.lock:
                return mmap.mmap(raw.open_fd("mmap"), size, access=mmap.ACCESS_READ, trackfd=False)
        return h_get_all(has_fs, h)


def parse_chunk_file[H](
    codec: Any,
    has_fs: HasFS[H],
    check_integrity: Callable[[Any], bool],
    path: FsPath,
    expected_checksums: Sequence[int],
) -> ParsedChunk:
    """Parse the chunk file at ``path``.

    * Each block is framed and decoded by ``codec``
      (:meth:`~.impl.ImmutableDbCodec.disk_block_size`, then
      :meth:`~.impl.ImmutableDbCodec.decode_disk`). A failure stops parsing
      with ``ChunkErrRead`` at the start of that block.
    * The ``i``-th block's CRC-32 is compared with ``expected_checksums[i]``
      (from the secondary index). If it matches, the block is good. If it
      differs, or there is no ``i``-th checksum, ``check_integrity`` decides;
      ``False`` stops parsing with ``ChunkErrCorrupt`` at the start of the
      block. Either way the next block is compared with the next checksum.
    * Every block after the first must have the previous block's hash as its
      previous hash, else parsing stops with ``ChunkErrHashMismatch`` at the
      start of that block.

    The CRC is checked before the hashes, as in Haskell's stream
    (``checkIfHashesLineUp . checkEntries``).

    Haskell: ``parseChunkFile`` (Parser.hs:75-210): ``checkEntries``
    (Parser.hs:123-159), ``entryForBlockAndInfo`` (Parser.hs:161-186),
    ``checkIfHashesLineUp`` (Parser.hs:188-210), over
    ``withStreamIncrementalOffsets`` (Util/CBOR.hs:245-310), which stops
    without an error at the end of the file and reports nothing for an empty
    file.
    """
    buf = _open_chunk_file(has_fs, path)
    try:
        return _parse(codec, check_integrity, buf, expected_checksums)
    finally:
        if isinstance(buf, mmap.mmap):
            buf.close()


def _parse(
    codec: Any,
    check_integrity: Callable[[Any], bool],
    buf: bytes | mmap.mmap,
    expected_checksums: Sequence[int],
) -> ParsedChunk:
    size = len(buf)
    out: list[tuple[BlockSummary, ChainHash]] = []
    offset = 0
    expected_i = 0
    prev_block_hash: bytes | None = None
    while offset < size:
        # withStreamIncrementalOffsets (Util/CBOR.hs:276-306): decode the next
        # block; a failure is reported at the offset where it starts.
        try:
            block_size = codec.disk_block_size(buf, offset)
            raw = buf[offset : offset + block_size]
            blk = codec.decode_disk(raw)
        except DecoderError as e:
            return out, (ChunkErrRead(e), offset)
        crc = zlib.crc32(raw)
        header = blk.get_header()
        fields = header.get_header_fields()
        # checkEntries (Parser.hs:145-157).
        if expected_i < len(expected_checksums) and expected_checksums[expected_i] == crc:
            expected_i += 1
        elif check_integrity(blk):
            expected_i += 1
        else:
            return out, (ChunkErrCorrupt(Point(fields.slot, fields.hash)), offset)
        # entryForBlockAndInfo (Parser.hs:161-186).
        prev_hash: ChainHash = codec.block_prev_hash(blk)
        binfo = codec.get_binary_block_info(blk)
        epoch = header.header_is_ebb()
        entry = Entry(
            block_offset=offset,
            header_offset=binfo.header_offset,
            header_size=binfo.header_size,
            checksum=crc,
            header_hash=fields.hash,
            block_or_ebb=EBB(epoch) if epoch is not None else Block(fields.slot),
        )
        # checkIfHashesLineUp (Parser.hs:197-210).
        if prev_block_hash is not None and prev_hash != BlockHash(prev_block_hash):
            return out, (ChunkErrHashMismatch(prev_block_hash, prev_hash), offset)
        out.append((BlockSummary(entry, fields.block_no, fields.slot), prev_hash))
        prev_block_hash = fields.hash
        offset += block_size
    return out, None
