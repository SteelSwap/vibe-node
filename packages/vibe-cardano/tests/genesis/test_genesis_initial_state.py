"""The genesis initial state and the test-state injection (m7.4.18, EPOCH-16).

Each test names the Haskell function it checks (cardano-ledger 8af7a3a9;
``T.hs`` is eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs,
``CT.hs`` eras/conway/impl/src/Cardano/Ledger/Conway/Transition.hs). The
inputs are the devnet genesis files the Haskell devnet runs
(tests/conformance/vectors/ledger/devnet-conway/env/).

``emptySnapShots`` and ``snapShotFromInstantStake`` are still stubs of
m7.4.13 (``core/state/snapshots.py``): the tests that reach them are strict
xfails naming that module; the others replace ``empty_snap_shots`` with a
sentinel, since nothing before ``resetStakeDistribution`` reads the snapshots.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.core_types import TxIn
from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.base_types import Network, ProtVer
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import (
    credential_hash,
    key_hash_obj,
    script_hash_obj,
)
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.eras.alonzo.genesis import alonzo_genesis_from_json
from vibe.cardano.ledger.eras.conway import _transition as T
from vibe.cardano.ledger.eras.conway.genesis import conway_genesis_from_json
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.transition import mk_transition_config
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DelegStake,
    DelegStakeVote,
    DelegVote,
    DRepAlwaysAbstain,
    DRepKeyHash,
)
from vibe.cardano.ledger.eras.shelley import _injection as inj
from vibe.cardano.ledger.eras.shelley.genesis import (
    EmbeddedInjection,
    InjectionFromFile,
    NoInjection,
    shelley_genesis_from_json,
)
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
ENV = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env"
FUND = 15000003000000  # each of the six devnet initialFunds
SNAPSHOT_OWNER = "m7.4.13-snap-poolreap"


def _load(name: str) -> Any:
    return a.loads((ENV / name).read_bytes())


def _tc(shelley_edit: Any = None, conway_edit: Any = None) -> Any:
    sj, cj = _load("shelley-genesis.json"), _load("conway-genesis.json")
    if shelley_edit:
        shelley_edit(sj)
    if conway_edit:
        conway_edit(cj)
    return mk_transition_config(
        shelley_genesis_from_json(sj),
        alonzo_genesis_from_json(_load("alonzo-genesis.json")),
        conway_genesis_from_json(cj),
    )


@pytest.fixture
def no_snapshots(monkeypatch: pytest.MonkeyPatch) -> None:
    """``emptySnapShots`` is m7.4.13's stub; nothing here reads the snapshots."""
    monkeypatch.setattr(T, "empty_snap_shots", lambda: "empty-snapshots")


def _injected(tc: Any) -> Any:
    """``createInitialState`` then the injection up to (not including) ``resetStakeDistribution``."""
    cg = tc.ctc_conway_genesis
    nes = T.alonzo_inject_cost_models(tc, T.create_initial_state(tc))
    nes = T.inject_initial_funds_and_staking(None, tc, nes)
    dreps = inj.resolve_injection_source(
        "initialDReps", cg.cg_extra_config, lambda e: e.cec_initial_dreps, cg.cg_initial_dreps
    )
    delegs = inj.resolve_injection_source(
        "delegs", cg.cg_extra_config, lambda e: e.cec_delegs, cg.cg_delegs
    )
    return T.inject_dreps_then_delegs(Network.TESTNET, None, dreps, delegs, nes)


# ---------------------------------------------------------------------------
# createInitialState (T.hs:412-467)
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("no_snapshots")
def test_create_initial_state_devnet() -> None:
    tc = _tc()
    sg = tc.shelley_genesis
    nes = T.create_initial_state(tc)
    es = nes.nes_es
    assert nes.nes_el == 0
    assert dict(nes.nes_bprev.un_blocks_made) == {} == dict(nes.nes_bcur.un_blocks_made)
    assert nes.nes_ru is None
    assert dict(nes.nes_pd.un_pool_distr) == {}
    assert nes.nes_pd.pd_total_active_stake.un_non_zero.un_coin == 1  # knownNonZeroCoin @1
    assert es.es_chain_account_state.cas_treasury.un_coin == 0
    assert es.es_chain_account_state.cas_reserves.un_coin == sg.sg_max_lovelace_supply
    us = es.es_l_state.ls_utxo_state
    assert dict(us.utxos_utxo.un_utxo) == {}
    assert dict(us.utxos_instant_stake.cis_credential_stake) == {}
    gs = us.utxos_gov_state
    assert gs.cgs_cur_pparams == gs.cgs_prev_pparams == T.tc_initial_p_params(tc)
    assert gs.cgs_committee is None  # emptyGovState: translateGovState sets it (m7.3.15)
    cs = es.es_l_state.ls_cert_state
    assert dict(cs.dstate.ds_gen_delegs.gen_delegs) == sg.sg_gen_delegs
    assert dict(cs.dstate.ds_accounts.accounts_map) == {}
    assert dict(cs.pstate.ps_stake_pools) == {}
    assert dict(cs.vstate.vs_dreps) == {}


@pytest.mark.xfail(raises=NotImplementedError, strict=True, reason=SNAPSHOT_OWNER)
def test_create_initial_state_needs_empty_snap_shots() -> None:
    T.create_initial_state(_tc())


def test_tc_initial_p_params_translation_chain() -> None:
    """``tcInitialPParamsG``: Shelley -> Alonzo -> Babbage -> Conway upgrades."""
    tc = _tc()
    spp = tc.shelley_genesis.sg_protocol_params
    ag = tc.alonzo_genesis
    up = tc.ctc_conway_genesis.cg_upgrade_pparams
    pp = T.tc_initial_p_params(tc)
    assert pp.cpp_protocol_version == spp.protocol_version == ProtVer(10, 0)
    assert pp.cpp_key_deposit == spp.key_deposit
    assert pp.cpp_max_tx_size == spp.max_tx_size
    # coinsPerUTxOWordToCoinsPerUTxOByte: div 8 (Babbage/PParams.hs:391-392).
    want = ag.ag_coins_per_utxo_word.un_coin // 8
    assert pp.cpp_coins_per_u_tx_o_byte.un_coin_per_byte.un_compact_coin == want
    # {PlutusV1} from Alonzo, PlutusV3 added by upgradeConwayPParams; the extraConfig
    # models are injected later (alonzoInjectCostModels), not here.
    assert set(pp.cpp_cost_models.valid) == {Language.PlutusV1, Language.PlutusV3}
    assert pp.cpp_cost_models.valid[Language.PlutusV1] == ag.ag_plutus_v1_cost_model
    assert pp.cpp_cost_models.valid[Language.PlutusV3] == up.plutus_v3_cost_model
    assert pp.cpp_d_rep_deposit.un_compact_coin == up.drep_deposit.un_coin
    assert pp.cpp_gov_action_deposit.un_compact_coin == up.gov_action_deposit.un_coin
    assert pp.cpp_prices == ag.ag_prices


def test_create_initial_state_refuses_mainnet() -> None:
    """``protectMainnet "InitialState" tc (const False)`` (T.hs:391-400, 427-432)."""
    tc = _tc(shelley_edit=lambda j: j.update(networkId="Mainnet"))
    with pytest.raises(
        RuntimeError, match=r"^Injection of InitialState is not possible on Mainnet$"
    ):
        T.create_initial_state(tc)


@pytest.mark.usefixtures("no_snapshots")
@pytest.mark.parametrize("major", [8, 12])
def test_validate_prot_ver_bounds(major: int) -> None:
    """``validateProtVerBounds`` (T.hs:474-492): Conway accepts majors 9 to 11."""
    tc = _tc(
        shelley_edit=lambda j: j["protocolParams"].update(
            protocolVersion={"major": major, "minor": 0}
        )
    )
    with pytest.raises(
        RuntimeError,
        match=(
            rf"^Current protocol version Version {major} is out of current era bounds: "
            r"\[Version 9, Version 11\]$"
        ),
    ):
        T.create_initial_state(tc)


# ---------------------------------------------------------------------------
# Initial funds, pools, credentials (T.hs:239-267, 527-545, 636-713; CT.hs:214-237)
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("no_snapshots")
def test_inject_initial_funds_and_staking_devnet() -> None:
    tc = _tc()
    sg = tc.shelley_genesis
    nes = T.inject_initial_funds_and_staking(None, tc, T.create_initial_state(tc))
    es = nes.nes_es
    funds = sg.sg_extra_config.sec_initial_funds.data
    assert len(funds) == 6
    # Reserves lose the injected total; the treasury is untouched.
    assert es.es_chain_account_state.cas_reserves.un_coin == sg.sg_max_lovelace_supply - 6 * FUND
    utxo = es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo
    for addr, coin in funds:
        txin = TxIn(hashlib.blake2b(addr, digest_size=32).digest(), 0)  # initialFundsPseudoTxIn
        assert txin in utxo
        assert utxo[txin].coin() == coin.un_coin
        assert utxo[txin].compact_addr() == addr
    # Instant stake: the three base addresses (header 0x00) carry a stake credential;
    # the three enterprise ones (0x60) do not.
    stake = dict(es.es_l_state.ls_utxo_state.utxos_instant_stake.cis_credential_stake)
    base = [addr for addr, _ in funds if addr[0] >> 4 == 0]
    assert len(base) == 3
    assert stake == {key_hash_obj(addr[29:57]): CompactCoin(FUND) for addr in base}
    # Pools: mkStakePoolState epoch 0, poolDeposit, delegators added by the credentials.
    cs = es.es_l_state.ls_cert_state
    pp = es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_cur_pparams
    pools = dict(cs.pstate.ps_stake_pools)
    creds = dict(sg.sg_extra_config.sec_stake_credentials.data)
    assert set(pools) == {k for k, _ in sg.sg_extra_config.sec_stake_pools.data}
    for pool_id, sps in pools.items():
        assert sps.sps_deposit == pp.cpp_pool_deposit
        assert set(sps.sps_delegators) == {
            key_hash_obj(k) for k, p in creds.items() if p == pool_id
        }
    # Accounts: registerConwayAccount (KeyHashObj k) keyDeposit (Just (DelegStake pool)).
    accounts = dict(cs.dstate.ds_accounts.accounts_map)
    assert accounts == {
        key_hash_obj(k): ConwayAccountState(CompactCoin(0), pp.cpp_key_deposit, pool, None)
        for k, pool in creds.items()
    }


@pytest.mark.usefixtures("no_snapshots")
def test_inject_dreps_then_delegs_devnet() -> None:
    tc = _tc()
    nes = _injected(tc)
    cg = tc.ctc_conway_genesis
    cs = nes.nes_es.es_l_state.ls_cert_state
    delegs = dict(cg.cg_extra_config.cec_delegs.data)
    dreps = dict(cs.vstate.vs_dreps)
    assert set(dreps) == {k for k, _ in cg.cg_extra_config.cec_initial_dreps.data}
    accounts = cs.dstate.ds_accounts.accounts_map
    for cred, delegatee in delegs.items():
        assert isinstance(delegatee, DelegVote)
        assert accounts[cred].drep_delegation == delegatee.drep
        assert cred in dreps[key_hash_obj(delegatee.drep.key_hash)].drep_delegs
    # The stake delegation of injectStakeCredentials is kept.
    assert all(accounts[c].stake_pool_delegation is not None for c in delegs)


@pytest.mark.usefixtures("no_snapshots")
def test_alonzo_inject_cost_models_overrides_current_only() -> None:
    """``overrideCostModels`` updates ``curPParamsEpochStateL`` only (Alonzo/Transition.hs:72-82)."""
    tc = _tc()
    nes = T.create_initial_state(tc)
    gs0 = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    gs = T.alonzo_inject_cost_models(tc, nes).nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    extra = tc.alonzo_genesis.ag_extra_config.aec_cost_models.valid
    assert set(extra) == {Language.PlutusV1, Language.PlutusV2}
    cur = gs.cgs_cur_pparams.cpp_cost_models.valid
    assert set(cur) == {Language.PlutusV1, Language.PlutusV2, Language.PlutusV3}
    assert cur[Language.PlutusV2] == extra[Language.PlutusV2]
    assert cur[Language.PlutusV1] == extra[Language.PlutusV1]
    assert gs.cgs_prev_pparams == gs0.cgs_prev_pparams


@pytest.mark.xfail(raises=NotImplementedError, strict=True, reason=SNAPSHOT_OWNER)
@pytest.mark.usefixtures("no_snapshots")
def test_reset_stake_distribution_needs_snap_shot_from_instant_stake() -> None:
    """EPOCH-16: the epoch-0 pool distribution comes from ``resetStakeDistribution``."""
    T.reset_stake_distribution(_injected(_tc()))


@pytest.mark.xfail(raises=NotImplementedError, strict=True, reason=SNAPSHOT_OWNER)
@pytest.mark.usefixtures("no_snapshots")
def test_inject_into_test_state_devnet() -> None:
    """``conwayInjectIntoTestState`` end to end: three pools with non-zero stake (EPOCH-16)."""
    tc = _tc()
    nes = T.inject_into_test_state(None, tc, T.create_initial_state(tc))
    assert len(nes.nes_pd.un_pool_distr) == 3


def test_injection_refuses_mainnet() -> None:
    """``when (network == Mainnet) $ throwIO InjectionNotAllowedOnMainnet`` (T.hs:252-253)."""
    tc = _tc(shelley_edit=lambda j: j.update(networkId="Mainnet"))
    with pytest.raises(inj.InjectionNotAllowedOnMainnet) as e:
        T.inject_initial_funds_and_staking(None, tc, None)  # type: ignore[arg-type]
    assert str(e.value) == "Injection of initial data is not allowed on Mainnet"
    for f in (T.inject_stake_pools, T.inject_stake_credentials):
        with pytest.raises(inj.InjectionNotAllowedOnMainnet):
            f(Network.MAINNET, None, NoInjection(), None)  # type: ignore[arg-type]


def test_mainnet_protected_lenses() -> None:
    """``tcDelegsL``/``tcInitialDRepsL``: ``protectMainnetLens name null`` (CT.hs:140-150)."""
    tc = _tc(shelley_edit=lambda j: j.update(networkId="Mainnet"))
    assert T.tc_delegs(tc) == ()
    tc2 = _tc(
        shelley_edit=lambda j: j.update(networkId="Mainnet"),
        conway_edit=lambda j: j.update(
            delegs={"keyHash-" + "11" * 28: {"dRep": "drep-alwaysAbstain"}}
        ),
    )
    with pytest.raises(
        RuntimeError, match="^Injection of ConwayDelegs is not possible on Mainnet$"
    ):
        T.tc_delegs(tc2)


def test_resolve_injection_source() -> None:
    """``resolveInjectionSource`` (T.hs:497-517)."""
    legacy = ((b"k", 1),)
    extra = EmbeddedInjection(((b"x", 2),))
    get = lambda e: e  # noqa: E731
    assert inj.resolve_injection_source("n", None, get, legacy) == EmbeddedInjection(legacy)
    assert inj.resolve_injection_source("n", NoInjection(), get, legacy) == EmbeddedInjection(
        legacy
    )
    assert inj.resolve_injection_source("n", extra, get, ()) == extra
    with pytest.raises(inj.InjectionConflictingSources) as e:
        inj.resolve_injection_source("stakePools", extra, get, legacy)
    assert str(e.value) == (
        "Conflicting injection sources: Both legacy and 'extraConfig.stakePools' are "
        "specified. Please use only one source."
    )


@pytest.mark.usefixtures("no_snapshots")
def test_register_initial_funds_overlap_is_an_error() -> None:
    """``mergeUtxoNoOverlap``: ``error "initial fund part of UTxO: ..."`` (T.hs:705-713)."""
    tc = _tc()
    nes = T.register_initial_funds(None, tc, T.create_initial_state(tc))
    with pytest.raises(RuntimeError, match="^initial fund part of UTxO: "):
        T.register_initial_funds(None, tc, nes)


@pytest.mark.usefixtures("no_snapshots")
def test_delegation_to_unregistered_pool_is_an_error() -> None:
    """``delegationInvariantMsg`` (CT.hs:227, 239-244)."""
    tc = _tc()
    nes = T.create_initial_state(tc)
    source = EmbeddedInjection((((b"\x01" * 28), (b"\x02" * 28)),))
    with pytest.raises(RuntimeError, match="^Delegation of .* to an unregistered stake pool "):
        T.inject_stake_credentials(Network.TESTNET, None, source, nes)


# ---------------------------------------------------------------------------
# foldInjectionData from a file (Shelley/Genesis.hs:874-937)
# ---------------------------------------------------------------------------


def _write(tmp_path: Path, name: str, obj: object) -> tuple[bytes, InjectionFromFile]:
    raw = json.dumps(obj, indent=1).encode()
    (tmp_path / name).write_bytes(raw)
    return raw, InjectionFromFile((name,), hashlib.blake2b(raw, digest_size=32).digest())


@pytest.mark.parametrize("chunk", [1, 7, 65_536])
def test_fold_injection_file_matches_embedded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chunk: int
) -> None:
    """A file source folds the same pairs, in file order, at any chunk boundary."""
    from vibe.cardano.ledger.core._ledger_json import parse_credential_key, parse_drep_state

    monkeypatch.setattr(inj, "_CHUNK", chunk)
    dreps = _load("conway-genesis.json")["extraConfig"]["initialDReps"]["data"]
    _, src = _write(tmp_path, "dreps.json", dreps)
    fs = io_has_fs(MountPoint(str(tmp_path)))
    got = inj.fold_injection_data(
        fs, src, parse_credential_key, parse_drep_state, lambda acc, kv: [*acc, kv], []
    )
    want = [(parse_credential_key(k), parse_drep_state(v)) for k, v in dreps.items()]
    assert got == want
    assert all(isinstance(v, DRepState) for _, v in got)


def test_fold_injection_file_hash_mismatch(tmp_path: Path) -> None:
    raw, src = _write(tmp_path, "f.json", {"keyHash-" + "11" * 28: "22" * 28})
    bad = InjectionFromFile(src.file, bytes(32))
    fs = io_has_fs(MountPoint(str(tmp_path)))
    from vibe.cardano.ledger.core._ledger_json import parse_key_hash, parse_key_hash_key

    with pytest.raises(inj.InjectionHashMismatch) as e:
        inj.fold_injection_data(
            fs, bad, lambda t: parse_key_hash_key(t[8:]), parse_key_hash, lambda a, _kv: a, 0
        )
    actual = hashlib.blake2b(raw, digest_size=32).hexdigest()
    assert str(e.value) == (
        f"Hash mismatch for injection file f.json: expected {'00' * 32}, got {actual}"
    )


def test_fold_injection_file_value_error(tmp_path: Path) -> None:
    """``fromJSON``'s message (no path), prefixed as Genesis.hs:913-918 does."""
    from vibe.cardano.ledger.core._ledger_json import parse_credential_key, parse_drep_state

    key = "keyHash-" + "11" * 28
    _, src = _write(tmp_path, "d.json", {key: {"expiry": 1, "deposit": "x"}})
    fs = io_has_fs(MountPoint(str(tmp_path)))
    with pytest.raises(inj.InjectionParseError) as e:
        inj.fold_injection_data(fs, src, parse_credential_key, parse_drep_state, lambda a, _: a, 0)
    assert str(e.value).startswith(
        f"Parse error in injection file d.json: Failed to parse value for key {key}: "
    )


def test_fold_injection_file_key_error(tmp_path: Path) -> None:
    """``fromJSONKeyText`` = ``parseEither``: aeson's ``Error in $: ...`` (cardano-base Aeson.hs:15-20)."""
    from vibe.cardano.ledger.core._ledger_json import parse_credential_key, parse_drep_state

    _, src = _write(tmp_path, "d.json", {"nope": {}})
    fs = io_has_fs(MountPoint(str(tmp_path)))
    with pytest.raises(inj.InjectionParseError) as e:
        inj.fold_injection_data(fs, src, parse_credential_key, parse_drep_state, lambda a, _: a, 0)
    assert str(e.value) == (
        "Parse error in injection file d.json: Failed to parse key from text: nope: "
        'Error in $: Invalid credential: "nope"'
    )


# ---------------------------------------------------------------------------
# processDelegation (Conway Rules/Deleg.hs:308-380)
# ---------------------------------------------------------------------------

_POOLS = [(bytes([0xA0 + i]) * 28) for i in range(3)]
_DREPS = [key_hash_obj(bytes([0xD0 + i]) * 28) for i in range(3)]
_CREDS = [key_hash_obj(bytes([0x10 + i]) * 28) for i in range(4)] + [script_hash_obj(b"\x55" * 28)]


def _build_staked_nes() -> Any:
    """The devnet state with three test pools, three DReps and five registered accounts."""
    tc = _tc()
    nes = T.create_initial_state(tc)
    params = tc.shelley_genesis.sg_extra_config.sec_stake_pools.data[0][1]
    nes = T.inject_stake_pools(
        Network.TESTNET,
        None,
        EmbeddedInjection(tuple((p, dataclasses.replace(params, spp_id=p)) for p in _POOLS)),
        nes,
    )
    nes = T.inject_dreps_then_delegs(
        Network.TESTNET,
        None,
        EmbeddedInjection(
            tuple((d, DRepState(10, None, CompactCoin(0), frozenset())) for d in _DREPS)
        ),
        NoInjection(),
        nes,
    )
    cs = nes.nes_es.es_l_state.ls_cert_state
    accts = cs.dstate.ds_accounts.with_delta(
        {c: ConwayAccountState(CompactCoin(0), CompactCoin(0), None, None) for c in _CREDS}
    )
    ds = dataclasses.replace(cs.dstate, ds_accounts=accts)
    return T._with_cert_state(nes, dataclasses.replace(cs, conway_cert_d_state=ds))


@pytest.fixture
def staked_nes(no_snapshots: None) -> Any:
    return _build_staked_nes()


@pytest.fixture(scope="module")
def staked_nes_factory() -> Any:
    """:func:`_build_staked_nes` once per module (Hypothesis reruns one test call)."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(T, "empty_snap_shots", lambda: "empty-snapshots")
        nes = _build_staked_nes()
    return lambda: nes


def _delegate(nes: Any, pairs: list[tuple[Any, Any]]) -> Any:
    """``injectDRepsThenDelegs`` with the DReps already in ``nes`` and these delegations."""
    return T.inject_dreps_then_delegs(
        Network.TESTNET, None, _keep_dreps(nes), EmbeddedInjection(tuple(pairs)), nes
    )


def _keep_dreps(nes: Any) -> EmbeddedInjection:
    """The DReps already in ``nes`` (``injectDRepsThenDelegs`` replaces the map)."""
    dreps = nes.nes_es.es_l_state.ls_cert_state.vstate.vs_dreps
    return EmbeddedInjection(tuple(dreps.items()))


def test_process_delegation_redelegates(staked_nes: Any) -> None:
    c = _CREDS[0]
    d0, d1 = (DRepKeyHash(credential_hash(x)) for x in _DREPS[:2])
    nes = _delegate(staked_nes, [(c, DelegStakeVote(_POOLS[0], d0))])
    nes = _delegate(nes, [(c, DelegStake(_POOLS[1])), (c, DelegVote(d1))])
    cs = nes.nes_es.es_l_state.ls_cert_state
    acct = cs.dstate.ds_accounts.accounts_map[c]
    assert (acct.stake_pool_delegation, acct.drep_delegation) == (_POOLS[1], d1)
    pools = cs.pstate.ps_stake_pools
    assert c not in pools[_POOLS[0]].sps_delegators and c in pools[_POOLS[1]].sps_delegators
    assert c not in cs.vstate.vs_dreps[_DREPS[0]].drep_delegs
    assert c in cs.vstate.vs_dreps[_DREPS[1]].drep_delegs


def test_process_delegation_predefined_drep_clears_reverse(staked_nes: Any) -> None:
    c = _CREDS[1]
    nes = _delegate(staked_nes, [(c, DelegVote(DRepKeyHash(credential_hash(_DREPS[2]))))])
    nes = _delegate(nes, [(c, DelegVote(DRepAlwaysAbstain()))])
    cs = nes.nes_es.es_l_state.ls_cert_state
    assert c not in cs.vstate.vs_dreps[_DREPS[2]].drep_delegs
    assert cs.dstate.ds_accounts.accounts_map[c].drep_delegation == DRepAlwaysAbstain()


def test_process_delegation_unregistered_credential(staked_nes: Any) -> None:
    """No account: ``adjustAccountState`` is a no-op, the reverse delegations are added."""
    c = key_hash_obj(b"\x99" * 28)
    nes = _delegate(
        staked_nes, [(c, DelegStakeVote(_POOLS[2], DRepKeyHash(credential_hash(_DREPS[0]))))]
    )
    cs = nes.nes_es.es_l_state.ls_cert_state
    assert c not in cs.dstate.ds_accounts.accounts_map
    assert c in cs.pstate.ps_stake_pools[_POOLS[2]].sps_delegators
    assert c in cs.vstate.vs_dreps[_DREPS[0]].drep_delegs


_DELEGATEE = st.one_of(
    st.builds(DelegStake, st.sampled_from(_POOLS)),
    st.builds(
        DelegVote,
        st.sampled_from([DRepKeyHash(credential_hash(d)) for d in _DREPS] + [DRepAlwaysAbstain()]),
    ),
    st.builds(
        DelegStakeVote,
        st.sampled_from(_POOLS),
        st.sampled_from([DRepKeyHash(credential_hash(d)) for d in _DREPS] + [DRepAlwaysAbstain()]),
    ),
)


@pytest.mark.property
@settings(max_examples=60, derandomize=True, deadline=None)
@given(st.lists(st.tuples(st.sampled_from(_CREDS), _DELEGATEE), max_size=12))
def test_process_delegation_keeps_reverse_maps_exact(
    staked_nes_factory: Any, pairs: list[tuple[Any, Any]]
) -> None:
    """For registered accounts, every pool's delegators and every DRep's delegations are
    exactly the accounts delegating to it, after any sequence of delegations.
    """
    nes = _delegate(staked_nes_factory(), pairs)
    cs = nes.nes_es.es_l_state.ls_cert_state
    accounts = cs.dstate.ds_accounts.accounts_map
    for pool, sps in cs.pstate.ps_stake_pools.items():
        assert set(sps.sps_delegators) == {
            c for c, s in accounts.items() if s.stake_pool_delegation == pool
        }
    for drep, ds in cs.vstate.vs_dreps.items():
        want = {
            c
            for c, s in accounts.items()
            if s.drep_delegation == DRepKeyHash(credential_hash(drep))
        }
        assert set(ds.drep_delegs) == want
