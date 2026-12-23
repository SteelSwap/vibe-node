"""Cardano blocks and headers on disk and on the wire: the contract for ``Ouroboros.Consensus.Cardano.Node``'s ``SerialiseHFC`` instance.

Three encodings matter and must not be confused:

* **Disk** (ImmutableDB / VolatileDB and the ``Serialised`` payloads): a
  two-element list ``[tag, era_block]`` with tag 0 = Byron EBB, 1 = Byron
  main block, 2 = Shelley, ..., 7 = Conway, 8 = Dijkstra. The tags and the
  ``NS`` indices below are converted only through
  ``vibe.cardano.consensus.hardfork.cardano.eras`` (``era_of_block_tag``,
  ``block_tag_of_era``, ``era_of_index``). Shelley-based era
  blocks are decoded at that era's ``eraProtVerLow`` (Conway: 9), not at the
  chain's current protocol version.
* **Block-fetch (N2N) and local chain-sync (N2C) blocks**: the disk encoding
  wrapped in CBOR-in-CBOR (tag 24).
* **Chain-sync (N2N) headers**: an ``NS`` (``[era_index, ...]``, 0 = Byron
  ... 7 = Dijkstra; see ``vibe.cardano.serialization.ns``) around the era's
  serialised header; for Shelley-based eras that is the header wrapped in
  CBOR-in-CBOR.

Module m7.1.7 (cardano-envelope-codecs) fills the stubs; m7.1.14
(legacy-serialization-removal) deletes the legacy
``vibe.cardano.serialization.block`` decoders.

Haskell counterparts (11.2.4 pins, ``N`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs,
``B`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs,
``S2N`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs,
``S2C`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs,
``NB`` = vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Block.hs).

The per-era block (``ShelleyBlock proto era`` over the ledger's ``Block``) and
the Byron block are typed ``object`` until the era block contracts land;
``BinaryBlockInfo`` is returned as ``(header_offset, header_size)`` until the
storage system's contract defines the record
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/Common.hs:77-85).
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder

__haskell_api__ = "Ouroboros.Consensus.Cardano.Node"

RECONSTRUCT_PREFIX_LEN = 2
"""Haskell: ``reconstructHfcPrefixLen _ = PrefixLen 2`` (N:209)."""


@dataclass(frozen=True, slots=True)
class CardanoBlock:
    """A block of any era.

    Haskell: ``HardForkBlock (CardanoEras c)`` (``OneEraBlock``, an ``NS`` over the
    eras); the ``Block*`` patterns name each era.

    Attributes:
        era_index: ``NS`` index: 0 = Byron ... 6 = Conway, 7 = Dijkstra.
        block: The era's block (placeholder ``object``).
        is_ebb: True for a Byron epoch boundary block (disk tag 0).
    """

    era_index: int
    block: object
    is_ebb: bool = False


def encode_disk_block(blk: CardanoBlock) -> bytes:
    """Byron blocks use Byron's own ``[0|1, ...]`` encoding; later eras get
    ``prependTag (era_index + 1)`` around the era block's original bytes.

    Haskell: ``encodeDiskHfcBlock`` (N:159-180), ``prependTag`` (N:263-271);
    ``encodeShelleyBlock = toEraCBOR @era`` (B:314-318).
    """
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")


def decode_disk_block(d: Decoder) -> CardanoBlock:
    """Decode ``[tag, block]``: ``enforceSize "CardanoBlock" 2``, a ``Word`` tag 0-8,
    and any other tag fails with ``DecoderErrorUnknownTag "CardanoBlock"``.

    Haskell: ``decodeDiskHfcBlock`` (N:181-207); ``decodeShelleyBlock`` decodes at
    ``eraProtVerLow @era`` with full-annotator semantics (B:320-327).
    """
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")


def encode_n2n_block(blk: CardanoBlock) -> bytes:
    """Haskell: ``encodeNodeToNode ccfg _ = wrapCBORinCBOR (encodeDiskHfcBlock ccfg)``
    (S2N:118-123); ``wrapCBORinCBOR`` (NB:454-455).
    """
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")


def decode_n2n_block(d: Decoder) -> CardanoBlock:
    """Haskell: ``decodeNodeToNode ccfg _ = unwrapCBORinCBOR (decodeDiskHfcBlock ccfg)``
    (S2N:118-123); ``unwrapCBORinCBOR`` (NB:465-467).
    """
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")


def encode_n2c_block(blk: CardanoBlock) -> bytes:
    """Haskell: ``encodeNodeToClient ccfg _ = wrapCBORinCBOR (encodeDiskHfcBlock ccfg)``
    (S2C:340-345).
    """
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")


def decode_n2c_block(d: Decoder) -> CardanoBlock:
    """Haskell: ``decodeNodeToClient ccfg _ = unwrapCBORinCBOR (decodeDiskHfcBlock ccfg)``
    (S2C:340-345).
    """
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")


def encode_n2n_header(era_index: int, header: object) -> bytes:
    """``NS`` around the era's serialised header; Shelley-based headers are
    ``wrapCBORinCBOR encodeShelleyHeader``.

    Haskell: ``SerialiseNodeToNode (HardForkBlock xs) (Header (HardForkBlock xs))``
    via ``dispatchEncoder`` (S2N:48-68, 125-130); Shelley instance
    vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/Serialisation.hs:208-212.
    """
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")


def decode_n2n_header(d: Decoder) -> tuple[int, object]:
    """Haskell: ``dispatchDecoder`` (S2N:80-109, 125-130); Shelley headers decode with
    ``unwrapCBORinCBOR`` at ``eraProtVerLow`` (B:347-357).
    """
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")


def binary_block_info(blk: CardanoBlock) -> tuple[int, int]:
    """Where the header sits inside the disk encoding: ``(header_offset, header_size)``.

    Shelley-based eras: offset 1 (the block's list header) + 2 (the ``[tag,``
    envelope) = 3, size = the header's serialised length at ``eraProtVerLow``.

    Haskell: ``getHfcBinaryBlockInfo`` with ``shiftHeaderOffset 2`` (N:224-248);
    ``shelleyBinaryBlockInfo`` (B:329-338).
    """
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")
