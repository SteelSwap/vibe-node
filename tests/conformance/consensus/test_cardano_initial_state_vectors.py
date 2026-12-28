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

M7.3.16b (VNODE-746, interim): the pre-M7.6.9d ``run.py`` seeded the kernel's
legacy stake copy from ``pInfoInitLedger`` on an empty database, so the
epoch-boundary hook's pool distribution of epoch 2 is Haskell's; section (5)
compares epochs 2, 3 and 4 of a second genesis-started devnet chain with
Haskell's states. Since M7.6.9d the boot seeds nothing (it opens the ported
ChainDB); the seed lives on here as a test helper for the kernel's legacy copy
and its forge gate until step 2 retires them, and the two boot cases went with
the legacy boot.

The direct oracle check (an ``init_ext_ledger_state`` op that writes
``pInfoInitLedger`` as disk CBOR) needs an op the pinned image lacks: it is
specified in the VNODE-540 oracle-op note and skipped here.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class _LegacyPoolParams:
    """A pool's parameters as the legacy stake copy's reader takes them (interim, M7.3.16b).

    ``consensus/snap.mark_pool_distr`` reads exactly these five fields of a
    ``DelegationState.pools`` value; the copy's other writers hold pycardano
    ``PoolParams`` there, which only ``vibe.cardano.core_types`` and the legacy
    modules may import.

    Haskell: the ``StakePoolParams`` fields ``sppVrf``, ``sppPledge``, ``sppCost``,
    ``sppMargin`` and ``sppOwners`` (cardano-ledger-core State/StakePool.hs:461-473).
    """

    vrf_keyhash: bytes
    pledge: int
    cost: int
    margin: Fraction
    pool_owners: tuple[bytes, ...]


def seed_legacy_stake_copy_from_genesis(node_kernel: Any, ext: Any) -> bool:
    """Seed the kernel's legacy stake copy from the genesis ``ExtLedgerState`` (interim).

    Test-only since M7.6.9d: the pre-cutover boot (``run.py``, M7.3.16b,
    VNODE-746) ran it on an empty database; the node now boots through
    ``open_chain_db`` and seeds nothing. Kept here, as it was, so that the
    kernel's legacy stake copy and its forge gate (M7.3.16c), which stay until
    the consumers switch to the ported ChainDB (M7.6.9d step 2), keep their
    tests; deleted with them.

    On an empty database the kernel holds ``pInfoInitLedger`` (M7.3.16), whose
    ``nesPd`` gives the leader-check stake of epochs 0 and 1. From epoch 2 the
    kernel's ledger view reads the pool distribution the epoch-boundary hook
    (``NodeKernel.rotate_snapshots``) builds from the legacy copy
    (``_cred_stakes``, ``_delegation_state``), which nothing else seeds on an
    empty-DB start, so every pool's sigma was 0. This writes into the copy what
    Haskell's SNAP reads at the next boundary (``snapTransition``: the mark is
    ``snapShotFromInstantStake instantStake dState pState``, and NEWEPOCH installs
    its ``calculatePoolDistr`` as ``nesPd`` one boundary later):

    * ``_cred_stakes``: per credential, the instant stake (``instantStakeCredentialsL``)
      plus the account balance of a registered credential, the sum
      ``resolveActiveInstantStakeCredentials`` makes for a delegating account;
    * ``_delegation_state.rewards``: every registered account with its balance
      (the copy's registration index), ``delegations`` the accounts' pool
      delegations, ``pools`` / ``future_pools`` / ``retiring`` the ``PState``'s,
      each pool's ``stakePoolStateToStakePoolParams`` fields kept as
      :class:`_LegacyPoolParams`, the fields the copy's reader
      (``consensus/snap.mark_pool_distr``) takes.

    The copy keeps only 28-byte credential hashes (``credential_hash``), as its
    other writers do, and no pointer stake (``instantStakeCredentialsL`` only; the
    copy's live path counts none either, Conway's rule). The copy has no reward accounting, so from the third
    epoch after genesis its stake lacks the rewards the ledger credits at each
    boundary (held off with the copy itself; ``docs/specs/gaps/consensus.md``), and
    the forge does not lead on it (below).

    A no-op (``False``) when the copy is already seeded (a Mithril bootstrap or a
    replay wrote it) or the state is in Byron (no Shelley stake).

    M7.3.16c (Elder's decision of 2026-12-26): the forge never leads on the
    copy's pool distribution (``NodeKernel.leader_stake_unproven`` passes only the
    held state's two epochs), because the copy is not provably the ledger's even
    in epoch 2 (no genesis UTxO in the Arrow LedgerDB, the boundary hook after the
    new epoch's first block, no reward accounting). So this seed no longer feeds
    any leader decision; it still makes the copy's view of epoch 2 the genesis
    stake. The gate and this seed are deleted together at C2.

    Haskell: Cardano.Ledger.Shelley.Rules.Snap.snapTransition
    (vendor/cardano-ledger eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Snap.hs:77-102);
    Cardano.Ledger.State.SnapShots.snapShotFromInstantStake (SnapShots.hs:619-631);
    Cardano.Ledger.State.Stake.resolveActiveInstantStakeCredentials (Stake.hs:220-246);
    Cardano.Ledger.State.StakePool.stakePoolStateToStakePoolParams (StakePool.hs:310-328);
    Ouroboros.Consensus.Cardano.Node.protocolInfoCardano's ``pInfoInitLedger``.

    Returns:
        ``True`` when the copy was seeded.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.ledger.core.credential import credential_hash

    hfs = ext.ledger_state
    if hfs.era == CardanoEra.BYRON:
        return False
    ds = node_kernel._delegation_state
    if node_kernel._cred_stakes or ds.delegations or ds.pools or ds.rewards:
        return False
    ls = hfs.current.current_state.shelley_ledger_state.nes_es.es_l_state
    cert_state = ls.ls_cert_state

    def pool_params(vrf: Any, pledge: Any, cost: Any, margin: Any, owners: Any) -> Any:
        # stakePoolStateToStakePoolParams's fields, as the copy's reader takes them.
        return _LegacyPoolParams(
            vrf_keyhash=bytes(vrf),
            pledge=pledge.un_coin,
            cost=cost.un_coin,
            margin=margin.unbound_rational(),
            pool_owners=tuple(sorted(bytes(o) for o in owners)),
        )

    # Built aside and published at the end, so a failure leaves the copy unseeded.
    cred_stakes: dict[bytes, int] = {}
    for cred, coin in ls.ls_utxo_state.utxos_instant_stake.instant_stake_credentials.items():
        h = credential_hash(cred)
        cred_stakes[h] = cred_stakes.get(h, 0) + coin.un_compact_coin
    rewards: dict[bytes, int] = {}
    delegations: dict[bytes, bytes] = {}
    for cred, acct in cert_state.dstate.ds_accounts.accounts_map.items():
        h = credential_hash(cred)
        balance = acct.balance.un_compact_coin
        rewards[h] = balance
        if balance:
            cred_stakes[h] = cred_stakes.get(h, 0) + balance
        if acct.stake_pool_delegation is not None:
            delegations[h] = bytes(acct.stake_pool_delegation)
    pstate = cert_state.pstate
    pools = {
        bytes(pool): pool_params(
            sps.sps_vrf, sps.sps_pledge, sps.sps_cost, sps.sps_margin, sps.sps_owners
        )
        for pool, sps in pstate.ps_stake_pools.items()
    }
    future_pools = {
        bytes(pool): pool_params(
            spp.spp_vrf, spp.spp_pledge, spp.spp_cost, spp.spp_margin, spp.spp_owners
        )
        for pool, spp in pstate.ps_future_stake_pool_params.items()
    }
    retiring = {bytes(pool): int(epoch) for pool, epoch in pstate.ps_retiring.items()}
    ds.rewards.update(rewards)
    ds.delegations.update(delegations)
    ds.pools.update(pools)
    ds.future_pools.update(future_pools)
    ds.retiring.update(retiring)
    node_kernel._cred_stakes = cred_stakes
    return True


REPO = Path(__file__).resolve().parents[3]
DEVNET = REPO / "tests/conformance/vectors/ledger/devnet-conway"
SNAPSHOT = DEVNET / "snapshot/1349_db-analyser"
FORECAST = REPO / "tests/conformance/vectors/consensus/ledger-view-forecast/forecast.oracle.jsonl"
EPOCH_LENGTH = 500


def _protocol_info(env: Path = DEVNET / "env") -> ProtocolInfo:
    config = env / "configuration.yaml"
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
# (4) the forge loop's sigma
# ---------------------------------------------------------------------------


def test_forge_loop_sigma_is_the_snapshots(pinfo: ProtocolInfo, haskell: Any) -> None:
    """An empty-DB node's leader check reads the genesis stake: each pool 1/3, not 0.

    The kernel is fed ``pInfoInitLedger`` as the pre-M7.6.9d ``run.py`` did on
    an empty database; sigma at slots of epochs 0 and 1 is ``individualPoolStake`` of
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


def _genesis_started_kernel(pinfo: ProtocolInfo, *, seed: bool = True) -> NodeKernel:
    """A kernel fed as the pre-M7.6.9d ``run.py`` fed it on an empty database (M7.3.16, M7.3.16b)."""
    kernel = NodeKernel(chain_db=None)
    kernel.set_ext_ledger_state(pinfo.pinfo_config.ledger, pinfo.pinfo_init_ledger)
    if seed:
        assert seed_legacy_stake_copy_from_genesis(kernel, pinfo.pinfo_init_ledger)
    return kernel


def test_forge_sigma_from_epoch_2_of_a_genesis_start(pinfo: ProtocolInfo, haskell: Any) -> None:
    """At slot 1349 (epoch 2) a genesis-started kernel's sigma is Haskell's ``nesPd``: 1/3 each.

    The kernel is fed ``pInfoInitLedger`` and its legacy stake copy seeded from it
    as ``run.py`` does on an empty database (M7.3.16b), then the epoch-boundary hook
    runs at the starts of epochs 1 and 2 as ``apply_adopted_block`` runs it.
    Nothing was spent before slot 1349 (the UTxO tables are equal), so Haskell's
    epoch-2 ``nesPd`` is the genesis stake. Until M7.3.16b this was a strict xfail
    (sigma 0 from epoch 2); the unseeded run is the mutation check below.
    """
    kernel = _genesis_started_kernel(pinfo)
    asyncio.run(kernel.rotate_snapshots(1))
    asyncio.run(kernel.rotate_snapshots(2))
    hpd = _current(haskell).shelley_ledger_state.nes_pd
    view = kernel.ledger_view(1349)
    assert view.plv_pool_distr == hpd
    for pool, ips in hpd.un_pool_distr.items():
        assert leader_sigma(view, pool) == ips.individual_pool_stake == Fraction(1, 3)


def test_an_unseeded_genesis_start_has_sigma_0_from_epoch_2(pinfo: ProtocolInfo) -> None:
    """Mutation check of M7.3.16b: without the seed every pool's sigma at slot 1349 is 0."""
    kernel = _genesis_started_kernel(pinfo, seed=False)
    asyncio.run(kernel.rotate_snapshots(1))
    asyncio.run(kernel.rotate_snapshots(2))
    view = kernel.ledger_view(1349)
    assert view.plv_pool_distr.un_pool_distr == {}
    assert view.plv_pool_distr.pd_total_active_stake.un_non_zero.un_coin == 1
    for pool in _current(pinfo.pinfo_init_ledger).shelley_ledger_state.nes_pd.un_pool_distr:
        assert leader_sigma(view, pool) == 0


def test_the_seed_is_the_ledgers_genesis_mark(pinfo: ProtocolInfo) -> None:
    """The seeded copy gives the ledger's own SNAP of the genesis state, exactly.

    ``mark_pool_distr`` of the seed (the epoch-boundary hook's computation) equals
    ``calculatePoolDistr (snapShotFromInstantStake instantStake dState pState)`` of
    ``pInfoInitLedger``, which vibe's SNAP rule computes (``snapTransition``,
    Shelley Rules/Snap.hs:77-102), and the genesis ``ssStakeMarkPoolDistr``.
    """
    from vibe.cardano.consensus.snap import mark_pool_distr
    from vibe.cardano.ledger.eras.shelley.rules.snap import SNAP, SnapEnv
    from vibe.cardano.ledger.small_steps import TRC, apply_sts

    kernel = _genesis_started_kernel(pinfo)
    seeded = mark_pool_distr(kernel._cred_stakes, kernel._delegation_state)
    es = _current(pinfo.pinfo_init_ledger).shelley_ledger_state.nes_es
    snap = apply_sts(SNAP, TRC(SnapEnv(es.es_l_state, None), es.es_snapshots, 0))
    assert seeded == snap.ss_stake_mark_pool_distr == es.es_snapshots.ss_stake_mark_pool_distr


def test_the_seed_is_a_no_op_on_a_seeded_copy(pinfo: ProtocolInfo) -> None:
    """A copy a Mithril bootstrap or a replay already wrote is left as it is."""
    kernel = NodeKernel(chain_db=None)
    kernel._cred_stakes = {b"\x01" * 28: 7}
    assert not seed_legacy_stake_copy_from_genesis(kernel, pinfo.pinfo_init_ledger)
    assert kernel._cred_stakes == {b"\x01" * 28: 7}
    assert kernel._delegation_state.pools == {}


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
# (``nesPd`` of epoch 4) include the delegators' reward balances. The legacy copy
# has no reward accounting: from epoch 3 its stake lacks exactly those balances.


EB = REPO / "tests/conformance/vectors/ledger/epoch-boundary"


@pytest.fixture(scope="module")
def eb_pinfo() -> ProtocolInfo:
    return _protocol_info(EB / "chain/env")


def _eb_nes(slot: int) -> Any:
    state = (EB / f"chain/snapshot/{slot}_db-analyser/state").read_bytes()
    return _current(decode_ext_ledger_state(state)).shelley_ledger_state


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


def _eb_run(eb_pinfo: ProtocolInfo) -> dict[int, Any]:
    """The genesis-started kernel's ledger views at a slot of epochs 2, 3 and 4."""
    kernel = _genesis_started_kernel(eb_pinfo)
    views = {}
    for epoch in (1, 2, 3):
        asyncio.run(kernel.rotate_snapshots(epoch))
        views[epoch + 1] = kernel.ledger_view((epoch + 1) * EPOCH_LENGTH + 100)
    return views


def test_epoch_2_of_a_second_genesis_start_is_haskells_exactly(eb_pinfo: ProtocolInfo) -> None:
    """Epoch 2's whole ``PoolDistr`` (ratios, stakes, VRF keys, total) equals Haskell's."""
    hpd = _eb_haskell_pool_distrs()[2]
    view = _eb_run(eb_pinfo)[2]
    assert view.plv_pool_distr == hpd
    for pool, ips in hpd.un_pool_distr.items():
        assert leader_sigma(view, pool) == ips.individual_pool_stake == Fraction(1, 3)


def test_epochs_3_and_4_lack_exactly_the_reward_balances(eb_pinfo: ProtocolInfo) -> None:
    """From epoch 3 the seeded copy's stake is Haskell's minus the credited rewards.

    For each pool, vibe's stake plus the reward balance of its delegator in
    Haskell's state of the epoch before (the balance the boundary credited, the
    chain has no withdrawals) is Haskell's stake; the VRF keys are equal. This
    pins the residual to the copy's missing reward accounting (held off, owners
    M7.4.23a / M7.4.15b / M7.4.25 / M7.6.9), not to the seed.
    """
    hpds = _eb_haskell_pool_distrs()
    views = _eb_run(eb_pinfo)
    for epoch, balances_at in ((3, 1348), (4, 1898)):
        accounts = _eb_nes(balances_at).nes_es.es_l_state.ls_cert_state.dstate.ds_accounts
        credited = {
            bytes(a.stake_pool_delegation): a.balance.un_compact_coin
            for a in accounts.accounts_map.values()
        }
        assert all(credited.values())
        ours = views[epoch].plv_pool_distr.un_pool_distr
        theirs = hpds[epoch].un_pool_distr
        assert ours.keys() == theirs.keys()
        for pool, ips in theirs.items():
            mine = ours[pool]
            assert mine.individual_pool_stake_vrf == ips.individual_pool_stake_vrf
            assert (
                mine.individual_total_pool_stake.un_compact_coin + credited[bytes(pool)]
                == ips.individual_total_pool_stake.un_compact_coin
            )
            assert mine.individual_pool_stake == Fraction(1, 3) != ips.individual_pool_stake


def test_the_seed_counts_account_balances_as_snap_does() -> None:
    """On a state whose accounts hold rewards, the seed's mark is SNAP's of that state.

    The genesis accounts hold no balance, so this seeds a kernel from Haskell's own
    state at slot 1348 of ``epoch-boundary/chain`` (balances credited at the epoch
    1 to 2 boundary) and compares ``mark_pool_distr`` of the seed with vibe's SNAP
    of the same ledger state (``snapShotFromInstantStake``: UTxO stake plus each
    delegating account's balance, ``resolveActiveInstantStakeCredentials``).
    Mutation check: dropping the balances gives every pool exactly 1/3.
    """
    from vibe.cardano.consensus.snap import mark_pool_distr
    from vibe.cardano.ledger.eras.shelley.rules.snap import SNAP, SnapEnv
    from vibe.cardano.ledger.small_steps import TRC, apply_sts

    ext = decode_ext_ledger_state((EB / "chain/snapshot/1348_db-analyser/state").read_bytes())
    kernel = NodeKernel(chain_db=None)
    assert seed_legacy_stake_copy_from_genesis(kernel, ext)
    seeded = mark_pool_distr(kernel._cred_stakes, kernel._delegation_state)
    es = _current(ext).shelley_ledger_state.nes_es
    snap = apply_sts(SNAP, TRC(SnapEnv(es.es_l_state, None), es.es_snapshots, 3))
    assert seeded == snap.ss_stake_mark_pool_distr
    assert {ips.individual_pool_stake for ips in seeded.un_pool_distr.values()} != {Fraction(1, 3)}


def test_sigma_at_epochs_3_and_4_of_a_genesis_start_is_haskells(eb_pinfo: ProtocolInfo) -> None:
    hpds = _eb_haskell_pool_distrs()
    views = _eb_run(eb_pinfo)
    for epoch in (3, 4):
        for pool, ips in hpds[epoch].un_pool_distr.items():
            assert leader_sigma(views[epoch], pool) == ips.individual_pool_stake


# ---------------------------------------------------------------------------
# (6) M7.3.16c: the forge fails closed where its stake is not the held state's
# ---------------------------------------------------------------------------
#
# Elder's decision of 2026-12-26: the forge skips a slot whenever its stake cannot
# come straight from the ledger state it holds (``NodeKernel.leader_stake_unproven``).
# The epochs of the held state and the next come from the held ``ExtLedgerState``;
# later epochs come from the legacy copy, which is never provably Haskell's
# ``nesPd``: not even epoch 2 of a genesis start, which equals Haskell's on these
# vectors only because no transaction reached the chain before slot 1349 (the
# regression ``test_a_transaction_before_the_first_boundary_moves_the_copy`` below).


def _first_slot(epoch: int) -> int:
    return epoch * EPOCH_LENGTH


def test_the_forge_leads_in_the_held_states_epochs_only(eb_pinfo: ProtocolInfo) -> None:
    """On the genesis-started ``epoch-boundary/chain`` kernel the gate passes in epochs
    0 and 1 (the held genesis state's ``nesPd`` and mark) and refuses from epoch 2,
    the first epoch read from the legacy copy: also there, where the copy happens to
    equal Haskell's ``nesPd`` on this transaction-free chain, and in epochs 3 and 4,
    where it does not (the test above, a known divergence in
    tests/conformance/divergences/consensus.toml).

    Mutation checks: trusting a genesis-seeded copy before epoch 3 leads in epoch 2;
    the gate removed leads everywhere.
    """
    hpds = _eb_haskell_pool_distrs()
    kernel = _genesis_started_kernel(eb_pinfo)
    for slot in (0, 1, EPOCH_LENGTH - 1, _first_slot(1), _first_slot(2) - 1):
        assert kernel.leader_stake_unproven(slot) is None
    asyncio.run(kernel.rotate_snapshots(1))
    for slot in (_first_slot(2), _first_slot(2) + 100, _first_slot(3) - 1):
        unproven = kernel.leader_stake_unproven(slot)
        assert unproven is not None and (unproven.slot, unproven.epoch) == (slot, 2)
        assert "legacy stake copy" in unproven.reason
        assert kernel.ledger_view(slot).plv_pool_distr == hpds[2]  # equal here, by luck
    asyncio.run(kernel.rotate_snapshots(2))
    asyncio.run(kernel.rotate_snapshots(3))
    for epoch in (3, 4):
        for slot in (_first_slot(epoch), _first_slot(epoch) + 100, _first_slot(epoch + 1) - 1):
            unproven = kernel.leader_stake_unproven(slot)
            assert unproven is not None
            assert (unproven.slot, unproven.epoch) == (slot, epoch)
            # the view itself is unchanged: it still differs from Haskell's
            assert kernel.ledger_view(slot).plv_pool_distr != hpds[epoch]


def test_the_devnet_genesis_start_leads_with_haskells_sigma_in_epochs_0_and_1(
    pinfo: ProtocolInfo, haskell: Any
) -> None:
    """The Conway devnet's genesis-started kernel: leading slots of epochs 0 and 1 keep
    the leader decisions of the vectors above (sigma 1/3, Haskell's); epoch 2
    (slot 1349, the snapshot's) fails closed.
    """
    hpd = _current(haskell).shelley_ledger_state.nes_pd
    kernel = _genesis_started_kernel(pinfo)
    for slot in (1, EPOCH_LENGTH - 1, EPOCH_LENGTH, _first_slot(2) - 1):
        if slot == EPOCH_LENGTH:
            asyncio.run(kernel.rotate_snapshots(1))
        assert kernel.leader_stake_unproven(slot) is None
        view = kernel.ledger_view(slot)
        for pool, ips in hpd.un_pool_distr.items():
            assert leader_sigma(view, pool) == ips.individual_pool_stake == Fraction(1, 3)
    asyncio.run(kernel.rotate_snapshots(2))
    for slot in (_first_slot(2), 1349, _first_slot(3)):
        assert kernel.leader_stake_unproven(slot) is not None


def test_a_transaction_before_the_first_boundary_moves_the_copy(
    pinfo: ProtocolInfo, tmp_path: Path
) -> None:
    """Regression (M7.3.16c review): the copy's epoch-2 ``PoolDistr`` is not Haskell's
    once a transaction reaches the chain before the first boundary, so the forge
    must not lead on it.

    Through the real ``apply_adopted_block`` and an empty Arrow ``LedgerDB`` (as on
    an empty-database start: the genesis UTxO is only in the ``ExtLedgerState``'s
    tables), (A) an epoch-0 transaction spends a genesis output of one delegated
    credential and pays it back minus a fee: Haskell's UTXO rule removes the input,
    so the credential's stake falls by the fee and every sigma stays about 1/3; the
    copy never sees the spent output (``get_utxo`` misses it) and doubles the
    credential's stake (sigma about 1/2). (B) the first block of epoch 1 creates an
    output for that credential: Haskell's SNAP runs in TICK before the block
    (Conway Rules/Epoch.hs:289 on the state before BBODY), the copy's boundary hook
    after it, so the output is in the copy's mark and not in Haskell's. In both the
    gate refuses epoch 2. Mutation check: trusting the genesis-seeded copy in epoch 2
    leads on these wrong sigmas.
    """
    from types import SimpleNamespace as NS

    from vibe.cardano.core_types import Address, KeyHash
    from vibe.cardano.node.ledger_updater import (
        InlineEpochCursor,
        _reset_writer_thread_for_tests,
        apply_adopted_block,
    )
    from vibe.cardano.storage.ledger import LedgerDB

    def tx(tag: int, cred: bytes, value: int) -> Any:
        out = NS(
            address=Address(KeyHash(b"\x01" * 28), KeyHash(cred)),
            amount=value,
            datum_hash=b"",
        )
        genesis_in = NS(transaction_id=NS(payload=b"\xee" * 32), index=0)
        return NS(
            valid=True, tx_hash=bytes([tag]) * 32, body=NS(inputs=[genesis_in], outputs=[out])
        )

    async def run(case: str) -> Fraction:
        _reset_writer_thread_for_tests()
        kernel = _genesis_started_kernel(pinfo)
        kernel._replay_complete = True
        cred = sorted(kernel._cred_stakes)[0]
        pool = kernel._delegation_state.delegations[cred]
        db = LedgerDB(k=10, snapshot_dir=tmp_path / case)
        cursor = InlineEpochCursor()
        e0 = [tx(1, cred, kernel._cred_stakes[cred] - 200_000)] if case == "A" else []
        e1 = [tx(2, cred, 5_000_000_000_000)] if case == "B" else []
        await apply_adopted_block(
            kernel, db, None, 10, cursor, EPOCH_LENGTH, body=NS(transactions=e0)
        )
        await apply_adopted_block(
            kernel, db, None, EPOCH_LENGTH, cursor, EPOCH_LENGTH, body=NS(transactions=e1)
        )
        slot = _first_slot(2) + 100
        unproven = kernel.leader_stake_unproven(slot)
        assert unproven is not None and unproven.epoch == 2
        return leader_sigma(kernel.ledger_view(slot), pool)

    try:
        sigma_a = asyncio.run(run("A"))
        sigma_b = asyncio.run(run("B"))
    finally:
        _reset_writer_thread_for_tests()
    # Haskell's sigma for that pool is at most 1/3 in both cases; the copy's is not.
    assert sigma_a > Fraction(49, 100)
    assert sigma_b > Fraction(39, 100)


def test_a_seed_from_a_later_state_leads_in_its_held_epochs_only(eb_pinfo: ProtocolInfo) -> None:
    """Seeding from Haskell's slot-1348 state: the held state's epochs 2 and 3 lead,
    epoch 4 (the copy's) fails closed.
    """
    ext = decode_ext_ledger_state((EB / "chain/snapshot/1348_db-analyser/state").read_bytes())
    kernel = NodeKernel(chain_db=None)
    kernel.set_ext_ledger_state(eb_pinfo.pinfo_config.ledger, ext)
    assert seed_legacy_stake_copy_from_genesis(kernel, ext)
    asyncio.run(kernel.rotate_snapshots(3))
    assert kernel.leader_stake_unproven(1348) is None
    assert kernel.leader_stake_unproven(_first_slot(3) + 1) is None
    assert kernel.leader_stake_unproven(_first_slot(4)) is not None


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
