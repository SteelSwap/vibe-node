"""TEMPORARY ADAPTER, replaced when the serialization system's M7.1.7
(cardano-envelope-codecs) lands: the Cardano block codec the ImmutableDB uses
until ``decode_disk_block`` and ``binary_block_info``
(:mod:`vibe.cardano.serialization.cardano_block`) are implemented.

Everything that touches block bytes goes through the one function
:func:`decode_cardano_disk_block` (and :func:`decode_cardano_disk_header`,
its header-only half, and :func:`cbor_item_end`, which finds where a block
ends in a chunk file for validation). It reads the disk encoding ``[tag, era_block]`` with
the existing token-level CBOR reader
(:class:`~vibe.cardano.binary.decoder.VersionedDecoder`) and keeps the block's
original bytes; it finds the header's extent and reads the three header
fields the ImmutableDB needs (block number, slot, previous hash). The other
header fields and the body are skipped as CBOR terms, not decoded, so a block
the era decoder would reject still decodes here instead of raising Haskell's
``ParseError`` (recorded in ``docs/specs/gaps/storage.md``). When M7.1.7
lands, :class:`CardanoImmutableCodec` wraps
``decode_disk_block``/``encode_disk_block``/``binary_block_info`` instead and
this module's block and header records give way to ``CardanoBlock``.

Byron blocks (disk tags 0 and 1) raise ``NotImplementedError``: their header
layout and hash envelope need the Byron decoder (DEFER-LOW in the plan; the
preview fixtures have none).

Haskell counterparts (``N`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs):
``decodeDiskHfcBlock`` (N:181-207), ``reconstructHfcPrefixLen`` and
``reconstructHfcNestedCtxt`` (N:209-222), ``getHfcBinaryBlockInfo``
(N:224-248), and for one era ``shelleyBinaryBlockInfo``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:329-338).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoder import decode_full, enforce_size
from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    Decoder,
    DecoderErrorDeserialiseFailure,
    DecoderErrorUnknownTag,
    TokenType,
)
from vibe.cardano.binary.term import decode_term
from vibe.cardano.network.block import GENESIS_HASH, BlockHash, ChainHash, HeaderFields
from vibe.cardano.serialization.cardano_block import RECONSTRUCT_PREFIX_LEN
from vibe.cardano.storage.immutable_db.api import BinaryBlockInfo

__all__ = [
    "CardanoDiskBlock",
    "CardanoDiskHeader",
    "CardanoImmutableCodec",
    "CardanoNestedCtxt",
    "cbor_item_end",
    "decode_cardano_disk_block",
    "decode_cardano_disk_header",
]

_ERA_OF_TAG = {
    2: "Shelley",
    3: "Allegra",
    4: "Mary",
    5: "Alonzo",
    6: "Babbage",
    7: "Conway",
    8: "Dijkstra",
}
"""Disk tag -> era (N:172-180); each era's blocks decode at its
``eraProtVerLow``."""


@dataclass(frozen=True, slots=True)
class CardanoNestedCtxt:
    """Which era a header belongs to, from the block's first two bytes.

    Haskell: the ``SomeSecond (NestedCtxt Header)`` of
    ``reconstructHfcNestedCtxt`` (N:211-222).
    """

    disk_tag: int
    block_size: int


@dataclass(frozen=True, slots=True)
class CardanoDiskHeader:
    """A Shelley-based header: its original bytes and the fields the
    ImmutableDB needs. Satisfies :class:`~.api.HeaderWithEBB`.
    """

    disk_tag: int
    raw: bytes
    slot: int
    block_no: int
    hash: bytes
    prev_hash: ChainHash

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=self.hash)

    def header_is_ebb(self) -> int | None:
        """Shelley-based blocks are never EBBs."""
        return None


@dataclass(frozen=True, slots=True)
class CardanoDiskBlock:
    """A block in its disk encoding, with its header located. Satisfies
    :class:`~.api.GetHeader`.

    Attributes:
        raw: The disk encoding, kept byte for byte (``encodeDisk``).
        header: The decoded header.
        header_offset: Where ``header.raw`` starts in ``raw``.
    """

    raw: bytes
    header: CardanoDiskHeader
    header_offset: int

    def get_header(self) -> CardanoDiskHeader:
        return self.header

    def get_header_fields(self) -> HeaderFields:
        return self.header.get_header_fields()


def _skip(d: Decoder) -> None:
    decode_term(d, build=False)  # type: ignore[arg-type]


def _decode_header(d: Decoder, disk_tag: int, data: bytes) -> CardanoDiskHeader:
    """``[header_body, signature]`` from the reader's position: block number,
    slot and previous hash are the first three fields of the body in every
    Shelley-based era; the rest is skipped.
    """
    start = d.offset()
    enforce_size(d, "Header", 2)
    n_body = d.decode_list_len()
    block_no = d.decode_word64()
    slot = d.decode_word64()
    prev: ChainHash
    if d.peek_token_type() is TokenType.NULL:
        d.decode_null()
        prev = GENESIS_HASH
    else:
        prev = BlockHash(d.decode_bytes())
    for _ in range(n_body - 3):
        _skip(d)
    _skip(d)  # the KES signature
    raw = data[start : d.offset()]
    return CardanoDiskHeader(
        disk_tag, raw, slot, block_no, hashlib.blake2b(raw, digest_size=32).digest(), prev
    )


def _tag(d: Decoder) -> int:
    tag = d.decode_word()
    if tag in (0, 1):
        raise NotImplementedError("Byron disk blocks need the Byron decoder (M7.1.7)")
    if tag not in _ERA_OF_TAG:
        raise DecoderErrorUnknownTag("CardanoBlock", tag)
    return tag


def decode_cardano_disk_block(raw: bytes) -> CardanoDiskBlock:
    """THE adapter: decode the disk encoding of a Shelley-based block far
    enough for the ImmutableDB. Raises the decoder's ``DecoderError``\\ s
    (``DecoderErrorLeftover`` for trailing bytes) and ``NotImplementedError``
    for Byron.

    Haskell: ``decodeDiskHfcBlock`` (N:181-207) for the envelope;
    ``getHfcBinaryBlockInfo`` (N:224-248) for the header's position: the era
    block's header starts after the 2-byte ``[tag,`` envelope and the era
    block's own list head.
    """

    def block(d: Decoder) -> CardanoDiskBlock:
        enforce_size(d, "CardanoBlock", 2)
        tag = _tag(d)
        n_items = d.decode_list_len()
        header_offset = d.offset()
        header = _decode_header(d, tag, raw)
        for _ in range(n_items - 1):
            _skip(d)
        return CardanoDiskBlock(raw, header, header_offset)

    # Each era decodes at its own eraProtVerLow; the tag is the second byte
    # of a well-formed envelope (an ill-formed one fails in ``block``).
    era = _ERA_OF_TAG.get(raw[1] if len(raw) > 1 else -1, "Conway")
    return decode_full(ERA_PROT_VER_LOW[era], "CardanoBlock", block, raw)


def decode_cardano_disk_header(ctxt: CardanoNestedCtxt, raw_header: bytes) -> CardanoDiskHeader:
    """Decode a header sliced out of a block (the header half of the adapter).

    Haskell: ``decodeDiskDep`` for ``NestedCtxt Header`` of a Shelley-based
    era (via the ``CardanoBlock`` HFC instance).
    """
    if ctxt.disk_tag in (0, 1):
        raise NotImplementedError("Byron headers need the Byron decoder (M7.1.7)")
    version = ERA_PROT_VER_LOW[_ERA_OF_TAG[ctxt.disk_tag]]
    return decode_full(
        version,
        "Header",
        lambda d: _decode_header(d, ctxt.disk_tag, raw_header),
        raw_header,
    )


def _ill_formed(offset: int, message: str) -> DecoderErrorDeserialiseFailure:
    return DecoderErrorDeserialiseFailure("CardanoBlock", offset, message)


def cbor_item_end(buf: bytes | bytearray | memoryview | Any, offset: int) -> int:
    """The offset just past the well-formed CBOR data item that starts at
    ``offset`` of ``buf`` (anything indexable by position and slice, such as
    ``bytes`` or an ``mmap``). Raises ``DecoderErrorDeserialiseFailure`` if
    the item is cut short by the end of ``buf`` ("end of input") or is not
    well-formed (RFC 8949 §3: reserved additional information 28-30, an
    indefinite length on a major type that has none, a break outside an
    indefinite-length item or right after a tag, a chunk of an
    indefinite-length string that is not a definite string of the same major
    type, or a one-byte simple value below 32).

    No values are built: the walk only reads the item heads, iteratively, so
    a deeply nested block cannot exhaust the Python stack.

    Haskell: the extent cborg's incremental decoder consumes for one block
    (``CBOR.R.deserialiseIncremental`` returning ``Done`` with the consumed
    size, ``withStreamIncrementalOffsets``,
    vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/CBOR.hs:276-306).
    The era decoder then runs on exactly those bytes
    (:func:`decode_cardano_disk_block`). Haskell decodes the structure in the
    same pass, so a malformed block fails there; here it fails in either of
    the two steps, and in both cases at the offset where the block starts,
    which is all validation uses.
    """
    end = len(buf)
    pos = offset
    # The enclosing containers: (items left or -1 if indefinite, the major
    # type of an indefinite-length string or -1).
    stack: list[tuple[int, int]] = []
    left, string_major = 1, -1
    after_tag = False
    while True:
        if left == 0:
            if not stack:
                return pos
            left, string_major = stack.pop()
            continue
        if pos >= end:
            raise _ill_formed(pos, "end of input")
        ib = buf[pos]
        pos += 1
        if ib == 0xFF:
            if left != -1 or after_tag:
                raise _ill_formed(pos - 1, "unexpected break")
            left, string_major = stack.pop()
            continue
        major, ai = ib >> 5, ib & 0x1F
        if string_major >= 0 and (major != string_major or ai == 31):
            raise _ill_formed(pos - 1, "invalid chunk in an indefinite-length string")
        if ai < 24:
            arg = ai
        elif ai < 28:
            n = 1 << (ai - 24)
            if pos + n > end:
                raise _ill_formed(pos, "end of input")
            arg = int.from_bytes(buf[pos : pos + n])
            pos += n
        elif ai == 31:
            if major not in (2, 3, 4, 5):
                raise _ill_formed(pos - 1, "indefinite length not allowed")
            if left > 0:
                left -= 1
            after_tag = False
            stack.append((left, string_major))
            left, string_major = -1, (major if major in (2, 3) else -1)
            continue
        else:
            raise _ill_formed(pos - 1, f"reserved additional information {ai}")
        if major == 6:
            # A tag: the tagged item follows and fills the same slot.
            after_tag = True
            continue
        after_tag = False
        if left > 0:
            left -= 1
        if major in (2, 3):
            if pos + arg > end:
                raise _ill_formed(pos, "end of input")
            pos += arg
        elif major in (4, 5) and arg:
            stack.append((left, string_major))
            left, string_major = (arg if major == 4 else 2 * arg), -1
        elif major == 7 and ai == 24 and arg < 32:
            raise _ill_formed(pos - 2, f"invalid simple value {arg}")


class CardanoImmutableCodec:
    """The :class:`~.impl.ImmutableDbCodec` of Cardano blocks, over the
    adapter above.
    """

    def encode_disk(self, blk: CardanoDiskBlock) -> bytes:
        """The original bytes (``encodeDiskHfcBlock``, N:159-180, re-emits them)."""
        return blk.raw

    def get_binary_block_info(self, blk: CardanoDiskBlock) -> BinaryBlockInfo:
        """Haskell: ``getHfcBinaryBlockInfo`` (N:224-248)."""
        return BinaryBlockInfo(blk.header_offset, len(blk.header.raw))

    def decode_disk(self, raw: bytes) -> CardanoDiskBlock:
        return decode_cardano_disk_block(raw)

    def disk_block_size(self, buf: Any, offset: int) -> int:
        """The size of the block whose disk encoding starts at ``offset`` of
        ``buf``: one CBOR data item (:func:`cbor_item_end`).
        """
        return cbor_item_end(buf, offset) - offset

    def block_prev_hash(self, blk: CardanoDiskBlock) -> ChainHash:
        """Haskell: ``blockPrevHash`` (Block/Abstract.hs:153-154)."""
        return blk.header.prev_hash

    def reconstruct_prefix_len(self) -> int:
        """Haskell: ``reconstructHfcPrefixLen _ = PrefixLen 2`` (N:209)."""
        return RECONSTRUCT_PREFIX_LEN

    def reconstruct_nested_ctxt(self, prefix: bytes, block_size: int) -> CardanoNestedCtxt:
        """The era from the tag byte, ``prefix[1]``. Raises ``ValueError`` for an
        unknown tag (Haskell's ``error "CardanoBlock: invalid prefix"``).

        Haskell: ``reconstructHfcNestedCtxt`` (N:211-222).
        """
        tag = prefix[1]
        if tag > 8:
            raise ValueError(f"CardanoBlock: invalid prefix {prefix.hex()}")
        return CardanoNestedCtxt(tag, block_size)

    def decode_disk_dep(self, ctxt: object, raw_header: bytes) -> CardanoDiskHeader:
        assert isinstance(ctxt, CardanoNestedCtxt)
        return decode_cardano_disk_header(ctxt, raw_header)
