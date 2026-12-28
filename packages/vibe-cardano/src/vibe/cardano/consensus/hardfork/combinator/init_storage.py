"""``nodeCheckIntegrity`` of the Cardano hard fork block: the integrity check
both block stores are opened with.

Haskell (``OC`` = ouroboros-consensus 88ae3dbc):

* ``instance NodeInitStorage (HardForkBlock xs)``, ``nodeCheckIntegrity``:
  "Dispatch based on the era" (OC
  ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Node/InitStorage.hs:32-41``),
  ``hczipWith`` of each era's storage config with the block's ``NS``;
* the Shelley-based eras: ``nodeCheckIntegrity cfg = verifyBlockIntegrity
  (shelleyStorageConfigSlotsPerKESPeriod cfg)`` (OC
  ``ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/Common.hs:113-114``),
  :func:`vibe.cardano.consensus.shelley.integrity.verify_block_integrity`;
* Byron: ``nodeCheckIntegrity = verifyBlockIntegrity . getByronBlockConfig``
  (OC ``ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Node.hs:333``,
  ``.../Byron/Ledger/Integrity.hs:63-68``),
  :func:`vibe.cardano.consensus.byron.integrity.verify_block_integrity` (m7.3.8d);
* the storage config: ``CardanoStorageConfig`` gives Byron ``configStorage
  topLevelConfigByron``, which is ``ByronStorageConfig blockConfig`` of
  ``protocolInfoByron`` (OC N:866-867; Byron/Node.hs:236, 257), and every
  Shelley-based era ``ShelleyStorageConfig tpraosSlotsPerKESPeriod k`` or
  ``praosSlotsPerKESPeriod``
  (OC ``ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:866-876``),
  both ``sgSlotsPerKESPeriod`` of the Shelley genesis and asserted equal (N:630, N:1014),
  so one number serves every era here;
* the user: ``openChainDB`` passes ``nodeCheckIntegrity (configStorage cfg)``
  as both ``immCheckIntegrity`` and ``volCheckIntegrity`` (OC
  ``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:869-879``).

The block is the storage adapter's
:class:`~vibe.cardano.storage.cardano_disk.CardanoDiskBlock` (its ``raw`` is
the whole disk encoding), the block type of both stores' codecs until M7.1.7
(cardano-envelope-codecs) gives them ``CardanoBlock``. Haskell's ``blk`` is
already the era's fully decoded ``ShelleyBlock``; the adapter only located the
header, so the era block is decoded here with the era's own decoder.

Implementation module (no contract marker): created by m7.2.6b.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibe.cardano.consensus.byron.integrity import ByronBlockConfig
    from vibe.cardano.storage.cardano_disk import CardanoDiskBlock

__all__ = ["CardanoStorageConfig", "NoByronStorageConfig", "node_check_integrity"]


class NoByronStorageConfig(ValueError):
    """A Byron block reached a :class:`CardanoStorageConfig` built without
    Byron's entry (no Byron genesis was given).

    Haskell's ``CardanoStorageConfig`` always holds the Byron
    ``StorageConfig`` (Cardano/Node.hs:866-867); a config without it is a
    caller error here (tests and tools that open stores of Shelley-based
    blocks only), not a verdict on the block.
    """


@dataclass(frozen=True, slots=True)
class CardanoStorageConfig:
    """The part of ``StorageConfig (CardanoBlock c)`` the integrity check reads.

    Attributes:
        slots_per_kes_period: ``shelleyStorageConfigSlotsPerKESPeriod`` of
            every Shelley-based era (the Shelley genesis's
            ``slotsPerKESPeriod``; Cardano/Node.hs:866-876).
        byron: ``getByronBlockConfig`` of Byron's ``ByronStorageConfig``
            (Byron/Ledger/Config.hs:87-88), the two projections
            ``verifyBlockIntegrity`` reads: the node builds it from the Byron
            genesis (``node/run.py`` ``node_byron_block_config``). ``None``
            for a store opened without a Byron genesis; a Byron block then
            raises :class:`NoByronStorageConfig`.
    """

    slots_per_kes_period: int
    byron: ByronBlockConfig | None = None


def node_check_integrity(cfg: CardanoStorageConfig, blk: CardanoDiskBlock) -> bool:
    """Whether ``blk`` is not corrupt: Haskell's ``nodeCheckIntegrity`` of the
    hard fork block.

    Dispatches on the block's era (the envelope's era index, as
    ``decodeDiskHfcBlock`` reads the tag, Cardano/Node.hs:181-207) as
    InitStorage.hs:31-41 does:

    * Shelley to Conway: the era block is decoded with the era's decoder at
      its ``eraProtVerLow`` (``decodeShelleyBlock = eraDecoder @era
      (runAnnotator <$> decCBOR)``, Shelley/Ledger/Block.hs:320-327), as the
      block-integrity oracle test decodes it (``cb.decode_disk_block``, then
      the era's ``Block`` decoder), wrapped by ``mkShelleyBlock``
      (Block.hs:172-180) and checked with ``verifyBlockIntegrity``
      (Shelley/Ledger/Integrity.hs:15-22): the header's KES signature, then
      ``blockMatchesHeader``;
    * Byron, disk tags 0 (EBB) and 1 (main block), both era index 0
      (``verifyBlockIntegrity . getByronBlockConfig``, Byron/Node.hs:333):
      Byron's disk encoding is the block's own ``[0|1, block]`` (no HFC
      envelope, ``encodeDiskHfcBlock``, N:159-180), so the whole disk bytes
      decode with ``decodeByronBoundaryBlock``/``decodeByronRegularBlock
      epochSlots`` as ``decodeDiskHfcBlock`` dispatches them (N:194-196;
      ``decCBORABlockOrBoundary`` reads the same tag), at the epoch size of
      the config (``mkByronCodecConfig`` and ``byronEpochSlots`` are both
      ``configEpochSlots`` of the one genesis, Byron/Ledger/Config.hs:65-66,
      77-81), and the answer is
      :func:`~vibe.cardano.consensus.byron.integrity.verify_block_integrity`'s:
      the block signature, the header's protocol magic against the genesis's,
      the body against the header's proof; always ``True`` for an EBB,
      which has nothing to verify (Byron/Ledger/Integrity.hs:58-68).
      Without a Byron entry in ``cfg``, :class:`NoByronStorageConfig`;
    * Dijkstra: raises ``UnsupportedEra``, as the decoders do.

    A block whose envelope or era block does not decode (the decoder's
    :class:`~vibe.cardano.binary.decoding.DecoderError`, Haskell's
    ``DecoderError`` / ``DeserialiseFailure``) is ``False``; any other
    exception is not a verdict and propagates. On the node's path
    this is unreachable in Haskell: ``decodeDisk`` already fails inside the
    parser (``withStreamIncrementalOffsets``, Util/CBOR.hs:298-300), which
    truncates at the same offset with ``BlockReadErr`` / ``ChunkErrRead``;
    here the lenient disk adapter (M7.1.7) can pass a block the strict era
    decoder refuses, and the open then truncates at that block with
    ``BlockCorruptedErr`` / ``ChunkErrCorrupt``. The file and index come out
    the same; only the trace constructor differs (gap entry,
    docs/specs/gaps/storage.md). The transactions are decoded as raw slices
    (``RAW_TX_PARTS``) until their strict decoders are registered (m7.1.12b,
    m7.1.15).

    Raises:
        AlignedValidFlagsError: an Alonzo-family body whose IsValid indices
            are in range but not strictly ascending. Haskell's block value is
            bottom there (``alignedValidFlags`` calls ``Seq.replicate`` with a
            negative count while ``runAnnotator`` builds the transactions,
            Alonzo/BlockBody/Internal.hs:233, 248-251, 284-291), so its
            ``decodeDisk`` throws ``ErrorCall`` out of the store's open under
            either validation policy; it is not a ``False``.
        NoByronStorageConfig: a Byron block and ``cfg.byron`` is ``None``.
        UnsupportedEra: a Dijkstra block (upgrade track).
        ZeroDivisionError: ``slots_per_kes_period`` is 0 (Haskell's ``div``).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import DecoderError, Version
    from vibe.cardano.consensus.hardfork.cardano.eras import (
        DIJKSTRA_ERA_INDEX,
        UnsupportedEra,
        era_index_of_block_tag,
    )
    from vibe.cardano.consensus.shelley.block import mk_shelley_block
    from vibe.cardano.consensus.shelley.integrity import verify_block_integrity
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.serialization import cardano_block as cb

    raw = blk.raw
    if len(raw) > 1 and raw[0] == 0x82 and raw[1] <= 8:
        # The envelope Haskell writes (encodeDiskHfcBlock, N:159-180). Not
        # cardano_block.decode_disk_block, whose decodeTerm-rules skip refuses
        # a Plutus bignum over a chunked byte string (VNODE-763).
        era_index = era_index_of_block_tag(raw[1])[0]
    else:
        try:
            era_index = decode_full(
                Version(0), "CardanoBlock", cb.decode_disk_block, raw
            ).era_index
        except DecoderError:
            # An envelope decodeDiskHfcBlock rejects (N:181-207): a decode
            # failure, so False, as for the era block below.
            return False
    if era_index == 0:
        return _byron_check_integrity(cfg, blk.raw)
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra(f"nodeCheckIntegrity of a Dijkstra block {blk.header.hash.hex()}")
    # ``decodeDisk``: the era's registered block decoder, with its landed
    # transaction decoders (not lb.decode_block's raw transaction slices, which
    # cut with decodeTerm's rules; VNODE-763).
    lb.register_block_decoders()
    try:
        _env, value = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block_strict, raw)
    except DecoderError:
        # The era decoder's failure (Haskell's DecoderError /
        # DeserialiseFailure). Not reachable on the node's path in Haskell
        # (see above). Any other exception is not a verdict and propagates;
        # AlignedValidFlagsError among them, from mk_shelley_block below,
        # as Haskell throws there under either policy (see Raises).
        return False
    shelley_block = mk_shelley_block(value)
    return verify_block_integrity(cfg.slots_per_kes_period, shelley_block)


def _byron_check_integrity(cfg: CardanoStorageConfig, raw: bytes) -> bool:
    """Byron's ``nodeCheckIntegrity = verifyBlockIntegrity . getByronBlockConfig``
    (Byron/Node.hs:333) on a Byron block's disk bytes (``[0|1, block]``).

    The disk adapter (:func:`~vibe.cardano.storage.cardano_disk.decode_cardano_disk_block`)
    decoded the same bytes with the same Byron decoders before the store
    called the check, so a decoder failure here is not a verdict: it
    propagates.
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.consensus.byron import integrity as byron_integrity
    from vibe.cardano.consensus.byron import serialisation as byron

    if cfg.byron is None:
        raise NoByronStorageConfig(
            "nodeCheckIntegrity of a Byron block needs the Byron BlockConfig "
            "(CardanoStorageConfig has no Byron genesis entry)"
        )
    codec = byron.ByronCodecConfig(cfg.byron.epoch_slots)
    blk = decode_full(Version(0), "ByronBlock", lambda d: byron.decode_byron_block(codec, d), raw)
    return byron_integrity.verify_block_integrity(cfg.byron, blk)
