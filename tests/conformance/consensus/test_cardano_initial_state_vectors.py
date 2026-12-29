"""vibe's genesis ``ExtLedgerState`` against a Haskell-written devnet snapshot.

Plan module 3.16 (M7.3.16, VNODE-540, finding BHFC-7): ``protocolInfoCardano``'s
``pInfoInitLedger`` (ouroboros-consensus 88ae3dbc
ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:880-960)
built by vibe from the 11.2.4 Conway devnet's genesis files
(``tests/conformance/vectors/ledger/devnet-conway/env/``), compared with the
db-analyser V2 snapshot cardano-node 11.2.4 wrote for the same devnet at slot 1349
(epoch 2, epoch length 500) and with the pinned ledger oracle's
``protocol_ledger_view`` / ``ledger_view_forecast`` of that snapshot (frozen by
3.11a, ``tests/conformance/vectors/consensus/ledger-view-forecast/``).

Why the comparison is sound at slot 1349: the snapshot's UTxO table is exactly the
genesis UTxO vibe builds (nine entries, nothing spent, nothing created), so no
transaction, and hence no certificate, reached the chain up to slot 1349. The
stake distribution at the end of epoch 0 is therefore the genesis one, and that is
what epoch 2's ``nesPd`` is (the epoch 0 to 1 mark snapshot, installed at the
epoch 1 to 2 boundary). Rewards reached the accounts at that boundary, so account
balances are compared only through their delegations, not their balances.

M7.6.9d: the forge's ledger view is the hard fork forecast from the ledger state
at ``bcPrevPoint`` (``getLedgerView``, NodeKernel/Forge.hs:327-356); sections (4)
and (5) check it on ``pInfoInitLedger`` and on a second genesis-started devnet
chain's states. The legacy stake copy, its genesis seed (M7.3.16b, VNODE-746) and
the forge's fail-closed gate (M7.3.16c) are gone, and with them their tests.

The direct oracle check (an ``init_ext_ledger_state`` op that writes
``pInfoInitLedger`` as disk CBOR) needs an op the pinned image lacks: it is
specified in the VNODE-540 oracle-op note and skipped here.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.consensus.hardfork.cardano.node import ProtocolInfo, protocol_info_cardano
from vibe.cardano.consensus.hardfork.cardano.protocol_params import protocol_params_from_files
from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
from vibe.cardano.consensus.ledger.tables import iter_tables
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.forge_loop import leader_sigma
from vibe.cardano.node.protocol.cardano import read_genesis_files
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs

pytestmark = [pytest.mark.golden, pytest.mark.conformance]


REPO = Path(__file__).resolve().parents[3]
DEVNET = REPO / "tests/conformance/vectors/ledger/devnet-conway"
SNAPSHOT = DEVNET / "snapshot/1349_db-analyser"
FORECAST = REPO / "tests/conformance/vectors/consensus/ledger-view-forecast/forecast.oracle.jsonl"
EPOCH_LENGTH = 500


PREVIEW = REPO / "infra/preview-deploy/haskell-preview/config"


def _params(env: Path, config_name: str) -> tuple[Any, Path]:
    nc = build_node_configuration(["run", "--config", str(env / config_name)])
    files = read_genesis_files(nc.protocol_config, nc.protocol_files)
    genesis_dir = Path(nc.protocol_config.shelley.genesis_file).parent
    return protocol_params_from_files(nc.protocol_config, files), genesis_dir


def _protocol_info(
    env: Path = DEVNET / "env", config_name: str = "configuration.yaml"
) -> ProtocolInfo:
    params, genesis_dir = _params(env, config_name)
    return protocol_info_cardano(io_has_fs(MountPoint(str(genesis_dir))), params)


@pytest.fixture(scope="module")
def pinfo() -> ProtocolInfo:
    return _protocol_info()


@pytest.fixture(scope="module")
def haskell() -> Any:
    return decode_ext_ledger_state((SNAPSHOT / "state").read_bytes())


def _current(ext: Any) -> Any:
    return ext.ledger_state.current.current_state


def _haskell_tables() -> dict[bytes, bytes]:
    (m,) = cbor2.loads((SNAPSHOT / "tables").read_bytes())
    return {bytes(k): bytes(v) for k, v in m.items()}


def _vibe_tables(pinfo: ProtocolInfo) -> dict[bytes, bytes]:
    # MemPack TxIn: the 32-byte TxId, then the TxIx as a little-endian Word16.
    return {
        k._txid + k.index.to_bytes(2, "little"): v.mempack()
        for k, v in iter_tables(_current(pinfo.pinfo_init_ledger).shelley_ledger_tables)
    }


def _forecast_row() -> dict[str, Any]:
    for line in FORECAST.read_text().splitlines():  # frozen: a missing file fails, never skips
        row = json.loads(line)
        if row["name"] == "devnet-1349":
            return row
    pytest.skip("no forecast row devnet-1349")


def _haskell_pools(pool_distr_cbor: str) -> tuple[dict[bytes, tuple[Fraction, int, bytes]], int]:
    """Haskell's ``PoolDistr`` read with cbor2: ``[{pool: [ratio, stake, vrf]}, total]``."""
    pools, total = cbor2.loads(bytes.fromhex(pool_distr_cbor))
    out = {}
    for pool, entry in pools.items():
        ratio = entry[0]
        if isinstance(ratio, cbor2.CBORTag):
            ratio = Fraction(*ratio.value)
        out[bytes(pool)] = (Fraction(ratio), int(entry[1]), bytes(entry[2]))
    return out, int(total)


def _ours(pd: Any) -> tuple[dict[bytes, tuple[Fraction, int, bytes]], int]:
    pools = {
        bytes(pool): (
            ips.individual_pool_stake,
            ips.individual_total_pool_stake.un_compact_coin,
            bytes(ips.individual_pool_stake_vrf),
        )
        for pool, ips in pd.un_pool_distr.items()
    }
    return pools, pd.pd_total_active_stake.un_non_zero.un_coin


# ---------------------------------------------------------------------------
# (b) the genesis UTxO, Shelley funds and the Byron genesis balances
# ---------------------------------------------------------------------------


def test_the_genesis_utxo_is_the_snapshots_byte_for_byte(pinfo: ProtocolInfo) -> None:
    """Every genesis-funded and Byron-genesis entry: identical ``TxIn`` and ``TxOut`` bytes.

    Nine entries: the six ``extraConfig`` initial funds and the three Byron
    ``nonAvvmBalances`` (``genesisUtxo`` then ``translateUTxOByronToShelley``).
    Nothing was spent by slot 1349, so the two tables are equal, which is also
    the proof that no transaction changed stake in epoch 0.
    """
    ours, theirs = _vibe_tables(pinfo), _haskell_tables()
    assert len(ours) == 9
    assert ours == theirs


def test_the_byron_balances_are_in_the_utxo(pinfo: ProtocolInfo) -> None:
    """The three Byron ``nonAvvmBalances`` are in the table at ``TxIn (blake2b-256 addr) 0``.

    Mutation check: before 3.16 the Byron/Shelley translation refused a
    non-empty Byron UTxO, and dropping it leaves six entries.
    """
    import hashlib

    from vibe.cardano.ledger.eras.byron.chain.genesis_utxo import decode_base58

    genesis = json.loads((DEVNET / "env/byron-genesis.json").read_text())
    theirs = _haskell_tables()
    for addr_b58, lovelace in genesis["nonAvvmBalances"].items():
        addr = decode_base58(addr_b58)
        assert addr is not None
        key = hashlib.blake2b(addr, digest_size=32).digest() + b"\x00\x00"
        assert key in theirs
        out = theirs[key]
        assert out[0] == 0 and out[2 : 2 + len(addr)] == addr  # TxOutCompact, bootstrap addr
        assert int(lovelace) == 3_000_000_000
    assert set(theirs) <= set(_vibe_tables(pinfo))


def test_the_reserves_lose_the_byron_and_shelley_funds(pinfo: ProtocolInfo) -> None:
    """``maxLovelaceSupply - sumCoinUTxO`` of the Byron UTxO, then minus the initial funds."""
    nes = _current(pinfo.pinfo_init_ledger).shelley_ledger_state
    sg = json.loads((DEVNET / "env/shelley-genesis.json").read_text())
    funds = sum(sg["extraConfig"]["initialFunds"]["data"].values())
    byron = 3 * 3_000_000_000
    assert nes.nes_es.es_chain_account_state.cas_reserves.un_coin == (
        sg["maxLovelaceSupply"] - byron - funds
    )


# ---------------------------------------------------------------------------
# (a) nesPd against the snapshot and the pinned oracle
# ---------------------------------------------------------------------------


def test_nes_pd_equals_the_snapshots_and_the_oracles(pinfo: ProtocolInfo, haskell: Any) -> None:
    """The genesis ``nesPd`` = epoch 2's: the snapshot's and the oracle's ``protocol_ledger_view``."""
    nes = _current(pinfo.pinfo_init_ledger).shelley_ledger_state
    assert nes.nes_pd == _current(haskell).shelley_ledger_state.nes_pd
    row = _forecast_row()
    assert row["forecast_at"] == 1349 and row["forecast_at"] // EPOCH_LENGTH == 2
    views = [v for v in row["views"] if v["ok"] and v["slot"] == row["forecast_at"]]
    views += [p for p in row["protocol_ledger_views"] if p["slot"] == row["forecast_at"]]
    assert views
    for view in views:
        assert _ours(nes.nes_pd) == _haskell_pools(view["pool_distr_cbor"])


def test_the_stake_snapshots_are_seeded_at_epoch_0(pinfo: ProtocolInfo) -> None:
    """``TestConwayHardForkAtEpoch 0``: ``go = set = mark`` (``seedInitialStakeSnapshots``).

    Mutation check: without the seeding, ``set`` and ``go`` are the empty
    snapshots of the translation.
    """
    ss = _current(pinfo.pinfo_init_ledger).shelley_ledger_state.nes_es.es_snapshots
    assert ss.ss_stake_mark.ms_snap_shot.ss_total_active_stake == (
        ss.ss_stake_set.ss_snap_shot.ss_total_active_stake
    )
    assert ss.ss_stake_set.ss_snap_shot == ss.ss_stake_mark.ms_snap_shot
    assert ss.ss_stake_go.gs_snap_shot == ss.ss_stake_mark.ms_snap_shot
    assert ss.ss_stake_set.ss_pool_distr == ss.ss_stake_mark_pool_distr


# ---------------------------------------------------------------------------
# (c) pools, DReps, delegations, committee, constitution
# ---------------------------------------------------------------------------


def test_pools_dreps_and_delegations_equal_the_snapshots(
    pinfo: ProtocolInfo, haskell: Any
) -> None:
    ours = _current(pinfo.pinfo_init_ledger).shelley_ledger_state.nes_es.es_l_state.ls_cert_state
    theirs = _current(haskell).shelley_ledger_state.nes_es.es_l_state.ls_cert_state
    pools = dict(ours.conway_cert_p_state.ps_stake_pools)
    assert len(pools) == 3
    assert pools == dict(theirs.conway_cert_p_state.ps_stake_pools)
    dreps = dict(ours.conway_cert_v_state.vs_dreps.items())
    assert len(dreps) == 3
    assert dreps == dict(theirs.conway_cert_v_state.vs_dreps.items())
    assert ours.conway_cert_v_state.vs_committee_state == (
        theirs.conway_cert_v_state.vs_committee_state
    )
    a = dict(ours.conway_cert_d_state.ds_accounts.accounts_map.items())
    b = dict(theirs.conway_cert_d_state.ds_accounts.accounts_map.items())
    assert a.keys() == b.keys() and len(a) == 3

    def delegation(s: Any) -> tuple[Any, ...]:
        return (s.deposit, s.stake_pool_delegation, s.drep_delegation)

    assert {k: delegation(v) for k, v in a.items()} == {k: delegation(v) for k, v in b.items()}


def test_committee_constitution_and_parameters_equal_the_snapshots(
    pinfo: ProtocolInfo, haskell: Any
) -> None:
    """The gov state's committee, constitution and current parameters.

    The snapshot's gov state is read field by field (its DRep pulser holds
    ``DRepState`` values whose decoder is m7.1.0b's).
    """
    from vibe.cardano.ledger.eras.conway.governance import state as gs

    ours = _current(pinfo.pinfo_init_ledger).shelley_ledger_state
    ours_gov = ours.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    raw = _current(haskell).shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    d = VersionedDecoder(bytes(raw.raw), 10)
    w, bd = gs._w(), gs._bd()
    assert d.decode_list_len() == 7
    gs.decode_proposals_share(d)
    committee = bd.decode_strict_maybe(d, gs.decode_committee)
    constitution = w.dec_constitution(d)
    cur = w.dec_pparams(d)
    assert ours_gov.cgs_committee == committee
    assert ours_gov.cgs_constitution == constitution
    assert ours_gov.cgs_cur_pparams == cur


# ---------------------------------------------------------------------------
# (4) the forge's sigma on an empty database
# ---------------------------------------------------------------------------
#
# Since M7.6.9d the forge's ledger view is the hard fork forecast from the ledger
# state the ChainDB's forker gives at ``bcPrevPoint`` (``getLedgerView``,
# NodeKernel/Forge.hs:327-356): on an empty database that is ``pInfoInitLedger``
# at ``Origin``, whose forecast reaches the slots below ``maxFor = 3k/f`` (300 on
# this devnet, Shelley/Ledger/SupportsProtocol.hs:55-77). No other stake source
# exists: the legacy stake copy, its genesis seed (M7.3.16b) and its fail-closed
# gate (M7.3.16c) are gone.

#: The devnet's stability window ``3k/f`` (k = 5, f = 0.05).
STABILITY_WINDOW = 300


def _forge_view(ledger_cfg: Any, ext: Any, slot: int) -> Any:
    """The forge's Praos view of ``slot`` forecast from ``ext``."""
    from vibe.cardano.consensus.hardfork.combinator.ledger import ledger_view_forecast_at

    view = ledger_view_forecast_at(ledger_cfg, ext.ledger_state).forecast_for(slot)
    return view.per_era.current.current_state


def test_forge_loop_sigma_is_the_snapshots(pinfo: ProtocolInfo, haskell: Any) -> None:
    """An empty-DB node's leader check reads the genesis stake: each pool 1/3, not 0.

    The view is forecast from ``pInfoInitLedger``; at every slot of the forecast
    range sigma is ``individualPoolStake`` of the genesis ``nesPd``, equal to
    Haskell's at slot 1349. Mutation check: before 3.16 the empty-DB node held no
    state, and before 3.11b its sigma was 0.
    """
    hpd = _current(haskell).shelley_ledger_state.nes_pd
    pools = list(hpd.un_pool_distr)
    assert len(pools) == 3
    for slot in (0, 1, STABILITY_WINDOW - 1):
        view = _forge_view(pinfo.pinfo_config.ledger, pinfo.pinfo_init_ledger, slot)
        for pool in pools:
            sigma = leader_sigma(view, pool)
            assert sigma == hpd.un_pool_distr[pool].individual_pool_stake == Fraction(1, 3)


def test_an_empty_database_forecasts_3k_f_slots_from_origin(pinfo: ProtocolInfo) -> None:
    """``OutsideForecastRange Origin 300 slot`` from slot 300 on: Haskell's forge traces
    ``TraceNoLedgerView`` there until a block moves the tip.
    """
    from vibe.cardano.consensus.forecast import OutsideForecastRange
    from vibe.cardano.network.block import ORIGIN

    for slot in (STABILITY_WINDOW, EPOCH_LENGTH, 1349):
        with pytest.raises(OutsideForecastRange) as e:
            _forge_view(pinfo.pinfo_config.ledger, pinfo.pinfo_init_ledger, slot)
        assert e.value == OutsideForecastRange(ORIGIN, STABILITY_WINDOW, slot)


# ---------------------------------------------------------------------------
# (5) epochs 2, 3 and 4 of a genesis start: a second Haskell devnet chain
# ---------------------------------------------------------------------------
#
# ``epoch-boundary/chain`` (m7.4.13's vectors) is another 11.2.4 Conway devnet
# started from genesis, epoch length 500, with no transactions; db-analyser wrote
# its ledger state at slots 873 (epoch 1), 1348 (epoch 2) and 1898 (epoch 3), and
# the pinned oracle ticked the 1898 state to slot 2000 (``chain-e3``,
# ``post.pd.cbor``: Haskell's ``nesPd`` of epoch 4). Haskell's NEWEPOCH credits the
# epoch's rewards (``applyRUpd``) before SNAP takes the mark, so the mark of the
# epoch 1 to 2 boundary (``nesPd`` of epoch 3) and of the epoch 2 to 3 boundary
# (``nesPd`` of epoch 4) include the delegators' reward balances. The forge's view,
# forecast from the ledger state at its tip, carries them (the legacy stake copy,
# which had no reward accounting, is gone with M7.6.9d); vibe's own replay of a
# genesis-started chain to such a state is ``tests/node/test_kernel_ledger_view.py``.


EB = REPO / "tests/conformance/vectors/ledger/epoch-boundary"


@pytest.fixture(scope="module")
def eb_pinfo() -> ProtocolInfo:
    return _protocol_info(EB / "chain/env")


def _eb_ext(slot: int) -> Any:
    return decode_ext_ledger_state((EB / f"chain/snapshot/{slot}_db-analyser/state").read_bytes())


def _eb_nes(slot: int) -> Any:
    return _current(_eb_ext(slot)).shelley_ledger_state


def _eb_haskell_pool_distrs() -> dict[int, Any]:
    """Haskell's ``nesPd`` of epochs 2, 3 and 4 of the chain."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.core.state_codec import enc_pool_distr
    from vibe.cardano.ledger.eras.conway.rules.new_epoch import new_epoch_pool_distr

    e2, e3 = _eb_nes(1348), _eb_nes(1898)
    assert (e2.nes_el, e3.nes_el) == (2, 3)
    e4 = new_epoch_pool_distr(e3.nes_es)  # ssStakeMarkPoolDistr, NEWEPOCH's next nesPd
    enc = Encoder(Version(10))
    enc_pool_distr(enc, e4)
    assert enc.result() == (EB / "chain-e3/post.pd.cbor").read_bytes()  # the oracle's
    return {2: e2.nes_pd, 3: e3.nes_pd, 4: e4}


def _eb_views(eb_pinfo: ProtocolInfo) -> dict[int, list[Any]]:
    """The forge's views at slots of epochs 2, 3 and 4, from the states at 1348 and 1898."""
    cfg = eb_pinfo.pinfo_config.ledger
    e2, e3 = _eb_ext(1348), _eb_ext(1898)
    return {
        2: [_forge_view(cfg, e2, s) for s in (1348, 1400, 1499)],
        3: [_forge_view(cfg, e3, s) for s in (1898, 1999)],
        4: [_forge_view(cfg, e3, s) for s in (2000, 2100, 1898 + STABILITY_WINDOW - 1)],
    }


def test_epoch_2_of_a_second_genesis_start_is_haskells_exactly(eb_pinfo: ProtocolInfo) -> None:
    """Epoch 2's whole ``PoolDistr`` (ratios, stakes, VRF keys, total) equals Haskell's."""
    hpd = _eb_haskell_pool_distrs()[2]
    for view in _eb_views(eb_pinfo)[2]:
        assert view.plv_pool_distr == hpd
        for pool, ips in hpd.un_pool_distr.items():
            assert leader_sigma(view, pool) == ips.individual_pool_stake == Fraction(1, 3)


def test_sigma_at_epochs_3_and_4_of_a_genesis_start_is_haskells(eb_pinfo: ProtocolInfo) -> None:
    """From epoch 3 the stake includes the credited rewards, so sigma is no longer 1/3:
    the forge's sigma is Haskell's exactly. Until M7.6.9d this was a registered
    divergence (BHFC-7): the legacy stake copy lacked the reward balances.
    """
    hpds = _eb_haskell_pool_distrs()
    views = _eb_views(eb_pinfo)
    for epoch in (3, 4):
        assert {ips.individual_pool_stake for ips in hpds[epoch].un_pool_distr.values()} != {
            Fraction(1, 3)
        }
        for view in views[epoch]:
            assert view.plv_pool_distr == hpds[epoch]
            for pool, ips in hpds[epoch].un_pool_distr.items():
                assert leader_sigma(view, pool) == ips.individual_pool_stake


# ---------------------------------------------------------------------------
# (3) the direct oracle check
# ---------------------------------------------------------------------------


@pytest.mark.oracle  # the direct check runs the oracle image (m7.0.15)
@pytest.mark.skip(
    reason=(
        "VNODE-540: the pinned ledger-oracle image has no init_ext_ledger_state op "
        "(pInfoInitLedger as disk CBOR and digests); the op is specified for Elder's "
        "image order and this check runs once it is in the image"
    )
)
def test_init_ext_ledger_state_equals_the_oracles() -> None:
    """``init_ext_ledger_state``: Haskell's ``pInfoInitLedger`` of the devnet env, byte for byte."""
    raise AssertionError("unreachable while skipped")


@pytest.mark.parametrize(
    ("env", "config_name", "magic", "start"),
    [
        (DEVNET / "env", "configuration.yaml", 42, datetime(2026, 12, 22, 1, 4, 47, tzinfo=UTC)),
        (PREVIEW, "config.json", 2, datetime(2022, 10, 25, tzinfo=UTC)),
    ],
    ids=["devnet", "preview"],
)
def test_block_config_gives_the_byron_genesis_start_and_magic(
    env: Path, config_name: str, magic: int, start: datetime
) -> None:
    """The block config's system start is the Byron genesis start (M7.8.12e).

    ``protocolInfoCardano``'s block config is ``CardanoBlockConfig`` of the
    eight eras (Cardano/Block.hs:1184-1196, filled by ``cfg``,
    Cardano/Node.hs:824-875).

    The hard fork system start and network magic are ``getSameConfigValue``,
    Byron's (HardFork/Combinator/Node.hs:35-56).

    The node's blockchain time starts from that value (``runWith``,
    Consensus/Node.hs:467-504), and so does the Byron genesis fallback, so
    both paths agree. On both configs the Byron start time and the Shelley
    system start name the same instant.

    The Shelley-based eras use the restricted VRF tiebreaker from Conway on
    (``mkShelleyBlockConfig``, Shelley/Ledger/Config.hs:67-93), and a node
    with no leader credentials has no issuer keys.
    """
    from vibe.cardano.consensus.blockchain_time import SystemStart
    from vibe.cardano.consensus.config.supports_node import get_network_magic, get_system_start
    from vibe.cardano.consensus.shelley.block import shelley_vrf_tiebreaker_flavor

    info = _protocol_info(env, config_name)
    bcfg = info.pinfo_config.block
    params, _ = _params(env, config_name)
    byron = params.byron_protocol_params.byron_genesis
    assert len(bcfg) == 8
    assert get_system_start(bcfg) == SystemStart(start) == SystemStart(byron.system_start)
    assert get_network_magic(bcfg) == magic == byron.protocol_magic
    shelley = params.cardano_ledger_transition_config.shelley_genesis
    assert {c.get_system_start() for c in bcfg[1:]} == {SystemStart(shelley.sg_system_start)}
    assert SystemStart(shelley.sg_system_start) == SystemStart(start)
    assert [c.shelley_vrf_tiebreaker_flavor for c in bcfg[1:]] == [
        shelley_vrf_tiebreaker_flavor(era < 6) for era in range(1, 8)
    ]
    assert all(c.shelley_block_issuer_vkeys == {} for c in bcfg[1:])
