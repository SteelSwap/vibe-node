"""The VolatileDB's codec of Cardano blocks (``VolatileDbCodec``) and its
``volCheckIntegrity``, over the temporary disk-block adapter
:mod:`vibe.cardano.storage.cardano_disk` it shares with the ImmutableDB. Both
give way to ``CardanoBlock`` when M7.1.7 (cardano-envelope-codecs) lands.

Haskell counterparts (``N`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs):
``encodeDiskHfcBlock`` (N:159-180), ``decodeDiskHfcBlock`` (N:181-207),
``reconstructHfcPrefixLen`` and ``reconstructHfcNestedCtxt`` (N:209-222),
``getHfcBinaryBlockInfo`` (N:224-248), and for one era ``shelleyBinaryBlockInfo``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:329-338).
"""

from __future__ import annotations

from collections.abc import Callable

from vibe.cardano.network.block import ChainHash
from vibe.cardano.storage.cardano_disk import (
    CardanoDiskBlock,
    CardanoDiskHeader,
    CardanoNestedCtxt,
    decode_cardano_disk_block,
    decode_cardano_disk_header,
)

__all__ = [
    "CardanoDiskBlock",
    "CardanoDiskHeader",
    "CardanoNestedCtxt",
    "CardanoVolatileCodec",
    "cardano_check_integrity",
    "decode_cardano_disk_block",
    "decode_cardano_disk_header",
]


def cardano_check_integrity(slots_per_kes_period: int) -> Callable[[CardanoDiskBlock], bool]:
    """The Cardano ``nodeCheckIntegrity``: the ``checkIntegrity`` predicate
    both stores get, ``immCheckIntegrity`` and ``volCheckIntegrity``
    (``completeChainDbArgs``,
    vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Args.hs:201,211,219;
    ``openChainDB`` passes ``nodeCheckIntegrity (configStorage cfg)``,
    vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:869-879).

    The HFC instance dispatches on the block's era
    (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Node/InitStorage.hs:31-41).
    For a Shelley-based era it is ``verifyBlockIntegrity
    (shelleyStorageConfigSlotsPerKESPeriod cfg)``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/Common.hs:113-114),
    the header's KES signature and the body hash
    (.../Shelley/Ledger/Integrity.hs:15-22;
    :func:`vibe.cardano.consensus.shelley.integrity.verify_block_integrity`).
    The era block is decoded as the block-integrity oracle test decodes it
    (``cb.decode_disk_block``, then the era's ``Block`` decoder).

    Byron (``verifyBlockIntegrity . getByronBlockConfig``,
    .../Byron/Node.hs:333) is not ported (M7.3.8): a Byron block or EBB
    raises :class:`~vibe.cardano.consensus.hardfork.cardano.eras.ByronBlockNotSupported`
    (a ``NotImplementedError``) instead of passing or failing a block it
    cannot check, so the open stops before it truncates anything (gap entry
    "the Byron integrity check fails closed", docs/specs/gaps/storage.md). A
    Dijkstra block raises ``UnsupportedEra``, as the decoders do.

    A block that does not decode as its era is ``False``. On the node's path
    this is unreachable in Haskell: ``decodeDisk`` already fails inside the
    parser, which truncates at the same offset with ``BlockReadErr`` /
    ``ChunkErrRead``; here the lenient disk adapter can pass a block the
    strict era decoder refuses, and the open then truncates at that block
    with ``BlockCorruptedErr`` / ``ChunkErrCorrupt``.

    Raises:
        ZeroDivisionError: ``slots_per_kes_period`` is 0 (Haskell's ``div``).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.consensus.hardfork.cardano.eras import (
        DIJKSTRA_ERA_INDEX,
        ERA_NAMES,
        ByronBlockNotSupported,
        UnsupportedEra,
    )
    from vibe.cardano.consensus.shelley.block import mk_shelley_block
    from vibe.cardano.consensus.shelley.integrity import verify_block_integrity
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.serialization import cardano_block as cb

    def check(blk: CardanoDiskBlock) -> bool:
        disk = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block, blk.raw)
        if disk.era_index == 0:
            raise ByronBlockNotSupported(
                "nodeCheckIntegrity of a Byron block (Byron/Node.hs:333) is not "
                f"ported (M7.3.8): block {blk.header.hash.hex()}"
            )
        if disk.era_index == DIJKSTRA_ERA_INDEX:
            raise UnsupportedEra(f"nodeCheckIntegrity of a Dijkstra block {blk.header.hash.hex()}")
        era = ERA_NAMES[disk.era_index]
        try:
            shelley_block = mk_shelley_block(
                decode_full(
                    lb.era_version(era), "Block", lambda d: lb.decode_block(d, era), disk.raw
                )
            )
        except Exception:
            # Not reachable on the node's path in Haskell (see above).
            return False
        return verify_block_integrity(slots_per_kes_period, shelley_block)

    return check


class CardanoVolatileCodec:
    """The :class:`~.types.VolatileDbCodec` of Cardano blocks, over the
    adapter above.

    ``byron_epoch_slots`` is the Byron part of the codec config
    (``volCodecConfig``; ``ByronCodecConfig getByronEpochSlots``,
    Byron/Ledger/Config.hs:72-81). ``None`` decodes Byron blocks with the
    process's registered epoch size
    (:func:`~vibe.cardano.storage.cardano_disk.register_byron_codec_config`,
    set by the node at boot), and refuses them if none is registered.
    ``parseBlockFile ccfg`` (VolatileDB/Impl/Parser.hs:52-107) and every read
    decode through it.
    """

    __slots__ = ("byron_epoch_slots",)

    def __init__(self, byron_epoch_slots: int | None = None) -> None:
        self.byron_epoch_slots = byron_epoch_slots

    def encode_disk(self, blk: CardanoDiskBlock) -> bytes:
        """The original bytes (``encodeDiskHfcBlock``, N:159-180, re-emits them)."""
        return blk.raw

    def decode_disk(self, raw: bytes) -> CardanoDiskBlock:
        """Haskell: ``decodeDisk ccfg`` (``decodeDiskHfcBlock``, N:181-207)."""
        return decode_cardano_disk_block(raw, byron_epoch_slots=self.byron_epoch_slots)

    def decode_disk_dep(self, ctxt: object, raw_header: bytes) -> CardanoDiskHeader:
        assert isinstance(ctxt, CardanoNestedCtxt)
        return decode_cardano_disk_header(
            ctxt, raw_header, byron_epoch_slots=self.byron_epoch_slots
        )

    def get_nested_ctxt(self, blk: CardanoDiskBlock) -> CardanoNestedCtxt:
        """The era from the disk tag and, for Byron, the header's block size hint.

        Haskell: ``unnest (getHeader blk)`` (VolatileDB/Impl/Parser.hs:96-97).
        A Byron header's context is ``CtxtByronBoundary``/``CtxtByronRegular
        byronHeaderBlockSizeHint``, the block annotation's length plus 9
        (``getHeader``,
        vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/Block.hs:154-174),
        not the stored size the ImmutableDB's ``reconstructNestedCtxt`` gives
        (Byron/Node/Serialisation.hs:208-214). A Shelley-based context
        carries no size, so the block size is kept there.
        """
        hint = blk.byron_size_hint
        return CardanoNestedCtxt(blk.header.disk_tag, len(blk.raw) if hint is None else hint)

    def get_binary_block_info(self, blk: CardanoDiskBlock) -> tuple[int, int]:
        """Haskell: ``getHfcBinaryBlockInfo`` (N:224-248)."""
        return blk.header_offset, len(blk.header.raw)

    def block_hash(self, blk: CardanoDiskBlock) -> bytes:
        return blk.header.hash

    def block_slot(self, blk: CardanoDiskBlock) -> int:
        return blk.header.slot

    def block_no(self, blk: CardanoDiskBlock) -> int:
        return blk.header.block_no

    def block_prev_hash(self, blk: CardanoDiskBlock) -> ChainHash:
        return blk.header.prev_hash

    def block_to_is_ebb(self, blk: CardanoDiskBlock) -> bool:
        return blk.header.header_is_ebb() is not None
