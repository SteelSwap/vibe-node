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
    * Byron (``verifyBlockIntegrity . getByronBlockConfig``, Byron/Node.hs:333):
      not ported. A Byron block or EBB raises
      :class:`~vibe.cardano.consensus.hardfork.cardano.eras.ByronBlockNotSupported`
      (a ``NotImplementedError``) instead of passing or failing a block it
      cannot check, so the open stops before it truncates anything (gap entry
      "the Byron integrity check fails closed", docs/specs/gaps/storage.md;
      decided by Elder, 2026-12-26: under ``ValidateAllChunks`` a Byron block
      whose CRC does not match stops the open and truncates nothing, where
      Haskell would verify and keep it, until the S1/S3/S5 lane's next wave
      ports Byron's ``verifyBlockIntegrity``, an M7.3.8 part);
    * Dijkstra: raises ``UnsupportedEra``, as the decoders do.

    A block that does not decode as its era is ``False``. On the node's path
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
        ByronBlockNotSupported: a Byron block, until the Byron check is
            ported (M7.3.8, with the Byron ledger m7.4.27).
        UnsupportedEra: a Dijkstra block (upgrade track).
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
    from vibe.cardano.ledger.eras.alonzo.block_body import AlignedValidFlagsError
    from vibe.cardano.serialization import cardano_block as cb

    disk = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block, blk.raw)
    if disk.era_index == 0:
        raise ByronBlockNotSupported(
            "nodeCheckIntegrity of a block (Byron/Node.hs:333) is not ported "
            f"(M7.3.8; {BYRON_INTEGRITY_OWNER}): block {blk.header.hash.hex()}"
        )
    if disk.era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra(f"nodeCheckIntegrity of a Dijkstra block {blk.header.hash.hex()}")
    era = ERA_NAMES[disk.era_index]
    try:
        shelley_block = mk_shelley_block(
            decode_full(lb.era_version(era), "Block", lambda d: lb.decode_block(d, era), disk.raw)
        )
    except AlignedValidFlagsError:
        # Haskell throws here (see Raises), under either policy.
        raise
    except Exception:
        # Not reachable on the node's path in Haskell (see above).
        return False
    return verify_block_integrity(cfg.slots_per_kes_period, shelley_block)
