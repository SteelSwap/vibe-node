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

The block is the decoded hard fork block,
:class:`~vibe.cardano.consensus.miniprotocol.blockfetch.client_interface.HardForkBlock`
(``decodeDiskHfcBlock`` of ``HardForkVolatileCodec`` and
``HardForkImmutableCodec``, Cardano/Node.hs:181-207): Haskell's ``blk``, the
era's ``ShelleyBlock`` or Byron's ``ByronBlock`` in the block's ``NS``. This is
the only port of the check (M7.6.9d collapsed the two of row 699); the legacy
adapter's ``cardano_check_integrity``
(``storage/volatile_db/cardano_codec.py``) decodes its
``CardanoDiskBlock`` to a ``HardForkBlock`` and calls it, until M7.1.7 /
M7.1.14 delete the adapter.

Implementation module (no contract marker): created by m7.2.6b.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibe.cardano.consensus.byron.integrity import ByronBlockConfig
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import HardForkBlock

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
            genesis (``node/chain_db_open.py`` ``cardano_storage_config``). ``None``
            for a store opened without a Byron genesis; a Byron block then
            raises :class:`NoByronStorageConfig`.
    """

    slots_per_kes_period: int
    byron: ByronBlockConfig | None = None


def node_check_integrity(cfg: CardanoStorageConfig, blk: HardForkBlock) -> bool:
    """Whether ``blk`` is not corrupt: ``nodeCheckIntegrity`` of the hard fork block.

    "Dispatch based on the era" (InitStorage.hs:32-41): ``hczipWith`` of each
    era's storage config with the block's ``NS``, here on ``blk.era_index``:

    * era 0, Byron (a main block or an EBB):
      ``nodeCheckIntegrity = verifyBlockIntegrity . getByronBlockConfig``
      (Byron/Node.hs:333) of ``blk.block``, the ``ByronBlock`` (M7.7.9c):
      :func:`~vibe.cardano.consensus.byron.integrity.verify_block_integrity`,
      the block signature, the header's protocol magic against the genesis's
      and the body against the header's proof, always ``True`` for an EBB
      (Byron/Ledger/Integrity.hs:58-68). Without a Byron entry in ``cfg``,
      :class:`NoByronStorageConfig`;
    * Shelley to Conway: ``nodeCheckIntegrity cfg = verifyBlockIntegrity
      (shelleyStorageConfigSlotsPerKESPeriod cfg)`` (Shelley/Node/Common.hs:113-114)
      of the era's ``ShelleyBlock`` (Shelley/Ledger/Integrity.hs:15-22): the
      header's KES signature, then ``blockMatchesHeader``;
    * Dijkstra: ``UnsupportedEra``, as its decoders raise.

    Both stores are opened with it (``immCheckIntegrity``,
    ``volCheckIntegrity``, set by ``completeChainDbArgs``,
    ChainDB/Impl/Args.hs:196-219; ``openChainDB``, Consensus/Node.hs:869-879).
    It takes a decoded block (``nodeCheckIntegrity :: StorageConfig blk ->
    blk -> Bool``, Node/InitStorage.hs:25), so a block that does not decode
    never reaches it: the parsers truncate there with ``ChunkErrRead`` /
    ``BlockReadErr`` (ImmutableDB/Impl/Parser.hs:51-52, 103;
    VolatileDB/Impl/Parser.hs:89), as the stores' disk codec
    (:func:`~vibe.cardano.storage.cardano_disk.decode_cardano_disk_block`)
    does with the strict era decoders (VNODE-763).

    Raises:
        AlignedValidFlagsError: an Alonzo-family body whose IsValid indices
            are in range but not strictly ascending. Haskell's block value is
            bottom there (``alignedValidFlags`` calls ``Seq.replicate`` with a
            negative count while ``runAnnotator`` builds the transactions,
            Alonzo/BlockBody/Internal.hs:233, 248-251, 284-291), so its
            ``decodeDisk`` throws ``ErrorCall`` out of the store's open under
            either validation policy. The ``HardForkBlock`` decoders
            (``decode_disk``) raise it while they build ``blk``, before this
            check runs; the legacy adapter raises it from its decode too.
        NoByronStorageConfig: a Byron block and ``cfg.byron`` is ``None``.
        UnsupportedEra: a Dijkstra block (upgrade track).
        ZeroDivisionError: ``slots_per_kes_period`` is 0 (Haskell's ``div``).
    """
    from vibe.cardano.consensus.byron import integrity as byron_integrity
    from vibe.cardano.consensus.hardfork.cardano.eras import DIJKSTRA_ERA_INDEX, UnsupportedEra
    from vibe.cardano.consensus.shelley.integrity import verify_block_integrity

    era_index = blk.era_index
    if era_index == 0:
        if cfg.byron is None:
            raise NoByronStorageConfig(
                "nodeCheckIntegrity of a Byron block needs the Byron BlockConfig "
                "(CardanoStorageConfig has no Byron genesis entry)"
            )
        return byron_integrity.verify_block_integrity(cfg.byron, blk.block)
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra("nodeCheckIntegrity of a Dijkstra block")
    return verify_block_integrity(cfg.slots_per_kes_period, blk.block)
