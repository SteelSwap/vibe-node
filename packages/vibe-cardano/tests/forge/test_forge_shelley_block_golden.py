"""``forgeShelleyBlock`` re-forges Haskell-forged blocks byte for byte (m7.8.8a, FORGE-8).

Evidence, strongest first:

* **Haskell's own forger, 1,125 blocks.** The ImmutableDB fixture
  ``tests/conformance/vectors/network/n2n-servers/immutable`` was written by
  ``db-synthesizer --bulk-credentials-file bulk-creds-k2.json -s 21800 -f`` in
  the pinned 11.2.4 image (``traces.meta.json`` "fixture"; recipe
  ``infra/ledger-oracle/n2n-server-traces/capture.sh synthesize``, reproduced by
  ``capture.sh check``). db-synthesizer forges through ``protocolInfoCardano``'s
  ``mkBlockForgings``: ``hardForkBlockForging (const "Cardano")`` over
  ``blockForgingShelleyBased``'s ``praosSharedBlockForging`` records, whose
  ``forgeBlock`` is ``forgeShelleyBlock`` (vendor/ouroboros-consensus/
  ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/
  Consensus/Cardano/Node.hs:975-1050; .../Shelley/Node/Praos.hs:60-92;
  .../Shelley/Ledger/Forge.hs:41-86). vibe's Cardano assembly, from the same
  vendored credentials, gives every block's disk bytes exactly. The header
  protocol version is the block config's: db-synthesizer's
  ``mkProtocolVersion`` is ``ProtVer (eraProtVerHigh @(PreviousEra
  LatestKnownEra)) 0`` = (11, 0) (.../unstable-cardano-tools/Cardano/Tools/
  Config.hs:170-180), the node's is ``cardanoProtocolVersion`` = (11, 6)
  (cardano-node ``Cardano/Node/Protocol/Cardano.hs:192-194``).
* **Haskell-written preview Conway blocks with transactions.** Every Conway
  block of ``tests/fixtures/haskell-db/preview/immutable`` (Haskell 11.2.4
  adopted them) whose body Haskell's own ``AlonzoBlockBody`` constructor
  reproduces (the selection of ``tests/ledger/eras/test_block_body.py``) is
  re-forged byte for byte from its own transactions, with a HotKey stand-in
  that checks the bytes it is asked to sign and returns the original
  signature (no signing keys exist for those pools).

These tests fail on the code before m7.8.8a: ``forge_shelley_block`` raised
``NotImplementedError`` and there was no hard fork forging record.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, Version
from vibe.cardano.consensus.config.supports_node import mk_shelley_block_config
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name
from vibe.cardano.consensus.hardfork.combinator import forging as hff
from vibe.cardano.consensus.hardfork.combinator.ledger import TickedHardForkLedgerState
from vibe.cardano.consensus.hardfork.combinator.protocol import (
    HardForkConsensusConfig,
    TickedHardForkChainDepState,
)
from vibe.cardano.consensus.hardfork.combinator.state import (
    TRANSITION_IMPOSSIBLE,
    Current,
    HardForkLedgerConfig,
    HardForkState,
    Past,
)
from vibe.cardano.consensus.hardfork.history.epoch_info import dummy_epoch_info
from vibe.cardano.consensus.hardfork.history.summary import INIT_BOUND, Shape
from vibe.cardano.consensus.ledger.extended import TopLevelConfig
from vibe.cardano.consensus.protocol.leader import mk_input_vrf
from vibe.cardano.consensus.protocol.praos import (
    PraosConfig,
    PraosIsLeader,
    mk_praos_params,
)
from vibe.cardano.consensus.protocol.praos_common import (
    MaxMajorProtVer,
    PraosCanBeLeader,
    PraosCredentialsUnsound,
)
from vibe.cardano.consensus.shelley.ledger import (
    ShelleyTip,
    TickedShelleyLedgerState,
    shelley_era_params,
)
from vibe.cardano.crypto.vrf import vrf_prove
from vibe.cardano.forge import api as forge_api
from vibe.cardano.forge.api import ForgeBlockArgs, ForgeStateUpdated
from vibe.cardano.forge.block import disk_block_bytes
from vibe.cardano.ledger.core import _aeson as aeson
from vibe.cardano.ledger.core.base_types import Nonce, ProtVer
from vibe.cardano.ledger.eras import block as lb
from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoBlockBody, mk_alonzo_block_body
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.node.configuration import ProtocolFilepaths
from vibe.cardano.node.protocol.shelley import read_leader_credentials
from vibe.cardano.protocol.praos.header import header_hash
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[4]
TESTS = Path(__file__).resolve().parents[1]
SYNTH = REPO / "tests/conformance/vectors/network/n2n-servers/immutable"
SYNTH_CONFIG = (
    REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/test/tools-test/disk/config"
)
PREVIEW = TESTS / "fixtures/haskell-db/preview/immutable"
#: The published preview Shelley genesis (upstream config, verbatim).
PREVIEW_GENESIS = REPO / "infra/preview-deploy/haskell-preview/config/shelley-genesis.json"

#: Header protocol version of the fixture: db-synthesizer's ``mkProtocolVersion``
#: (Cardano/Tools/Config.hs:179-180).
SYNTH_PV = ProtVer(11, 0)
#: The node's ``cardanoProtocolVersion`` (cardano-node Protocol/Cardano.hs:192-194).
NODE_PV = ProtVer(11, 6)
#: ``KES_SIG_SIZE`` with its CBOR byte-string head ``59 01 c0``.
SIG_ITEM = 3 + 448

needs_config = pytest.mark.skipif(
    not (SYNTH_CONFIG / "bulk-creds-k2.json").is_file(),
    reason="vendor/ouroboros-consensus is not checked out (git submodule update)",
)


def _chunk_blocks(directory: Path, chunks: list[str]) -> list[bytes]:
    """The disk blocks of ImmutableDB chunks, cut at the secondary index's block
    offsets (``Secondary.Entry`` is 56 bytes, ``blockOffset`` first,
    ImmutableDB/Impl/Index/Secondary.hs:60-104).
    """
    out = []
    for stem in chunks:
        data = (directory / f"{stem}.chunk").read_bytes()
        sec = (directory / f"{stem}.secondary").read_bytes()
        offs = [int.from_bytes(sec[i : i + 8]) for i in range(0, len(sec), 56)] + [len(data)]
        out.extend(data[a:b] for a, b in zip(offs, offs[1:], strict=False))
    return out


def _chunk_header_info(directory: Path, chunks: list[str]) -> list[tuple[int, int]]:
    """Each block's ``(headerOffset, headerSize)`` from the secondary index Haskell wrote
    (``Secondary.Entry``: ``blockOffset`` Word64, then ``headerOffset`` and
    ``headerSize`` Word16 big-endian, Secondary.hs:65-104): what
    ``getHfcBinaryBlockInfo`` gave when the block was appended.
    """
    out = []
    for stem in chunks:
        sec = (directory / f"{stem}.secondary").read_bytes()
        out.extend(
            (int.from_bytes(sec[i + 8 : i + 10]), int.from_bytes(sec[i + 10 : i + 12]))
            for i in range(0, len(sec), 56)
        )
    return out


def _ledger_block(disk: bytes) -> tuple[int, lb.Block]:
    env = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block, disk)
    era = era_name(env.era_index)
    blk = decode_full(lb.era_version(era), "Block", lambda d: lb.decode_block(d, era), env.raw)
    return env.era_index, blk


# ---------------------------------------------------------------------------
# The db-synthesizer chain: configuration as protocolInfoCardano builds it
# ---------------------------------------------------------------------------


def _genesis() -> Any:
    return shelley_genesis_from_json(
        aeson.loads((SYNTH_CONFIG / "shelley-genesis.json").read_bytes())
    )


def _credentials() -> list[Any]:
    files = ProtocolFilepaths(
        byron_cert_file=None,
        byron_key_file=None,
        shelley_kes_source=None,
        shelley_vrf_file=None,
        shelley_cert_file=None,
        shelley_bulk_creds_file=str(SYNTH_CONFIG / "bulk-creds-k2.json"),
    )
    return read_leader_credentials(files)


def _past_eras(n: int) -> tuple[Past, ...]:
    # TestXHardForkAtEpoch 0 for every era (config.json): each past era is empty.
    return tuple(Past(INIT_BOUND, INIT_BOUND) for _ in range(n))


def _praos_params(genesis: Any, era: CardanoEra, pv: ProtVer) -> Any:
    """The era's ``PraosParams`` from the Shelley genesis (Node.hs:627-641, 731-741)."""
    return mk_praos_params(
        era,
        slots_per_kes_period=genesis.sg_slots_per_kes_period,
        active_slots_coeff=genesis.sg_active_slot_coeff,
        security_param=genesis.sg_security_param,
        max_kes_evolutions=genesis.sg_max_kes_evolutions,
        max_major_pv=MaxMajorProtVer(pv.major),
    )


def hfc_config(genesis: Any, pv: ProtVer) -> TopLevelConfig:
    """The Cardano ``TopLevelConfig`` as far as forging reads it.

    Consensus: ``PraosParams`` for Babbage and Conway (Node.hs:627-641,
    731-741); block: ``mkShelleyBlockConfig pv`` per Shelley-based era
    (Node.hs:647-777). Byron..Alonzo hold no consensus config (every block
    here is Conway, so their ``TPraosParams`` are never read), and no ledger
    config is read by ``forgeShelleyBlock``: placeholders.
    """
    shape = Shape(tuple(shelley_era_params(genesis, max(i, 1)) for i in range(8)))
    consensus = (
        (None,) * 5
        + tuple(_praos_params(genesis, e, pv) for e in (CardanoEra.BABBAGE, CardanoEra.CONWAY))
        + (None,)
    )
    blocks = (None,) + tuple(
        mk_shelley_block_config(pv, genesis, is_before_conway=i < CardanoEra.CONWAY)
        for i in range(1, 8)
    )
    return TopLevelConfig(
        protocol=HardForkConsensusConfig(
            k=genesis.sg_security_param, shape=shape, per_era=consensus
        ),
        ledger=HardForkLedgerConfig(shape=shape, per_era=tuple(object() for _ in range(8))),
        block=blocks,
        codec=None,
        storage=None,
        checkpoints={},
    )


def ticked_chain_dep_state(era: CardanoEra) -> TickedHardForkChainDepState:
    # Praos's updateForgeState and checkCanForge read no chain-dependent state.
    return TickedHardForkChainDepState(
        per_era=HardForkState(_past_eras(int(era)), Current(INIT_BOUND, None)),
        epoch_info=dummy_epoch_info(),
    )


def _ticked_shelley(tip: ShelleyTip | None) -> TickedShelleyLedgerState:
    # forgeShelleyBlock reads only getTipHash of the ticked ledger state (Forge.hs:81-86).
    return TickedShelleyLedgerState(
        unticked_shelley_ledger_tip=tip,
        ticked_shelley_ledger_transition=None,  # type: ignore[arg-type]
        ticked_shelley_ledger_state=None,  # type: ignore[arg-type]
    )


def ticked_ledger_state(era: CardanoEra, tip: ShelleyTip | None) -> TickedHardForkLedgerState:
    return TickedHardForkLedgerState(
        TRANSITION_IMPOSSIBLE,
        HardForkState(_past_eras(int(era)), Current(INIT_BOUND, _ticked_shelley(tip))),
    )


@pytest.fixture(scope="module")
def synth_blocks() -> list[bytes]:
    blocks = _chunk_blocks(SYNTH, ["00000", "00001"])
    assert len(blocks) == 1125
    return blocks


@needs_config
def test_hard_fork_forging_reforges_every_db_synthesizer_block(synth_blocks: list[bytes]) -> None:
    """Haskell's forger wrote these 1,125 Conway blocks; vibe's assembly writes the same bytes.

    For each block in order: the credential whose cold key issued it; its
    ``MkBlockForging`` from ``cardano_block_forgings`` (allocated once, as the
    forging thread does); ``update_forge_state`` at the slot;
    ``check_can_forge`` with the block's VRF certificate as the ``IsLeader``
    proof; ``forge_block`` on a Conway ledger whose tip is the previous block
    (genesis for the first); ``encodeDiskHfcBlock`` of the result. The VRF
    proof is also recomputed: ``evalCertified () (mkInputVRF slot eta0) sk``
    with ``eta0`` the initial nonce, ``genesisHashToPraosNonce`` of the Shelley
    genesis file hash (every block is in epoch 0).
    """
    genesis = _genesis()
    creds = _credentials()
    assert [c.label for c in creds] == ["Shelley", "Shelley"]
    mks = hff.cardano_block_forgings(
        creds, genesis.sg_slots_per_kes_period, genesis.sg_max_kes_evolutions
    )
    forgings = [mk.mk_block_forging() for mk in mks]
    assert [f.forge_label for f in forgings] == ["Cardano", "Cardano"]
    by_issuer = {
        bytes(c.can_be_leader.praos_can_be_leader_cold_ver_key): (c, f)
        for c, f in zip(creds, forgings, strict=True)
    }
    cfg = hfc_config(genesis, SYNTH_PV)
    eta0 = Nonce(
        hashlib.blake2b(
            (SYNTH_CONFIG / "shelley-genesis.json").read_bytes(), digest_size=32
        ).digest()
    )

    tip: ShelleyTip | None = None
    issuers: set[bytes] = set()
    codec = HardForkVolatileCodec()
    header_info = iter(_chunk_header_info(SYNTH, ["00000", "00001"]))
    for disk in synth_blocks:
        era_index, blk = _ledger_block(disk)
        assert era_index == CardanoEra.CONWAY
        hb = blk.block_header.body
        cred, forging = by_issuer[bytes(hb.issuer_vk)]
        issuers.add(bytes(hb.issuer_vk))
        vrf_sk = cred.can_be_leader.praos_can_be_leader_sign_key_vrf
        assert vrf_prove(vrf_sk, mk_input_vrf(hb.slot_no, eta0)) == hb.vrf_res.proof

        cds = ticked_chain_dep_state(CardanoEra.CONWAY)
        info = forging.update_forge_state(cfg, hb.slot_no, cds)
        assert isinstance(info, ForgeStateUpdated)
        assert isinstance(info.info, hff.CurrentEraForgeStateUpdated)
        assert info.info.era_index == CardanoEra.CONWAY
        is_leader = hff.OneEraIsLeader(int(CardanoEra.CONWAY), PraosIsLeader(hb.vrf_res))
        assert forging.check_can_forge(cfg, hb.slot_no, cds, is_leader, info.info) is None

        args = ForgeBlockArgs(
            fb_config=cfg,
            fb_current_block_no=hb.block_no,
            fb_current_slot_no=hb.slot_no,
            fb_current_ticked_ledger_state=ticked_ledger_state(CardanoEra.CONWAY, tip),
            fb_txs=(),
            fb_is_leader=is_leader,
        )
        forged = forging.forge_block(args)
        assert forged.era_index == CardanoEra.CONWAY
        assert disk_block_bytes(CardanoEra.CONWAY, forged.block) == disk
        # The forged HardForkBlock carries its envelope (m7.6.9c): the ChainDB's codec
        # writes Haskell's disk bytes (encodeDiskHfcBlock) and gives the header extent
        # Haskell's secondary index holds (getHfcBinaryBlockInfo, Cardano/Node.hs:159-248).
        assert codec.encode_disk(forged) == disk
        assert codec.get_binary_block_info(forged) == next(header_info)
        tip = ShelleyTip(hb.slot_no, hb.block_no, forged.block.shelley_block_header_hash)
    assert len(issuers) == 2
    for f in forgings:
        f.finalize()


@needs_config
def test_header_protocol_version_is_the_block_configs(synth_blocks: list[bytes]) -> None:
    """``protocolVersion = shelleyProtocolVersion (configBlock fbConfig)`` (Forge.hs:69).

    Block 0 forged with the node's ``ProtVer 11 6`` instead of the tool's
    ``ProtVer 11 0``: the header decodes to (11, 6), and the bytes differ from
    the fixture only in the minor version and the KES signature over it.
    """
    genesis = _genesis()
    creds = _credentials()
    disk = synth_blocks[0]
    _, blk = _ledger_block(disk)
    hb = blk.block_header.body
    (cred,) = [
        c
        for c in creds
        if bytes(c.can_be_leader.praos_can_be_leader_cold_ver_key) == bytes(hb.issuer_vk)
    ]
    (mk,) = hff.cardano_block_forgings(
        [cred], genesis.sg_slots_per_kes_period, genesis.sg_max_kes_evolutions
    )
    forging = mk.mk_block_forging()
    cfg = hfc_config(genesis, NODE_PV)
    forging.update_forge_state(cfg, hb.slot_no, ticked_chain_dep_state(CardanoEra.CONWAY))
    forged = forging.forge_block(
        ForgeBlockArgs(
            fb_config=cfg,
            fb_current_block_no=hb.block_no,
            fb_current_slot_no=hb.slot_no,
            fb_current_ticked_ledger_state=ticked_ledger_state(CardanoEra.CONWAY, None),
            fb_txs=(),
            fb_is_leader=hff.OneEraIsLeader(6, PraosIsLeader(hb.vrf_res)),
        )
    )
    got = disk_block_bytes(CardanoEra.CONWAY, forged.block)
    _, got_blk = _ledger_block(got)
    assert got_blk.block_header.body.prot_ver == NODE_PV
    assert len(got) == len(disk)
    diff = [i for i, (a, b) in enumerate(zip(got, disk, strict=True)) if a != b]
    header = blk.block_header.memo.original_bytes
    start = disk.index(header)
    sig_start = start + len(header) - SIG_ITEM + 3
    pv_minor = start + len(header) - SIG_ITEM - 1
    assert diff[0] == pv_minor and (disk[pv_minor], got[pv_minor]) == (0x00, 0x06)
    assert all(sig_start <= i < sig_start + 448 for i in diff[1:])
    assert diff[1:]


# ---------------------------------------------------------------------------
# Preview Conway blocks with transactions
# ---------------------------------------------------------------------------


class _RecordingHotKey:
    """A HotKey stand-in for a pool whose KES key we do not have.

    ``getOCertMaybe`` is the header's opcert; ``sign_`` checks that the bytes
    ``forgePraosFields`` signs are the original header body's bytes (what the
    Haskell producer signed, since its header body re-serialises to them) and
    answers with the original signature.
    """

    def __init__(self, header: Any) -> None:
        raw = header.memo.original_bytes
        assert raw[0] == 0x82 and raw[-SIG_ITEM:-448] == b"\x59\x01\xc0"
        self._body_bytes = raw[1:-SIG_ITEM]
        self._sig = header.sig
        self._ocert = header.body.ocert
        self.signed = 0

    def get_ocert_maybe(self) -> Any:
        return self._ocert

    def sign_(self, to_sign: bytes) -> bytes:
        assert to_sign == self._body_bytes
        self.signed += 1
        return self._sig


def _preview_conway() -> list[tuple[bytes, lb.Block]]:
    out = []
    for chunk in sorted(PREVIEW.glob("*.chunk")):
        for disk in _chunk_blocks(PREVIEW, [chunk.stem]):
            era_index, blk = _ledger_block(disk)
            if era_index == CardanoEra.CONWAY:
                out.append((disk, blk))
    return out


def test_forge_shelley_block_reforges_haskell_written_preview_blocks() -> None:
    """``forgeShelleyBlock`` over each block's own transactions gives its exact disk bytes.

    The selection is ``test_block_body.py``'s: the Conway bodies Haskell's
    ``AlonzoBlockBody`` constructor reproduces (the 26 whose producer wrote
    indefinite-length segments are skipped there and here). The header's
    fields come from ``forgePraosFields`` (issuer key, ``deriveVerKeyVRF`` of
    the VRF signing key, the ``IsLeader`` certificate, the HotKey's opcert)
    and from ``forgeShelleyBlock`` (block number, slot, previous hash from the
    ledger tip, body size and hash of the constructed body, the block
    config's protocol version). The ``verifyBlockIntegrity`` assertion runs on
    each, with preview's ``slotsPerKESPeriod`` 129600.
    """
    blocks = _preview_conway()
    assert len(blocks) == 460
    genesis = shelley_genesis_from_json(aeson.loads(PREVIEW_GENESIS.read_bytes()))
    assert genesis.sg_slots_per_kes_period == 129600
    praos = _praos_params(genesis, CardanoEra.CONWAY, NODE_PV)
    reproduced = with_txs = invalid_txs = chained = 0
    prev: tuple[int, bytes] | None = None  # (block no, header hash) of the block before
    for disk, blk in blocks:
        hdr = blk.block_header
        hb = hdr.body
        before, prev = prev, (hb.block_no, bytes(header_hash(hdr)))
        body = blk.block_body
        assert isinstance(body, AlonzoBlockBody)
        if mk_alonzo_block_body(body.txs(), ERA_PROT_VER_LOW["Conway"]) != body:
            continue
        # The ledger tip is the block before this one in the fixture (its own
        # header hash), or for the first block of a run, the header's claim.
        if before is not None and before[0] == hb.block_no - 1:
            tip_hash = before[1]
            chained += 1
        else:
            tip_hash = hb.prev_hash
        hot_key = _RecordingHotKey(hdr)
        can_be_leader = PraosCanBeLeader(
            praos_can_be_leader_cold_ver_key=hb.issuer_vk,
            # deriveVerKeyVRF reads only the last 32 bytes (seed || pk).
            praos_can_be_leader_sign_key_vrf=bytes(32) + hb.vrf_vk,
            praos_can_be_leader_credentials_source=PraosCredentialsUnsound(hb.ocert, None),  # type: ignore[arg-type]
        )
        cfg = TopLevelConfig(
            protocol=PraosConfig(praos_params=praos, praos_epoch_info=dummy_epoch_info()),
            ledger=None,
            block=mk_shelley_block_config(hb.prot_ver, genesis, is_before_conway=False),
            codec=None,
            storage=None,
            checkpoints={},
        )
        tip = None if tip_hash is None else ShelleyTip(0, hb.block_no - 1, tip_hash)
        args = ForgeBlockArgs(
            fb_config=cfg,
            fb_current_block_no=hb.block_no,
            fb_current_slot_no=hb.slot_no,
            fb_current_ticked_ledger_state=_ticked_shelley(tip),
            fb_txs=body.txs(),
            fb_is_leader=PraosIsLeader(hb.vrf_res),
        )
        forged = forge_api.forge_shelley_block(hot_key, can_be_leader, args, era=CardanoEra.CONWAY)
        assert hot_key.signed == 1
        assert disk_block_bytes(CardanoEra.CONWAY, forged) == disk
        reproduced += 1
        with_txs += bool(body.abb_tx_bodies)
        invalid_txs += len(body.abb_is_valid_indices)
    # Measured: all but the first reproduced block build on the block before
    # them in the fixture, and 240 of them carry transactions.
    assert (reproduced, chained, with_txs) == (434, 433, 240)
    # Measured: the fixture has no IsValid = false transaction.
    assert invalid_txs == 0
