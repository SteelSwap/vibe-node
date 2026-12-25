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

The direct oracle check (an ``init_ext_ledger_state`` op that writes
``pInfoInitLedger`` as disk CBOR) needs an op the pinned image lacks: it is
specified in the VNODE-540 oracle-op note and skipped here.
"""

from __future__ import annotations

import json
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
from vibe.cardano.node.kernel import NodeKernel
from vibe.cardano.node.protocol.cardano import read_genesis_files
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

REPO = Path(__file__).resolve().parents[3]
DEVNET = REPO / "tests/conformance/vectors/ledger/devnet-conway"
SNAPSHOT = DEVNET / "snapshot/1349_db-analyser"
FORECAST = REPO / "tests/conformance/vectors/consensus/ledger-view-forecast/forecast.oracle.jsonl"
EPOCH_LENGTH = 500


def _protocol_info() -> ProtocolInfo:
    config = DEVNET / "env/configuration.yaml"
    nc = build_node_configuration(["run", "--config", str(config)])
    files = read_genesis_files(nc.protocol_config, nc.protocol_files)
    params = protocol_params_from_files(nc.protocol_config, files)
    genesis_dir = Path(nc.protocol_config.shelley.genesis_file).parent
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
    if not FORECAST.exists():
        pytest.skip("ledger-view-forecast vectors not frozen")
    for line in FORECAST.read_text().splitlines():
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
# (4) the forge loop's sigma
# ---------------------------------------------------------------------------


def test_forge_loop_sigma_is_the_snapshots(pinfo: ProtocolInfo, haskell: Any) -> None:
    """An empty-DB node's leader check reads the genesis stake: each pool 1/3, not 0.

    The kernel is fed ``pInfoInitLedger`` as ``run.py`` does on an empty
    database; sigma at slots of epochs 0 and 1 is ``individualPoolStake`` of
    the genesis ``nesPd``, equal to Haskell's at slot 1349. Mutation check:
    before 3.16 the empty-DB kernel held no state (``NoHeldLedgerView``), and
    before 3.11b its sigma was 0.
    """
    kernel = NodeKernel(chain_db=None)
    kernel.set_ext_ledger_state(pinfo.pinfo_config.ledger, pinfo.pinfo_init_ledger)
    hpd = _current(haskell).shelley_ledger_state.nes_pd
    pools = list(hpd.un_pool_distr)
    assert len(pools) == 3
    for slot in (1, EPOCH_LENGTH - 1, EPOCH_LENGTH, 2 * EPOCH_LENGTH - 1):
        view = kernel.ledger_view(slot)
        for pool in pools:
            sigma = leader_sigma(view, pool)
            assert sigma == hpd.un_pool_distr[pool].individual_pool_stake == Fraction(1, 3)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "held off (milestones S1/S3/S5, M7.3.16 table): from epoch 2 the epoch-boundary hook "
        "reads the legacy stake copy, which an empty-DB start never seeds, so the PoolDistr is "
        "empty; owners M7.4.23a, M7.4.15b, M7.4.25 / M7.6.9 (VNODE-566)"
    ),
)
def test_forge_sigma_from_epoch_2_of_a_genesis_start(pinfo: ProtocolInfo, haskell: Any) -> None:
    """At slot 1349 (epoch 2) a genesis-started kernel's sigma is Haskell's ``nesPd``: 1/3 each.

    The kernel is fed ``pInfoInitLedger`` as ``run.py`` does on an empty database,
    then the epoch-boundary hook runs at the starts of epochs 1 and 2 as
    ``apply_adopted_block`` runs it, on the legacy stake copy the empty-DB path
    leaves as it is. Nothing was spent before slot 1349 (the UTxO tables are equal),
    so Haskell's epoch-2 ``nesPd`` is the genesis stake.
    """
    import asyncio

    kernel = NodeKernel(chain_db=None)
    kernel.set_ext_ledger_state(pinfo.pinfo_config.ledger, pinfo.pinfo_init_ledger)
    asyncio.run(kernel.rotate_snapshots(1))
    asyncio.run(kernel.rotate_snapshots(2))
    hpd = _current(haskell).shelley_ledger_state.nes_pd
    view = kernel.ledger_view(1349)
    for pool, ips in hpd.un_pool_distr.items():
        assert leader_sigma(view, pool) == ips.individual_pool_stake == Fraction(1, 3)


# ---------------------------------------------------------------------------
# (3) the direct oracle check
# ---------------------------------------------------------------------------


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
