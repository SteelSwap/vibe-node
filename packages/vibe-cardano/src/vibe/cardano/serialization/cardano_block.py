"""Cardano blocks and headers on disk and on the wire: ``Ouroboros.Consensus.Cardano.Node``'s ``SerialiseHFC`` instance.

Three encodings matter and must not be confused (docs/how-it-works/serialization.md,
"Era envelopes"):

* **Disk** (ImmutableDB / VolatileDB): a two-element list ``[tag, era_block]``
  with tag 0 = Byron EBB, 1 = Byron main block, 2 = Shelley, ..., 7 = Conway,
  8 = Dijkstra. A Byron block is Byron's own ``[0|1, block]`` encoding (the
  HFC was designed to be backwards compatible with it); later eras get
  ``prependTag``. Tags and ``NS`` indices are converted only through
  ``vibe.cardano.consensus.hardfork.cardano.eras``.
* **Block-fetch (N2N) and local chain-sync (N2C) blocks**: the disk encoding
  wrapped in CBOR-in-CBOR (``tag24(bytes)``).
* **Chain-sync (N2N) headers**: an ``NS`` ``[era_index, ...]`` (0 = Byron ...
  7 = Dijkstra; see ``vibe.cardano.serialization.ns``) around the era's
  serialised header: ``tag24(header)`` for the Shelley-based eras and
  ``[[0|1, block_size], tag24(header)]`` for Byron (its nested context).

These are the *envelopes*. They are plain cborg codecs, independent of the
ledger protocol version, and they return the era and the era value's original
bytes (:class:`CardanoBlock`, :class:`SerialisedHeader`) without decoding the
era's block or header. The era's strict decode is a separate step,
:func:`decode_era_block` / :func:`decode_era_header`, which runs the decoder
the era's owning module registered (:func:`register_block_decoder`,
:func:`register_header_decoder`) at the era's ``eraProtVerLow``. This is the
split Haskell has between ``Serialised``/``SerialisedHeader`` (bytes plus
nested context) and the decoded block. Until an era's decoder is registered,
its payload decode raises ``NotImplementedError`` naming the module that will
register it; Byron raises ``ByronBlockNotSupported`` (module 2.13) and
Dijkstra ``UnsupportedEra`` (upgrade track). Nothing here is wired into the
network, mempool or storage paths (rework plan §2.5: 2.6, 2.7, 6.9, 7.8, 7.12).

Filled in by m7.1.7 (cardano-envelope-codecs); m7.1.14
(legacy-serialization-removal) deletes the legacy
``vibe.cardano.serialization.block`` decoders.

Haskell counterparts (11.2.4 pins, ``N`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs,
``B`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs,
``BS`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Node/Serialisation.hs,
``BL`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/Serialisation.hs,
``SS`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/Serialisation.hs,
``S2N`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs,
``S2C`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs,
``HC`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Serialisation/Common.hs,
``SD`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/Serialisation.hs,
``NB`` = vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Block.hs).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    MIN_VERSION,
    Decoder,
    DecoderError,
    DecoderErrorLeftover,
    DecoderErrorSizeMismatch,
    DecoderErrorUnknownTag,
    Version,
)
from vibe.cardano.consensus.hardfork.cardano.eras import (
    BLOCK_TAG_BYRON_EBB,
    BLOCK_TAG_BYRON_MAIN,
    DIJKSTRA_BLOCK_TAG,
    DIJKSTRA_ERA_INDEX,
    ByronBlockNotSupported,
    CardanoEra,
    UnknownBlockTag,
    UnsupportedEra,
    era_index_of_block_tag,
    era_name,
    era_of_index,
)
from vibe.cardano.serialization.ns import NS_ERA_COUNT, decode_ns, encode_ns

__haskell_api__ = "Ouroboros.Consensus.Cardano.Node"

__all__ = [
    "HEADER_OFFSET",
    "RECONSTRUCT_PREFIX_LEN",
    "ByronHeaderCtxt",
    "CardanoBlock",
    "NestedCtxt",
    "SerialisedHeader",
    "binary_block_info",
    "cbor_item_end",
    "decode_disk_block",
    "decode_disk_block_bytes",
    "decode_era_block",
    "decode_era_header",
    "decode_n2c_block",
    "decode_n2n_block",
    "decode_n2n_header",
    "decode_serialised",
    "decode_serialised_header",
    "encode_disk_block",
    "encode_n2c_block",
    "encode_n2n_block",
    "encode_n2n_header",
    "encode_serialised",
    "encode_serialised_header",
    "reconstruct_nested_ctxt",
    "register_block_decoder",
    "register_header_decoder",
]

RECONSTRUCT_PREFIX_LEN = 2
"""Haskell: ``reconstructHfcPrefixLen _ = PrefixLen 2`` (N:209)."""

HEADER_OFFSET = 3
"""Where every era's header starts in the disk encoding of its block.

Haskell computes it, it does not read it: ``shelleyBinaryBlockInfo`` says
``headerOffset = 1`` (the era block's ``encodeListLen``, B:333-335) and
``getHfcBinaryBlockInfo`` adds ``shiftHeaderOffset 2`` for the ``[tag,``
envelope (N:228-243); Byron's ``byronBinaryBlockInfo`` is ``1 + 1 + 1``
(envelope list, tag, block list; BL:280-291) with no shift. All of them are
one-byte heads in every encoding Haskell writes.
"""


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CardanoBlock:
    """A block of any era, as the HFC envelope carries it.

    Haskell: ``HardForkBlock (CardanoEras c)`` (``OneEraBlock``, an ``NS`` over
    the eras); the ``Block*`` patterns name each era. Here the era block is
    kept as its original bytes; :func:`decode_era_block` decodes it.

    Attributes:
        era_index: ``NS`` index: 0 = Byron ... 6 = Conway, 7 = Dijkstra.
        raw: The era block's original bytes (the second item of the disk
            encoding ``[tag, era_block]``, byte for byte).
        is_ebb: True for a Byron epoch boundary block (disk tag 0).
    """

    era_index: int
    raw: bytes
    is_ebb: bool = False

    def __post_init__(self) -> None:
        if not 0 <= self.era_index < NS_ERA_COUNT:
            raise ValueError(f"CardanoBlock: no era at index {self.era_index}")
        if self.is_ebb and self.era_index != CardanoEra.BYRON:
            raise ValueError("only Byron has epoch boundary blocks")

    @property
    def disk_tag(self) -> int:
        """The block's disk/wire tag (0 = EBB, 1 = Byron main, 2..8)."""
        if self.era_index == CardanoEra.BYRON:
            return BLOCK_TAG_BYRON_EBB if self.is_ebb else BLOCK_TAG_BYRON_MAIN
        return self.era_index + 1

    @property
    def era(self) -> CardanoEra:
        """The repair-target era; Dijkstra raises :class:`UnsupportedEra`."""
        return era_of_index(self.era_index)


@dataclass(frozen=True, slots=True)
class ByronHeaderCtxt:
    """Byron's nested header context: boundary or regular, and the block's size.

    Haskell: ``CtxtByronBoundary !SizeInBytes`` / ``CtxtByronRegular
    !SizeInBytes`` (``NestedCtxt_ ByronBlock Header``), encoded by
    ``encodeDiskDepIx`` as ``[word8 0|1, word32 size]`` (BS:216-231).
    """

    is_ebb: bool
    block_size: int

    def __post_init__(self) -> None:
        if not 0 <= self.block_size < 1 << 32:
            raise ValueError(f"Byron block size {self.block_size} is not a Word32")


@dataclass(frozen=True, slots=True)
class NestedCtxt:
    """Which kind of header a header is: the era, and for Byron its context.

    Haskell: ``NestedCtxt Header (HardForkBlock (CardanoEras c))``, an
    ``NCZ``/``NCS`` path to the era (its length is the era index) ending in
    the era's own context: ``CtxtShelley`` (trivial) for the Shelley-based
    eras, :class:`ByronHeaderCtxt` for Byron.
    """

    era_index: int
    byron: ByronHeaderCtxt | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.era_index < NS_ERA_COUNT:
            raise ValueError(f"NestedCtxt: no era at index {self.era_index}")
        if (self.byron is None) != (self.era_index != CardanoEra.BYRON):
            raise ValueError(
                "a Byron header context needs a ByronHeaderCtxt, no other era has one"
            )


@dataclass(frozen=True, slots=True)
class SerialisedHeader:
    """A header of any era as bytes, with the context that says what it is.

    Haskell: ``SerialisedHeader (HardForkBlock xs)`` =
    ``GenDepPair Serialised (NestedCtxt Header blk)`` (SD:222-226), which
    ``distribSerialisedHeader`` turns into an ``NS`` over the eras (HC:593-620).
    The chain-sync ``Header`` on the wire has the same envelope; the era's
    header is :func:`decode_era_header` of this value.

    Attributes:
        ctxt: The era (and Byron's context).
        raw: The header's own bytes (the contents of the tag-24 item).
    """

    ctxt: NestedCtxt
    raw: bytes

    @property
    def era_index(self) -> int:
        return self.ctxt.era_index


# ---------------------------------------------------------------------------
# Per-era payload decoders (registered by the modules that own them)
# ---------------------------------------------------------------------------

BlockDecoder = Callable[[Decoder], Any]
"""Decode one era block from ``d`` (positioned at the block's first byte).

It runs under ``decode_full_decoder`` over :attr:`CardanoBlock.raw` at the
era's ``eraProtVerLow``, so it must consume exactly the block; it can take
original bytes with ``d.with_slice``. Haskell: ``decodeDisk ccfg<Era>`` =
``decodeShelleyBlock`` (``eraDecoder @era``, B:320-327) or Byron's
``decodeByronBoundaryBlock``/``decodeByronRegularBlock`` (BL:209-242).
"""

HeaderDecoder = Callable[[Decoder, NestedCtxt], Any]
"""Decode one era header from ``d``, as :data:`BlockDecoder` (over
:attr:`SerialisedHeader.raw`). Haskell: ``decodeShelleyHeader`` (B:347-357)
via ``unwrapCBORinCBOR``, Byron's ``decodeDiskDep`` (BS:256-276)."""

# Which module registers each era's decoder (the error raised until it does).
_BLOCK_OWNER = {
    CardanoEra.SHELLEY: "m7.1.15 pre-conway-tx-decoders",
    CardanoEra.ALLEGRA: "m7.1.15 pre-conway-tx-decoders",
    CardanoEra.MARY: "m7.1.15 pre-conway-tx-decoders",
    CardanoEra.ALONZO: "m7.1.15 pre-conway-tx-decoders",
    CardanoEra.BABBAGE: "m7.1.15 pre-conway-tx-decoders",
    CardanoEra.CONWAY: "m7.1.12 block-body-integrity-forge",
}
_HEADER_OWNER = "m7.1.5 shelley-headers"


def _byron_block(is_ebb: bool) -> BlockDecoder:
    """Until module 2.13: the one Byron check that needs no Byron code, then stop.

    Byron's decoders start with ``enforceSize "BoundaryBlock" 3`` /
    ``enforceSize "Block" 3`` (``decCBORABoundaryBlock``/``decCBORABlock``,
    vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Block/Block.hs:483-486
    and 326-329); anything else is a ``DecoderErrorSizeMismatch``, as in
    Haskell. A 3-item list may be a real Byron block: ``ByronBlockNotSupported``.
    (This is the storage adapter's Byron rule, storage/cardano_disk.py ``_tag``.)
    """

    def dec(d: Decoder) -> Any:
        n = d.decode_list_len()
        label = "BoundaryBlock" if is_ebb else "Block"
        if n != 3:
            raise DecoderErrorSizeMismatch(label, 3, n)
        raise ByronBlockNotSupported("disk block", is_ebb=is_ebb)

    return dec


def _no_block_decoder(tag: int) -> BlockDecoder:
    def dec(_d: Decoder) -> Any:
        if tag == DIJKSTRA_BLOCK_TAG:
            raise UnsupportedEra("Dijkstra")
        era = CardanoEra(tag - 1)
        raise NotImplementedError(
            f"no strict {era_name(era)} block decoder registered yet ({_BLOCK_OWNER[era]})"
        )

    return dec


def _no_header_decoder(era_index: int) -> HeaderDecoder:
    def dec(_d: Decoder, ctxt: NestedCtxt) -> Any:
        if era_index == DIJKSTRA_ERA_INDEX:
            raise UnsupportedEra("Dijkstra")
        if era_index == CardanoEra.BYRON:
            assert ctxt.byron is not None
            raise ByronBlockNotSupported("header", is_ebb=ctxt.byron.is_ebb)
        raise NotImplementedError(
            f"no strict {era_name(era_index)} header decoder registered yet ({_HEADER_OWNER})"
        )

    return dec


_DEFAULT_BLOCK_DECODERS: dict[int, BlockDecoder] = {
    BLOCK_TAG_BYRON_EBB: _byron_block(True),
    BLOCK_TAG_BYRON_MAIN: _byron_block(False),
    **{t: _no_block_decoder(t) for t in range(2, DIJKSTRA_BLOCK_TAG + 1)},
}
_DEFAULT_HEADER_DECODERS: dict[int, HeaderDecoder] = {
    i: _no_header_decoder(i) for i in range(NS_ERA_COUNT)
}
_BLOCK_DECODERS: dict[int, BlockDecoder] = dict(_DEFAULT_BLOCK_DECODERS)
_HEADER_DECODERS: dict[int, HeaderDecoder] = dict(_DEFAULT_HEADER_DECODERS)


def register_block_decoder(tag: int, decoder: BlockDecoder) -> None:
    """Install the strict decoder of the era blocks with disk tag ``tag``.

    Called once by the module that owns the era's block codec (1.12 Conway,
    1.15 Shelley..Babbage, 2.13 Byron with tags 0 and 1). A second
    registration for the same tag is a ``ValueError`` (one owner per codec).
    The Dijkstra tag (8) cannot be registered in the repair (upgrade track).

    Haskell: the per-era ``CodecConfig`` entries of ``CardanoCodecConfig``
    that ``decodeDiskHfcBlock`` dispatches on (N:181-207).
    """
    try:
        era_index_of_block_tag(tag)
    except UnknownBlockTag:
        raise ValueError(f"no Cardano block tag {tag}") from None
    if tag == DIJKSTRA_BLOCK_TAG:
        raise UnsupportedEra("Dijkstra")
    if _BLOCK_DECODERS[tag] is not _DEFAULT_BLOCK_DECODERS[tag]:
        raise ValueError(f"a block decoder for tag {tag} is already registered")
    _BLOCK_DECODERS[tag] = decoder


def register_header_decoder(era_index: int, decoder: HeaderDecoder) -> None:
    """Install the strict header decoder of era ``era_index`` (1.5 for the
    Shelley-based eras, 2.13 for Byron); otherwise as :func:`register_block_decoder`.
    """
    if not 0 <= era_index < NS_ERA_COUNT:
        raise ValueError(f"no era at index {era_index}")
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra("Dijkstra")
    if _HEADER_DECODERS[era_index] is not _DEFAULT_HEADER_DECODERS[era_index]:
        raise ValueError(f"a header decoder for era {era_index} is already registered")
    _HEADER_DECODERS[era_index] = decoder


def _era_version(era_index: int) -> Version:
    return ERA_PROT_VER_LOW[era_name(era_index)]


def decode_era_block(blk: CardanoBlock) -> Any:
    """Decode the era block of ``blk`` strictly, with its era's registered decoder.

    Runs at the era's ``eraProtVerLow`` (Byron: version 0) over
    ``blk.raw`` in full: leftover bytes are ``DecoderErrorLeftover``.
    Raises ``NotImplementedError`` (naming the owning module) while the era
    has no decoder, ``ByronBlockNotSupported`` for Byron until 2.13,
    ``UnsupportedEra`` for Dijkstra.

    Haskell: the era branch of ``decodeDiskHfcBlock`` (N:192-205):
    ``decodeShelleyBlock = eraDecoder @era (runAnnotator <$> decCBOR)``
    (B:320-327).
    """
    from vibe.cardano.binary.decoder import decode_full

    dec = _BLOCK_DECODERS[blk.disk_tag]
    return decode_full(_era_version(blk.era_index), "CardanoBlock", dec, blk.raw)


def decode_era_header(hdr: SerialisedHeader) -> Any:
    """Decode the era header of ``hdr`` strictly, as :func:`decode_era_block`.

    Haskell: the era's ``decodeNodeToNode`` for ``Header``: Shelley-based
    ``unwrapCBORinCBOR decodeShelleyHeader`` (SS:206-212, B:347-357), Byron
    ``nest <$> decodeDisk`` (``decodeDepPair``, BS:98-106, SD:190-196).
    """
    from vibe.cardano.binary.decoder import decode_full

    dec = _HEADER_DECODERS[hdr.era_index]
    return decode_full(_era_version(hdr.era_index), "Header", lambda d: dec(d, hdr.ctxt), hdr.raw)


# ---------------------------------------------------------------------------
# Plain-cborg helpers
# ---------------------------------------------------------------------------


def _plain_bytes(d: Decoder) -> bytes:
    """A definite byte string at any ledger version (cborg ``decodeBytes``).

    The envelopes are plain cborg decoders; the ledger decoder's own
    ``decode_bytes`` also accepts indefinite strings from version 12.
    """
    from vibe.cardano.binary.reader import CborReader

    assert isinstance(d, CborReader)
    return CborReader.decode_bytes(d)


def _skip(d: Decoder) -> None:
    """One well-formed data item, unbuilt (cborg ``decodeTerm`` acceptance)."""
    from vibe.cardano.binary.term import decode_term

    decode_term(d, build=False)  # type: ignore[arg-type]


def _encoder():  # type: ignore[no-untyped-def]
    from vibe.cardano.binary.encoder import Encoder

    return Encoder(MIN_VERSION)


# ---------------------------------------------------------------------------
# Serialised (CBOR-in-CBOR)
# ---------------------------------------------------------------------------


def encode_serialised(raw: bytes) -> bytes:
    """``tag24(raw)``.

    Haskell: ``instance Serialise (Serialised a)``: ``encodeTag 24``,
    ``encodeBytes`` (NB:495-499); ``wrapCBORinCBOR enc = encode . mkSerialised
    enc`` (NB:454-455).
    """
    e = _encoder()
    e.encode_tag(24)
    e.encode_bytes(raw)
    return e.result()


def decode_serialised(d: Decoder) -> bytes:
    """The bytes inside ``tag24(...)``, not decoded.

    Any tag encoding cborg's ``decodeTag`` reads; a tag other than 24 fails
    with ``expected tag 24 (CBOR-in-CBOR)``; the contents are a definite
    byte string (cborg ``decodeBytes``).

    Haskell: ``decode`` of ``Serialised a`` (NB:501-504). This is the whole
    N2N and N2C codec of ``Serialised (HardForkBlock xs)`` (S2N:142-148,
    S2C:351-356) and the Shelley ``SerialisedHeader`` payload
    (``decodeTrivialSerialisedHeader``, SD:288-299).
    """
    if d.decode_tag() != 24:
        d.fail("expected tag 24 (CBOR-in-CBOR)")
    return _plain_bytes(d)


def _from_serialised(d: Decoder, dec: Callable[[Decoder], Any], payload: bytes) -> Any:
    """Run ``dec`` over the whole of ``payload``; any failure fails ``d`` here.

    Haskell: ``fromSerialised`` (NB:475-486): ``deserialiseFromBytes``, then
    ``fail "trailing bytes in CBOR-in-CBOR"`` if input is left, else the
    decoder's own failure reason.
    """
    from vibe.cardano.binary.decoder import decode_full

    try:
        return decode_full(MIN_VERSION, "CardanoBlock", dec, payload)
    except DecoderErrorLeftover as e:
        reason, inner = "trailing bytes in CBOR-in-CBOR", e
    except DecoderError as e:
        reason, inner = getattr(e, "message", str(e)), e
    try:
        d.fail(reason)
    except DecoderError as outer:
        raise outer from inner  # the inner error stays reachable as the cause


# ---------------------------------------------------------------------------
# Disk
# ---------------------------------------------------------------------------


def encode_disk_block(blk: CardanoBlock) -> bytes:
    """``[tag, era_block]`` with the era block's original bytes.

    Byron blocks use Byron's own encoding, which is the same ``[0|1, block]``
    pair; the other eras get ``prependTag (era_index + 1)``. Haskell writes
    an era block by its memoised bytes, so this is byte-identical to what
    was decoded.

    Haskell: ``encodeDiskHfcBlock`` (N:159-180), ``prependTag`` (N:263-271:
    ``encodeListLen 2``, ``encodeWord tag``, payload); ``encodeShelleyBlock =
    toEraCBOR @era`` (B:314-318).
    """
    e = _encoder()
    e.encode_list_len(2)
    e.encode_word(blk.disk_tag)
    e.encode_pre_encoded(blk.raw)
    return e.result()


def decode_disk_block(d: Decoder) -> CardanoBlock:
    """Decode the envelope ``[tag, era_block]``; the era block is kept as bytes.

    ``enforceSize "CardanoBlock" 2`` (a definite list of exactly two items,
    else ``DecoderErrorSizeMismatch``), a ``Word`` tag (any width cborg
    accepts) in ``0..8``, any other tag ``DecoderErrorUnknownTag
    "CardanoBlock"``, then one well-formed CBOR item, whose bytes become
    :attr:`CardanoBlock.raw`. Dijkstra (tag 8) decodes here, as in Haskell.

    Haskell: ``decodeDiskHfcBlock`` (N:181-207). The era branch is
    :func:`decode_era_block`.
    """
    n = d.decode_list_len()
    if n != 2:
        raise DecoderErrorSizeMismatch("CardanoBlock", 2, n)
    tag = d.decode_word()
    try:
        era_index, is_ebb = era_index_of_block_tag(tag)
    except UnknownBlockTag:
        raise DecoderErrorUnknownTag("CardanoBlock", tag) from None
    _, raw = d.with_slice(_skip)
    return CardanoBlock(era_index, bytes(raw), is_ebb)


def decode_disk_block_bytes(data: bytes) -> CardanoBlock:
    """:func:`decode_disk_block` over all of ``data`` (leftover bytes fail).

    Haskell: ``decodeDisk`` of one ImmutableDB/VolatileDB entry, whose
    extent is known (``withStreamIncrementalOffsets``,
    vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/CBOR.hs:276-306).
    """
    from vibe.cardano.binary.decoder import decode_full

    return decode_full(MIN_VERSION, "CardanoBlock", decode_disk_block, data)


def binary_block_info(blk: CardanoBlock) -> tuple[int, int]:
    """Where the header sits inside the disk encoding: ``(header_offset, header_size)``.

    ``header_offset`` is :data:`HEADER_OFFSET` (3), Haskell's arithmetic.
    ``header_size`` is the length of the era block's first item (its
    header), found by skipping tokens: for the Shelley-based eras Haskell's
    ``serialize eraProtVerLow (getHeader blk)``, which writes the header's
    memoised bytes; for Byron the header's annotation. These are the
    ``headerOffset``/``headerSize`` the ImmutableDB writes to its secondary
    index.

    Haskell: ``getHfcBinaryBlockInfo`` (N:224-248), ``shelleyBinaryBlockInfo``
    (B:329-338), ``byronBinaryBlockInfo`` (BL:280-291).
    """
    from vibe.cardano.binary.reader import CborReader

    r = CborReader(blk.raw)
    r.decode_list_len()
    start = r.offset()
    r.skip_term()
    return HEADER_OFFSET, r.offset() - start


def reconstruct_nested_ctxt(prefix: bytes, block_size: int) -> NestedCtxt:
    """The header's context from the first :data:`RECONSTRUCT_PREFIX_LEN` bytes of a block.

    ``prefix[1]`` is the disk tag (the byte after ``0x82``): 0 and 1 give
    Byron's boundary/regular context with ``block_size``, 2..8 the era at
    ``tag - 1``. Any other byte is ``ValueError`` (Haskell's ``error
    "CardanoBlock: invalid prefix"``).

    Haskell: ``reconstructHfcNestedCtxt`` (N:211-222).
    """
    tag = prefix[1]
    if tag in (BLOCK_TAG_BYRON_EBB, BLOCK_TAG_BYRON_MAIN):
        return NestedCtxt(
            int(CardanoEra.BYRON), ByronHeaderCtxt(tag == BLOCK_TAG_BYRON_EBB, block_size)
        )
    if 2 <= tag <= DIJKSTRA_BLOCK_TAG:
        return NestedCtxt(tag - 1)
    raise ValueError(f"CardanoBlock: invalid prefix {bytes(prefix).hex()}")


def cbor_item_end(buf: Any, offset: int) -> int:
    """The offset just past the well-formed CBOR data item that starts at ``offset``.

    ``buf`` is anything indexable by position and slice (``bytes``, an
    ``mmap``). Raises ``DecoderErrorDeserialiseFailure`` if the item is cut
    short ("end of input") or is not well formed (RFC 8949 §3: reserved
    additional information 28-30, an indefinite length on a major type that
    has none, a break outside an indefinite-length item or right after a
    tag, an invalid chunk of an indefinite-length string, a one-byte simple
    value below 32). No values are built and the walk is iterative.

    This is the storage adapter's ``cbor_item_end``
    (storage/cardano_disk.py), moved here so the adapter can be deleted.

    Haskell: the extent cborg's incremental decoder consumes for one block
    (``withStreamIncrementalOffsets``,
    vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/CBOR.hs:276-306).
    """
    from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure

    def bad(at: int, message: str) -> DecoderErrorDeserialiseFailure:
        return DecoderErrorDeserialiseFailure("CardanoBlock", at, message)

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
            raise bad(pos, "end of input")
        ib = buf[pos]
        pos += 1
        if ib == 0xFF:
            if left != -1 or after_tag:
                raise bad(pos - 1, "unexpected break")
            left, string_major = stack.pop()
            continue
        major, ai = ib >> 5, ib & 0x1F
        if string_major >= 0 and (major != string_major or ai == 31):
            raise bad(pos - 1, "invalid chunk in an indefinite-length string")
        if ai < 24:
            arg = ai
        elif ai < 28:
            n = 1 << (ai - 24)
            if pos + n > end:
                raise bad(pos, "end of input")
            arg = int.from_bytes(buf[pos : pos + n])
            pos += n
        elif ai == 31:
            if major not in (2, 3, 4, 5):
                raise bad(pos - 1, "indefinite length not allowed")
            if left > 0:
                left -= 1
            after_tag = False
            stack.append((left, string_major))
            left, string_major = -1, (major if major in (2, 3) else -1)
            continue
        else:
            raise bad(pos - 1, f"reserved additional information {ai}")
        if major == 6:
            # A tag: the tagged item follows and fills the same slot.
            after_tag = True
            continue
        after_tag = False
        if left > 0:
            left -= 1
        if major in (2, 3):
            if pos + arg > end:
                raise bad(pos, "end of input")
            pos += arg
        elif major in (4, 5) and arg:
            stack.append((left, string_major))
            left, string_major = (arg if major == 4 else 2 * arg), -1
        elif major == 7 and ai == 24 and arg < 32:
            raise bad(pos - 2, f"invalid simple value {arg}")


# ---------------------------------------------------------------------------
# Node-to-node and node-to-client blocks
# ---------------------------------------------------------------------------


def encode_n2n_block(blk: CardanoBlock) -> bytes:
    """``tag24(encode_disk_block blk)``.

    Haskell: ``encodeNodeToNode ccfg _ = wrapCBORinCBOR (encodeDiskHfcBlock ccfg)``
    (S2N:118-123); ``wrapCBORinCBOR`` (NB:454-455).
    """
    return encode_serialised(encode_disk_block(blk))


def decode_n2n_block(d: Decoder) -> CardanoBlock:
    """``tag24(bytes)``, then the disk envelope over the whole of ``bytes``.

    Leftover bytes inside the tag-24 item fail with ``trailing bytes in
    CBOR-in-CBOR``.

    Haskell: ``decodeNodeToNode ccfg _ = unwrapCBORinCBOR (decodeDiskHfcBlock ccfg)``
    (S2N:118-123); ``unwrapCBORinCBOR`` (NB:465-467).
    """
    return _from_serialised(d, decode_disk_block, decode_serialised(d))


def encode_n2c_block(blk: CardanoBlock) -> bytes:
    """Haskell: ``encodeNodeToClient ccfg _ = wrapCBORinCBOR (encodeDiskHfcBlock ccfg)``
    (S2C:340-345); the same bytes as N2N.
    """
    return encode_n2n_block(blk)


def decode_n2c_block(d: Decoder) -> CardanoBlock:
    """Haskell: ``decodeNodeToClient ccfg _ = unwrapCBORinCBOR (decodeDiskHfcBlock ccfg)``
    (S2C:340-345); the same codec as N2N.
    """
    return decode_n2n_block(d)


# ---------------------------------------------------------------------------
# Node-to-node headers (CardanoNodeToNodeVersion2: the HFC enabled)
# ---------------------------------------------------------------------------


def _encode_header_payload(hdr: SerialisedHeader) -> bytes:
    byron = hdr.ctxt.byron
    if byron is None:
        # encodeTrivialSerialisedHeader (SD:276-286): Serialised, i.e. tag 24.
        return encode_serialised(hdr.raw)
    # ByronNodeToNodeVersion2: encodeDisk of the GenDepPair (SD:198-204):
    # [encodeDiskDepIx ctxt, encode serialised], with encodeDiskDepIx =
    # [word8 0|1, word32 size] (BS:216-231).
    e = _encoder()
    e.encode_list_len(2)
    e.encode_list_len(2)
    e.encode_word8(0 if byron.is_ebb else 1)
    e.encode_word32(byron.block_size)
    e.encode_tag(24)
    e.encode_bytes(hdr.raw)
    return e.result()


def _decode_header_payload(era_index: int, d: Decoder) -> SerialisedHeader:
    if era_index != CardanoEra.BYRON:
        return SerialisedHeader(NestedCtxt(era_index), decode_serialised(d))
    # DecodeDisk GenDepPair (SD:206-210) and decodeDiskDepIx (BS:244-254).
    n = d.decode_list_len()
    if n != 2:
        raise DecoderErrorSizeMismatch("DecodeDisk GenDepPair", 2, n)
    n = d.decode_list_len()
    if n != 2:
        raise DecoderErrorSizeMismatch("decodeDiskDepIx ByronBlock", 2, n)
    t = d.decode_word8()
    if t > 1:
        raise DecoderErrorUnknownTag("decodeDiskDepIx ByronBlock", t)
    size = d.decode_word32()
    raw = decode_serialised(d)
    return SerialisedHeader(NestedCtxt(int(CardanoEra.BYRON), ByronHeaderCtxt(t == 0, size)), raw)


def encode_serialised_header(hdr: SerialisedHeader) -> bytes:
    """``NS`` of the era's serialised header.

    Shelley-based eras (and Dijkstra): ``[era_index, tag24(header)]``.
    Byron: ``[0, [[0|1, block_size], tag24(header)]]``.

    Haskell: ``encodeNodeToNode`` for ``SerialisedHeader (HardForkBlock xs)``
    = ``dispatchEncoder `after` distribSerialisedHeader`` (S2N:134-140,
    48-68); Shelley ``encodeTrivialSerialisedHeader`` (SS:213-216), Byron
    ``ByronNodeToNodeVersion2 -> encodeDisk ccfg`` (BS:113-127).
    """
    return encode_ns(hdr.era_index, _encode_header_payload(hdr))


def decode_serialised_header(d: Decoder) -> SerialisedHeader:
    """Inverse of :func:`encode_serialised_header`; the header bytes stay undecoded.

    Haskell: ``decodeNodeToNode`` for ``SerialisedHeader (HardForkBlock xs)``
    = ``undistribSerialisedHeader <$> dispatchDecoder`` (S2N:134-140, 80-109);
    ``decodeNS`` (``vibe.cardano.serialization.ns``); Shelley
    ``decodeTrivialSerialisedHeader`` (SS:213-216), Byron ``decodeDisk ccfg``
    of the ``GenDepPair`` (BS:129-140): ``enforceSize "DecodeDisk GenDepPair" 2``,
    ``enforceSize "decodeDiskDepIx ByronBlock" 2``, a ``Word8`` 0 or 1
    (else ``DecoderErrorUnknownTag``), a ``Word32`` size, ``Serialised``.
    """
    _, hdr = decode_ns(d, _decode_header_payload)
    return hdr


def encode_n2n_header(era_index: int, header: SerialisedHeader) -> bytes:
    """The chain-sync header: the same envelope as :func:`encode_serialised_header`.

    ``era_index`` must be the header's own (``ValueError`` otherwise).

    Haskell: ``SerialiseNodeToNode (HardForkBlock xs) (Header (HardForkBlock xs))``
    via ``dispatchEncoder`` (S2N:48-68, 125-130); Shelley ``wrapCBORinCBOR
    encodeShelleyHeader`` (SS:206-212), Byron V2 ``encodeDisk ccfg . unnest``
    (BS:90-96). Both write the header's memoised bytes, so the bytes of the
    header and of its ``SerialisedHeader`` are equal.
    """
    if era_index != header.era_index:
        raise ValueError(f"header of era {header.era_index} sent as era {era_index}")
    return encode_serialised_header(header)


def decode_n2n_header(d: Decoder) -> tuple[int, SerialisedHeader]:
    """The chain-sync header envelope: ``(era_index, header)``, the header undecoded.

    The era's strict header decode is :func:`decode_era_header` (the step
    ``unwrapCBORinCBOR decodeShelleyHeader`` / Byron's ``decodeDepPair``
    does inside Haskell's decoder).

    Haskell: ``dispatchDecoder`` (S2N:80-109, 125-130).
    """
    hdr = decode_serialised_header(d)
    return hdr.era_index, hdr
