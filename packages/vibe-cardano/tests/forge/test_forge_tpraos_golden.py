"""TPraos-era forging re-forges Haskell's bytes (m7.8.8b, FORGE-8).

Evidence, strongest first:

* **Haskell's golden TPraos headers, re-signed.** The consensus golden blocks
  ``golden/cardano/disk/Block_{Shelley,Allegra,Mary,Alonzo}``
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano) are the ledger's
  ``ledgerExamplesTPraos`` blocks (vendor/cardano-ledger/libs/
  cardano-protocol-tpraos/testlib/Test/Cardano/Protocol/TPraos/Examples.hs,
  ``exampleBlockHeader`` :124-146, ``exampleKeys`` :165-174,
  ``mkProtocolLedgerExamples`` :176-193). Every key is derived from a fixed
  seed: the cold key ``mkDSIGNKeyPair 1`` (32 bytes of 0x01), the VRF key
  ``mkVRFKeyPair 1`` (``genKeyVRF``, 32 bytes of 0x01), the KES key
  ``mkKESKeyPair (RawSeed 1 0 0 0 3)`` (``unsoundPureGenKeyKES`` of
  ``seedFromWords``: Blake2b-256 of the CBOR ``[1, 0, 0, 0, 3]``,
  eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Examples.hs:564-585).
  ``forge_tpraos_fields`` with a real ``HotKey`` over that KES key, the VRF
  certificates ``evalCertified () (mkBytes n) sk`` recomputed from the VRF
  key, and the body hash of the era's own body constructor over the golden's
  transaction, gives each golden header byte for byte, KES signature
  included.
* **forgeShelleyBlock over the golden transactions.** The ledger example sets
  ``bsize = 2345``, a placeholder; ``forgeShelleyBlock`` writes
  ``actualBodySize`` (Shelley/Ledger/Forge.hs:76). With that one field
  changed (and so the signature over it), the forged disk block is the golden
  one: the era's disk tag, the body's three or four segments, every other
  header field.
* **Haskell-written preview Alonzo blocks.** Every block of the preview
  ImmutableDB fixture chunks 00000 and 00001 (432 Alonzo blocks, written by
  the Haskell node from the preview Mithril snapshot) whose body Haskell's
  ``AlonzoBlockBody`` constructor reproduces is re-forged from its own
  transactions with a HotKey stand-in that checks the bytes it is asked to
  sign and answers the producer's signature.

These tests fail on the code before m7.8.8b: ``forge_shelley_block`` and the
TPraos records' ``check_can_forge`` raised ``NotImplementedError``, and there
was no ``forge_tpraos_fields``.
"""

from __future__ import annotations

import dataclasses
import hashlib
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.consensus.config.supports_node import mk_shelley_block_config
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name
from vibe.cardano.consensus.hardfork.history.epoch_info import dummy_epoch_info
from vibe.cardano.consensus.ledger.extended import TopLevelConfig
from vibe.cardano.consensus.protocol.hotkey import KESInfo, mk_hot_key
from vibe.cardano.consensus.protocol.praos_common import (
    MaxMajorProtVer,
    PraosCanBeLeader,
    PraosCredentialsUnsound,
)
from vibe.cardano.consensus.protocol.tpraos import (
    TPraosCannotForgeKeyNotUsableYet,
    TPraosCannotForgeWrongVRF,
    TPraosConfig,
    TPraosIsLeader,
    forge_tpraos_fields,
    forging_vrf_hash,
    mk_tpraos_params,
    tpraos_check_can_forge,
)
from vibe.cardano.consensus.shelley.ledger import ShelleyTip, TickedShelleyLedgerState
from vibe.cardano.crypto.dsign import ed25519_derive_vk, gen_key_dsign
from vibe.cardano.crypto.kes import kes_keygen_from_seed, kes_sign
from vibe.cardano.crypto.vrf import (
    CertifiedVRF,
    hash_vrf_vkey,
    vrf_keypair_from_seed,
    vrf_proof_to_hash,
    vrf_prove,
)
from vibe.cardano.forge.api import ForgeBlockArgs
from vibe.cardano.forge.block import disk_block_bytes, forge_shelley_block
from vibe.cardano.ledger.core import _aeson as aeson
from vibe.cardano.ledger.core.base_types import NEUTRAL_NONCE, ProtVer
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.ledger.eras import block as lb
from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoBlockBody, mk_alonzo_block_body
from vibe.cardano.ledger.eras.shelley.block_body import ShelleyBlockBody, mk_shelley_block_body
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.protocol.tpraos.header import (
    BHBody,
    bh_hash,
    mk_bheader,
    signable_representation,
)

from .test_forge_shelley_block_golden import (
    PREVIEW,
    PREVIEW_GENESIS,
    SYNTH_CONFIG,
    _chunk_blocks,
    _ledger_block,
    _RecordingHotKey,
)

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[4]
GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"

TPRAOS = [
    ("Shelley", CardanoEra.SHELLEY),
    ("Allegra", CardanoEra.ALLEGRA),
    ("Mary", CardanoEra.MARY),
    ("Alonzo", CardanoEra.ALONZO),
]

needs_golden = pytest.mark.skipif(
    not (GOLDEN / "Block_Shelley").is_file(),
    reason="vendor/ouroboros-consensus is not checked out (git submodule update)",
)


def _blake2b_256(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


# ---------------------------------------------------------------------------
# The ledger's exampleKeys and exampleBlockHeader inputs, derived from seeds
# ---------------------------------------------------------------------------

#: ``seedFromWords (RawSeed 1 0 0 0 3)``: ``hashWithEncoder shelleyProtVer encCBOR``
#: of the 5-tuple, a CBOR list of five words (Examples.hs:583-585, Arbitrary.hs:786-787).
KES_SEED = _blake2b_256(bytes.fromhex("850100000003"))
#: ``seedFromByte 1 32``: the cold key's and the VRF key's seed (Examples.hs:576-581).
BYTE_SEED = b"\x01" * 32
#: Sum6KES: ``KES StandardCrypto``.
KES_DEPTH = 6


def _mk_dummy_hash(n: int) -> bytes:
    """``mkDummyHash @Blake2b_256 n``: Blake2b-256 of ``encCBOR (n :: Int)`` (Binary/Random.hs:49-50).

    Only 0..23 are needed here: their CBOR is the one byte ``n``.
    """
    assert 0 <= n < 24
    return _blake2b_256(bytes([n]))


def _example_vrf() -> tuple[bytes, bytes]:
    """``mkVRFKeyPair 1``: ``genKeyVRF (seedFromByte 1 32)`` -> (vk, sk)."""
    return vrf_keypair_from_seed(BYTE_SEED)


def _certified(sk: bytes, seed: bytes) -> CertifiedVRF:
    """``mkCertifiedVRF (Seed (mkDummyHash n)) sk = evalCertified () seed sk`` (Examples.hs:212-222)."""
    proof = vrf_prove(sk, seed)
    return CertifiedVRF(output=vrf_proof_to_hash(proof), proof=proof)


def _example_is_leader() -> TPraosIsLeader:
    """``bheaderEta = mkCertifiedVRF (mkBytes 0) sk``, ``bheaderL = mkCertifiedVRF (mkBytes 1) sk``."""
    _vk, sk = _example_vrf()
    return TPraosIsLeader(
        tpraos_is_leader_eta=_certified(sk, _mk_dummy_hash(0)),
        tpraos_is_leader_proof=_certified(sk, _mk_dummy_hash(1)),
    )


def _golden(name: str) -> lb.Block:
    disk = (GOLDEN / f"Block_{name}").read_bytes()
    _era, blk = _ledger_block(disk)
    return blk


def _example_hot_key_and_leader(ocert: Any) -> tuple[Any, PraosCanBeLeader]:
    """A real ``HotKey`` over the example KES key, and the example credentials.

    The opcert is the golden's (``mkOCert exampleKeys 0 (KESPeriod 0)``: the
    cold key's signature over the hot key, which ``forgeTPraosFields`` copies
    from ``HotKey.getOCert``); its hot key must be the one derived from
    :data:`KES_SEED`.
    """
    _vk, vrf_sk = _example_vrf()
    kes_sk = kes_keygen_from_seed(KES_SEED, KES_DEPTH)
    hot_key = mk_hot_key(ocert, kes_sk, 0, 62)
    can_be_leader = PraosCanBeLeader(
        praos_can_be_leader_cold_ver_key=VKey(bytes(ed25519_derive_vk(gen_key_dsign(BYTE_SEED)))),
        praos_can_be_leader_sign_key_vrf=vrf_sk,
        praos_can_be_leader_credentials_source=PraosCredentialsUnsound(ocert, kes_sk),
    )
    return hot_key, can_be_leader


def _era_body(era: CardanoEra, txs: Any) -> Any:
    version = ERA_PROT_VER_LOW[era_name(int(era))]
    if era is CardanoEra.ALONZO:
        return mk_alonzo_block_body(txs, version)
    return mk_shelley_block_body(txs, version)


def _body_txs(body: Any) -> Any:
    return body.txs() if isinstance(body, AlonzoBlockBody) else body.sbb_txs


@needs_golden
@pytest.mark.parametrize(("name", "era"), TPRAOS)
def test_forge_tpraos_fields_signs_the_golden_tpraos_header(name: str, era: CardanoEra) -> None:
    """``forgeTPraosFields`` and the ``BHeader`` pattern give Haskell's golden header.

    The header body is ``exampleBlockHeader``'s (block 3, slot 9, previous hash
    ``mkDummyHash 2``, ``bsize`` 2345, ``ProtVer 2 0``), its ``bhash`` the hash
    of the era's body constructor over the golden's transaction; the issuer
    key, VRF key, the two certificates and the opcert come from
    ``forgeTPraosFields`` (TPraos.hs:132-160), the signature from the HotKey's
    real KES key at evolution 0 (``unsoundPureSignedKES () 0``).
    """
    blk = _golden(name)
    golden = blk.block_header
    body = blk.block_body
    assert isinstance(body, AlonzoBlockBody if era is CardanoEra.ALONZO else ShelleyBlockBody)
    rebuilt = _era_body(era, _body_txs(body))
    assert rebuilt == body
    hot_key, can_be_leader = _example_hot_key_and_leader(golden.body.ocert)

    def mk_bh_body(to_sign: Any) -> BHBody:
        return BHBody(
            block_no=3,
            slot_no=9,
            prev_hash=_mk_dummy_hash(2),
            issuer_vk=to_sign.tpraos_to_sign_issuer_vk,
            vrf_vk=to_sign.tpraos_to_sign_vrf_vk,
            eta=to_sign.tpraos_to_sign_eta,
            leader=to_sign.tpraos_to_sign_leader,
            body_size=2345,
            body_hash=rebuilt.hash,
            ocert=to_sign.tpraos_to_sign_ocert,
            prot_ver=ProtVer(2, 0),
        )

    fields = forge_tpraos_fields(hot_key, can_be_leader, _example_is_leader(), mk_bh_body)
    hdr = mk_bheader(fields.tpraos_to_sign, fields.tpraos_signature)
    assert hdr.memo.original_bytes == golden.memo.original_bytes
    assert bh_hash(hdr) == bh_hash(golden)


def _synth_genesis() -> Any:
    return shelley_genesis_from_json(
        aeson.loads((SYNTH_CONFIG / "shelley-genesis.json").read_bytes())
    )


def _ticked(tip: ShelleyTip | None) -> TickedShelleyLedgerState:
    # forgeShelleyBlock reads only getTipHash of the ticked ledger state (Forge.hs:81-86).
    return TickedShelleyLedgerState(
        unticked_shelley_ledger_tip=tip,
        ticked_shelley_ledger_transition=None,  # type: ignore[arg-type]
        ticked_shelley_ledger_state=None,  # type: ignore[arg-type]
    )


def _tpraos_cfg(genesis: Any, pv: ProtVer) -> TopLevelConfig:
    """The TPraos era's ``TopLevelConfig`` as far as ``forgeShelleyBlock`` reads it.

    ``protocol``: ``TPraosConfig`` of ``mkTPraosParams`` (Node.hs:618-623,
    ShelleyHFC.hs:265-270); ``block``: ``mkShelleyBlockConfig pv`` (Node.hs:647-777).
    """
    return TopLevelConfig(
        protocol=TPraosConfig(
            tpraos_params=mk_tpraos_params(MaxMajorProtVer(pv.major), NEUTRAL_NONCE, genesis),
            tpraos_epoch_info=dummy_epoch_info(),
        ),
        ledger=None,
        block=mk_shelley_block_config(pv, genesis, is_before_conway=True),
        codec=None,
        storage=None,
        checkpoints={},
    )


@needs_golden
@pytest.mark.parametrize(("name", "era"), TPRAOS)
def test_forge_shelley_block_forges_the_golden_block_with_its_actual_body_size(
    name: str, era: CardanoEra
) -> None:
    """``forgeShelleyBlock`` over the golden's transaction is the golden block, but for ``bsize``.

    The ledger example's ``bsize = 2345`` is a placeholder; ``forgeShelleyBlock``
    writes ``actualBodySize = blockBodySize protocolVersion body`` (Forge.hs:76).
    The expected block is the golden one with that field (and the signature
    over it) changed: same disk tag, same body segments, every other header
    field the golden's. ``verifyBlockIntegrity`` runs on it (Forge.hs:65-67).
    """
    disk = (GOLDEN / f"Block_{name}").read_bytes()
    _era, blk = _ledger_block(disk)
    golden = blk.block_header
    hot_key, can_be_leader = _example_hot_key_and_leader(golden.body.ocert)
    args = ForgeBlockArgs(
        fb_config=_tpraos_cfg(_synth_genesis(), ProtVer(2, 0)),
        fb_current_block_no=3,
        fb_current_slot_no=9,
        fb_current_ticked_ledger_state=_ticked(ShelleyTip(8, 2, _mk_dummy_hash(2))),
        fb_txs=tuple(_body_txs(blk.block_body)),
        fb_is_leader=_example_is_leader(),
    )
    forged = forge_shelley_block(hot_key, can_be_leader, args, era=era)
    actual = blk.block_body.size
    assert golden.body.body_size == 2345 != actual
    # The expected header: the golden's body with bsize = actualBodySize, re-signed.
    want_body = dataclasses.replace(golden.body, body_size=actual)
    sig = kes_sign(
        kes_keygen_from_seed(KES_SEED, KES_DEPTH), 0, signable_representation(want_body)
    )
    want_header = mk_bheader(want_body, sig).memo.original_bytes
    hdr_bytes = golden.memo.original_bytes
    want_disk = disk.replace(hdr_bytes, want_header, 1)
    assert disk.count(hdr_bytes) == 1
    assert disk_block_bytes(era, forged) == want_disk
    raw = forged.shelley_block_raw
    assert raw.block_body == blk.block_body
    assert raw.block_header.body == want_body


# ---------------------------------------------------------------------------
# Preview Alonzo blocks (Haskell-written)
# ---------------------------------------------------------------------------


def _preview_alonzo() -> list[tuple[bytes, lb.Block]]:
    out = []
    for stem in ("00000", "00001"):
        for disk in _chunk_blocks(PREVIEW, [stem]):
            era_index, blk = _ledger_block(disk)
            assert era_index == CardanoEra.ALONZO
            out.append((disk, blk))
    return out


def test_forge_shelley_block_reforges_haskell_written_preview_alonzo_blocks() -> None:
    """``forgeShelleyBlock`` over each Alonzo block's own transactions gives its exact disk bytes.

    The TPraos header's fields come from ``forgeTPraosFields`` (issuer key,
    ``deriveVerKeyVRF`` of the VRF signing key, the two certificates of the
    ``TPraosIsLeader`` proof, the HotKey's opcert) and from
    ``forgeShelleyBlock`` (block number, slot, previous hash from the ledger
    tip, body size and hash of the constructed ``AlonzoBlockBody``, the block
    config's protocol version). The HotKey stand-in checks that the bytes
    ``forgeTPraosFields`` signs are the producer's header body bytes. The
    ``verifyBlockIntegrity`` assertion runs on each at preview's
    ``slotsPerKESPeriod`` 129600 (``tpraosSlotsPerKESPeriod``).
    """
    blocks = _preview_alonzo()
    assert len(blocks) == 432
    genesis = shelley_genesis_from_json(aeson.loads(PREVIEW_GENESIS.read_bytes()))
    reproduced = chained = with_txs = 0
    versions: set[ProtVer] = set()
    prev: tuple[int, bytes] | None = None
    for disk, blk in blocks:
        hdr = blk.block_header
        hb = hdr.body
        before, prev = prev, (hb.block_no, bytes(bh_hash(hdr)))
        body = blk.block_body
        assert isinstance(body, AlonzoBlockBody)
        if mk_alonzo_block_body(body.txs(), ERA_PROT_VER_LOW["Alonzo"]) != body:
            continue
        if before is not None and before[0] == hb.block_no - 1:
            tip_hash = before[1]
            chained += 1
        else:
            tip_hash = hb.prev_hash
        can_be_leader = PraosCanBeLeader(
            praos_can_be_leader_cold_ver_key=hb.issuer_vk,
            # deriveVerKeyVRF reads only the last 32 bytes (seed || pk).
            praos_can_be_leader_sign_key_vrf=bytes(32) + hb.vrf_vk,
            praos_can_be_leader_credentials_source=PraosCredentialsUnsound(hb.ocert, None),  # type: ignore[arg-type]
        )
        hot_key = _RecordingHotKey(hdr)
        tip = None if tip_hash is None else ShelleyTip(0, hb.block_no - 1, tip_hash)
        args = ForgeBlockArgs(
            fb_config=_tpraos_cfg(genesis, hb.prot_ver),
            fb_current_block_no=hb.block_no,
            fb_current_slot_no=hb.slot_no,
            fb_current_ticked_ledger_state=_ticked(tip),
            fb_txs=body.txs(),
            fb_is_leader=TPraosIsLeader(hb.eta, hb.leader),
        )
        forged = forge_shelley_block(hot_key, can_be_leader, args, era=CardanoEra.ALONZO)
        assert hot_key.signed == 1
        assert disk_block_bytes(CardanoEra.ALONZO, forged) == disk
        reproduced += 1
        with_txs += bool(body.abb_tx_bodies)
        versions.add(hb.prot_ver)
    # Measured: every block of both chunks is reproduced, all but the first
    # builds on the block before it, 2 carry transactions; the headers carry
    # ProtVer 6.0 and 7.2 (preview's intra-Alonzo upgrade).
    assert (reproduced, chained, with_txs) == (432, 431, 2)
    assert versions == {ProtVer(6, 0), ProtVer(7, 2)}


# ---------------------------------------------------------------------------
# tpraosCheckCanForge (TPraos.hs:484-509)
# ---------------------------------------------------------------------------


def _check_cfg(slots_per_kes_period: int = 100) -> TPraosConfig:
    params = dataclasses.replace(
        mk_tpraos_params(MaxMajorProtVer(11), NEUTRAL_NONCE, _synth_genesis()),
        tpraos_slots_per_kes_period=slots_per_kes_period,
    )
    return TPraosConfig(params, dummy_epoch_info())


def _leader(gen_vrf_hash: bytes | None = None) -> TPraosIsLeader:
    vrf = CertifiedVRF(output=b"\x22" * 64, proof=b"\x11" * 80)
    return TPraosIsLeader(vrf, vrf, gen_vrf_hash)


OURS = b"\x0a" * 32
THEIRS = b"\x0b" * 32


@pytest.mark.parametrize(
    ("slot", "start", "gen_vrf_hash", "expected"),
    [
        # wallclockPeriod = slot `div` 100; a key starting later is not usable yet.
        (199, 2, None, TPraosCannotForgeKeyNotUsableYet(1, 2)),
        (200, 2, None, None),
        (0, 1, None, TPraosCannotForgeKeyNotUsableYet(0, 1)),
        (999, 2, None, None),
        # In the overlay schedule our VRF key must be the delegate's.
        (200, 2, THEIRS, TPraosCannotForgeWrongVRF(THEIRS, OURS)),
        (200, 2, OURS, None),
        # The KES guard comes first (the first guard that holds wins).
        (199, 2, THEIRS, TPraosCannotForgeKeyNotUsableYet(1, 2)),
    ],
)
def test_tpraos_check_can_forge(
    slot: int, start: int, gen_vrf_hash: bytes | None, expected: Any
) -> None:
    """The guards of ``tpraosCheckCanForge``, in order (TPraos.hs:493-509).

    ``KESInfo`` past its end is not a ``checkCanForge`` refusal: ``HotKey.evolve``
    poisons the key first (``updateForgeState``, KESCouldNotEvolve).
    """
    info = KESInfo(kes_start_period=start, kes_end_period=start + 62, kes_evolution=0)
    got = tpraos_check_can_forge(_check_cfg(), OURS, slot, _leader(gen_vrf_hash), info)
    assert got == expected


def test_forging_vrf_hash_is_the_hash_of_the_derived_vrf_key() -> None:
    """``hashVerKeyVRF . deriveVerKeyVRF . praosCanBeLeaderSignKeyVRF`` (Node/TPraos.hs:131-137)."""
    vk, sk = _example_vrf()
    cbl = PraosCanBeLeader(VKey(b"\x00" * 32), sk, PraosCredentialsUnsound(None, None))  # type: ignore[arg-type]
    assert forging_vrf_hash(cbl) == hash_vrf_vkey(vk) == _blake2b_256(vk)


# ---------------------------------------------------------------------------
# checkIsLeader -> forgeShelleyBlock (TPraos.hs:318-370, Forge.hs:41-86)
# ---------------------------------------------------------------------------


@needs_golden
@pytest.mark.parametrize(("name", "era"), TPRAOS)
def test_a_check_is_leader_proof_forges_a_header_whose_certificates_verify(
    name: str, era: CardanoEra
) -> None:
    """The ``TPraosIsLeader`` of ``checkIsLeader`` goes into the forged header as is.

    ``checkIsLeader`` (f = 1, d = 0, so a Praos slot that leads) evaluates
    ``rho`` on ``mkSeed seedEta slot eta0`` and ``y`` on ``mkSeed seedL slot
    eta0``; ``forgeTPraosFields`` copies them into ``bheaderEta`` and
    ``bheaderL`` (TPraos.hs:150-151), and ``bheaderVrfVK`` is the derived VRF
    key: so the two certificates verify against those seeds under the header's
    own VRF key, the check the OVERLAY rule's ``praosVrfChecks`` makes
    (Overlay.hs:193-217), and ``tpraosCheckCanForge`` passes.
    """
    from vibe.cardano.consensus.blockchain_time import slot_length_from_sec
    from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
    from vibe.cardano.consensus.protocol.tpraos import TickedTPraosState, tpraos_check_is_leader
    from vibe.cardano.consensus.protocol.tpraos_state import ChainDepState, PrtclState, TicknState
    from vibe.cardano.crypto.vrf import verify_certified
    from vibe.cardano.ledger.core.base_types import (
        Nonce,
        PositiveUnitInterval,
        mk_active_slot_coeff,
    )
    from vibe.cardano.ledger.core.keys import GenDelegs
    from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
    from vibe.cardano.protocol.tpraos.api import TPraosLedgerView
    from vibe.cardano.protocol.tpraos.header import SEED_ETA, SEED_L, mk_seed

    golden = _golden(name).block_header
    hot_key, can_be_leader = _example_hot_key_and_leader(golden.body.ocert)
    f_one = PositiveUnitInterval.bound_rational(1)
    assert f_one is not None
    cfg = _tpraos_cfg(_synth_genesis(), ProtVer(11, 6))
    params = dataclasses.replace(
        cfg.protocol.tpraos_params, tpraos_leader_f=mk_active_slot_coeff(f_one)
    )
    tpraos_cfg = TPraosConfig(params, fixed_epoch_info(100, slot_length_from_sec(1)))
    cfg = dataclasses.replace(cfg, protocol=tpraos_cfg)
    eta0 = Nonce(b"\x3c" * 32)
    ticked = TickedTPraosState(
        ChainDepState(
            PrtclState({}, NEUTRAL_NONCE, NEUTRAL_NONCE),
            TicknState(eta0, NEUTRAL_NONCE),
            NEUTRAL_NONCE,
        ),
        TPraosLedgerView(
            tplv_d=Fraction(0),  # type: ignore[arg-type]
            tplv_extra_entropy=NEUTRAL_NONCE,
            tplv_pool_distr=PoolDistr({}, 1),  # type: ignore[arg-type]
            tplv_gen_delegs=GenDelegs({}),
            tplv_chain_checks=None,  # type: ignore[arg-type]
        ),
    )
    slot = 9
    is_leader = tpraos_check_is_leader(tpraos_cfg, can_be_leader, slot, ticked)
    assert is_leader is not None
    kes = KESInfo(kes_start_period=0, kes_end_period=62, kes_evolution=0)
    assert (
        tpraos_check_can_forge(tpraos_cfg, forging_vrf_hash(can_be_leader), slot, is_leader, kes)
        is None
    )
    args = ForgeBlockArgs(
        fb_config=cfg,
        fb_current_block_no=3,
        fb_current_slot_no=slot,
        fb_current_ticked_ledger_state=_ticked(ShelleyTip(8, 2, _mk_dummy_hash(2))),
        fb_txs=(),
        fb_is_leader=is_leader,
    )
    forged = forge_shelley_block(hot_key, can_be_leader, args, era=era)
    _era, blk = _ledger_block(disk_block_bytes(era, forged))
    hb = blk.block_header.body
    vrf_vk, _sk = _example_vrf()
    assert hb.vrf_vk == vrf_vk and hb.slot_no == slot
    assert (hb.eta, hb.leader) == (
        is_leader.tpraos_is_leader_eta,
        is_leader.tpraos_is_leader_proof,
    )
    assert verify_certified(hb.vrf_vk, mk_seed(SEED_ETA, slot, eta0), hb.eta)
    assert verify_certified(hb.vrf_vk, mk_seed(SEED_L, slot, eta0), hb.leader)
    # The certificates are not interchangeable (seedEta /= seedL).
    assert not verify_certified(hb.vrf_vk, mk_seed(SEED_L, slot, eta0), hb.eta)
