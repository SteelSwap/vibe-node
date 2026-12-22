"""The ImmutableDB's codec of Cardano blocks (``ImmutableDbCodec``), over the
temporary disk-block adapter :mod:`vibe.cardano.storage.cardano_disk` it
shares with the VolatileDB. Both give way to ``CardanoBlock`` when M7.1.7
(cardano-envelope-codecs) lands.

Haskell counterparts (``N`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs):
``encodeDiskHfcBlock`` (N:159-180), ``decodeDiskHfcBlock`` (N:181-207),
``reconstructHfcPrefixLen`` and ``reconstructHfcNestedCtxt`` (N:209-222),
``getHfcBinaryBlockInfo`` (N:224-248), and for one era ``shelleyBinaryBlockInfo``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:329-338).
"""

from __future__ import annotations

from typing import Any

from vibe.cardano.network.block import ChainHash
from vibe.cardano.serialization.cardano_block import RECONSTRUCT_PREFIX_LEN
from vibe.cardano.storage.cardano_disk import (
    CardanoDiskBlock,
    CardanoDiskHeader,
    CardanoNestedCtxt,
    cbor_item_end,
    decode_cardano_disk_block,
    decode_cardano_disk_header,
)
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

    def disk_block_size(self, buf: Any, offset: int) -> int:
        """The size of the block whose disk encoding starts at ``offset`` of
        ``buf``: one CBOR data item (:func:`cbor_item_end`).
        """
        return cbor_item_end(buf, offset) - offset

    def block_prev_hash(self, blk: CardanoDiskBlock) -> ChainHash:
        """Haskell: ``blockPrevHash`` (Block/Abstract.hs:153-154)."""
        return blk.header.prev_hash
