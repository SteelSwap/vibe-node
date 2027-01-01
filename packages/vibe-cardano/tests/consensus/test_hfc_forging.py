"""The hard fork combinator's forging dispatch and the Cardano assembly (m7.8.8a, m7.8.8b; FORGE-8).

Every expectation is transcribed from the Haskell sources at the pins:

* ``F.hs`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/HardFork/Combinator/Forging.hs (88ae3dbc):
  ``hardForkUpdateForgeState`` (:112-210), ``hardForkCheckCanForge``
  (:212-300), ``hardForkForgeBlock`` (:302-431);
* ``N.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/
  ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:
  ``mkBlockForgings`` (:975-998), ``blockForgingShelleyBased`` (:1005-1050),
  ``encodeDiskHfcBlock`` (:159-180);
* ``NP.hs`` / ``NT.hs`` = .../Shelley/Node/Praos.hs:60-92 and
  .../Shelley/Node/TPraos.hs:71-138 (``forgeLabel = label <> "_" <> eraName``);
* ``HK.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/
  ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Ledger/HotKey.hs
  (``evolveKey``, :385-418), ``praosCheckCanForge``
  (.../Ouroboros/Consensus/Protocol/Praos.hs:697-717) and
  ``tpraosCheckCanForge`` (.../Ouroboros/Consensus/Protocol/TPraos.hs:484-509).

The credentials are the vendored upstream test credentials db-synthesizer
forges with (``bulk-creds-k2.json``). These tests fail before m7.8.8a: there
was no hard fork forging module.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.consensus.config.supports_node import mk_shelley_block_config
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator import forging as hff
from vibe.cardano.consensus.hardfork.combinator.ledger import TickedHardForkLedgerState
from vibe.cardano.consensus.hardfork.combinator.protocol import (
    HardForkConsensusConfig,
    TickedHardForkChainDepState,
)
from vibe.cardano.consensus.hardfork.combinator.query_answer import MustMatchNSError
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
from vibe.cardano.consensus.protocol.hotkey import KESCouldNotEvolve, KESInfo
from vibe.cardano.consensus.protocol.praos import (
    PraosCannotForgeKeyNotUsableYet,
    PraosIsLeader,
    mk_praos_params,
)
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.consensus.protocol.tpraos import (
    TPraosCannotForgeWrongVRF,
    TPraosConfig,
    TPraosIsLeader,
    forging_vrf_hash,
    mk_tpraos_params,
)
from vibe.cardano.consensus.shelley.ledger import TickedShelleyLedgerState, shelley_era_params
from vibe.cardano.crypto.vrf import VRF_OUTPUT_SIZE, VRF_PROOF_SIZE, CertifiedVRF
from vibe.cardano.forge.api import (
    ForgeBlockArgs,
    ForgeStateUpdated,
    ForgeStateUpdateFailed,
    ForgeStateUpdateSuppressed,
    MkBlockForging,
    Updated,
    UpdateFailed,
)
from vibe.cardano.forge.block import disk_block_bytes
from vibe.cardano.ledger.core import _aeson as aeson
from vibe.cardano.ledger.core.base_types import NEUTRAL_NONCE, ProtVer
from vibe.cardano.ledger.eras import block as lb
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.node.configuration import ProtocolFilepaths
from vibe.cardano.node.protocol.shelley import read_leader_credentials
from vibe.cardano.serialization import cardano_block as cb

REPO = Path(__file__).resolve().parents[4]
CONFIG = (
    REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/test/tools-test/disk/config"
)
PV = ProtVer(11, 6)

pytestmark = pytest.mark.conformance  # frozen Haskell evidence: never skips (m7.0.15b audit)

ERA_NAMES = ("Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway")


def _genesis() -> Any:
    return shelley_genesis_from_json(aeson.loads((CONFIG / "shelley-genesis.json").read_bytes()))


def _creds() -> list[Any]:
    return read_leader_credentials(
        ProtocolFilepaths(None, None, None, None, None, str(CONFIG / "bulk-creds-k2.json"))
    )


def _cfg(genesis: Any, n_eras: int = 8) -> TopLevelConfig:
    shape = Shape(tuple(shelley_era_params(genesis, max(i, 1)) for i in range(n_eras)))

    def praos(era: int) -> Any:
        return mk_praos_params(
            era,
            slots_per_kes_period=genesis.sg_slots_per_kes_period,
            active_slots_coeff=genesis.sg_active_slot_coeff,
            security_param=genesis.sg_security_param,
            max_kes_evolutions=genesis.sg_max_kes_evolutions,
            max_major_pv=MaxMajorProtVer(PV.major),
        )

    # Shelley..Alonzo share one TPraosParams (Node.hs:618-623, 654-714).
    tpraos = mk_tpraos_params(MaxMajorProtVer(PV.major), NEUTRAL_NONCE, genesis)
    consensus = tuple(
        praos(i) if i in (5, 6) else tpraos if 1 <= i <= 4 else None for i in range(n_eras)
    )
    blocks = tuple(
        None
        if i == 0
        else mk_shelley_block_config(PV, genesis, is_before_conway=i < CardanoEra.CONWAY)
        for i in range(n_eras)
    )
    return TopLevelConfig(
        protocol=HardForkConsensusConfig(genesis.sg_security_param, shape, consensus),
        ledger=HardForkLedgerConfig(shape, tuple(object() for _ in range(n_eras))),
        block=blocks,
        codec=None,
        storage=None,
        checkpoints={},
    )


def _telescope(era: int, current: Any) -> HardForkState[Any]:
    return HardForkState(
        tuple(Past(INIT_BOUND, INIT_BOUND) for _ in range(era)), Current(INIT_BOUND, current)
    )


def _cds(era: int) -> TickedHardForkChainDepState:
    return TickedHardForkChainDepState(_telescope(era, None), dummy_epoch_info())


def _ledger(era: int) -> TickedHardForkLedgerState:
    st = TickedShelleyLedgerState(None, None, None)  # type: ignore[arg-type]
    return TickedHardForkLedgerState(TRANSITION_IMPOSSIBLE, _telescope(era, st))


def _leader(era: int, gen_vrf_hash: bytes | None = None) -> hff.OneEraIsLeader:
    # A synthetic certificate: forgeShelleyBlock copies it into the header
    # unchecked (the leader check is checkIsLeader's, not the forge's).
    vrf = CertifiedVRF(output=b"\x22" * VRF_OUTPUT_SIZE, proof=b"\x11" * VRF_PROOF_SIZE)
    if 1 <= era <= 4:
        eta = CertifiedVRF(output=b"\x33" * VRF_OUTPUT_SIZE, proof=b"\x44" * VRF_PROOF_SIZE)
        return hff.OneEraIsLeader(era, TPraosIsLeader(eta, vrf, gen_vrf_hash))
    return hff.OneEraIsLeader(era, PraosIsLeader(vrf))


def _args(
    cfg: TopLevelConfig,
    era: int,
    slot: int = 10,
    txs: tuple[Any, ...] = (),
    leader_era: int | None = None,
) -> ForgeBlockArgs:
    return ForgeBlockArgs(
        fb_config=cfg,
        fb_current_block_no=0,
        fb_current_slot_no=slot,
        fb_current_ticked_ledger_state=_ledger(era),
        fb_txs=txs,
        fb_is_leader=_leader(era if leader_era is None else leader_era),
    )


@pytest.fixture
def forging() -> hff.HardForkBlockForging:
    genesis = _genesis()
    (mk, _) = hff.cardano_block_forgings(
        _creds(), genesis.sg_slots_per_kes_period, genesis.sg_max_kes_evolutions
    )
    return mk.mk_block_forging()


# ---------------------------------------------------------------------------
# The Cardano assembly
# ---------------------------------------------------------------------------


def test_cardano_record_labels_and_eras(forging: hff.HardForkBlockForging) -> None:
    """``hardForkBlockForging (const "Cardano")`` over ``OptSkip :* tpraos x4 :* praos x2``.

    The hard fork label is ``"Cardano"`` (N.hs:992-996); each era's record is
    ``label <> "_" <> eraName @era`` with the credential label ``"Shelley"``
    (NP.hs:81, NT.hs:113; ``mkPraosLeaderCredentials``); Byron has no record;
    one HotKey is shared by all eras (N.hs:1019-1023).
    """
    assert forging.forge_label == "Cardano"
    bfs = forging.block_forgings
    assert len(bfs) == 7 and bfs[0] is None
    assert [b.forge_label for b in bfs[1:]] == [f"Shelley_{n}" for n in ERA_NAMES]
    assert len({id(b.hot_key) for b in bfs[1:]}) == 1
    cbl = forging.can_be_leader.per_era
    assert cbl[0] is None and all(c is bfs[1].can_be_leader for c in cbl[1:])


def test_no_credentials_no_forgings() -> None:
    """``fmap mkHardForkBlockForgings blockForgings`` over no credentials (N.hs:977-998)."""
    assert hff.cardano_block_forgings([], 129600, 60) == []


def test_a_non_empty_opt_np_needs_an_era() -> None:
    """``NonEmptyOptNP`` cannot be all ``OptSkip`` (F.hs:84-85)."""
    with pytest.raises(ValueError):
        hff.hard_fork_block_forging(lambda _f: "x", (None, None))


# ---------------------------------------------------------------------------
# forgeBlock: the ledger's era picks the record
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("era", "tag"), [(CardanoEra.BABBAGE, 6), (CardanoEra.CONWAY, 7)])
def test_the_ledger_era_forges_its_own_block(
    forging: hff.HardForkBlockForging, era: CardanoEra, tag: int
) -> None:
    """The ticked ledger's era picks the era's ``forgeBlock`` (F.hs:313-326); the
    result is ``HardForkBlock (OneEraBlock ...)``, written with the era's disk tag
    (``prependTag``: Babbage 6, Conway 7, N.hs:159-180), and the header carries the
    era block config's protocol version.
    """
    cfg = _cfg(_genesis())
    forging.update_forge_state(cfg, 10, _cds(era))
    blk = forging.forge_block(_args(cfg, era))
    assert blk.era_index == era
    disk = disk_block_bytes(era, blk.block)
    assert disk[:2] == bytes((0x82, tag))
    env = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block, disk)
    name = ERA_NAMES[era - 1]
    led = decode_full(lb.era_version(name), "Block", lambda d: lb.decode_block(d, name), env.raw)
    assert led.block_header.body.prot_ver == PV
    assert led.block_header.body.slot_no == 10


@pytest.mark.parametrize(
    "era",
    [
        CardanoEra.SHELLEY,
        CardanoEra.ALLEGRA,
        CardanoEra.MARY,
        CardanoEra.ALONZO,
        CardanoEra.BABBAGE,
        CardanoEra.CONWAY,
    ],
)
def test_a_forged_block_round_trips_through_the_chain_db_codec(
    forging: hff.HardForkBlockForging, era: CardanoEra
) -> None:
    """A forged block carries its envelope bytes (m7.6.9c), so the ChainDB's codec takes it.

    ``encodeDiskHfcBlock`` (N.hs:159-180) writes ``prependTag (era + 1)`` over the era
    block, the bytes the forge's own ``disk_block_bytes`` gives; decoding them gives
    the same block back. ``getHfcBinaryBlockInfo`` (N.hs:224-248) is
    ``shelleyBinaryBlockInfo`` (Shelley/Ledger/Block.hs:329-338) shifted by the
    2-byte envelope: the header starts after the envelope's list head and tag and the
    era block's one-byte list head (offset 3) and is ``serialize`` of the header, its
    memoised bytes. The VolatileDB slices the header with it (``GetRawHeader``).
    """
    from vibe.cardano.storage.immutable_db.api import BlockComponent
    from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec
    from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
    from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
    from vibe.cardano.testing.fakes.fs import SimHasFS

    cfg = _cfg(_genesis())
    forging.update_forge_state(cfg, 10, _cds(era))
    blk = forging.forge_block(_args(cfg, era))
    codec = HardForkVolatileCodec()
    raw = codec.encode_disk(blk)
    assert raw == disk_block_bytes(era, blk.block)
    header_bytes = blk.block.shelley_block_raw.block_header.memo.original_bytes
    assert codec.get_binary_block_info(blk) == (3, len(header_bytes))
    assert raw[3 : 3 + len(header_bytes)] == header_bytes
    back = codec.decode_disk(raw)
    assert back.get_header() == blk.get_header()
    assert codec.encode_disk(back) == raw
    assert codec.get_binary_block_info(back) == codec.get_binary_block_info(blk)
    vol = open_volatile_db(
        VolatileDbArgs(check_integrity=lambda _b: True, codec=codec, has_fs=SimHasFS())
    )
    try:
        vol.put_block(blk)
        h = blk.get_header_fields().hash
        assert vol.get_block_component(BlockComponent.GET_RAW_BLOCK, h) == raw
        assert vol.get_block_component(BlockComponent.GET_RAW_HEADER, h) == header_bytes
    finally:
        vol.close_db()


@pytest.mark.parametrize(
    ("era", "tag"),
    [
        (CardanoEra.SHELLEY, 2),
        (CardanoEra.ALLEGRA, 3),
        (CardanoEra.MARY, 4),
        (CardanoEra.ALONZO, 5),
    ],
)
def test_tpraos_eras_forge_their_own_blocks(
    forging: hff.HardForkBlockForging, era: CardanoEra, tag: int
) -> None:
    """Shelley..Alonzo have ``shelleySharedBlockForging`` records (N.hs:1037-1048):
    the forge state updates (``HotKey.evolve``, NT.hs:115-117);
    ``tpraosCheckCanForge`` passes on a key in range outside the overlay
    schedule (TPraos.hs:484-509); ``forgeShelleyBlock`` builds a TPraos header
    (``mkHeader``, Shelley/Protocol/TPraos.hs:99-125) whose two certificates
    are the ``TPraosIsLeader``'s, written with the era's disk tag (N.hs:159-180).
    The completed config is a ``TPraosConfig`` (ShelleyHFC.hs:265-270).
    """
    cfg = _cfg(_genesis())
    info = forging.update_forge_state(cfg, 10, _cds(era))
    assert isinstance(info, ForgeStateUpdated)
    assert info.info == hff.CurrentEraForgeStateUpdated(int(era), KESInfo(0, 60, 0))
    assert forging.check_can_forge(cfg, 10, _cds(era), _leader(era), info.info) is None
    blk = forging.forge_block(_args(cfg, era))
    assert blk.era_index == era
    disk = disk_block_bytes(era, blk.block)
    assert disk[:2] == bytes((0x82, tag))
    env = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block, disk)
    name = ERA_NAMES[era - 1]
    led = decode_full(lb.era_version(name), "Block", lambda d: lb.decode_block(d, name), env.raw)
    hb = led.block_header.body
    leader = _leader(era).is_leader
    assert (hb.eta, hb.leader) == (leader.tpraos_is_leader_eta, leader.tpraos_is_leader_proof)
    assert hb.prot_ver == PV and hb.slot_no == 10


def test_tpraos_check_can_forge_refuses_a_wrong_genesis_delegate_vrf_key(
    forging: hff.HardForkBlockForging,
) -> None:
    """In the overlay schedule ``tpraosCheckCanForge`` compares the delegate's
    registered VRF key hash with ``forgingVRFHash`` (``hashVerKeyVRF .
    deriveVerKeyVRF`` of the credentials' VRF key, NT.hs:131-137): another hash
    is ``TPraosCannotForgeWrongVRF genVRFHash forgingVRFHash`` (TPraos.hs:503-504),
    injected as ``OneEraCannotForge`` (F.hs:212-300); our own hash forges.
    """
    cfg = _cfg(_genesis())
    era = CardanoEra.SHELLEY
    info = forging.update_forge_state(cfg, 10, _cds(era))
    assert isinstance(info, ForgeStateUpdated)
    ours = forging_vrf_hash(forging.block_forgings[era].can_be_leader)
    wrong = forging.check_can_forge(cfg, 10, _cds(era), _leader(era, b"\x55" * 32), info.info)
    assert wrong == hff.OneEraCannotForge(int(era), TPraosCannotForgeWrongVRF(b"\x55" * 32, ours))
    assert forging.check_can_forge(cfg, 10, _cds(era), _leader(era, ours), info.info) is None


def test_tpraos_partial_config_completes_to_a_tpraos_config() -> None:
    """``completeConsensusConfig _ tpraosEpochInfo tpraosParams = TPraosConfig{..}``
    (ShelleyHFC.hs:265-270): what each TPraos era's ``checkCanForge`` and
    ``forgeBlock`` read (``tpraosSlotsPerKESPeriod``).
    """
    from vibe.cardano.consensus.hardfork.combinator.basics import complete_consensus_config

    params = mk_tpraos_params(MaxMajorProtVer(11), NEUTRAL_NONCE, _genesis())
    ei = dummy_epoch_info()
    assert complete_consensus_config(params, ei) == TPraosConfig(params, ei)


# ---------------------------------------------------------------------------
# Byron: no record
# ---------------------------------------------------------------------------

MISSING_BYRON = (
    "impossible: current era lacks block forging but we have an IsLeader proof <EraIndex Byron>"
)


def test_byron_lacks_block_forging(forging: hff.HardForkBlockForging) -> None:
    """With two or more eras, no record for the current era is
    ``ForgeStateUpdated (CurrentEraLacksBlockForging era)`` (F.hs:203-205);
    ``checkCanForge`` and ``forgeBlock`` there are ``error
    missingBlockForgingImpossible`` (F.hs:253-262, 292-294, 336-339, 418-421),
    ``show eraIndex`` being ``<EraIndex Byron>`` (SingleEraBlock.hs:150-161).
    """
    cfg = _cfg(_genesis())
    info = forging.update_forge_state(cfg, 10, _cds(0))
    assert info == ForgeStateUpdated(hff.CurrentEraLacksBlockForging(0))
    with pytest.raises(RuntimeError) as ei:
        forging.check_can_forge(cfg, 10, _cds(0), _leader(0), info.info)
    assert str(ei.value) == MISSING_BYRON
    with pytest.raises(RuntimeError) as ei:
        forging.forge_block(_args(cfg, 0))
    assert str(ei.value) == MISSING_BYRON


def test_check_can_forge_without_a_record_for_an_updated_era() -> None:
    """``checkOne``'s ``fromMaybe (error ...)`` (F.hs:291-295): the forge state info
    claims an era whose record is absent.
    """
    rec = hff.HardForkBlockForging("x", (None, _Stub()))
    with pytest.raises(RuntimeError) as ei:
        rec.check_can_forge(
            _cfg(_genesis(), 2), 0, _cds(0), _leader(0), hff.CurrentEraForgeStateUpdated(0, None)
        )
    assert str(ei.value) == MISSING_BYRON


# ---------------------------------------------------------------------------
# Era mismatches (Match.mustMatchNS and injectValidatedTxs)
# ---------------------------------------------------------------------------


def test_is_leader_and_forge_state_info_must_match_the_era(
    forging: hff.HardForkBlockForging,
) -> None:
    """``mustMatchNS "IsLeader"`` (F.hs:244, 323-325) and ``mustMatchNS
    "ForgeStateInfo"`` (F.hs:243): ``error (lbl <> " from wrong era")``.
    """
    cfg = _cfg(_genesis())
    info = forging.update_forge_state(cfg, 10, _cds(6)).info
    with pytest.raises(MustMatchNSError, match="^IsLeader from wrong era$"):
        forging.check_can_forge(cfg, 10, _cds(6), _leader(5), info)
    with pytest.raises(MustMatchNSError, match="^ForgeStateInfo from wrong era$"):
        forging.check_can_forge(
            cfg, 10, _cds(6), _leader(6), dataclasses.replace(info, era_index=5)
        )
    with pytest.raises(MustMatchNSError, match="^IsLeader from wrong era$"):
        forging.forge_block(_args(cfg, 6, leader_era=5))


def test_transactions_must_be_in_the_ledger_era(forging: hff.HardForkBlockForging) -> None:
    """``injectValidatedTxs`` (F.hs:350-366) over ``rematchValidatedTxs`` (InjectTxs.hs:75-213),
    checked before the ``IsLeader`` match: Haskell calls ``error`` and forges nothing for

    * a Byron transaction on a Conway ledger: it never decodes there, so it is rejected
      ("untranslatable", F.hs:364-366), with nothing forgotten;
    * a Babbage transaction that Conway's body decoder refuses (an empty withdrawals map,
      Conway/TxBody.hs:205-210): rejected, the same ``error``;
    * a Babbage transaction that decodes again as a Conway one: upgraded, ``ApplyTxs``,
      the "translated" ``error`` (F.hs:358-360);
    * a batch mixing a Conway and an upgraded Babbage transaction:
      ``rematchValidatedTxs``'s own ``error`` (InjectTxs.hs:192-193).

    The Babbage era's ``txForgetValidated`` is a stand-in for m7.8.9b's
    (``ShelleyTx txid (extractValidatedTx vtx)``); the decode is the real codecs'.
    """
    from vibe.cardano.consensus.hardfork.combinator import inject_txs as itx
    from vibe.cardano.consensus.hardfork.combinator import mempool as hfm

    from .test_hfc_match_tx import FakeEra, case_gentx

    cfg = _cfg(_genesis())
    byron_tx = hff.HardForkValidatedGenTx(0, b"")
    with hfm.with_era_ledger_supports_mempool({0: FakeEra()}):
        with pytest.raises(RuntimeError) as ei:
            forging.forge_block(_args(cfg, 6, txs=(byron_tx,), leader_era=5))
    assert str(ei.value) == hff.UNTRANSLATABLE_IMPOSSIBLE

    def validated(case: str) -> hff.HardForkValidatedGenTx:
        return hff.HardForkValidatedGenTx(5, case_gentx(case))

    babbage = {5: FakeEra(tx_forget_validated=lambda v: v)}
    stub = _Stub()
    rec = hff.HardForkBlockForging("x", (None,) * 6 + (stub,))
    with hfm.with_era_ledger_supports_mempool(babbage):
        with pytest.raises(RuntimeError) as ei:
            rec.forge_block(_args(cfg, 6, txs=(validated("Babbage+05a0"),), leader_era=5))
        assert str(ei.value) == hff.UNTRANSLATABLE_IMPOSSIBLE
        with pytest.raises(RuntimeError) as ei:
            rec.forge_block(_args(cfg, 6, txs=(validated("Babbage"),)))
        assert str(ei.value) == hff.APPLY_TXS_IMPOSSIBLE
        conway = hff.HardForkValidatedGenTx(6, "conway")
        with pytest.raises(RuntimeError) as ei:
            rec.forge_block(_args(cfg, 6, txs=(conway, validated("Babbage"))))
        assert str(ei.value) == itx.BATCH_SPANS_ERAS
        # A rejection wins over the mix (the ``case`` on the rejections comes first).
        with pytest.raises(RuntimeError) as ei:
            rec.forge_block(
                _args(cfg, 6, txs=(conway, validated("Babbage"), validated("Babbage+05a0")))
            )
        assert str(ei.value) == hff.UNTRANSLATABLE_IMPOSSIBLE
    assert stub.forged == []
    # Without the fake, the table holds m7.8.9b's Babbage entry (registered since m7.8.9d).
    from vibe.cardano.consensus.shelley.mempool import PreConwayLedgerSupportsMempool

    assert isinstance(hfm.era_ledger_supports_mempool(5), PreConwayLedgerSupportsMempool)
    assert stub.forged == []


def test_conway_transactions_reach_the_conway_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """``fbTxs = map unwrapValidatedGenTx txs'`` (F.hs:429): the era record gets the
    era transactions, in order, with the era's config and ticked state.
    """
    # The stub's block is no ShelleyBlock: stand in for its envelope bytes.
    monkeypatch.setattr(hff, "era_block_envelope", lambda era, blk: ("envelope", era, blk))
    stub = _Stub()
    rec = hff.HardForkBlockForging("x", (None,) * 6 + (stub,))
    cfg = _cfg(_genesis())
    txs = (hff.HardForkValidatedGenTx(6, "a"), hff.HardForkValidatedGenTx(6, "b"))
    out = rec.forge_block(_args(cfg, 6, txs=txs))
    (args,) = stub.forged
    assert args.fb_txs == ("a", "b")
    assert args.fb_config.block is cfg.block[6]
    assert args.fb_is_leader == _leader(6).is_leader
    assert isinstance(args.fb_current_ticked_ledger_state, TickedShelleyLedgerState)
    assert out.era_index == 6 and out.block is stub.block
    assert out.envelope == ("envelope", CardanoEra.CONWAY, stub.block)


# ---------------------------------------------------------------------------
# The forge state: KES evolution and the key's start period
# ---------------------------------------------------------------------------


def test_update_past_the_kes_end_fails(forging: hff.HardForkBlockForging) -> None:
    """``evolveKey`` past ``kesEndPeriod`` (start 0 + ``maxKESEvolutions`` 60, exclusive)
    poisons the key: ``UpdateFailed (KESCouldNotEvolve info target)`` (HK.hs:398-406),
    injected as ``ForgeStateUpdateFailed (OneEraForgeStateUpdateError ...)`` (F.hs:209).
    """
    cfg = _cfg(_genesis())
    slot = 60 * 129600
    got = forging.update_forge_state(cfg, slot, _cds(6))
    assert got == ForgeStateUpdateFailed(
        hff.OneEraForgeStateUpdateError(6, KESCouldNotEvolve(KESInfo(0, 60, 0), 60))
    )


def test_key_not_usable_before_its_start() -> None:
    """``praosCheckCanForge``: an opcert starting at KES period 5 cannot forge in period 0
    (``PraosCannotForgeKeyNotUsableYet 0 5``, Praos.hs:697-717), wrapped in
    ``OneEraCannotForge`` (F.hs:251). Before the start ``evolveKey`` leaves the key
    as it is (HK.hs:394-396).
    """
    genesis = _genesis()
    cred = _creds()[0]
    cbl = cred.can_be_leader
    src = cbl.praos_can_be_leader_credentials_source
    late = dataclasses.replace(
        cred,
        can_be_leader=dataclasses.replace(
            cbl,
            praos_can_be_leader_credentials_source=dataclasses.replace(
                src, ocert=dataclasses.replace(src.ocert, kes_period=5)
            ),
        ),
    )
    (mk,) = hff.cardano_block_forgings([late], genesis.sg_slots_per_kes_period, 60)
    rec = mk.mk_block_forging()
    cfg = _cfg(genesis)
    info = rec.update_forge_state(cfg, 10, _cds(6))
    assert info == ForgeStateUpdated(hff.CurrentEraForgeStateUpdated(6, KESInfo(5, 65, 0)))
    assert rec.check_can_forge(cfg, 10, _cds(6), _leader(6), info.info) == hff.OneEraCannotForge(
        6, PraosCannotForgeKeyNotUsableYet(current_kes_period=0, start_kes_period=5)
    )


# ---------------------------------------------------------------------------
# One era (OptNP_ExactlyOne), the injections, finalize
# ---------------------------------------------------------------------------


class _Stub:
    """A per-era record that records its calls and answers what it is told."""

    def __init__(self, update: Any = None) -> None:
        self.update = Updated("info") if update is None else update
        self.forged: list[ForgeBlockArgs] = []
        self.block = object()
        self.finalized = 0
        self.can_be_leader = "cbl"

    def update_forge_state(self, cfg: Any, slot: int, st: Any) -> Any:
        from vibe.cardano.forge.api import forge_state_update_info_from_update_info

        if isinstance(self.update, ForgeStateUpdateSuppressed):
            return self.update
        return forge_state_update_info_from_update_info(self.update)

    def forge_block(self, args: ForgeBlockArgs) -> Any:
        self.forged.append(args)
        return self.block

    def finalize(self) -> None:
        self.finalized += 1


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        (Updated("info"), ForgeStateUpdated(hff.CurrentEraForgeStateUpdated(0, "info"))),
        (UpdateFailed("err"), ForgeStateUpdateFailed(hff.OneEraForgeStateUpdateError(0, "err"))),
        (ForgeStateUpdateSuppressed(), ForgeStateUpdateSuppressed()),
    ],
)
def test_a_single_era_injects_its_update(update: Any, expected: Any) -> None:
    """``OptNP_ExactlyOne``: the one era's update, injected (``injectSingle``, F.hs:128-155)."""
    rec = hff.HardForkBlockForging("x", (_Stub(update),))
    assert rec.update_forge_state(_cfg(_genesis(), 1), 0, _cds(0)) == expected


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        (UpdateFailed("err"), ForgeStateUpdateFailed(hff.OneEraForgeStateUpdateError(1, "err"))),
        (ForgeStateUpdateSuppressed(), ForgeStateUpdateSuppressed()),
    ],
)
def test_many_eras_inject_the_current_eras_update(update: Any, expected: Any) -> None:
    """``undistrib``'s ``inj`` (F.hs:196-210) for the failed and suppressed updates."""
    rec = hff.HardForkBlockForging("x", (None, _Stub(update)))
    assert rec.update_forge_state(_cfg(_genesis(), 2), 0, _cds(1)) == expected


def test_finalize_finalizes_every_record() -> None:
    """``hardForkFinalize = htraverse_ finalize`` (F.hs:106-110), skipping absent eras."""
    a, b = _Stub(), _Stub()
    hff.HardForkBlockForging("x", (a, None, b)).finalize()
    assert (a.finalized, b.finalized) == (1, 1)


def test_hard_fork_block_forging_runs_every_era_once() -> None:
    """``htraverse' mkBlockForging`` (F.hs:88): each era's action once, in era order."""
    calls: list[int] = []

    def mk(i: int) -> MkBlockForging:
        return MkBlockForging(lambda: calls.append(i) or _Stub())

    rec = hff.hard_fork_block_forging(
        lambda fs: f"n={sum(f is not None for f in fs)}", (mk(0), None, mk(2))
    )
    built = rec.mk_block_forging()
    assert calls == [0, 2]
    assert built.forge_label == "n=2"
