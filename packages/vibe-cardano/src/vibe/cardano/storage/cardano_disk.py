"""TEMPORARY ADAPTER, replaced when the serialization system's M7.1.7
(cardano-envelope-codecs) lands: the Cardano disk-block decoding the
ImmutableDB and the VolatileDB share until ``decode_disk_block`` and
``binary_block_info`` (:mod:`vibe.cardano.serialization.cardano_block`) are
implemented. Each database's codec (``immutable_db.cardano_codec``,
``volatile_db.cardano_codec``) wraps it.

Everything that touches block bytes goes through :func:`decode_cardano_disk_block`
(and :func:`decode_cardano_disk_header`, its header-only half;
:func:`cbor_item_end` finds where a block ends in a file). It reads the
disk encoding ``[tag, era_block]`` with the existing token-level CBOR reader
(:class:`~vibe.cardano.binary.decoder.VersionedDecoder`) at the era's
``eraProtVerLow``, keeps the block's original bytes, finds the header's extent
and reads the three header fields storage needs (block number, slot, previous
hash). A Shelley-based block (disk tag 2 to 7) is first decoded in full by
Haskell's decoder (``decodeDiskHfcBlock``: the M7.1.7 strict codec, each era's
decoder at its ``eraProtVerLow``), so it is refused exactly when, and where,
Haskell's ``decodeDisk`` refuses it (VNODE-763: the body used to be skipped
by cborg ``decodeTerm``'s rules, which refuse a Plutus bignum over a chunked
byte string that the era decoder reads, so ``ValidateAllChunks`` truncated a
valid preview chunk). The header's other fields are skipped by
``decodeTerm``'s rules, which every Shelley-based header field satisfies.

A Byron block (disk tag 0 or 1) is decoded in full by Byron's own decoders
(:mod:`vibe.cardano.consensus.byron.serialisation`, m7.2.13a) with the Byron
epoch size, Haskell's ``CodecConfig ByronBlock``: the ``byron_epoch_slots``
argument, else the process's (:func:`register_byron_codec_config`, which the
node calls at boot with its Byron genesis's ``kEpochSlots``, m7.2.13b). With
neither, a Byron tag on a 3-item list raises ``ByronBlockNotSupported`` and
on any other item fails to decode, as the Byron decoder does.

Haskell counterparts (``N`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs):
``encodeDiskHfcBlock`` (N:159-180), ``decodeDiskHfcBlock`` (N:181-207),
``reconstructHfcPrefixLen`` and ``reconstructHfcNestedCtxt`` (N:209-222),
``getHfcBinaryBlockInfo`` (N:224-248), and for one era ``shelleyBinaryBlockInfo``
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
    Version,
)
from vibe.cardano.binary.term import decode_term
from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    UnknownBlockTag,
    era_index_of_block_tag,
    era_name,
)
from vibe.cardano.network.block import GENESIS_HASH, BlockHash, ChainHash, HeaderFields

__all__ = [
    "CardanoDiskBlock",
    "CardanoDiskHeader",
    "CardanoNestedCtxt",
    "byron_epoch_slots_of",
    "cbor_item_end",
    "decode_cardano_disk_block",
    "decode_cardano_disk_header",
    "register_byron_codec_config",
]


_byron_epoch_slots: int | None = None
"""The process's Byron epoch size (``getByronEpochSlots`` of the node's
``CodecConfig ByronBlock``), ``None`` until :func:`register_byron_codec_config`."""


def register_byron_codec_config(cfg: Any) -> None:
    """Set the Byron epoch size the adapter decodes Byron blocks with when a
    caller passes none: ``cfg`` is a
    :class:`~vibe.cardano.consensus.byron.serialisation.ByronCodecConfig`.
    Once per process, as ``register_byron_codecs`` for the HFC codecs (a
    second registration is a ``ValueError``).

    Haskell has no process state: every ``decodeDisk ccfg`` gets the Byron
    entry of ``CardanoCodecConfig`` (``decodeDiskHfcBlock``, N:181-207), built
    once at start-up by ``mkByronCodecConfig`` from the Byron genesis
    (``getByronEpochSlots = configEpochSlots cfg``,
    vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/Config.hs:72-81)
    and passed to the ImmutableDB and VolatileDB as ``immCodecConfig`` and
    ``volCodecConfig``. The node registers that one value at boot
    (``node/run.py`` ``run_node``), so every call site, the ChainDB's
    included, decodes with it (gap "Byron block decoders need the epoch
    size", docs/specs/gaps/serialization.md).
    """
    global _byron_epoch_slots
    if _byron_epoch_slots is not None:
        raise ValueError(f"a Byron epoch size is already registered ({_byron_epoch_slots})")
    _byron_epoch_slots = cfg.epoch_slots


def byron_epoch_slots_of(explicit: int | None = None) -> int | None:
    """``explicit`` if given, else the registered Byron epoch size (or ``None``)."""
    return explicit if explicit is not None else _byron_epoch_slots


def _era_name_of_tag(tag: int) -> str:
    """The era of a disk tag (Byron for 0 and 1, Dijkstra for 8), by Haskell's
    ``singleEraName``; each era's blocks decode at its ``eraProtVerLow``.
    Raises :class:`UnknownBlockTag` outside ``0..8`` (N:181-205).
    """
    index, _is_ebb = era_index_of_block_tag(tag)
    return era_name(index)


@dataclass(frozen=True, slots=True)
class CardanoNestedCtxt:
    """Which era a header belongs to, and the block's size.

    Haskell: the ``SomeSecond (NestedCtxt Header)`` of the HFC block
    (``reconstructHfcNestedCtxt``, N:211-222, from the block's first two
    bytes in the ImmutableDB; the VolatileDB takes it from the block with
    ``unnest . getHeader``).
    """

    disk_tag: int
    block_size: int


@dataclass(frozen=True, slots=True)
class CardanoDiskHeader:
    """A header: its original bytes and the fields the ImmutableDB and
    VolatileDB need. Satisfies the ImmutableDB's
    :class:`~vibe.cardano.storage.immutable_db.api.HeaderWithEBB`.

    For Byron, ``raw`` is the header's annotation (what ``encodeDiskDep``
    writes and ``byronBinaryBlockInfo`` slices), ``hash`` the wrapped header
    hash (``headerHashAnnotated``/``boundaryHeaderHashAnnotated``), ``block_no``
    the chain difficulty and ``ebb_epoch`` an EBB's epoch.
    """

    disk_tag: int
    raw: bytes
    slot: int
    block_no: int
    hash: bytes
    prev_hash: ChainHash
    ebb_epoch: int | None = None

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=self.hash)

    def header_is_ebb(self) -> int | None:
        """``headerIsEBB``: the epoch of a Byron EBB, else ``None``
        (Byron/Ledger/Block.hs:183-189; Shelley-based blocks are never EBBs).
        """
        return self.ebb_epoch


@dataclass(frozen=True, slots=True)
class CardanoDiskBlock:
    """A block in its disk encoding, with its header located. Satisfies the
    ImmutableDB's :class:`~vibe.cardano.storage.immutable_db.api.GetHeader`.

    Attributes:
        raw: The disk encoding, kept byte for byte (``encodeDisk``).
        header: The decoded header.
        header_offset: Where ``header.raw`` starts in ``raw``.
        byron_size_hint: For a Byron block, ``byronHeaderBlockSizeHint`` of
            ``getHeader blk``: the block annotation's length plus 9
            (Byron/Ledger/Block.hs:154-174), the size in the nested context
            the VolatileDB keeps for it (``unnest (getHeader blk)``);
            ``None`` for the Shelley-based eras, whose context has no size.
    """

    raw: bytes
    header: CardanoDiskHeader
    header_offset: int
    byron_size_hint: int | None = None

    def get_header(self) -> CardanoDiskHeader:
        return self.header

    def get_header_fields(self) -> HeaderFields:
        return self.header.get_header_fields()


def _skip(d: Decoder) -> None:
    """One header field, unbuilt, by cborg ``decodeTerm``'s rules.

    Only for header fields: a Shelley-based header holds words of at most 64
    bits, definite byte strings and arrays, which ``decodeTerm`` accepts. It
    is not a block-body skip: ``decodeTerm`` refuses a bignum over a chunked
    byte string, which a Plutus datum may hold (VNODE-763).
    """
    decode_term(d, build=False)  # type: ignore[arg-type]


_strict_ready = False


def _decode_like_haskell(raw: bytes) -> None:
    """Haskell's verdict on a Shelley-based block: ``decodeDiskHfcBlock`` in full.

    The envelope, then the era's own block decoder at its ``eraProtVerLow``
    (:func:`~vibe.cardano.serialization.cardano_block.decode_disk_block_strict`,
    M7.1.7), so a block is refused exactly when, and where, Haskell's
    ``decodeDisk`` refuses it, with its error. The value is not kept: the
    stores need only the bytes and the header fields.

    Raises:
        DecoderError: Haskell's decoder fails (the chunk and block-file
            parsers truncate there, as ``BlockReadErr``/``ChunkErrRead``).
        AlignedValidFlagsError: an Alonzo-family body Haskell's decoder
            throws on (``ErrorCall`` out of ``decodeDisk``), under any
            validation policy.
    """
    global _strict_ready
    from vibe.cardano.serialization import cardano_block as cb

    if not _strict_ready:
        # The ledger's era decoders (idempotent); a contract module imports
        # only contracts at import time (tests/contracts/test_api_layering.py).
        from vibe.cardano.ledger.eras import block as lb

        lb.register_block_decoders()
        _strict_ready = True
    decode_full(Version(0), "CardanoBlock", cb.decode_disk_block_strict, raw)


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


def _byron_header(disk_tag: int, hdr: Any) -> CardanoDiskHeader:
    """The storage fields of a ``Header ByronBlock`` (``getHeaderFields``,
    ``headerPrevHash``, ``headerIsEBB``; Byron/Ledger/Block.hs:183-189, 232-246).
    """
    fields = hdr.get_header_fields()
    return CardanoDiskHeader(
        disk_tag,
        hdr.annotation,
        fields.slot,
        fields.block_no,
        fields.hash,
        hdr.prev_hash(),
        hdr.header_is_ebb(),
    )


def _byron_block(d: Decoder, tag: int, raw: bytes, epoch_slots: int) -> CardanoDiskBlock:
    """``decodeByronBoundaryBlock``/``decodeByronRegularBlock epochSlots`` after
    the HFC tag (N:194-196), and ``byronBinaryBlockInfo``'s header offset 3,
    which ``getHfcBinaryBlockInfo`` does not shift (N:224-248;
    Byron/Ledger/Serialisation.hs:280-291).
    """
    from vibe.cardano.consensus.byron import serialisation as bs

    cfg = bs.ByronCodecConfig(epoch_slots)
    if tag == 0:
        blk = bs.decode_byron_boundary_block(cfg, d)
    else:
        blk = bs.decode_byron_regular_block(cfg, d)
    offset, _size = bs.byron_binary_block_info(blk)
    hdr = bs.get_header(blk)
    return CardanoDiskBlock(raw, _byron_header(tag, hdr), offset, hdr.block_size_hint)


def _tag(d: Decoder, *, byron: bool = False) -> int:
    """The disk tag. With ``byron``, a Byron tag is returned for the Byron
    decoder; without, for Byron tags 0 and 1, the one check of the Byron
    decoder that needs no Byron code: its block is a list of exactly 3 items.

    A Byron tag on anything else fails with ``DecoderErrorSizeMismatch``, as
    the Byron decoder does, so a corrupted tag byte on a Shelley-based block
    (a 4- or 5-item list) is a ``ReadFailed`` and truncates the file there,
    as in Haskell. Only a 3-item list behind a Byron tag, which may be a real
    Byron block, raises ``ByronBlockNotSupported``.

    Haskell: ``decodeDiskHfcBlock`` (N:194-196) runs
    ``decodeByronBoundaryBlock``/``decodeByronRegularBlock``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/Serialisation.hs:209-242),
    which start with ``enforceSize "BoundaryBlock" 3`` and ``enforceSize
    "Block" 3`` (``decCBORABoundaryBlock`` and ``decCBORABlock``,
    vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Block/Block.hs:483-486
    and 326-329).
    """
    tag = d.decode_word()
    if tag in (0, 1) and byron:
        return tag
    if tag in (0, 1):
        enforce_size(d, "BoundaryBlock" if tag == 0 else "Block", 3)
        raise ByronBlockNotSupported("disk block", is_ebb=tag == 0)
    try:
        era_index_of_block_tag(tag)
    except UnknownBlockTag:
        raise DecoderErrorUnknownTag("CardanoBlock", tag) from None
    return tag


def decode_cardano_disk_block(
    raw: bytes, *, byron_epoch_slots: int | None = None
) -> CardanoDiskBlock:
    """THE adapter: decode the disk encoding of a block far enough for the
    ImmutableDB and the VolatileDB. Raises the decoder's ``DecoderError``\\ s
    (``DecoderErrorLeftover`` for trailing bytes). A Byron block is decoded in
    full with ``byron_epoch_slots``, else with the registered epoch size
    (:func:`register_byron_codec_config`); with neither, it raises
    ``ByronBlockNotSupported`` (see :func:`_tag`).

    Haskell: ``decodeDiskHfcBlock`` (N:181-207) for the envelope;
    ``getHfcBinaryBlockInfo`` (N:224-248) for the header's position: the era
    block's header starts after the 2-byte ``[tag,`` envelope and the era
    block's own list head.
    """
    epoch_slots = byron_epoch_slots_of(byron_epoch_slots)

    def block(d: Decoder) -> CardanoDiskBlock:
        enforce_size(d, "CardanoBlock", 2)
        tag = _tag(d, byron=epoch_slots is not None)
        if tag in (0, 1):
            assert epoch_slots is not None
            return _byron_block(d, tag, raw, epoch_slots)
        # Definite or indefinite, as the era decoder accepts (its block is a
        # decodeRecordNamed list; the block_indefinite rows of
        # block_body.oracle.jsonl decode in Haskell).
        n_items = d.decode_list_len_or_indef()
        header_offset = d.offset()
        header = _decode_header(d, tag, raw)
        # The body items' extent only: _decode_like_haskell has judged them.
        if n_items is None:
            while not d.decode_break_or():
                d.skip_well_formed()  # type: ignore[attr-defined]
        else:
            for _ in range(n_items - 1):
                d.skip_well_formed()  # type: ignore[attr-defined]
        return CardanoDiskBlock(raw, header, header_offset)

    if len(raw) > 1 and raw[0] == 0x82 and 2 <= raw[1] <= 7:
        # A Shelley-based block, by the envelope Haskell writes (a 2-list,
        # then the tag as one byte, encodeDiskHfcBlock, N:159-180).
        _decode_like_haskell(raw)

    # Each era decodes at its own eraProtVerLow; the tag is the second byte
    # of a well-formed envelope (an ill-formed one fails in ``block``).
    try:
        era = _era_name_of_tag(raw[1] if len(raw) > 1 else -1)
    except UnknownBlockTag:
        era = "Conway"
    if era == "Byron" and epoch_slots is None:
        era = "Conway"  # Byron fails in ``_tag`` before any version-gated decode
    return decode_full(ERA_PROT_VER_LOW[era], "CardanoBlock", block, raw)


def decode_cardano_disk_header(
    ctxt: CardanoNestedCtxt, raw_header: bytes, *, byron_epoch_slots: int | None = None
) -> CardanoDiskHeader:
    """Decode a header sliced out of a block (the header half of the adapter).

    A Byron header (the header's annotation) is decoded with
    ``byron_epoch_slots``, else the registered epoch size; with neither, it
    raises ``ByronBlockNotSupported``.

    Haskell: ``decodeDiskDep`` for ``NestedCtxt Header`` (via the
    ``CardanoBlock`` HFC instance); Byron's is
    ``decodeByronRegularHeader``/``decodeByronBoundaryHeader`` with the
    context's block size as the size hint
    (Byron/Node/Serialisation.hs:255-276).
    """
    if ctxt.disk_tag in (0, 1):
        epoch_slots = byron_epoch_slots_of(byron_epoch_slots)
        if epoch_slots is None:
            raise ByronBlockNotSupported("disk header", is_ebb=ctxt.disk_tag == 0)
        from vibe.cardano.consensus.byron import serialisation as bs

        cfg = bs.ByronCodecConfig(epoch_slots)
        is_ebb = ctxt.disk_tag == 0
        hdr = decode_full(
            ERA_PROT_VER_LOW["Byron"],
            "Header",
            lambda d: bs.decode_disk_dep(cfg, is_ebb, ctxt.block_size, d),
            raw_header,
        )
        return _byron_header(ctxt.disk_tag, hdr)
    version = ERA_PROT_VER_LOW[_era_name_of_tag(ctxt.disk_tag)]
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
