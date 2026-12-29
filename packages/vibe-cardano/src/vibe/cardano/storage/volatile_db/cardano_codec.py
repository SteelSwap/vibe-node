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
from typing import TYPE_CHECKING, Any

from vibe.cardano.network.block import ChainHash
from vibe.cardano.storage.cardano_disk import (
    CardanoDiskBlock,
    CardanoDiskHeader,
    CardanoNestedCtxt,
    decode_cardano_disk_block,
    decode_cardano_disk_header,
)

if TYPE_CHECKING:
    from vibe.cardano.consensus.byron.integrity import ByronBlockConfig

__all__ = [
    "CardanoDiskBlock",
    "CardanoDiskHeader",
    "CardanoNestedCtxt",
    "CardanoVolatileCodec",
    "cardano_check_integrity",
    "decode_cardano_disk_block",
    "decode_cardano_disk_header",
]


def cardano_check_integrity(
    slots_per_kes_period: int, byron: ByronBlockConfig | None = None
) -> Callable[[CardanoDiskBlock], bool]:
    """The legacy adapter's ``checkIntegrity``: the disk block decoded to a
    ``HardForkBlock``, then the one ``nodeCheckIntegrity`` port.

    Haskell has one predicate, ``nodeCheckIntegrity (configStorage cfg)``,
    which ``openChainDB`` passes as both ``immCheckIntegrity`` and
    ``volCheckIntegrity`` (Consensus/Node.hs:869-879; ``completeChainDbArgs``,
    ChainDB/Impl/Args.hs:196-219),
    on the store's own decoded block. The stores this adapter serves
    (:class:`CardanoVolatileCodec`, the ImmutableDB's ``CardanoImmutableCodec``)
    decode only the envelope and the header (:class:`CardanoDiskBlock`), so
    the check decodes the era block from ``blk.raw`` as ``decodeDiskHfcBlock``
    would (Cardano/Node.hs:181-207) and hands it to
    :func:`vibe.cardano.consensus.hardfork.combinator.init_storage.node_check_integrity`:

    * Byron (disk tags 0 and 1, era index 0): ``[0|1, block]`` decoded with
      ``decodeByronBoundaryBlock``/``decodeByronRegularBlock epochSlots`` at
      the epoch size of ``byron`` (``mkByronCodecConfig`` and
      ``byronEpochSlots`` are both ``configEpochSlots`` of the one genesis,
      Byron/Ledger/Config.hs:65-66, 77-81). The adapter decoded the same bytes
      with the same decoders before the store called the check, so a decoder
      failure here propagates. Without ``byron``, ``NoByronStorageConfig``;
    * the Shelley-based eras: the era's registered strict block decoder
      (``decodeShelleyBlock``, Shelley/Ledger/Block.hs:320-327) and
      ``mkShelleyBlock``. A block the strict decoder refuses answers
      ``False``: Haskell's ``decodeDisk`` would already have failed inside the
      parser (``withStreamIncrementalOffsets``'s ``go``, Util/CBOR.hs:277-300), which
      truncates at the same offset with ``BlockReadErr`` / ``ChunkErrRead``;
      the lenient adapter passes the block and the open truncates there with
      ``BlockCorruptedErr`` / ``ChunkErrCorrupt`` (gap entry,
      docs/specs/gaps/storage.md). ``AlignedValidFlagsError`` is raised, as
      Haskell's value is bottom there under either policy;
    * Dijkstra: ``UnsupportedEra``.

    Deleted with the adapter (M7.1.7 / M7.1.14); the ported ChainDB opens its
    stores with ``HardForkBlock`` codecs and calls ``node_check_integrity``
    directly (``node/chain_db_open.py``).

    Raises:
        AlignedValidFlagsError: see above.
        NoByronStorageConfig: a Byron block and ``byron`` is ``None``.
        UnsupportedEra: a Dijkstra block.
        ZeroDivisionError: ``slots_per_kes_period`` is 0 (Haskell's ``div``).
    """
    from vibe.cardano.consensus.hardfork.combinator.init_storage import (
        CardanoStorageConfig,
        node_check_integrity,
    )

    cfg = CardanoStorageConfig(slots_per_kes_period, byron)

    def check(blk: CardanoDiskBlock) -> bool:
        hfb = _hard_fork_block_of_disk(cfg, blk)
        return False if hfb is None else node_check_integrity(cfg, hfb)

    return check


def _hard_fork_block_of_disk(cfg: Any, blk: CardanoDiskBlock) -> Any:
    """``decodeDiskHfcBlock`` of the adapter block's bytes, or ``None`` when the
    Shelley-based era's strict decoder refuses them (see :func:`cardano_check_integrity`).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.consensus.hardfork.cardano.eras import (
        DIJKSTRA_ERA_INDEX,
        UnsupportedEra,
        era_index_of_block_tag,
    )
    from vibe.cardano.consensus.hardfork.combinator.init_storage import NoByronStorageConfig
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import hard_fork_block
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.ledger.eras.alonzo.block_body import AlignedValidFlagsError
    from vibe.cardano.serialization import cardano_block as cb

    raw = blk.raw
    if len(raw) > 1 and raw[0] == 0x82 and raw[1] <= 8:
        # The envelope Haskell writes (encodeDiskHfcBlock, N:159-180). Not
        # cardano_block.decode_disk_block, whose decodeTerm-rules skip refuses
        # a Plutus bignum over a chunked byte string (VNODE-763).
        era_index = era_index_of_block_tag(raw[1])[0]
    else:
        era_index = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block, raw).era_index
    if era_index == 0:
        from vibe.cardano.consensus.byron import serialisation as byron

        if cfg.byron is None:
            raise NoByronStorageConfig(
                "nodeCheckIntegrity of a Byron block needs the Byron BlockConfig "
                "(CardanoStorageConfig has no Byron genesis entry)"
            )
        codec = byron.ByronCodecConfig(cfg.byron.epoch_slots)
        value = decode_full(
            Version(0), "ByronBlock", lambda d: byron.decode_byron_block(codec, d), raw
        )
        return hard_fork_block(0, value)
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra(f"nodeCheckIntegrity of a Dijkstra block {blk.header.hash.hex()}")
    # ``decodeDisk``: the era's registered block decoder, with its landed
    # transaction decoders (not lb.decode_block's raw transaction slices, which
    # cut with decodeTerm's rules; VNODE-763).
    lb.register_block_decoders()
    try:
        envelope, value = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block_strict, raw)
        return hard_fork_block(envelope.era_index, value, envelope)
    except AlignedValidFlagsError:
        raise
    except Exception:
        return None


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
