"""The VolatileDB and ImmutableDB codecs of the ported ChainDB's block type, ``HardForkBlock (CardanoEras c)``.

The ported ChainDB (ChainSel, plan module 6.6; the LedgerDB forker, 6.3b)
stores the block that block fetch delivers: a
:class:`~vibe.cardano.consensus.miniprotocol.blockfetch.client_interface.HardForkBlock`
over the era's ``ByronBlock`` or ``ShelleyBlock``, with the HFC envelope's
original bytes. This
module is that block's :class:`~vibe.cardano.storage.volatile_db.types.VolatileDbCodec`,
built on the strict HFC disk codec of M7.1.7
(:mod:`vibe.cardano.serialization.cardano_block`). It is not wired into the
live VolatileDB, which stays on
:class:`~vibe.cardano.storage.volatile_db.cardano_codec.CardanoVolatileCodec`
until the C2 cutover (plan module 6.9); 6.7b's ``open_db`` and the cutover
take it.

The ImmutableDB half, :class:`HardForkImmutableCodec` (m7.6.9c), is the same
instances seen through the ImmutableDB's
:class:`~vibe.cardano.storage.immutable_db.impl.ImmutableDbCodec`: Haskell
selects one set of ``EncodeDisk`` / ``DecodeDisk`` / ``DecodeDiskDep`` /
``ReconstructNestedCtxt`` / ``HasBinaryBlockInfo`` instances per block type for
both stores (``ImmutableDbSerialiseConstraints``, ImmutableDB/Impl.hs:196-202;
``VolatileDbSerialiseConstraints``), so the ChainDB copies a VolatileDB block
to the ImmutableDB and the LedgerDB replays ImmutableDB blocks as the same
``HardForkBlock``. :func:`unnest_header` is the followers' ``unnest`` with
``encodeDiskDep`` (Follower.hs:342-348). The live ImmutableDB stays on
:class:`~vibe.cardano.storage.immutable_db.cardano_codec.CardanoImmutableCodec`
until the cutover (6.9d).

Haskell (``N`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs,
``SD`` =
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Serialisation/SerialiseDisk.hs,
``B`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs,
``BB`` / ``BL`` / ``BS`` = .../src/byron/Ouroboros/Consensus/Byron/Ledger/Block.hs,
.../Byron/Ledger/Serialisation.hs, .../Byron/Node/Serialisation.hs,
all at ouroboros-consensus ``88ae3dbc``):

* ``EncodeDisk (HardForkBlock xs) (HardForkBlock xs)`` = ``encodeDiskHfcBlock``
  (SD:48-52, N:159-180): Byron's own ``encodeByronBlock`` (``[0|1, block]``,
  BL:172-185), ``prependTag (era + 1)`` over a Shelley-based era block;
* ``DecodeDisk (HardForkBlock xs)`` = ``decodeDiskHfcBlock`` (SD:54-58,
  N:181-207): ``enforceSize "CardanoBlock" 2``, the tag, the era's decoder
  (tags 0 and 1: ``decodeByronBoundaryBlock`` / ``decodeByronRegularBlock
  epochSlots``, BL:209-242);
* ``ReconstructNestedCtxt Header (HardForkBlock xs)`` (SD:33-35):
  ``reconstructHfcPrefixLen`` and ``reconstructHfcNestedCtxt`` (N:209-222);
* ``HasBinaryBlockInfo (HardForkBlock xs)`` = ``getHfcBinaryBlockInfo``
  (SD:41-45, N:224-248): ``byronBinaryBlockInfo`` (BL:280-291) as it is,
  ``shelleyBinaryBlockInfo`` (B:329-338) shifted by the 2-byte envelope;
* ``DecodeDiskDep (NestedCtxt Header) (HardForkBlock xs)`` = ``decodeNested``
  (SD:83-91): for Byron ``decodeDiskDep ccfg`` of the boundary or regular
  context, then ``nest`` (BS:255-276, BL:120-124); for a Shelley-based era the
  trivial context's default, ``decodeDisk _ = decodeShelleyHeader`` (ouroboros-consensus-cardano
  ``src/shelley/Ouroboros/Consensus/Shelley/Node/Serialisation.hs:86, :430-437``;
  ``decodeShelleyHeader = eraDecoder @era (mkShelleyHeader <$> decCBOR)``, B:347-357);
* the header accessors ``extractBlockInfo`` reads (VolatileDB/Impl/Parser.hs:113-128)
  through ``getHeader`` of ``HardForkBlock`` (HardFork/Combinator/Block.hs:58-60, 85-89),
  :meth:`HardForkBlock.get_header`.

Byron (M7.7.9c): the Byron block and header decoders are the ones
``register_byron_codecs`` installs in the strict HFC registry with the Byron
genesis's epoch size (the node does it once at boot, ``node/run.py``), as
Haskell takes ``epochSlots`` from the Byron entry of ``CardanoCodecConfig``.
Until then a Byron block or header raises ``ByronBlockNotSupported`` (a
``NotImplementedError``, not a ``DecoderError``), so a parser lets it out and
the open stops instead of truncating.
"""

from __future__ import annotations

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.consensus.hardfork.cardano import chain_sel as cardano_chain_sel
from vibe.cardano.consensus.hardfork.cardano.eras import (
    CardanoEra,
    era_name,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    HardForkBlock,
    hard_fork_block,
)
from vibe.cardano.network.block import ChainHash
from vibe.cardano.serialization.cardano_block import (
    MIN_VERSION,
    RECONSTRUCT_PREFIX_LEN,
    ByronHeaderCtxt,
    NestedCtxt,
    binary_block_info,
    cbor_item_end,
    decode_disk_block_strict,
    decode_disk_dep_strict,
    encode_disk_block,
    reconstruct_nested_ctxt,
)
from vibe.cardano.storage.immutable_db.api import BinaryBlockInfo

__all__ = ["HardForkImmutableCodec", "HardForkVolatileCodec", "unnest_header"]

_TPRAOS_ERAS = frozenset(
    {CardanoEra.SHELLEY, CardanoEra.ALLEGRA, CardanoEra.MARY, CardanoEra.ALONZO}
)


def _decode_era_header(ctxt: NestedCtxt, raw_header: bytes) -> HardForkHeader:
    """``decodeDiskDep`` of the era over the header's bytes, as a ``HardForkHeader``.

    Byron: ``decodeDiskDep ccfg`` of the boundary or regular context, then
    ``nest``: the ``ByronHeader`` whose size hint is the context's block
    size (BS:255-276, BL:120-124), through the registered Byron header decoder
    (:func:`~vibe.cardano.serialization.cardano_block.decode_disk_dep_strict`;
    ``ByronBlockNotSupported`` until ``register_byron_codecs`` runs). The
    Shelley-based eras: ``decodeShelleyHeader``. Raises ``UnsupportedEra`` for
    Dijkstra (``era_of_index``).
    """
    from vibe.cardano.consensus.shelley.block import ShelleyHeader, p_header_hash

    era_index = ctxt.era_index
    era = era_of_index(era_index)
    if era == CardanoEra.BYRON:
        hdr = decode_full(
            ERA_PROT_VER_LOW["Byron"],
            "Header",
            lambda d: decode_disk_dep_strict(ctxt, d),
            raw_header,
        )
        return HardForkHeader(era_index, hdr)
    if era in _TPRAOS_ERAS:
        from vibe.cardano.protocol.tpraos.header import decode_bheader as dec
    else:
        from vibe.cardano.protocol.praos.header import decode_header as dec
    raw = decode_full(ERA_PROT_VER_LOW[era_name(era_index)], "Header", dec, raw_header)
    return HardForkHeader(era_index, ShelleyHeader(raw, p_header_hash(raw)))


class HardForkVolatileCodec:
    """The :class:`~vibe.cardano.storage.volatile_db.types.VolatileDbCodec` of ``HardForkBlock``.

    Constructing it registers the strict Shelley-based block decoders
    (:func:`vibe.cardano.ledger.eras.block.register_block_decoders`, idempotent):
    the ``CardanoCodecConfig`` half Haskell selects by type. A body with
    transactions decodes only once the era's transaction part decoders are
    registered (m7.1.12b, m7.1.15); until then its decode raises
    ``NotImplementedError``, which stops an open (never a truncation).
    """

    __slots__ = ()

    def __init__(self) -> None:
        from vibe.cardano.ledger.eras.block import register_block_decoders

        register_block_decoders()

    def encode_disk(self, blk: HardForkBlock) -> bytes:
        """``encodeDiskHfcBlock`` (N:159-180) of the block's envelope.

        A Byron block is ``encodeByronBlock`` (BL:172-185): ``[0|1,
        annotation]``, the bytes the block was read from with no HFC tag
        added (Byron's tags 0 and 1 are the HFC's). For a Shelley-based block
        the envelope's era block keeps the bytes it was read from, and
        :func:`~vibe.cardano.serialization.cardano_block.encode_disk_block`
        writes them under a canonical list head, as Haskell writes the
        memoised header and body parts (``toEraCBOR``, B:314-318).

        Raises:
            ValueError: a Shelley-based block has no envelope (it was not
                decoded from bytes).
        """
        if blk.era_index == CardanoEra.BYRON:
            from vibe.cardano.consensus.byron.serialisation import encode_byron_block

            return encode_byron_block(blk.block)
        if blk.envelope is None:
            raise ValueError("encodeDisk: a HardForkBlock without its envelope bytes")
        return encode_disk_block(blk.envelope)

    def decode_disk(self, raw: bytes) -> HardForkBlock:
        """``decodeDiskHfcBlock`` (N:181-207) of exactly ``raw``, then ``mkShelleyBlock``.

        The value is the block type block fetch delivers and the forge builds,
        :class:`HardForkBlock`, with ``getHeader`` (HardFork/Combinator/Block.hs:58-60).
        A Byron block or EBB is Byron's ``ByronBlock`` (BL:209-242).

        Raises the strict codec's ``DecoderError`` (``DecoderErrorLeftover`` for
        trailing bytes), ``ByronBlockNotSupported`` for Byron until
        ``register_byron_codecs`` runs, and ``UnsupportedEra`` for Dijkstra.
        """
        envelope, value = decode_full(MIN_VERSION, "CardanoBlock", decode_disk_block_strict, raw)
        return hard_fork_block(envelope.era_index, value, envelope)

    def decode_disk_dep(self, ctxt: object, raw_header: bytes) -> HardForkHeader:
        """``decodeDiskDep`` of the header sliced out of a block (SD:83-91).

        ``ctxt`` is the :class:`~vibe.cardano.serialization.cardano_block.NestedCtxt`
        :meth:`get_nested_ctxt` kept.
        """
        if not isinstance(ctxt, NestedCtxt):
            raise TypeError(f"decodeDiskDep: not a NestedCtxt: {ctxt!r}")
        return _decode_era_header(ctxt, raw_header)

    def get_nested_ctxt(self, blk: HardForkBlock) -> NestedCtxt:
        """``unnest (getHeader blk)`` (VolatileDB/Impl/Parser.hs:98-99).

        ``CtxtShelley`` at a Shelley-based era. For Byron
        ``CtxtByronBoundary`` / ``CtxtByronRegular`` with
        ``byronHeaderBlockSizeHint`` of ``getHeader``: the block's length
        plus 9 (BL:112-118, BB:154-174), not the stored size the
        ImmutableDB's ``reconstructNestedCtxt`` gives (gap entry "a Byron
        block's nested context carries a different size in the ImmutableDB
        and the VolatileDB", ``docs/specs/gaps/storage.md``).
        """
        if era_of_index(blk.era_index) == CardanoEra.BYRON:
            return unnest_header(cardano_chain_sel.get_header(blk))[0]
        return NestedCtxt(blk.era_index)

    def get_binary_block_info(self, blk: HardForkBlock) -> tuple[int, int]:
        """``getHfcBinaryBlockInfo`` (N:224-248).

        Byron: ``byronBinaryBlockInfo`` unshifted (BL:280-291), ``(3, length
        of the header's annotation)``. A Shelley-based block: ``(3, header
        size)``, ``shelleyBinaryBlockInfo`` shifted by 2.
        """
        if blk.era_index == CardanoEra.BYRON:
            from vibe.cardano.consensus.byron.serialisation import byron_binary_block_info

            return byron_binary_block_info(blk.block)
        if blk.envelope is None:
            raise ValueError("getBinaryBlockInfo: a HardForkBlock without its envelope bytes")
        return binary_block_info(blk.envelope)

    def block_hash(self, blk: HardForkBlock) -> bytes:
        """``blockHash``: the cached ``byronBlockHash`` or ``shelleyBlockHeaderHash``."""
        return blk.get_header_fields().hash  # type: ignore[no-any-return]

    def block_slot(self, blk: HardForkBlock) -> int:
        """``blockSlot``."""
        return blk.get_header_fields().slot  # type: ignore[no-any-return]

    def block_no(self, blk: HardForkBlock) -> int:
        """``blockNo``."""
        return blk.get_header_fields().block_no  # type: ignore[no-any-return]

    def block_prev_hash(self, blk: HardForkBlock) -> ChainHash:
        """``blockPrevHash`` through ``getHeader`` (``GetPrevHash``, HardFork/Combinator/Block.hs:110-118)."""
        return cardano_chain_sel.get_header(blk).header_prev_hash()  # type: ignore[no-any-return]

    def block_to_is_ebb(self, blk: HardForkBlock) -> bool:
        """``blockToIsEBB``: ``headerToIsEBB . getHeader``; a Byron EBB only (Block/Abstract.hs:181-182)."""
        return cardano_chain_sel.header_to_is_ebb(cardano_chain_sel.get_header(blk))  # type: ignore[no-any-return]


def unnest_header(hdr: HardForkHeader) -> tuple[NestedCtxt, bytes]:
    """``unnest`` then ``encodeDiskDep``: the header's nested context and its bytes in its block.

    For a Byron header the context is ``CtxtByronBoundary`` /
    ``CtxtByronRegular`` with the header's ``byronHeaderBlockSizeHint``
    (BL:112-118), and the bytes are ``encodeByronRegularHeader`` /
    ``encodeByronBoundaryHeader``, the header's annotation, the bytes it has
    inside its block (BS:233-242). For a Shelley-based header the context is
    the era (``CtxtShelley``) and the bytes are ``encodeShelleyHeader``, the
    header's memoised bytes
    (ouroboros-consensus-cardano ``src/shelley/Ouroboros/Consensus/Shelley/Node/Serialisation.hs:80-86``;
    ``EncodeDiskDep (NestedCtxt Header) (HardForkBlock xs)``, SD:72-81). The
    followers serve them as ``GetRawHeader`` / ``GetNestedCtxt``
    (Follower.hs:342-348).
    """
    from vibe.cardano.binary.memo_bytes import original_bytes

    if era_of_index(hdr.era_index) == CardanoEra.BYRON:
        byron = hdr.header
        ctxt = NestedCtxt(hdr.era_index, ByronHeaderCtxt(byron.is_ebb, byron.block_size_hint))
        return ctxt, byron.annotation
    return NestedCtxt(hdr.era_index), original_bytes(hdr.header.shelley_header_raw)


class HardForkImmutableCodec:
    """The :class:`~vibe.cardano.storage.immutable_db.impl.ImmutableDbCodec` of ``HardForkBlock``.

    The ImmutableDB's view of the instances :class:`HardForkVolatileCodec`
    implements (module docstring), plus the two the ImmutableDB alone reads:
    ``reconstructHfcPrefixLen`` / ``reconstructHfcNestedCtxt`` (N:209-222),
    which find a header's context from a block's first bytes, and the extent
    of one block in a chunk file (the incremental ``decodeDisk``,
    ``withStreamIncrementalOffsets``, Util/CBOR.hs:245-310).

    Byron blocks and EBBs decode through Byron's registered decoders
    (M7.7.9c; ``ByronBlockNotSupported`` until ``register_byron_codecs``
    runs, which is not a ``DecoderError``: the chunk parser lets it out and
    the open stops instead of truncating).
    """

    __slots__ = ("_vol",)

    def __init__(self) -> None:
        self._vol = HardForkVolatileCodec()

    def encode_disk(self, blk: HardForkBlock) -> bytes:
        """``encodeDiskHfcBlock`` (N:159-180); see :meth:`HardForkVolatileCodec.encode_disk`."""
        return self._vol.encode_disk(blk)

    def get_binary_block_info(self, blk: HardForkBlock) -> BinaryBlockInfo:
        """``getHfcBinaryBlockInfo`` (N:224-248) as the ImmutableDB's record."""
        offset, size = self._vol.get_binary_block_info(blk)
        return BinaryBlockInfo(offset, size)

    def decode_disk(self, raw: bytes) -> HardForkBlock:
        """``decodeDiskHfcBlock`` (N:181-207); see :meth:`HardForkVolatileCodec.decode_disk`."""
        return self._vol.decode_disk(raw)

    def reconstruct_prefix_len(self) -> int:
        """``reconstructHfcPrefixLen _ = PrefixLen 2`` (N:209)."""
        return RECONSTRUCT_PREFIX_LEN

    def reconstruct_nested_ctxt(self, prefix: bytes, block_size: int) -> NestedCtxt:
        """``reconstructHfcNestedCtxt`` (N:211-222): the era from the envelope's tag.

        Raises ``ValueError`` for an unknown tag (Haskell's ``error
        "CardanoBlock: invalid prefix"``).
        """
        return reconstruct_nested_ctxt(prefix, block_size)

    def decode_disk_dep(self, ctxt: object, raw_header: bytes) -> HardForkHeader:
        """``decodeDiskDep`` (SD:83-91); see :meth:`HardForkVolatileCodec.decode_disk_dep`."""
        return self._vol.decode_disk_dep(ctxt, raw_header)

    def disk_block_size(self, buf: object, offset: int) -> int:
        """The size of the one CBOR item (the ``[tag, block]`` envelope) at ``offset`` of ``buf``.

        Raises a ``DecoderError`` when ``buf`` holds no complete, well-formed
        item there (``DeserialiseFailure`` of the incremental decoder).
        """
        return cbor_item_end(buf, offset) - offset

    def block_prev_hash(self, blk: HardForkBlock) -> ChainHash:
        """``blockPrevHash`` (``GetPrevHash``, HardFork/Combinator/Block.hs:110-118)."""
        return self._vol.block_prev_hash(blk)
