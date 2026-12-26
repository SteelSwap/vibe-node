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
    """The Cardano ``volCheckIntegrity`` (and ``immCheckIntegrity``):
    ``nodeCheckIntegrity (configStorage cfg)``, which ``openChainDB`` gives
    both block stores (Node.hs:869-879).

    For a Shelley-based block it is ``verifyBlockIntegrity`` (the header's KES
    signature, then the body hash): see
    :func:`vibe.cardano.consensus.hardfork.combinator.init_storage.node_check_integrity`,
    which also says where it raises (Byron until m7.4.27, Dijkstra, a body
    Haskell cannot build) and why a block the era decoder rejects answers
    ``False``. ``parseBlockFile`` runs it on every block under ``ValidateAll``
    (Parser.hs:98-107), ``GET_VERIFIED_BLOCK`` on the block it reads
    (Impl.hs:308-314).

    Haskell: ``nodeCheckIntegrity`` of the HFC block, which dispatches to
    the era
    (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Node/InitStorage.hs:32-41);
    for a Shelley-based era ``verifyBlockIntegrity
    (shelleyStorageConfigSlotsPerKESPeriod cfg)``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/Common.hs:113-114,
    .../Shelley/Ledger/Integrity.hs:15-22).
    """
    from vibe.cardano.consensus.hardfork.combinator.init_storage import (
        CardanoStorageConfig,
        node_check_integrity,
    )

    cfg = CardanoStorageConfig(slots_per_kes_period)

    def check(blk: CardanoDiskBlock) -> bool:
        return node_check_integrity(cfg, blk)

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
