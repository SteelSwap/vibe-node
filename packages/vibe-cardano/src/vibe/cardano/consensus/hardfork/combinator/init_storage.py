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
  ``.../Byron/Ledger/Integrity.hs:63-67``): not ported, the Byron ledger and
  PBFT block config are m7.4.27 (byron-ledger-pbft, DEFER-LOW);
* the storage config: ``CardanoStorageConfig`` gives every Shelley-based era
  ``ShelleyStorageConfig tpraosSlotsPerKESPeriod k`` or ``praosSlotsPerKESPeriod``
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
    from vibe.cardano.storage.cardano_disk import CardanoDiskBlock

__all__ = ["CardanoStorageConfig", "node_check_integrity"]

BYRON_INTEGRITY_OWNER = "m7.4.27 byron-ledger-pbft"
"""The module that ports Byron's ``verifyBlockIntegrity`` (Byron/Ledger/Integrity.hs:63-67)."""


@dataclass(frozen=True, slots=True)
class CardanoStorageConfig:
    """The part of ``StorageConfig (CardanoBlock c)`` the integrity check reads.

    Attributes:
        slots_per_kes_period: ``shelleyStorageConfigSlotsPerKESPeriod`` of
            every Shelley-based era (the Shelley genesis's
            ``slotsPerKESPeriod``; Cardano/Node.hs:866-876). Byron's
            ``BlockConfig`` (protocol magic, genesis) is added by m7.4.27.
    """

    slots_per_kes_period: int


def node_check_integrity(cfg: CardanoStorageConfig, blk: CardanoDiskBlock) -> bool:
    """Whether ``blk`` is not corrupt: Haskell's ``nodeCheckIntegrity`` of the
    hard fork block.

    Dispatches on the block's era (its disk tag, ``decodeDiskHfcBlock``,
    Cardano/Node.hs:181-207) as InitStorage.hs:32-41 does:

    * tags 2 to 7 (Shelley to Conway): the era block is decoded with the era's
      decoder at its ``eraProtVerLow`` (``decodeShelleyBlock = eraDecoder
      @era (runAnnotator <$> decCBOR)``, Shelley/Ledger/Block.hs:320-327),
      wrapped by ``mkShelleyBlock`` (Block.hs:172-180) and checked with
      ``verifyBlockIntegrity`` (Shelley/Ledger/Integrity.hs:15-22): the
      header's KES signature, then ``blockMatchesHeader``;
    * tags 0 and 1 (Byron): raises ``NotImplementedError`` naming m7.4.27;
    * tag 8 (Dijkstra): raises ``UnsupportedEra``.

    A block the era decoder rejects (``DecoderError``) answers ``False``. In
    Haskell such a block is never handed to the check: ``decodeDisk`` fails
    in ``withStreamIncrementalOffsets`` (Util/CBOR.hs:298-300) and the store
    truncates at the same offset as a ``BlockReadErr``; the adapter that
    decoded it here is lenient (M7.1.7). The file and index then come out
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
        NotImplementedError: a Byron block (tags 0 and 1), until m7.4.27.
        UnsupportedEra: a Dijkstra block (tag 8; upgrade track).
        ZeroDivisionError: ``slots_per_kes_period`` is 0 (Haskell's ``div``).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import MIN_VERSION, DecoderError
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name, era_of_block_tag
    from vibe.cardano.consensus.shelley.block import mk_shelley_block
    from vibe.cardano.consensus.shelley.integrity import verify_block_integrity
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.serialization import cardano_block as cb

    era, _is_ebb = era_of_block_tag(blk.header.disk_tag)  # Dijkstra: UnsupportedEra
    if era is CardanoEra.BYRON:
        raise NotImplementedError(
            "Byron nodeCheckIntegrity (verifyBlockIntegrity, Byron/Ledger/Integrity.hs:63-67) "
            f"is not ported ({BYRON_INTEGRITY_OWNER}); block {blk.header.hash.hex()}"
        )
    name = era_name(int(era))
    try:
        envelope = decode_full(MIN_VERSION, "CardanoBlock", cb.decode_disk_block, blk.raw)
        ledger_block = decode_full(
            lb.era_version(name), "Block", lambda d: lb.decode_block(d, name), envelope.raw
        )
    except DecoderError:
        return False
    return verify_block_integrity(cfg.slots_per_kes_period, mk_shelley_block(ledger_block))
