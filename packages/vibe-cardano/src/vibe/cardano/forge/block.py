"""Shelley-based block forging: ``forgeShelleyBlock`` and the per-era ``BlockForging`` records.

A forged block is exactly what Haskell's forging code builds (m7.8.8a, FORGE-8):

* the **body** is the ledger's ``AlonzoBlockBody`` pattern constructor
  (:func:`vibe.cardano.ledger.eras.alonzo.block_body.mk_alonzo_block_body`) over
  every transaction the forge was given, serialised at the era's
  ``eraProtVerLow``;
* the **header** is the Praos ``HeaderBody`` with the protocol version of the
  block config (``shelleyProtocolVersion``: ``cardanoProtocolVersion``, 11.6 for
  cardano-node 11.2.4), signed by the KES ``HotKey`` through
  ``forgePraosFields`` and memoized by the ``Header`` pattern
  (:func:`vibe.cardano.protocol.praos.header.mk_header`);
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
* ``NP.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
  Ouroboros/Consensus/Shelley/Node/Praos.hs: ``praosBlockForging`` (:41-58),
  ``praosSharedBlockForging`` (:60-92);
* ``NT.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
  Ouroboros/Consensus/Shelley/Node/TPraos.hs: ``shelleySharedBlockForging``
  (:71-138), whose TPraos ``checkCanForge`` and ``mkHeader`` are m7.8.8b's;
* ``Block.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
  Ouroboros/Consensus/Shelley/Ledger/Block.hs: ``toShelleyPrevHash`` (:274-277),
  ``encodeShelleyBlock`` (:314-318);
* ``I.hs`` = vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/
  BlockBody/Internal.hs: ``pattern AlonzoBlockBody`` (:126-160),
  ``blockBodySize`` (:104); Babbage and Conway reuse it
  (eras/conway/impl/src/Cardano/Ledger/Conway/BlockBody.hs:33-39).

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
from vibe.cardano.consensus.shelley.block import mk_shelley_block
from vibe.cardano.consensus.shelley.integrity import verify_block_integrity
from vibe.cardano.consensus.shelley.ledger import ShelleyTip, TickedShelleyLedgerState
from vibe.cardano.forge.api import (
    BlockContext,
    ForgeBlockArgs,
    ForgeStateUpdateInfo,
    forge_state_update_info_from_update_info,
)
from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoSegWitTx, mk_alonzo_block_body
from vibe.cardano.ledger.eras.block import Block as LedgerBlock
from vibe.cardano.ledger.eras.block import block_body_size, encode_block, hash_block_body
from vibe.cardano.network.block import Point
from vibe.cardano.protocol.praos.header import HeaderBody, mk_header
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

_TPRAOS_PENDING = (
    "TPraos forging (forgeTPraosFields, the TPraos mkHeader and tpraosCheckCanForge) "
    "lands in m7.8.8b"
)


def _shelley_based(era: CardanoEra) -> CardanoEra:
    era = CardanoEra(era)
    if era is CardanoEra.BYRON:
        raise ValueError("forgeShelleyBlock forges Shelley-based blocks, not Byron blocks")
    return era


# ---------------------------------------------------------------------------
# forgeShelleyBlock (Forge.hs:41-86)
# ---------------------------------------------------------------------------


def _extract_tx(vtx: Any) -> Any:
    """``extractTx (ShelleyValidatedTx _txid vtx) = SL.extractValidatedTx vtx`` (Forge.hs:78-79).

    The body constructor needs each transaction's parts as their original
    bytes and its is-valid flag (``originalBytes . view bodyTxL``, ``witsTxL``,
    ``auxDataTxL``, ``isPhase2ValidTxL``, I.hs:126-160), which is what an
    ``AlonzoSegWitTx`` holds. Accepted here:

    * the mempool's typed ``Validated (GenTx (ShelleyBlock proto era))``, a
      :class:`~vibe.cardano.consensus.shelley.mempool.ShelleyValidatedTx`
      (m7.8.9b): ``extractValidatedTx`` gives the ``ConwayTx`` as validated (its
      flag as ``applyAlonzoBasedTx`` set it), and ``ConwayTx.seg_wit_tx`` its parts'
      original bytes;
    * an ``AlonzoSegWitTx`` as is;
    * a transaction's original bytes, split by :meth:`AlonzoSegWitTx.from_tx_bytes`
      (the parts' bytes are slices, never re-encoded, as a memoized ``AlonzoTx``
      keeps them).

    Raises:
        TypeError: anything else.
        DecoderError: bytes that are not an Alonzo-family transaction.
    """
    from vibe.cardano.consensus.shelley.mempool import ShelleyValidatedTx
    from vibe.cardano.ledger.api.mempool import extract_validated_tx

    if isinstance(vtx, ShelleyValidatedTx):
        return extract_validated_tx(vtx.vtx).seg_wit_tx()
    if isinstance(vtx, AlonzoSegWitTx):
        return vtx
    if isinstance(vtx, bytes | bytearray | memoryview):
        return AlonzoSegWitTx.from_tx_bytes(bytes(vtx))
    raise TypeError(f"extractTx: no ledger transaction in {type(vtx).__name__}")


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
    * ``body = mkBasicBlockBody & txSeqBlockBodyL .~ txs`` (:71-74), i.e. the
      ``AlonzoBlockBody`` pattern at the era's ``eraProtVerLow`` (I.hs:126-160);
    * ``actualBodySize = blockBodySize protocolVersion body`` (:76), the length
      of the body's segments (I.hs:104);
    * ``hdr <- mkHeader hotKey cbl fbIsLeader fbCurrentSlotNo fbCurrentBlockNo
      prevHash (hashBlockBody body) actualBodySize protocolVersion`` (:53-63),
      Praos ``mkHeader`` (PP.hs:97-120): ``forgePraosFields`` signs the
      ``HeaderBody`` with the HotKey and the ``Header`` pattern memoizes it at
      ``pvMajor protocolVersion``;
    * ``blk = mkShelleyBlock (SL.Block hdr body)`` (:64), returned under
      ``assert (verifyBlockIntegrity (configSlotsPerKESPeriod (configConsensus
      fbConfig)) blk)`` (:65-67). GHC's ``assert`` is a Python ``assert``
      statement here: both are in the source and both are dropped by the
      optimiser (``-O``); vibe runs without ``-O`` (gap entry "Forging --
      assert (verifyBlockIntegrity ...) runs").

    ``era`` is the type application ``@era`` (Haskell's function is
    era-polymorphic): Babbage and Conway forge here; the TPraos eras
    (Shelley..Alonzo) need TPraos ``mkHeader`` and raise ``NotImplementedError``
    (m7.8.8b). ``args.fb_config`` is the era's ``TopLevelConfig``: ``block`` a
    ``ShelleyBlockConfig``, ``protocol`` a ``PraosConfig``.
    ``args.fb_current_ticked_ledger_state`` is a ``TickedShelleyLedgerState``;
    only its tip is read (``getTipHash``).

    Returns:
        The ``ShelleyBlock`` (``vibe.cardano.consensus.shelley.block``).

    Raises:
        NotImplementedError: a TPraos era (m7.8.8b).
        ValueError: Byron (never a Shelley block).
        RuntimeError: from ``HotKey.getOCert`` / ``HotKey.sign`` on a poisoned key.
        AssertionError: the forged block fails ``verifyBlockIntegrity``.
    """
    era = _shelley_based(era)
    if era in TPRAOS_ERAS:
        raise NotImplementedError(_TPRAOS_PENDING)
    if era not in PRAOS_ERAS:
        raise ValueError(f"forgeShelleyBlock: {era_name(int(era))} is not a Praos era")

    protocol_version = args.fb_config.block.shelley_protocol_version
    body = mk_alonzo_block_body(
        [_extract_tx(t) for t in args.fb_txs], ERA_PROT_VER_LOW[era_name(int(era))]
    )
    actual_body_size = block_body_size(body, Version(protocol_version.major))
    body_hash = hash_block_body(body)
    prev_hash = _prev_hash(args.fb_current_ticked_ledger_state)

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
    hdr = mk_header(fields.praos_to_sign, fields.praos_signature)
    blk = mk_shelley_block(LedgerBlock(hdr, body))
    # configSlotsPerKESPeriod for Praos: praosSlotsPerKESPeriod (praosParams cfg)
    # (PP.hs:72-75).
    slots_per_kes_period = args.fb_config.protocol.praos_params.praos_slots_per_kes_period
    assert verify_block_integrity(slots_per_kes_period, blk), (
        "forgeShelleyBlock: the forged block fails verifyBlockIntegrity"
    )
    return blk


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
    ``shelleySharedBlockForging`` (NT.hs:111-124), whose fields are the same
    except ``checkCanForge`` (``tpraosCheckCanForge``) and the header the
    shared ``forgeShelleyBlock`` builds (TPraos ``mkHeader``), both m7.8.8b's.
    Several eras' records share one ``hot_key`` (``blockForgingShelleyBased``,
    Cardano/Node.hs:1005-1050).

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
        """``praosCheckCanForge (configConsensus cfg) curSlot`` on the forge state info.

        ``None`` is ``Right ()``. Haskell: NP.hs:86-89 (TPraos: NT.hs:118-122,
        m7.8.8b).
        """
        if self.era in TPRAOS_ERAS:
            raise NotImplementedError(_TPRAOS_PENDING)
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
    """``shelleySharedBlockForging``: a TPraos era's record (NT.hs:71-138).

    Its ``check_can_forge`` and ``forge_block`` raise ``NotImplementedError``
    until m7.8.8b; the record exists so that the hard fork dispatch never
    reports ``CurrentEraLacksBlockForging`` where Haskell has a forging.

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
      the header body (``forgePraosFields``, Protocol/Praos.hs:172-205);
    * ``can_be_leader``: the ``PraosCanBeLeader`` of the leader credentials
      (the header's issuer key is its cold key, its VRF key
      ``deriveVerKeyVRF`` of its VRF signing key).

    It builds:

    * the era's ``TopLevelConfig``: ``block = mkShelleyBlockConfig
      protocol_version genesis`` and ``protocol = PraosConfig`` of the era's
      ``PraosParams``, both from the Shelley genesis (Cardano/Node.hs:627-641,
      647-777); ``protocol_version`` is the node's ``cardanoProtocolVersion``
      (``ProtVer 11 6``), which also gives ``MaxMajorProtVer`` (Node.hs:588);
    * a ``TickedShelleyLedgerState`` holding only the tip at
      ``bc_prev_point`` (``ShelleyTip prev.slot (bc_block_no - 1) prev.hash``,
      ``Origin`` at genesis): ``forgeShelleyBlock`` reads only its
      ``getTipHash`` (Forge.hs:81-86), and ``forge`` takes the ledger state at
      ``bcPrevPoint`` (NodeKernel/Forge.hs:91-127);
    * ``fbTxs``: all of ``mempool_txs`` (transaction bytes, split by
      ``AlonzoSegWitTx.from_tx_bytes``); there is no size selection here.

    Raises:
        NotImplementedError: a TPraos era (m7.8.8b).
        RuntimeError: ``HotKey.getOCert`` / ``HotKey.sign`` on a poisoned key
            (``"trying to read OpCert for poisoned key"``); the forge loop never
            gets here then, since ``updateForgeState`` failed first.
        AssertionError: the block fails ``verifyBlockIntegrity`` (Forge.hs:65-67).
    """
    era = _shelley_based(era)
    if era in TPRAOS_ERAS:
        raise NotImplementedError(_TPRAOS_PENDING)
    g = shelley_genesis
    cfg = TopLevelConfig(
        # forgeShelleyBlock reads no EpochInfo.
        protocol=PraosConfig(
            praos_params=mk_praos_params(
                era,
                slots_per_kes_period=g.sg_slots_per_kes_period,
                active_slots_coeff=g.sg_active_slot_coeff,
                security_param=g.sg_security_param,
                max_kes_evolutions=g.sg_max_kes_evolutions,
                max_major_pv=MaxMajorProtVer(protocol_version.major),
            ),
            praos_epoch_info=dummy_epoch_info(),
        ),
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
