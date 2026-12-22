"""A synthetic block for the ImmutableDB tests that do not need Cardano
blocks: the model test and the cache tests.

Port of the parts of ``Test.Ouroboros.Storage.TestBlock`` (vendor/
ouroboros-consensus/ouroboros-consensus/src/unstable-consensus-testlib/Test/
Ouroboros/Storage/TestBlock.hs) the ImmutableDB uses: a header with slot,
block number, hash, previous hash and EBB flag, a body, a disk encoding with
the header at a fixed offset, a two-byte nested-context prefix and an
integrity check (``testBlockIsValid``).

Disk layout (all big-endian)::

    b"TB" | ebb_epoch_plus_one:Q | slot:Q | block_no:Q | hash:32 | valid:B
          | has_prev:B | prev_hash:32                                       <- header
          | body_len:H | body
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoding import DecoderErrorCustom, DecoderErrorLeftover
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import GENESIS_HASH, BlockHash, ChainHash, HeaderFields
from vibe.cardano.storage.immutable_db.api import (
    BinaryBlockInfo,
    BlockComponent,
    Tip,
    tuple_component,
)

MAGIC = b"TB"
_HEADER = struct.Struct(">QQQ32sBB32s")
HEADER_OFFSET = len(MAGIC)
HEADER_SIZE = _HEADER.size
_BODY_LEN = struct.Struct(">H")


@dataclass(frozen=True, slots=True)
class SynHeader:
    slot: int
    block_no: int
    hash: bytes
    ebb_epoch: int | None
    valid: bool = True
    prev_hash: ChainHash = GENESIS_HASH

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(self.slot, self.block_no, self.hash)

    def header_is_ebb(self) -> int | None:
        return self.ebb_epoch


@dataclass(frozen=True, slots=True)
class SynBlock:
    header: SynHeader
    body: bytes = b""

    def get_header(self) -> SynHeader:
        return self.header

    def get_header_fields(self) -> HeaderFields:
        return self.header.get_header_fields()


def mk_block(
    slot: int,
    block_no: int,
    *,
    ebb_epoch: int | None = None,
    body: bytes = b"",
    salt: int = 0,
    prev_hash: ChainHash = GENESIS_HASH,
) -> SynBlock:
    """A block whose hash is derived from its fields (and ``salt``, to make
    distinct blocks with the same fields).
    """
    h = hashlib.blake2b(
        struct.pack(">QQqQ", slot, block_no, -1 if ebb_epoch is None else ebb_epoch, salt) + body,
        digest_size=32,
    ).digest()
    return SynBlock(SynHeader(slot, block_no, h, ebb_epoch, prev_hash=prev_hash), body)


def encode_header(h: SynHeader) -> bytes:
    epoch = 0 if h.ebb_epoch is None else h.ebb_epoch + 1
    prev = h.prev_hash
    has_prev, prev_bytes = (1, prev.hash) if isinstance(prev, BlockHash) else (0, bytes(32))
    return _HEADER.pack(
        epoch, h.slot, h.block_no, h.hash, 1 if h.valid else 0, has_prev, prev_bytes
    )


def decode_header(raw: bytes) -> SynHeader:
    if len(raw) < HEADER_SIZE:
        raise DecoderErrorCustom("SynHeader", "short header")
    if len(raw) > HEADER_SIZE:
        raise DecoderErrorLeftover("SynHeader", raw[HEADER_SIZE:])
    epoch, slot, block_no, h, valid, has_prev, prev = _HEADER.unpack(raw)
    # Canonical: every encoding decodes to a different header, so a changed
    # byte never decodes to the block it was (as a changed byte of
    # Haskell's TestBlock breaks its hashes).
    if valid > 1 or has_prev > 1 or (not has_prev and prev != bytes(32)):
        raise DecoderErrorCustom("SynHeader", "non-canonical header")
    prev_hash: ChainHash = BlockHash(prev) if has_prev else GENESIS_HASH
    return SynHeader(slot, block_no, h, None if epoch == 0 else epoch - 1, valid == 1, prev_hash)


class SynCodec:
    """An :class:`~vibe.cardano.storage.immutable_db.impl.ImmutableDbCodec`
    of :class:`SynBlock`.
    """

    def encode_disk(self, blk: SynBlock) -> bytes:
        return MAGIC + encode_header(blk.header) + _BODY_LEN.pack(len(blk.body)) + blk.body

    def get_binary_block_info(self, blk: SynBlock) -> BinaryBlockInfo:
        return BinaryBlockInfo(HEADER_OFFSET, HEADER_SIZE)

    def decode_disk(self, raw: bytes) -> SynBlock:
        if raw[:2] != MAGIC:
            raise DecoderErrorCustom("SynBlock", "bad magic")
        header = decode_header(raw[2 : 2 + HEADER_SIZE])
        at = 2 + HEADER_SIZE
        (n,) = _BODY_LEN.unpack_from(raw, at)
        at += _BODY_LEN.size
        body = raw[at : at + n]
        if len(raw) > at + n:
            raise DecoderErrorLeftover("SynBlock", raw[at + n :])
        return SynBlock(header, body)

    def reconstruct_prefix_len(self) -> int:
        return 2

    def reconstruct_nested_ctxt(self, prefix: bytes, block_size: int) -> tuple[bytes, int]:
        return prefix, block_size

    def decode_disk_dep(self, ctxt: object, raw_header: bytes) -> SynHeader:
        return decode_header(raw_header)

    def disk_block_size(self, buf: Any, offset: int) -> int:
        """Magic, header, body length and body; ``DecoderError`` if cut short."""
        fixed = 2 + HEADER_SIZE + _BODY_LEN.size
        if offset + fixed > len(buf):
            raise DecoderErrorCustom("SynBlock", "end of input")
        if buf[offset : offset + 2] != MAGIC:
            raise DecoderErrorCustom("SynBlock", "bad magic")
        (n,) = _BODY_LEN.unpack(buf[offset + fixed - _BODY_LEN.size : offset + fixed])
        if offset + fixed + n > len(buf):
            raise DecoderErrorCustom("SynBlock", "end of input")
        return fixed + n

    def block_prev_hash(self, blk: SynBlock) -> ChainHash:
        return blk.header.prev_hash


def is_valid(blk: SynBlock) -> bool:
    """``testBlockIsValid``: the flag in the header."""
    return blk.header.valid


def point(blk: SynBlock) -> RealPoint:
    return RealPoint(blk.header.slot, blk.header.hash)


def block_tip(blk: SynBlock) -> Tip:
    h = blk.header
    return Tip(h.slot, h.ebb_epoch is not None, h.block_no, h.hash)


ALL_COMPONENTS = tuple_component(
    BlockComponent.GET_VERIFIED_BLOCK,
    BlockComponent.GET_BLOCK,
    BlockComponent.GET_RAW_BLOCK,
    BlockComponent.GET_HEADER,
    BlockComponent.GET_RAW_HEADER,
    BlockComponent.GET_HASH,
    BlockComponent.GET_SLOT,
    BlockComponent.GET_IS_EBB,
    BlockComponent.GET_BLOCK_SIZE,
    BlockComponent.GET_HEADER_SIZE,
    BlockComponent.GET_NESTED_CTXT,
)
"""Haskell: ``allComponents`` (StateMachine.hs)."""


def all_components(blk: SynBlock) -> tuple[Any, ...]:
    """What ``ALL_COMPONENTS`` must return for ``blk``: the model's
    ``extractBlockComponent`` (Model.hs:543-559).
    """
    raw = SynCodec().encode_disk(blk)
    h = blk.header
    return (
        blk,
        blk,
        raw,
        h,
        encode_header(h),
        h.hash,
        h.slot,
        h.ebb_epoch is not None,
        len(raw),
        len(encode_header(h)),
        (raw[:2], len(raw)),
    )
