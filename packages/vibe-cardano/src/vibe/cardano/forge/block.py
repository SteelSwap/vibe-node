"""Shelley-based block forging: ``forgeShelleyBlock`` and the per-era ``BlockForging`` records.

A forged block is exactly what Haskell's forging code builds (m7.8.8a for the
Praos eras, m7.8.8b for the TPraos eras; FORGE-8):

* the **body** is the era's ledger block-body pattern constructor over every
  transaction the forge was given, serialised at the era's ``eraProtVerLow``:
  ``ShelleyBlockBody``
  (:func:`vibe.cardano.ledger.eras.shelley.block_body.mk_shelley_block_body`)
  for Shelley, Allegra and Mary, ``AlonzoBlockBody``
  (:func:`vibe.cardano.ledger.eras.alonzo.block_body.mk_alonzo_block_body`) for
  Alonzo, Babbage and Conway; its hash and size are the M7.1.12a
  ``hashBlockBody``/``blockBodySize``
  (:mod:`vibe.cardano.ledger.eras.block`);
* the **header** is the protocol's ``mkHeader`` with the protocol version of
  the block config (``shelleyProtocolVersion``: ``cardanoProtocolVersion``,
  11.6 for cardano-node 11.2.4), signed by the KES ``HotKey``: for Babbage and
  Conway the Praos ``HeaderBody`` through ``forgePraosFields``, memoized by the
  ``Header`` pattern (:func:`vibe.cardano.protocol.praos.header.mk_header`);
  for Shelley to Alonzo the TPraos ``BHBody`` through ``forgeTPraosFields``
  (:func:`vibe.cardano.consensus.protocol.tpraos.forge_tpraos_fields`),
  memoized by the ``BHeader`` pattern
  (:func:`vibe.cardano.protocol.tpraos.header.mk_bheader`);
* the block is ``mkShelleyBlock (SL.Block hdr body)``, asserted to pass
  ``verifyBlockIntegrity``.

The era comes from the hard fork combinator's dispatch
(:mod:`vibe.cardano.consensus.hardfork.combinator.forging`), never from a
constant; the disk envelope is ``encodeDiskHfcBlock``
(:func:`vibe.cardano.serialization.cardano_block.encode_disk_block`).

Haskell sources (11.2.4 pins: ouroboros-consensus 88ae3dbc, cardano-ledger 8af7a3a9):

* ``Forge.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
  Ouroboros/Consensus/Shelley/Ledger/Forge.hs: ``forgeShelleyBlock`` (:41-86);
* ``PP.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
  Ouroboros/Consensus/Shelley/Protocol/Praos.hs: Praos ``mkHeader`` (:97-120);
* ``TP.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
  Ouroboros/Consensus/Shelley/Protocol/TPraos.hs: TPraos
  ``configSlotsPerKESPeriod`` (:80), ``mkHeader`` (:99-125);
* ``NP.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
  Ouroboros/Consensus/Shelley/Node/Praos.hs: ``praosBlockForging`` (:41-58),
  ``praosSharedBlockForging`` (:60-92);
* ``NT.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
  Ouroboros/Consensus/Shelley/Node/TPraos.hs: ``shelleyBlockForging`` (:80-100),
  ``shelleySharedBlockForging`` (:102-137);
* ``Block.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
  Ouroboros/Consensus/Shelley/Ledger/Block.hs: ``toShelleyPrevHash`` (:274-277),
  ``encodeShelleyBlock`` (:314-318);
* ``I.hs`` = vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/
  BlockBody/Internal.hs: ``pattern AlonzoBlockBody`` (:126-160),
  ``blockBodySize`` (:104); Babbage and Conway reuse it
  (eras/conway/impl/src/Cardano/Ledger/Conway/BlockBody.hs:33-39);
* ``SI.hs`` = vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/
  BlockBody/Internal.hs: ``pattern ShelleyBlockBody`` (:170-202),
  ``blockBodySize`` (:113); Allegra and Mary reuse it.

:func:`forge_block` is the **interim** adapter the forge loop
(``node/forge_loop.py``) calls until m7.8.15 replaces the loop with Haskell's
``forkBlockForging``/``forge`` over the hard fork record; see its docstring and
the gap entry "Forging -- the interim forge adapter takes the era from the tip
and a ticked state holding only the tip" (docs/specs/gaps/block_production.md).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, Version
from vibe.cardano.binary.encoder import serialize_encoding
from vibe.cardano.consensus.config.supports_node import mk_shelley_block_config
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name
from vibe.cardano.consensus.hardfork.history.epoch_info import dummy_epoch_info
from vibe.cardano.consensus.ledger.extended import TopLevelConfig
from vibe.cardano.consensus.protocol.praos import (
    PraosConfig,
    PraosToSign,
    forge_praos_fields,
    mk_praos_params,
    praos_check_can_forge,
)
from vibe.cardano.consensus.protocol.praos_common import (
    MaxMajorProtVer,
    PraosCanBeLeader,
)
from vibe.cardano.consensus.protocol.tpraos import (
    TPraosConfig,
    TPraosIsLeader,
    TPraosToSign,
    forge_tpraos_fields,
    forging_vrf_hash,
    mk_tpraos_params,
    tpraos_check_can_forge,
)
from vibe.cardano.consensus.shelley.block import mk_shelley_block
from vibe.cardano.consensus.shelley.integrity import verify_block_integrity
from vibe.cardano.consensus.shelley.ledger import ShelleyTip, TickedShelleyLedgerState
from vibe.cardano.forge.api import (
    BlockContext,
    ForgeBlockArgs,
    ForgeStateUpdateInfo,
    forge_state_update_info_from_update_info,
)
from vibe.cardano.ledger.core.base_types import NEUTRAL_NONCE
from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoSegWitTx, mk_alonzo_block_body
from vibe.cardano.ledger.eras.block import Block as LedgerBlock
from vibe.cardano.ledger.eras.block import block_body_size, encode_block, hash_block_body
from vibe.cardano.ledger.eras.shelley.block_body import SegWitTx, mk_shelley_block_body
from vibe.cardano.network.block import Point
from vibe.cardano.protocol.praos.header import HeaderBody, mk_header
from vibe.cardano.protocol.tpraos.header import BHBody, mk_bheader
from vibe.cardano.serialization.cardano_block import CardanoBlock, encode_disk_block

logger = logging.getLogger(__name__)

__all__ = [
    "PRAOS_ERAS",
    "TPRAOS_ERAS",
    "Block",
    "ForgedBlock",
    "ShelleyBasedBlockForging",
    "disk_block_bytes",
    "era_block_envelope",
    "forge_block",
    "forge_shelley_block",
    "praos_block_forging",
    "praos_shared_block_forging",
    "shelley_block_forging",
    "shelley_shared_block_forging",
    "slot_to_kes_period",
]

#: The Shelley-based eras whose protocol is Praos: their blocks have a Praos
#: header (``ShelleyBlock (Praos c) era``, Cardano/Block.hs). Dijkstra is
#: Praos too but is ``UnsupportedEra`` on the 11.2.4 repair target.
PRAOS_ERAS: frozenset[CardanoEra] = frozenset({CardanoEra.BABBAGE, CardanoEra.CONWAY})

#: The Shelley-based eras whose protocol is TPraos (``ShelleyBlock (TPraos c) era``).
TPRAOS_ERAS: frozenset[CardanoEra] = frozenset(
    {CardanoEra.SHELLEY, CardanoEra.ALLEGRA, CardanoEra.MARY, CardanoEra.ALONZO}
)

#: The eras whose ``BlockBody`` is ``ShelleyBlockBody`` (Shelley, and Allegra
#: and Mary, which reuse it); every later era's is ``AlonzoBlockBody``.
_SHELLEY_BODY_ERAS: frozenset[CardanoEra] = frozenset(
    {CardanoEra.SHELLEY, CardanoEra.ALLEGRA, CardanoEra.MARY}
)


def _shelley_based(era: CardanoEra) -> CardanoEra:
    era = CardanoEra(era)
    if era is CardanoEra.BYRON:
        raise ValueError("forgeShelleyBlock forges Shelley-based blocks, not Byron blocks")
    return era


# ---------------------------------------------------------------------------
# forgeShelleyBlock (Forge.hs:41-86)
# ---------------------------------------------------------------------------


def _extract_tx(vtx: Any, era: CardanoEra) -> Any:
    """``extractTx (ShelleyValidatedTx _txid vtx) = SL.extractValidatedTx vtx`` (Forge.hs:78-79).

    The body constructor needs each transaction's parts as their original
    bytes (``originalBytes . view bodyTxL``, ``witsTxL``, ``auxDataTxL``,
    I.hs:141-150, SI.hs:179-202) and, from Alonzo on, its is-valid flag
    (``isPhase2ValidTxL``, I.hs:126-160). Accepted here:

    * the mempool's typed ``Validated (GenTx (ShelleyBlock proto era))``, a
      :class:`~vibe.cardano.consensus.shelley.mempool.ShelleyValidatedTx`
      (m7.8.9b): ``extractValidatedTx`` gives the ``ConwayTx`` as validated (its
      flag as ``applyAlonzoBasedTx`` set it), and ``ConwayTx.seg_wit_tx`` its
      parts' original bytes. The mempool instance is Conway's only, so this is
      an Alonzo-family transaction; for a Shelley-family era it is a
      ``TypeError`` naming the era, never an Alonzo body;
    * the era family's parts as is: an ``AlonzoSegWitTx`` for Alonzo, Babbage
      and Conway, a ``SegWitTx`` for Shelley, Allegra and Mary;
    * a transaction's original bytes, split by the family's ``from_tx_bytes``
      (the parts' bytes are slices, never re-encoded, as a memoized ledger
      ``Tx`` keeps them).

    Raises:
        TypeError: anything else, or the other body family's parts.
        DecoderError: bytes that are not a transaction of the era's family.
    """
    from vibe.cardano.consensus.shelley.mempool import ShelleyValidatedTx
    from vibe.cardano.ledger.api.mempool import extract_validated_tx

    shelley_family = era in _SHELLEY_BODY_ERAS
    if isinstance(vtx, ShelleyValidatedTx):
        if shelley_family:
            raise TypeError(
                f"extractTx: a validated Alonzo-family transaction in {era_name(int(era))}"
            )
        return extract_validated_tx(vtx.vtx).seg_wit_tx()
    seg_wit = SegWitTx if shelley_family else AlonzoSegWitTx
    if isinstance(vtx, seg_wit):
        return vtx
    if isinstance(vtx, bytes | bytearray | memoryview):
        return seg_wit.from_tx_bytes(bytes(vtx))
    raise TypeError(f"extractTx: no {era_name(int(era))} transaction in {type(vtx).__name__}")


def _mk_basic_block_body(era: CardanoEra, txs: list[Any]) -> Any:
    """``mkBasicBlockBody & txSeqBlockBodyL .~ txs`` at the era's ``eraProtVerLow`` (Forge.hs:71-74).

    Shelley, Allegra, Mary: the ``ShelleyBlockBody`` pattern (SI.hs:170-202);
    Alonzo, Babbage, Conway: the ``AlonzoBlockBody`` pattern (I.hs:126-160).
    """
    version = ERA_PROT_VER_LOW[era_name(int(era))]
    if era in _SHELLEY_BODY_ERAS:
        return mk_shelley_block_body(txs, version)
    return mk_alonzo_block_body(txs, version)


def _prev_hash(ticked_ledger_state: Any) -> bytes | None:
    """``toShelleyPrevHash . castHash . getTipHash`` of the ticked ledger state (Forge.hs:81-86).

    ``getTipHash`` of a ticked Shelley state is the hash of
    ``untickedShelleyLedgerTipPoint = shelleyTipToPoint . untickedShelleyLedgerTip``
    (Shelley/Ledger/Ledger.hs:264-267, 534): ``GenesisHash`` for ``Origin``
    (``None``, CBOR null in the header), else the tip's header hash
    (``toShelleyPrevHash``, Block.hs:274-277).
    """
    tip = ticked_ledger_state.unticked_shelley_ledger_tip
    return None if tip is None else bytes(tip.shelley_tip_hash)


def forge_shelley_block(
    hot_key: Any, can_be_leader: Any, args: ForgeBlockArgs, *, era: CardanoEra
) -> Any:
    """``forgeShelleyBlock``: a Shelley-based block from the forge's validated transactions.

    Every transaction of ``args.fb_txs`` goes into the body, in order: there is
    no size check and no selection here (the forge's mempool snapshot is
    already the prefix that fits, ``snapshotTake`` by
    ``blockCapacityTxMeasure``). Then (Forge.hs:48-86):

    * ``protocolVersion = shelleyProtocolVersion (configBlock fbConfig)`` (:69);
    * ``body = mkBasicBlockBody & txSeqBlockBodyL .~ txs`` (:71-74): the
      era's body pattern at its ``eraProtVerLow`` (``ShelleyBlockBody``,
      SI.hs:170-202, for Shelley, Allegra and Mary; ``AlonzoBlockBody``,
      I.hs:126-160, from Alonzo on);
    * ``actualBodySize = blockBodySize protocolVersion body`` (:76), the length
      of the body's segments (I.hs:104, SI.hs:113);
    * ``hdr <- mkHeader hotKey cbl fbIsLeader fbCurrentSlotNo fbCurrentBlockNo
      prevHash (hashBlockBody body) actualBodySize protocolVersion`` (:53-63),
      the protocol's ``mkHeader``: Praos (PP.hs:97-120), where
      ``forgePraosFields`` signs the ``HeaderBody`` and the ``Header`` pattern
      memoizes it, or TPraos (TP.hs:99-125), where ``forgeTPraosFields``
      signs the ``BHBody`` and the ``BHeader`` pattern memoizes it, both at
      ``pvMajor protocolVersion``;
    * ``blk = mkShelleyBlock (SL.Block hdr body)`` (:64), returned under
      ``assert (verifyBlockIntegrity (configSlotsPerKESPeriod (configConsensus
      fbConfig)) blk)`` (:65-67). GHC's ``assert`` is a Python ``assert``
      statement here: both are in the source and both are dropped by the
      optimiser (``-O``); vibe runs without ``-O`` (gap entry "Forging --
      assert (verifyBlockIntegrity ...) runs").

    ``era`` is the type application ``@era`` (Haskell's function is
    era-polymorphic). ``args.fb_config`` is the era's ``TopLevelConfig``:
    ``block`` a ``ShelleyBlockConfig``, ``protocol`` a ``PraosConfig``
    (Babbage, Conway) or a ``TPraosConfig`` (Shelley to Alonzo), whose
    ``slotsPerKESPeriod`` is the ``configSlotsPerKESPeriod`` of the assertion
    (PP.hs:72-75, TP.hs:80). ``args.fb_is_leader`` is the protocol's
    ``IsLeader`` (``PraosIsLeader`` or ``TPraosIsLeader``).
    ``args.fb_current_ticked_ledger_state`` is a ``TickedShelleyLedgerState``;
    only its tip is read (``getTipHash``).

    Returns:
        The ``ShelleyBlock`` (``vibe.cardano.consensus.shelley.block``).

    Raises:
        ValueError: Byron (never a Shelley block).
        RuntimeError: from ``HotKey.getOCert`` / ``HotKey.sign`` on a poisoned key.
        AssertionError: the forged block fails ``verifyBlockIntegrity``.
    """
    era = _shelley_based(era)
    protocol_version = args.fb_config.block.shelley_protocol_version
    body = _mk_basic_block_body(era, [_extract_tx(t, era) for t in args.fb_txs])
    actual_body_size = block_body_size(body, Version(protocol_version.major))
    body_hash = hash_block_body(body)
    prev_hash = _prev_hash(args.fb_current_ticked_ledger_state)

    if era in TPRAOS_ERAS:
        hdr = _tpraos_mk_header(
            hot_key,
            can_be_leader,
            args,
            prev_hash=prev_hash,
            body_hash=body_hash,
            actual_body_size=actual_body_size,
            protocol_version=protocol_version,
        )
        # configSlotsPerKESPeriod for TPraos: tpraosSlotsPerKESPeriod (tpraosParams cfg)
        # (TP.hs:80).
        slots_per_kes_period = args.fb_config.protocol.tpraos_params.tpraos_slots_per_kes_period
    else:
        hdr = _praos_mk_header(
            hot_key,
            can_be_leader,
            args,
            prev_hash=prev_hash,
            body_hash=body_hash,
            actual_body_size=actual_body_size,
            protocol_version=protocol_version,
        )
        # configSlotsPerKESPeriod for Praos: praosSlotsPerKESPeriod (praosParams cfg)
        # (PP.hs:72-75).
        slots_per_kes_period = args.fb_config.protocol.praos_params.praos_slots_per_kes_period
    blk = mk_shelley_block(LedgerBlock(hdr, body))
    assert verify_block_integrity(slots_per_kes_period, blk), (
        "forgeShelleyBlock: the forged block fails verifyBlockIntegrity"
    )
    return blk


def _praos_mk_header(
    hot_key: Any,
    can_be_leader: Any,
    args: ForgeBlockArgs,
    *,
    prev_hash: bytes | None,
    body_hash: bytes,
    actual_body_size: int,
    protocol_version: Any,
) -> Any:
    """Praos ``mkHeader`` (PP.hs:97-120): ``forgePraosFields`` over ``mkBhBodyBytes``, then ``Header``."""

    def mk_bh_body_bytes(to_sign: PraosToSign) -> HeaderBody:
        # mkBhBodyBytes (PP.hs:101-119).
        return HeaderBody(
            block_no=args.fb_current_block_no,
            slot_no=args.fb_current_slot_no,
            prev_hash=prev_hash,
            issuer_vk=to_sign.praos_to_sign_issuer_vk,
            vrf_vk=to_sign.praos_to_sign_vrf_vk,
            vrf_res=to_sign.praos_to_sign_vrf_res,
            body_size=actual_body_size,
            body_hash=body_hash,
            ocert=to_sign.praos_to_sign_ocert,
            prot_ver=protocol_version,
        )

    fields = forge_praos_fields(hot_key, can_be_leader, args.fb_is_leader, mk_bh_body_bytes)
    return mk_header(fields.praos_to_sign, fields.praos_signature)


def _tpraos_mk_header(
    hot_key: Any,
    can_be_leader: Any,
    args: ForgeBlockArgs,
    *,
    prev_hash: bytes | None,
    body_hash: bytes,
    actual_body_size: int,
    protocol_version: Any,
) -> Any:
    """TPraos ``mkHeader`` (TP.hs:99-125).

    ``TPraosFields{tpraosSignature, tpraosToSign} <- forgeTPraosFields hotKey
    canBeLeader isLeader mkBhBody``, then ``SL.BHeader tpraosToSign
    tpraosSignature``: the ``BHeader`` pattern memoizes the header at
    ``pvMajor (bprotver body)`` (cardano-protocol
    ``Cardano/Protocol/TPraos/BlockHeader.hs:269-278``).
    """

    def mk_bh_body(to_sign: TPraosToSign) -> BHBody:
        # mkBhBody (TP.hs:104-125): bsize = fromIntegral actualBodySize.
        return BHBody(
            block_no=args.fb_current_block_no,
            slot_no=args.fb_current_slot_no,
            prev_hash=prev_hash,
            issuer_vk=to_sign.tpraos_to_sign_issuer_vk,
            vrf_vk=to_sign.tpraos_to_sign_vrf_vk,
            eta=to_sign.tpraos_to_sign_eta,
            leader=to_sign.tpraos_to_sign_leader,
            body_size=actual_body_size,
            body_hash=body_hash,
            ocert=to_sign.tpraos_to_sign_ocert,
            prot_ver=protocol_version,
        )

    fields = forge_tpraos_fields(hot_key, can_be_leader, args.fb_is_leader, mk_bh_body)
    return mk_bheader(fields.tpraos_to_sign, fields.tpraos_signature)


def era_block_envelope(era: CardanoEra, shelley_block: Any) -> Any:
    """The hard fork envelope of a Shelley-based block: its era and its era-block bytes.

    The era block is ``encCBOR (SL.Block h era)`` (``encodeListLen 5 <> encCBOR
    h <> encCBORGroup body``: the header's and the body's memoized bytes) at the
    era's ``eraProtVerLow`` (``encodeShelleyBlock = toEraCBOR @era``,
    Block.hs:314-318). Returns a
    :class:`~vibe.cardano.serialization.cardano_block.CardanoBlock`.
    """
    era = _shelley_based(era)
    raw = serialize_encoding(
        ERA_PROT_VER_LOW[era_name(int(era))],
        lambda e: encode_block(e, shelley_block.shelley_block_raw),
    )
    return CardanoBlock(int(era), raw)


def disk_block_bytes(era: CardanoEra, shelley_block: Any) -> bytes:
    """``encodeDiskHfcBlock`` of a Shelley-based block: ``[tag, era_block]``.

    ``prependTag (era_index + 1)`` over :func:`era_block_envelope`'s bytes
    (Cardano/Node.hs:159-180, 263-271).
    """
    return encode_disk_block(era_block_envelope(era, shelley_block))


# ---------------------------------------------------------------------------
# praosBlockForging / praosSharedBlockForging (NP.hs:41-92),
# shelleySharedBlockForging (NT.hs:71-138)
# ---------------------------------------------------------------------------


def slot_to_kes_period(slots_per_kes_period: int) -> Callable[[int], int]:
    """``slotToPeriod (SlotNo s) = KESPeriod (s `div` slotsPerKESPeriod)`` (NP.hs:55-58).

    The same function is built by ``blockForgingShelleyBased`` from
    ``praosSlotsPerKESPeriod`` (Cardano/Node.hs:1012-1017).
    """

    def slot_to_period(slot: int) -> int:
        return slot // slots_per_kes_period

    return slot_to_period


@dataclass(frozen=True, slots=True)
class ShelleyBasedBlockForging:
    """The ``BlockForging`` record of one Shelley-based era (``forge.api.BlockForging``).

    Praos eras: ``praosSharedBlockForging`` (NP.hs:73-92); TPraos eras:
    ``shelleySharedBlockForging`` (NT.hs:111-137), whose fields are the same
    except ``checkCanForge`` (``tpraosCheckCanForge`` with ``forgingVRFHash``)
    and the header the shared ``forgeShelleyBlock`` builds (TPraos
    ``mkHeader``). Several eras' records share one ``hot_key``
    (``blockForgingShelleyBased``, Cardano/Node.hs:1005-1050).

    Attributes:
        hot_key: The KES ``HotKey`` (``vibe.cardano.consensus.protocol.hotkey``).
        slot_to_period: ``SlotNo -> Absolute.KESPeriod``.
        credentials: The ``ShelleyLeaderCredentials`` (``can_be_leader``, ``label``).
        era: The era (``@era``).
    """

    hot_key: Any
    slot_to_period: Callable[[int], int]
    credentials: Any
    era: CardanoEra

    @property
    def forge_label(self) -> str:
        """``label <> "_" <> eraName @era`` (NP.hs:81; NT.hs:113)."""
        return f"{self.credentials.label}_{era_name(int(self.era))}"

    @property
    def can_be_leader(self) -> Any:
        """``shelleyLeaderCredentialsCanBeLeader`` (NP.hs:77, 82)."""
        return self.credentials.can_be_leader

    def update_forge_state(
        self, cfg: Any, slot: int, ticked_chain_dep_state: Any
    ) -> ForgeStateUpdateInfo:
        """``forgeStateUpdateInfoFromUpdateInfo <$> HotKey.evolve hotKey (slotToPeriod curSlot)``.

        Haskell: NP.hs:83-85; NT.hs:115-117.
        """
        return forge_state_update_info_from_update_info(
            self.hot_key.evolve(self.slot_to_period(slot))
        )

    def check_can_forge(
        self,
        cfg: Any,
        slot: int,
        ticked_chain_dep_state: Any,
        is_leader: Any,
        forge_state_info: Any,
    ) -> Any:
        """The era protocol's ``checkCanForge`` on the forge state info; ``None`` is ``Right ()``.

        Praos: ``praosCheckCanForge (configConsensus cfg) curSlot`` (NP.hs:86-89),
        which ignores the ``IsLeader`` proof. TPraos: ``tpraosCheckCanForge
        (configConsensus cfg) forgingVRFHash curSlot`` (NT.hs:118-122), with
        ``forgingVRFHash`` the hash of the VRF key derived from the
        credentials' VRF signing key (NT.hs:131-137).
        """
        if self.era in TPRAOS_ERAS:
            return tpraos_check_can_forge(
                cfg.protocol,
                forging_vrf_hash(self.can_be_leader),
                slot,
                is_leader,
                forge_state_info,
            )
        return praos_check_can_forge(cfg.protocol, slot, forge_state_info)

    def forge_block(self, args: ForgeBlockArgs) -> Any:
        """``forgeShelleyBlock hotKey canBeLeader`` (NP.hs:90; NT.hs:123)."""
        return forge_shelley_block(self.hot_key, self.can_be_leader, args, era=self.era)

    def finalize(self) -> None:
        """``HotKey.finalize hotKey`` (NP.hs:91; NT.hs:124)."""
        self.hot_key.finalize()


def praos_shared_block_forging(
    hot_key: Any, slot_to_period: Callable[[int], int], credentials: Any, era: CardanoEra
) -> ShelleyBasedBlockForging:
    """``praosSharedBlockForging``: a Praos era's record over a shared ``HotKey`` (NP.hs:60-92).

    Raises:
        ValueError: ``era`` is not a Praos era (Babbage, Conway).
    """
    era = _shelley_based(era)
    if era not in PRAOS_ERAS:
        raise ValueError(f"praosSharedBlockForging: {era_name(int(era))} is not a Praos era")
    return ShelleyBasedBlockForging(hot_key, slot_to_period, credentials, era)


def shelley_shared_block_forging(
    hot_key: Any, slot_to_period: Callable[[int], int], credentials: Any, era: CardanoEra
) -> ShelleyBasedBlockForging:
    """``shelleySharedBlockForging``: a TPraos era's record over a shared ``HotKey`` (NT.hs:97-137).

    Raises:
        ValueError: ``era`` is not a TPraos era (Shelley..Alonzo).
    """
    era = _shelley_based(era)
    if era not in TPRAOS_ERAS:
        raise ValueError(f"shelleySharedBlockForging: {era_name(int(era))} is not a TPraos era")
    return ShelleyBasedBlockForging(hot_key, slot_to_period, credentials, era)


def praos_block_forging(
    praos_params: Any, hot_key: Any, credentials: Any, era: CardanoEra
) -> ShelleyBasedBlockForging:
    """``praosBlockForging``: one era's record, ``slotToPeriod`` from ``praosSlotsPerKESPeriod``.

    Haskell: NP.hs:41-58.
    """
    return praos_shared_block_forging(
        hot_key, slot_to_kes_period(praos_params.praos_slots_per_kes_period), credentials, era
    )


def shelley_block_forging(
    tpraos_params: Any, hot_key: Any, credentials: Any, era: CardanoEra
) -> ShelleyBasedBlockForging:
    """``shelleyBlockForging``: one TPraos era's record, ``slotToPeriod`` from ``tpraosSlotsPerKESPeriod``.

    Haskell: NT.hs:80-100.
    """
    return shelley_shared_block_forging(
        hot_key, slot_to_kes_period(tpraos_params.tpraos_slots_per_kes_period), credentials, era
    )


# ---------------------------------------------------------------------------
# The interim forge-loop adapter (deleted with node/forge_loop.py by m7.8.15)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Block:
    """The forged block's fields the forge loop reads.

    Attributes:
        header_cbor: The header's original bytes (the ``Header`` memo).
        block_hash: ``shelleyBlockHeaderHash``: Blake2b-256 of ``header_cbor``.
        block_number: ``fbCurrentBlockNo``.
        slot: ``fbCurrentSlotNo``.
    """

    header_cbor: bytes
    block_hash: bytes
    block_number: int
    slot: int


@dataclass(frozen=True, slots=True)
class ForgedBlock:
    """A forged block: the loop's fields, the disk bytes, the era and the ``ShelleyBlock``.

    Attributes:
        block: The fields the forge loop reads (:class:`Block`).
        cbor: ``encodeDiskHfcBlock`` of the block (:func:`disk_block_bytes`).
        era: The block's era.
        shelley_block: The ``ShelleyBlock`` ``forgeShelleyBlock`` returned.
    """

    block: Block
    cbor: bytes
    era: CardanoEra
    shelley_block: Any


def forge_block(
    slot: int,
    is_leader: Any,
    block_context: BlockContext,
    mempool_txs: list[bytes],
    hot_key: Any,
    can_be_leader: PraosCanBeLeader,
    *,
    protocol_version: Any,
    era: CardanoEra,
    shelley_genesis: Any,
) -> ForgedBlock:
    """Forge a block in ``slot`` on ``block_context``: :func:`forge_shelley_block`, interim inputs.

    NOT Haskell's shape. It is deleted with ``node/forge_loop.py`` by m7.8.15,
    which drives the hard fork record of
    :mod:`vibe.cardano.consensus.hardfork.combinator.forging` from the ticked
    HFC ledger and chain-dependent states. The forge loop holds raw
    credentials and no ticked ledger state, so this builds the inputs
    ``forgeShelleyBlock`` reads from them, and nothing else. It takes, as
    ``forgeShelleyBlock hotKey canBeLeader`` does (NP.hs:90):

    * ``hot_key``: the KES ``HotKey``, already evolved to the slot's KES period
      by ``updateForgeState`` (m7.8.15a, ``checkShouldForge``): the header's
      opcert is ``HotKey.getOCert`` and its KES signature ``HotKey.sign`` of
      the header body (``forgePraosFields``, Protocol/Praos.hs:172-205;
      ``forgeTPraosFields``, Protocol/TPraos.hs:132-160);
    * ``can_be_leader``: the ``PraosCanBeLeader`` of the leader credentials
      (the header's issuer key is its cold key, its VRF key
      ``deriveVerKeyVRF`` of its VRF signing key);
    * ``is_leader``: the era protocol's ``IsLeader``: a ``PraosIsLeader`` for
      Babbage and Conway, a ``TPraosIsLeader`` for Shelley to Alonzo.

    It builds:

    * the era's ``TopLevelConfig``: ``block = mkShelleyBlockConfig
      protocol_version genesis`` and ``protocol`` the era's consensus config
      from the Shelley genesis: ``PraosConfig`` of the era's ``PraosParams``
      (Cardano/Node.hs:627-641), or for a TPraos era ``TPraosConfig`` of
      ``mkTPraosParams`` (Node.hs:618-623), with no initial nonce
      (``NeutralNonce``: only the Byron to Shelley ``ChainDepState``
      translation reads it, never ``forgeShelleyBlock``); the block configs
      are Node.hs:647-777; ``protocol_version`` is the node's
      ``cardanoProtocolVersion`` (``ProtVer 11 6``), which also gives
      ``MaxMajorProtVer`` (Node.hs:588);
    * a ``TickedShelleyLedgerState`` holding only the tip at
      ``bc_prev_point`` (``ShelleyTip prev.slot (bc_block_no - 1) prev.hash``,
      ``Origin`` at genesis): ``forgeShelleyBlock`` reads only its
      ``getTipHash`` (Forge.hs:81-86), and ``forge`` takes the ledger state at
      ``bcPrevPoint`` (NodeKernel/Forge.hs:91-127);
    * ``fbTxs``: all of ``mempool_txs`` (transaction bytes, split by
      ``SegWitTx.from_tx_bytes`` or ``AlonzoSegWitTx.from_tx_bytes``); there
      is no size selection here.

    Raises:
        TypeError: a TPraos era with a leader proof that is not a
            ``TPraosIsLeader``. A caller-contract guard only: the forge loop
            never gets here in a TPraos era, since its ledger view and tick
            raise ``NotImplementedError`` for a pre-Babbage state first
            (``hardfork/combinator/protocol.py`` ``_complete_consensus_config``
            and ``ledger.py``; ``node/forge_loop.py`` logs "No leadership check
            at slot N (not ported)" and skips the slot) until M7.3.18 wires the
            TPraos tick, ledger view and leader check.
        RuntimeError: ``HotKey.getOCert`` / ``HotKey.sign`` on a poisoned key
            (``"trying to read OpCert for poisoned key"``); the forge loop never
            gets here then, since ``updateForgeState`` failed first.
        AssertionError: the block fails ``verifyBlockIntegrity`` (Forge.hs:65-67).
    """
    era = _shelley_based(era)
    if era in TPRAOS_ERAS and not isinstance(is_leader, TPraosIsLeader):
        # Unreachable in Haskell (IsLeader (TPraos c) is a type), and from the
        # forge loop too: in a TPraos era its hard fork ledger view and tick
        # raise NotImplementedError before any leader check (M7.3.18 wires
        # them). A guard for direct callers only.
        raise TypeError(
            f"forge_block: a {era_name(int(era))} block needs a TPraosIsLeader proof, got "
            f"{type(is_leader).__name__} (the TPraos leader check is m7.3.18's)"
        )
    g = shelley_genesis
    max_major_pv = MaxMajorProtVer(protocol_version.major)
    # forgeShelleyBlock reads no EpochInfo.
    protocol: PraosConfig | TPraosConfig
    if era in TPRAOS_ERAS:
        protocol = TPraosConfig(
            tpraos_params=mk_tpraos_params(max_major_pv, NEUTRAL_NONCE, g),
            tpraos_epoch_info=dummy_epoch_info(),
        )
    else:
        protocol = PraosConfig(
            praos_params=mk_praos_params(
                era,
                slots_per_kes_period=g.sg_slots_per_kes_period,
                active_slots_coeff=g.sg_active_slot_coeff,
                security_param=g.sg_security_param,
                max_kes_evolutions=g.sg_max_kes_evolutions,
                max_major_pv=max_major_pv,
            ),
            praos_epoch_info=dummy_epoch_info(),
        )
    cfg = TopLevelConfig(
        protocol=protocol,
        ledger=None,
        block=mk_shelley_block_config(
            protocol_version, g, is_before_conway=era < CardanoEra.CONWAY
        ),
        codec=None,
        storage=None,
        checkpoints={},
    )
    prev = block_context.bc_prev_point
    tip = (
        ShelleyTip(prev.slot, block_context.bc_block_no - 1, prev.hash)
        if isinstance(prev, Point)
        else None
    )
    ticked = TickedShelleyLedgerState(
        unticked_shelley_ledger_tip=tip,
        ticked_shelley_ledger_transition=None,  # type: ignore[arg-type]
        ticked_shelley_ledger_state=None,  # type: ignore[arg-type]
    )
    args = ForgeBlockArgs(
        fb_config=cfg,
        fb_current_block_no=block_context.bc_block_no,
        fb_current_slot_no=slot,
        fb_current_ticked_ledger_state=ticked,
        fb_txs=tuple(mempool_txs),
        fb_is_leader=is_leader,
    )
    blk = forge_shelley_block(hot_key, can_be_leader, args, era=era)
    forged = ForgedBlock(
        block=Block(
            header_cbor=blk.shelley_block_raw.block_header.memo.original_bytes,
            block_hash=blk.shelley_block_header_hash,
            block_number=block_context.bc_block_no,
            slot=slot,
        ),
        cbor=disk_block_bytes(era, blk),
        era=era,
        shelley_block=blk,
    )
    logger.debug(
        "forge_block: %s block #%d slot=%d txs=%d hash=%s",
        era_name(int(era)),
        forged.block.block_number,
        slot,
        len(mempool_txs),
        forged.block.block_hash.hex()[:16],
    )
    return forged
