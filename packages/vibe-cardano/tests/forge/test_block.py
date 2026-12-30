"""The forge loop's block forging (``vibe.cardano.forge.block.forge_block``), m7.8.8a.

``forge_block`` is the interim adapter over ``forgeShelleyBlock``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/
Consensus/Shelley/Ledger/Forge.hs:41-86 at 88ae3dbc). Checked here against
Haskell-written blocks and Haskell rules:

* the header's block number and previous hash come from the ``BlockContext``
  (``fbCurrentBlockNo`` and the tip of the ledger state at ``bcPrevPoint``),
  checked against the 460 blocks an 11.2.4 node forged in the ImmutableDB
  fixture chunks 30380-30382;
* the body is the ledger's ``AlonzoBlockBody`` constructor over the forge's
  transactions: re-forging a Haskell-written preview block from its own
  transactions gives the body size and body hash its producer wrote;
* the header carries the block config's protocol version, the block is
  written with its era's disk tag, and it passes ``verifyBlockIntegrity`` (the
  ``assert``, Forge.hs:65-67) at any KES evolution of the HotKey;
* the TPraos eras (Shelley to Alonzo) forge TPraos headers over their era's
  body (m7.8.8b); Byron is never a Shelley block.

The byte-for-byte reproductions are in test_forge_shelley_block_golden.py.
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from vibe.cardano.binary.decoder import DecoderError, decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.protocol.hotkey import mk_hot_key_at_evolution
from vibe.cardano.consensus.protocol.praos import PraosIsLeader
from vibe.cardano.consensus.protocol.praos_common import (
    PraosCanBeLeader,
    PraosCredentialsUnsound,
)
from vibe.cardano.consensus.protocol.tpraos import TPraosIsLeader
from vibe.cardano.consensus.shelley.block import (
    ShelleyHeader,
    header_block_no,
    header_prev_hash,
    mk_shelley_header,
)
from vibe.cardano.consensus.shelley.integrity import verify_header_integrity
from vibe.cardano.crypto.kes import kes_derive_vk, kes_keygen, kes_update
from vibe.cardano.crypto.vrf import VRF_OUTPUT_SIZE, VRF_PROOF_SIZE, CertifiedVRF
from vibe.cardano.forge.api import BlockContext, mk_current_block_context
from vibe.cardano.forge.block import ForgedBlock, forge_block
from vibe.cardano.ledger.core import _aeson as aeson
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoBlockBody, mk_alonzo_block_body
from vibe.cardano.ledger.eras.shelley.block_body import ShelleyBlockBody
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.network.anchored_fragment import AnchoredFragment, anchor_from_block
from vibe.cardano.network.block import ORIGIN, BlockHash, GenesisHash, Point
from vibe.cardano.protocol.praos.header import OCert, decode_header
from vibe.cardano.protocol.tpraos.header import BHeader

from .test_block_context import chain  # noqa: F401  (the Haskell-written fixture chain)
from .test_forge_shelley_block_golden import (
    PREVIEW,
    PREVIEW_GENESIS,
    _chunk_blocks,
    _ledger_block,
)

#: The node's ``cardanoProtocolVersion`` (cardano-node Protocol/Cardano.hs:192-194).
PV = ProtVer(11, 6)
#: Conway's header decoder takes the 448-byte Sum6KES signature.
DEPTH = 6


@pytest.fixture(scope="module")
def genesis() -> Any:
    """The published preview Shelley genesis: slotsPerKESPeriod 129600."""
    return shelley_genesis_from_json(aeson.loads(PREVIEW_GENESIS.read_bytes()))


@pytest.fixture(scope="module")
def kes() -> tuple[Any, OCert]:
    kes_sk = kes_keygen(DEPTH)
    return kes_sk, OCert(vk_hot=kes_derive_vk(kes_sk), n=0, kes_period=0, sigma=b"\x44" * 64)


def _is_leader(era: CardanoEra = CardanoEra.CONWAY) -> PraosIsLeader | TPraosIsLeader:
    """A synthetic leader proof: fixed VRF output and proof bytes.

    ``PraosIsLeader`` for Babbage and Conway; ``TPraosIsLeader`` (a nonce and a
    leader certificate) for Shelley to Alonzo. ``forgeShelleyBlock`` copies it
    into the header unchecked.
    """
    leader = CertifiedVRF(output=b"\x22" * VRF_OUTPUT_SIZE, proof=b"\x11" * VRF_PROOF_SIZE)
    if era < CardanoEra.BABBAGE:
        eta = CertifiedVRF(output=b"\x33" * VRF_OUTPUT_SIZE, proof=b"\x44" * VRF_PROOF_SIZE)
        return TPraosIsLeader(eta, leader)
    return PraosIsLeader(leader)


def _ctx(block_no: int, prev_hash: bytes | None, prev_slot: int = 0) -> BlockContext:
    """``BlockContext block_no prev``: ``GenesisPoint`` when ``prev_hash`` is ``None``."""
    prev = ORIGIN if prev_hash is None else Point(slot=prev_slot, hash=prev_hash)
    return BlockContext(bc_block_no=block_no, bc_prev_point=prev)


def _can_be_leader(ocert: OCert, kes_sk: Any) -> PraosCanBeLeader:
    """``PraosCanBeLeader``: the cold key ``0xbb..``, the VRF signing key ``0x00.. || 0xcc..``."""
    return PraosCanBeLeader(
        praos_can_be_leader_cold_ver_key=VKey(b"\xbb" * 32),
        praos_can_be_leader_sign_key_vrf=b"\x00" * 32 + b"\xcc" * 32,
        praos_can_be_leader_credentials_source=PraosCredentialsUnsound(ocert, kes_sk),
    )


def _forge(
    genesis: Any,
    kes: tuple[Any, OCert],
    slot: int,
    ctx: BlockContext,
    *,
    txs: list[bytes] | None = None,
    era: CardanoEra = CardanoEra.CONWAY,
    kes_sk: Any = None,
    kes_period: int = 0,
    pv: ProtVer = PV,
) -> ForgedBlock:
    sk, ocert = kes
    sk = sk if kes_sk is None else kes_sk
    # The HotKey at the key's evolution (mkHotKeyAtEvolution, HotKey.hs:229-243):
    # forge_block signs through it (forgePraosFields, Protocol/Praos.hs:172-205).
    hot_key = mk_hot_key_at_evolution(
        kes_period, ocert, sk, ocert.kes_period, genesis.sg_max_kes_evolutions
    )
    return forge_block(
        slot=slot,
        is_leader=_is_leader(era),
        block_context=ctx,
        mempool_txs=[] if txs is None else txs,
        hot_key=hot_key,
        can_be_leader=_can_be_leader(ocert, sk),
        protocol_version=pv,
        era=era,
        shelley_genesis=genesis,
    )


def _decode(raw_header: bytes) -> ShelleyHeader:
    """The Conway header decoder (``decCBOR @(Header (ShelleyBlock ...))``)."""
    return mk_shelley_header(
        decode_full(ERA_PROT_VER_LOW["Conway"], "Header", decode_header, raw_header)
    )


def _header_body(forged: ForgedBlock) -> Any:
    return _decode(forged.block.header_cbor).shelley_header_raw.body


# ---------------------------------------------------------------------------
# The body: Haskell's AlonzoBlockBody over the forge's transactions
# ---------------------------------------------------------------------------


def _tx_bytes(tx: Any) -> bytes:
    """``encCBOR (AlonzoTx body wits isValid aux)``: a 4-list of the parts' bytes
    (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs, ``encodeNullMaybe`` aux).
    """
    aux = b"\xf6" if tx.aux_data is None else tx.aux_data
    return b"\x84" + tx.body + tx.wits + (b"\xf5" if tx.is_valid else b"\xf4") + aux


def test_forged_body_has_the_size_and_hash_haskell_wrote(genesis: Any, kes: Any) -> None:
    """Re-forging a Haskell-written preview Conway block from its own transactions.

    ``forge_block`` takes each transaction's bytes, so the body is
    ``mkBasicBlockBody & txSeqBlockBodyL .~ txs`` (Forge.hs:71-74, the
    ``AlonzoBlockBody`` pattern, Alonzo/BlockBody/Internal.hs:126-160): the
    header's ``bsize`` and ``bhash`` are the ones the block's producer wrote,
    and the written body decodes to the same segments. The block is the first
    of the fixture with three or more transactions whose body the constructor
    writes (indefinite-length bodies are not written by ``AlonzoBlockBody``).
    """
    for disk in _chunk_blocks(PREVIEW, ["30380", "30381", "30382"]):
        era_index, blk = _ledger_block(disk)
        body = blk.block_body
        if (
            era_index == CardanoEra.CONWAY
            and isinstance(body, AlonzoBlockBody)
            and len(body.txs()) >= 3
            and mk_alonzo_block_body(body.txs(), ERA_PROT_VER_LOW["Conway"]) == body
        ):
            break
    else:
        pytest.fail("no Conway block with three transactions in the fixture")
    hb = blk.block_header.body
    txs = [_tx_bytes(t) for t in body.txs()]
    sk, ocert = kes
    # A fresh key whose opcert starts at the block slot's KES period.
    at_slot = OCert(ocert.vk_hot, 0, hb.slot_no // genesis.sg_slots_per_kes_period, ocert.sigma)
    forged = _forge(genesis, (sk, at_slot), hb.slot_no, _ctx(hb.block_no, b"\xaa" * 32), txs=txs)
    got = _header_body(forged)
    assert (got.body_size, got.body_hash) == (hb.body_size, hb.body_hash)
    era_index, era_blk = _ledger_block(forged.cbor)
    assert era_index == CardanoEra.CONWAY
    assert era_blk.block_body == body


def test_forge_takes_typed_shelley_validated_txs(genesis: Any, kes: Any) -> None:
    """``extractTx (ShelleyValidatedTx _ vtx) = SL.extractValidatedTx vtx`` (Forge.hs:78-79):
    the mempool's typed ``Validated (GenTx ...)`` (m7.8.9b) gives the same body, size and
    hash as the transactions' bytes, through ``ConwayTx.seg_wit_tx`` (the parts' original
    bytes, the flag as the ledger saw it).
    """
    from vibe.cardano.consensus.shelley.mempool import ShelleyValidatedTx
    from vibe.cardano.ledger.api.mempool import ValidatedTx
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx

    for disk in _chunk_blocks(PREVIEW, ["30380", "30381", "30382"]):
        era_index, blk = _ledger_block(disk)
        body = blk.block_body
        if (
            era_index == CardanoEra.CONWAY
            and isinstance(body, AlonzoBlockBody)
            and len(body.txs()) >= 3
            and mk_alonzo_block_body(body.txs(), ERA_PROT_VER_LOW["Conway"]) == body
        ):
            break
    else:
        pytest.fail("no Conway block with three transactions in the fixture")
    hb = blk.block_header.body
    vtxs = []
    for t in body.txs():
        tx = decode_full(ERA_PROT_VER_LOW["Conway"], "Tx", decode_conway_tx, _tx_bytes(t))
        st_ann = type("StAnnTx", (), {"tx": tx})()
        vtxs.append(ShelleyValidatedTx(tx.tx_id(), ValidatedTx(st_ann, PV, hb.slot_no)))
    sk, ocert = kes
    at_slot = OCert(ocert.vk_hot, 0, hb.slot_no // genesis.sg_slots_per_kes_period, ocert.sigma)
    forged = _forge(genesis, (sk, at_slot), hb.slot_no, _ctx(hb.block_no, b"\xaa" * 32), txs=vtxs)
    got = _header_body(forged)
    assert (got.body_size, got.body_hash) == (hb.body_size, hb.body_hash)
    assert _ledger_block(forged.cbor)[1].block_body == body


@pytest.mark.parametrize("era", [CardanoEra.SHELLEY, CardanoEra.ALLEGRA, CardanoEra.MARY])
def test_a_shelley_family_era_takes_no_alonzo_family_transaction(era: CardanoEra) -> None:
    """``extractTx`` gives the era's own ``Tx`` (Forge.hs:78-79); the mempool's typed
    ``ShelleyValidatedTx`` holds a ``ConwayTx`` (the mempool instance is Conway's
    only), and an ``AlonzoSegWitTx`` is the other body family's parts: for Shelley,
    Allegra and Mary both are a ``TypeError`` naming the era, never an Alonzo body.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import era_name
    from vibe.cardano.consensus.shelley.mempool import ShelleyValidatedTx
    from vibe.cardano.core_types import TxId
    from vibe.cardano.forge.block import _extract_tx
    from vibe.cardano.ledger.api.mempool import ValidatedTx
    from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoSegWitTx

    vtx = ShelleyValidatedTx(TxId(b"\x00" * 32), ValidatedTx(object(), None, 1))  # type: ignore[arg-type]
    with pytest.raises(TypeError, match=era_name(int(era))):
        _extract_tx(vtx, era)
    parts = AlonzoSegWitTx(body=b"\xa0", wits=b"\xa0")
    with pytest.raises(TypeError, match=era_name(int(era))):
        _extract_tx(parts, era)


def test_forge_with_no_transactions(genesis: Any, kes: Any) -> None:
    """An empty body: four empty segments, ``tx_bodies``, ``tx_witness_sets``,
    ``auxiliary_data`` (a map) and ``invalid_transactions`` (``80 80 a0 80``), size 4.
    """
    forged = _forge(genesis, kes, 500, _ctx(42, b"\xaa" * 32, 499))
    assert _header_body(forged).body_size == 4
    assert forged.block.block_number == 42 and forged.block.slot == 500
    assert forged.cbor.endswith(b"\x80\x80\xa0\x80")


def test_forge_rejects_what_is_not_a_transaction(genesis: Any, kes: Any) -> None:
    """``extractTx`` takes a validated transaction; bytes that are not an
    Alonzo-family 4-list fail to split (``AlonzoSegWitTx.from_tx_bytes``).
    """
    with pytest.raises(DecoderError):
        _forge(genesis, kes, 500, _ctx(42, b"\xaa" * 32), txs=[b"\x83\x01\x02\x03"])


# ---------------------------------------------------------------------------
# The header: protocol version, era tag, KES evolution
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("era", "tag"), [(CardanoEra.BABBAGE, 6), (CardanoEra.CONWAY, 7)])
def test_era_tag_and_protocol_version(genesis: Any, kes: Any, era: CardanoEra, tag: int) -> None:
    """The header's ``protVer`` is ``shelleyProtocolVersion`` of the block config
    (Forge.hs:69), and the disk block is ``prependTag (era + 1)``
    (Cardano/Node.hs:159-180: Babbage 6, Conway 7).
    """
    forged = _forge(genesis, kes, 500, _ctx(1, b"\xaa" * 32), era=era, pv=ProtVer(10, 2))
    assert forged.era is era
    assert forged.cbor[:2] == bytes((0x82, tag))
    assert _header_body(forged).prot_ver == ProtVer(10, 2)


def test_kes_signature_at_a_later_evolution(genesis: Any, kes: Any) -> None:
    """The HotKey signs at its evolution: a key evolved to period 3 forges in
    slot ``3 * 129600``, and the header verifies (``verifyHeaderIntegrity``,
    Shelley/Protocol/Praos.hs:122-140). The same key one period later makes a
    block that fails ``verifyBlockIntegrity``, which the ``assert`` of
    Forge.hs:65-67 catches.
    """
    sk = kes[0]
    for p in range(3):
        sk = kes_update(sk, p)
    spkp = genesis.sg_slots_per_kes_period
    forged = _forge(genesis, kes, 3 * spkp, _ctx(1, b"\xaa" * 32), kes_sk=sk, kes_period=3)
    hdr = _decode(forged.block.header_cbor).shelley_header_raw
    assert verify_header_integrity(spkp, hdr)
    with pytest.raises(AssertionError, match="verifyBlockIntegrity"):
        _forge(genesis, kes, 4 * spkp, _ctx(1, b"\xaa" * 32), kes_sk=sk, kes_period=3)


def test_block_hash_is_the_header_hash(genesis: Any, kes: Any) -> None:
    """``shelleyBlockHeaderHash``: Blake2b-256 of the header's bytes."""
    forged = _forge(genesis, kes, 500, _ctx(1, b"\xaa" * 32))
    digest = hashlib.blake2b(forged.block.header_cbor, digest_size=32).digest()
    assert forged.block.block_hash == digest


@pytest.mark.parametrize(
    ("era", "tag", "body"),
    [
        (CardanoEra.SHELLEY, 2, ShelleyBlockBody),
        (CardanoEra.ALLEGRA, 3, ShelleyBlockBody),
        (CardanoEra.MARY, 4, ShelleyBlockBody),
        (CardanoEra.ALONZO, 5, AlonzoBlockBody),
    ],
)
def test_tpraos_eras_forge_tpraos_blocks(
    genesis: Any, kes: Any, era: CardanoEra, tag: int, body: type
) -> None:
    """A TPraos era forges a TPraos header (``BHeader``, TPraos ``mkHeader``,
    Shelley/Protocol/TPraos.hs:99-125) over its era's body
    (``mkBasicBlockBody``: ``ShelleyBlockBody`` for Shelley, Allegra and Mary,
    ``AlonzoBlockBody`` for Alonzo), with the era's disk tag; its KES signature
    verifies at ``tpraosSlotsPerKESPeriod`` (TPraos.hs:80-98).
    """
    sk, ocert = kes
    tx = _shelley_tx() if body is ShelleyBlockBody else _alonzo_tx()
    forged = _forge(genesis, kes, 500, _ctx(7, b"\xaa" * 32), era=era, txs=[tx])
    assert forged.cbor[:2] == bytes((0x82, tag))
    blk = forged.shelley_block.shelley_block_raw
    assert isinstance(blk.block_header, BHeader)
    assert isinstance(blk.block_body, body)
    hb = blk.block_header.body
    leader = _is_leader(era)
    assert (hb.eta, hb.leader) == (leader.tpraos_is_leader_eta, leader.tpraos_is_leader_proof)  # type: ignore[union-attr]
    assert (hb.block_no, hb.slot_no, hb.prev_hash, hb.prot_ver) == (7, 500, b"\xaa" * 32, PV)
    assert (hb.body_size, hb.body_hash) == (blk.block_body.size, blk.block_body.hash)
    assert verify_header_integrity(genesis.sg_slots_per_kes_period, blk.block_header)


def test_a_tpraos_era_needs_a_tpraos_leader_proof(genesis: Any, kes: Any) -> None:
    """The forge loop's leadership step is Praos's ``checkIsLeader`` (a
    ``PraosIsLeader``); in a TPraos era the interim adapter refuses it by name
    instead of failing inside ``forgeTPraosFields`` (Haskell's types rule the
    case out; the TPraos leader check is M7.3.18's).
    """
    sk, ocert = kes
    hot_key = mk_hot_key_at_evolution(0, ocert, sk, 0, genesis.sg_max_kes_evolutions)
    with pytest.raises(TypeError, match="TPraosIsLeader"):
        forge_block(
            slot=500,
            is_leader=_is_leader(CardanoEra.CONWAY),
            block_context=_ctx(1, b"\xaa" * 32),
            mempool_txs=[],
            hot_key=hot_key,
            can_be_leader=_can_be_leader(ocert, sk),
            protocol_version=PV,
            era=CardanoEra.ALONZO,
            shelley_genesis=genesis,
        )


def _shelley_tx() -> bytes:
    """A structurally valid Shelley-family transaction ``[body, wits, null]``."""
    return bytes.fromhex("83a0a0f6")


def _alonzo_tx() -> bytes:
    """A structurally valid Alonzo-family transaction ``[body, wits, true, null]``."""
    return bytes.fromhex("84a0a0f5f6")


def test_byron_is_not_a_shelley_block(genesis: Any, kes: Any) -> None:
    with pytest.raises(ValueError):
        _forge(genesis, kes, 500, _ctx(1, b"\xaa" * 32), era=CardanoEra.BYRON)


# ---------------------------------------------------------------------------
# The header Haskell forged, from the block context (Haskell-written chain)
# ---------------------------------------------------------------------------


def _expected_context(
    slot: int, anchor: ShelleyHeader, on_chain: list[ShelleyHeader]
) -> tuple[int, bytes]:
    """``(bcBlockNo, hash of bcPrevPoint)`` by ``mkCurrentBlockContext``'s rules
    (vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
    ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs:201-261
    at 88ae3dbc), read off a plain list of headers (oldest first) after the
    anchor block, for the branches the fixture chain takes:

    * no headers, ``Empty (Anchor s h b)`` with ``s < slot`` (Forge.hs:216-218):
      ``succ b`` on the anchor;
    * ``c' :> hdr`` with ``blockSlot hdr < slot`` (LT, Forge.hs:221-225):
      ``blockContextFromPrevHeader hdr`` = ``succ (blockNo hdr)`` on ``hdr``
      (Forge.hs:184-191);
    * ``blockSlot hdr == slot`` and ``hdr`` not an EBB (EQ, Forge.hs:251-261):
      ``blockNo hdr`` on ``AF.headPoint c'``, the header before ``hdr`` or the
      anchor.
    """
    newest_first = [*reversed(on_chain), anchor]
    tip = newest_first[0].get_header_fields()
    if tip.slot < slot:
        return tip.block_no + 1, tip.hash
    assert on_chain and tip.slot == slot
    return tip.block_no, newest_first[1].get_header_fields().hash


def test_forged_header_carries_haskells_block_no_and_prev_hash(
    chain: list[ShelleyHeader],  # noqa: F811
    genesis: Any,
    kes: Any,
) -> None:
    """``forgeShelleyBlock`` (vendor/ouroboros-consensus/ouroboros-consensus-cardano/
    src/shelley/Ouroboros/Consensus/Shelley/Ledger/Forge.hs:48-86) writes
    ``fbCurrentSlotNo``, ``fbCurrentBlockNo`` (the context's ``bcBlockNo``,
    NodeKernel/Forge.hs:124) and ``prevHash = toShelleyPrevHash . castHash .
    getTipHash`` of the ledger state at ``bcPrevPoint``.

    The context is ``mk_current_block_context`` over an anchored fragment of the
    11.2.4-forged fixture chain, grown one header at a time from an anchor at its
    first block. For each block ``B`` with parent ``P``:

    * the fragment ends at ``P`` (``B`` not yet on it): the forged header's block
      number and previous hash are the ones ``mkCurrentBlockContext``'s rules give
      for that fragment (``_expected_context``, from ``P`` alone), and they are
      ``B``'s, as the Haskell node forged ``B`` on ``P``;
    * the fragment ends at ``B`` and the forge slot is ``slot(B)`` (a sibling):
      again the rules' answer, ``B``'s block number on ``P``.
    """
    sk, ocert = kes

    def forge_on(slot: int, frag: AnchoredFragment) -> ShelleyHeader:
        ctx = mk_current_block_context(slot, frag)
        assert isinstance(ctx, BlockContext)
        # verifyBlockIntegrity checks the header's KES period: the fresh key's
        # opcert starts at the fixture slot's period (evolution 0).
        period = slot // genesis.sg_slots_per_kes_period
        at_slot = OCert(vk_hot=ocert.vk_hot, n=0, kes_period=period, sigma=ocert.sigma)
        got = _decode(_forge(genesis, (sk, at_slot), slot, ctx).block.header_cbor)
        assert got.get_header_fields().slot == slot
        return got

    # The chain twice: a plain list the rules read, and the anchored fragment
    # (anchored at the first block) that mk_current_block_context reads.
    anchor, on_chain = chain[0], []
    frag = AnchoredFragment(anchor_from_block(anchor))
    checked = 0
    for hdr in chain[1:]:
        slot = hdr.get_header_fields().slot
        exp_no, exp_prev = _expected_context(slot, anchor, on_chain)
        got = forge_on(slot, frag)
        assert (header_block_no(got), header_prev_hash(got)) == (exp_no, BlockHash(exp_prev))
        # The rules agree with the Haskell node, which forged hdr on this chain.
        assert (header_block_no(hdr), header_prev_hash(hdr)) == (exp_no, BlockHash(exp_prev))

        on_chain.append(hdr)
        frag = frag.add_block(hdr)
        sib_no, sib_prev = _expected_context(slot, anchor, on_chain)
        assert (sib_no, sib_prev) == (exp_no, exp_prev)
        sib = forge_on(slot, frag)
        assert (header_block_no(sib), header_prev_hash(sib)) == (sib_no, BlockHash(sib_prev))
        checked += 1
    assert checked == 459


def test_forged_header_on_genesis_has_genesis_prev_hash(genesis: Any, kes: Any) -> None:
    """``GenesisPoint`` decodes back as ``GenesisHash`` (Block.hs:274-277)."""
    got = _decode(_forge(genesis, kes, 3, _ctx(0, None)).block.header_cbor)
    assert header_block_no(got) == 0
    assert isinstance(header_prev_hash(got), GenesisHash)
