"""``protocolInfoCardano``'s genesis ``ExtLedgerState`` (plan module 3.16, VNODE-540).

Unit checks of the parts the devnet snapshot comparison
(``tests/conformance/consensus/test_cardano_initial_state_vectors.py``) does not
reach: the Byron genesis UTxO (``genesisUtxo``, base58 addresses, AVVM refusal),
``translateUTxOByronToShelley``, ``seedInitialStakeSnapshots`` per trigger,
``initialLeiosMaxKeyAge``, the pre-Conway ``injectIntoTestState`` on the legacy
compare configuration (Babbage at epoch 0) and on the official networks (Byron,
nothing injected), and the Shelley instant stake.

Haskell: ouroboros-consensus 88ae3dbc
``Ouroboros.Consensus.Cardano.Node`` (Node.hs:378-411, 880-960);
cardano-ledger 8af7a3a9 ``Cardano.Chain.Genesis.Data``/``UTxO``,
``Cardano.Ledger.Shelley.API.ByronTranslation``,
``Cardano.Ledger.Shelley.Transition``.
"""

from __future__ import annotations

import dataclasses
import hashlib
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.node import (
    ProtocolInfo,
    initial_leios_max_key_age,
    protocol_info_cardano,
    seed_initial_stake_snapshots,
)
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    TriggerHardForkAtEpoch,
    TriggerHardForkAtVersion,
    protocol_params_from_files,
)
from vibe.cardano.ledger.eras.byron.chain.genesis_utxo import (
    AvvmBalancesNotBuilt,
    decode_address_base58,
    decode_base58,
    encode_address,
    genesis_non_avvm_balances,
    genesis_utxo,
    is_redeem_address,
)
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.protocol.cardano import read_genesis_files
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs

REPO = Path(__file__).resolve().parents[4]
DEVNET = REPO / "tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml"
LEGACY = REPO / "vendor/cardano-node/cardano-node/test/cardano-config-compare/config/config.json"
PREVIEW = REPO / "infra/preview-deploy/haskell-preview/config/config.json"
MAINNET = REPO / "vendor/cardano-node/configuration/cardano/mainnet-config.json"


def _params(config: Path) -> Any:
    if not config.exists():
        pytest.skip(f"{config.name} not checked out")
    nc = build_node_configuration(["run", "--config", str(config)])
    files = read_genesis_files(nc.protocol_config, nc.protocol_files)
    return nc, protocol_params_from_files(nc.protocol_config, files)


def _pinfo(config: Path) -> ProtocolInfo:
    nc, params = _params(config)
    fs = io_has_fs(MountPoint(str(Path(nc.protocol_config.shelley.genesis_file).parent)))
    return protocol_info_cardano(fs, params)


def _byron_document(config: Path) -> dict[str, Any]:
    _, params = _params(config)
    return params.byron_protocol_params.byron_genesis.document


# ---------------------------------------------------------------------------
# genesisUtxo
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("config", [DEVNET, PREVIEW], ids=["devnet", "preview"])
def test_base58_addresses_reencode_to_their_bytes(config: Path) -> None:
    """``decodeAddressBase58`` then ``serialize'``: the base58 bytes (Byron Address CBOR)."""
    for addr_b58 in _byron_document(config)["nonAvvmBalances"]:
        raw = decode_base58(addr_b58)
        assert raw is not None
        assert encode_address(decode_address_base58(addr_b58)) == raw
        assert not is_redeem_address(raw)


def test_genesis_utxo_keys_are_blake2b_of_the_address() -> None:
    """``genesisUtxo``: ``TxInUtxo (hash addr) 0`` for each ``nonAvvmBalances`` entry."""
    doc = _byron_document(DEVNET)
    utxo = genesis_utxo(doc)
    balances = genesis_non_avvm_balances(doc)
    assert len(utxo) == len(balances) == 3
    for txin, out in utxo.items():
        assert txin.index == 0
        assert txin.tx_id == hashlib.blake2b(out.address, digest_size=32).digest()
        assert out.lovelace == balances[out.address]


def test_bad_base58_and_bad_lovelace_are_refused() -> None:
    doc = dict(_byron_document(DEVNET))
    with pytest.raises(Exception):  # noqa: B017 - Haskell's own error text is a golden case
        genesis_utxo({**doc, "nonAvvmBalances": {"0OIl": "1"}})
    addr = next(iter(doc["nonAvvmBalances"]))
    with pytest.raises(Exception):  # noqa: B017
        genesis_utxo({**doc, "nonAvvmBalances": {addr: str(2**64)}})


def test_avvm_balances_are_refused_when_read_not_when_built() -> None:
    """``avvmDistr`` needs ``makeRedeemAddress`` (M7.4.27): the UTxO raises on first use.

    Haskell's ``genesisUtxo`` is lazy too: a configuration whose Byron UTxO is
    never translated (a node that starts in Byron) is not refused here.
    """
    doc = {**_byron_document(DEVNET), "avvmDistr": {"x" * 44: "1"}}
    utxo = genesis_utxo(doc)
    with pytest.raises(AvvmBalancesNotBuilt):
        len(utxo)
    with pytest.raises(AvvmBalancesNotBuilt):
        list(utxo)


# ---------------------------------------------------------------------------
# translateUTxOByronToShelley
# ---------------------------------------------------------------------------


def test_byron_utxo_translation_drops_zero_outputs_and_keeps_txids() -> None:
    from vibe.cardano.ledger.eras.byron.chain.genesis_utxo import CompactTxOut
    from vibe.cardano.ledger.eras.shelley.api.byron_translation import (
        translate_utxo_byron_to_shelley,
    )

    utxo = dict(genesis_utxo(_byron_document(DEVNET)))
    (k0, v0), *_ = utxo.items()
    utxo[k0] = CompactTxOut(v0.address, 0)
    by_key = {(k.tx_id, k.index): v for k, v in utxo.items()}
    shelley = translate_utxo_byron_to_shelley(utxo)
    assert len(shelley.un_utxo) == 2
    for txin, out in shelley.un_utxo.items():
        key = (bytes(txin.transaction_id), txin.index)
        assert key in by_key and key != (k0.tx_id, k0.index)
        assert out.coin() == by_key[key].lovelace
        assert out.compact_addr() == by_key[key].address


# ---------------------------------------------------------------------------
# seedInitialStakeSnapshots and initialLeiosMaxKeyAge
# ---------------------------------------------------------------------------


def test_initial_leios_max_key_age_rounds_up() -> None:
    """``ceiling (maxKESEvo * slotsPerKESPeriod / epochLength) + 2`` (Snap.hs:137-146)."""
    _, params = _params(LEGACY)
    sg = params.cardano_ledger_transition_config.shelley_genesis
    # 60 * 129600 / 432000 = 18 exactly
    assert initial_leios_max_key_age(sg) == 20
    sg2 = dataclasses.replace(sg, sg_epoch_length=432001)
    assert initial_leios_max_key_age(sg2) == 20  # 17.99.. rounds up to 18
    sg3 = dataclasses.replace(sg, sg_epoch_length=431999)
    assert initial_leios_max_key_age(sg3) == 21


def test_seeding_per_trigger() -> None:
    """Epoch 0: set and go from mark. Epoch 1: set only. Anything else: unchanged."""
    nes = _pinfo(LEGACY).pinfo_init_ledger.ledger_state.current.current_state
    seeded = nes.shelley_ledger_state
    empty = seeded.nes_es.es_snapshots
    base = dataclasses.replace(
        seeded,
        nes_es=dataclasses.replace(
            seeded.nes_es,
            es_snapshots=dataclasses.replace(
                empty, ss_stake_set=_empty_set(empty), ss_stake_go=_empty_go(empty)
            ),
        ),
    )
    mark = base.nes_es.es_snapshots.ss_stake_mark.ms_snap_shot
    e0 = seed_initial_stake_snapshots(0, TriggerHardForkAtEpoch(0), base).nes_es.es_snapshots
    assert e0.ss_stake_set.ss_snap_shot == mark and e0.ss_stake_go.gs_snap_shot == mark
    e1 = seed_initial_stake_snapshots(0, TriggerHardForkAtEpoch(1), base).nes_es.es_snapshots
    assert e1.ss_stake_set.ss_snap_shot == mark
    assert e1.ss_stake_go == base.nes_es.es_snapshots.ss_stake_go
    assert seed_initial_stake_snapshots(0, TriggerHardForkAtEpoch(2), base) is base
    assert seed_initial_stake_snapshots(0, TriggerHardForkAtVersion(10), base) is base


def _empty_set(ss: Any) -> Any:
    from vibe.cardano.ledger.core.state.snapshots import empty_snap_shots

    return empty_snap_shots().ss_stake_set


def _empty_go(ss: Any) -> Any:
    from vibe.cardano.ledger.core.state.snapshots import empty_snap_shots

    return empty_snap_shots().ss_stake_go


# ---------------------------------------------------------------------------
# The legacy compare configuration: Babbage at epoch 0
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def legacy() -> ProtocolInfo:
    return _pinfo(LEGACY)


def test_legacy_babbage_genesis_state(legacy: ProtocolInfo) -> None:
    """Three initial funds and two Byron balances, two pools, two keys; pool stake 1/2 each.

    Mutation check: without ``injectIntoTestState`` the pools, accounts and
    ``nesPd`` are empty and every sigma is 0.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra

    hfs = legacy.pinfo_init_ledger.ledger_state
    assert hfs.era == CardanoEra.BABBAGE
    st = hfs.current.current_state
    nes = st.shelley_ledger_state
    assert st.shelley_ledger_tables.tables_size == 3 + 2
    cs = nes.nes_es.es_l_state.ls_cert_state
    assert len(cs.shelley_cert_p_state.ps_stake_pools) == 2
    accounts = cs.shelley_cert_d_state.ds_accounts
    assert len(dict(accounts.sa_states.items())) == 2
    ptrs = sorted((p.slot_no, p.tx_ix, p.cert_ix) for p in dict(accounts.sa_ptrs.items()))
    assert ptrs == [(0, 0, 0), (0, 0, 1)]
    pd = nes.nes_pd.un_pool_distr
    assert len(pd) == 2
    assert {ips.individual_pool_stake for ips in pd.values()} == {Fraction(1, 2)}
    assert nes.nes_pd.pd_total_active_stake.un_non_zero.un_coin == 2 * 999_500_000_000_000
    cas = nes.nes_es.es_chain_account_state
    byron = 30_000 + 270_000
    funds = 2 * 999_500_000_000_000 + 9_000_000_000_000
    assert cas.cas_reserves.un_coin == 2_010_000_000_000_000 - byron - funds
    ss = nes.nes_es.es_snapshots
    assert ss.ss_stake_go.gs_snap_shot == ss.ss_stake_mark.ms_snap_shot


@pytest.mark.parametrize("config", [PREVIEW, MAINNET], ids=["preview", "mainnet"])
def test_networks_that_start_in_byron_inject_nothing(config: Path) -> None:
    """``hap perEraInjections``: only the current era injects; a Byron start is unchanged."""
    from vibe.cardano.consensus.byron.ledger import ByronLedgerState

    pinfo = _pinfo(config)
    hfs = pinfo.pinfo_init_ledger.ledger_state
    st = hfs.current.current_state
    if config is MAINNET:
        assert isinstance(st, ByronLedgerState)
        assert hfs.era == 0
    else:  # preview: TestAlonzoHardForkAtEpoch 0, translated up to Alonzo
        assert hfs.era == 4


def test_mainnet_has_no_avvm_until_read() -> None:
    """Mainnet's Byron genesis has AVVM balances: the UTxO is built lazily, so start-up works."""
    pinfo = _pinfo(MAINNET)
    utxo = pinfo.pinfo_init_ledger.ledger_state.current.current_state.cvs_utxo
    with pytest.raises(AvvmBalancesNotBuilt):
        len(utxo)


# ---------------------------------------------------------------------------
# Shelley instant stake
# ---------------------------------------------------------------------------


def test_shelley_instant_stake_counts_base_and_pointer_addresses() -> None:
    """``applyUTxOShelleyInstantStake``: base by credential, pointer by ``Ptr``, enterprise none."""
    from types import MappingProxyType

    from vibe.cardano.core_types import TxIn
    from vibe.cardano.ledger.core.credential import Ptr
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.core.tx_out import TxOutEra, mk_tx_out
    from vibe.cardano.ledger.eras.shelley.state import ShelleyInstantStake

    pay, stake = b"\x11" * 28, b"\x22" * 28
    base = bytes([0x00]) + pay + stake
    ptr = bytes([0x40]) + pay + bytes([0x81, 0x00, 0x02, 0x03])  # Ptr 128 2 3
    ent = bytes([0x60]) + pay
    outs = {
        TxIn(bytes([i]) * 32, 0): mk_tx_out(a, c, era=TxOutEra.SHELLEY)
        for i, (a, c) in enumerate([(base, 5), (ptr, 7), (ent, 9), (base, 1)])
    }
    utxo = UTxO(MappingProxyType(outs))
    st = ShelleyInstantStake({}, {}).add_instant_stake(utxo)
    creds = {k: v.un_compact_coin for k, v in st.sis_credential_stake.items()}
    ptrs = {k: v.un_compact_coin for k, v in st.sis_ptr_stake.items()}
    assert list(creds.values()) == [6]
    assert ptrs == {Ptr(128, 2, 3): 7}
    gone = st.delete_instant_stake(utxo)
    assert dict(gone.sis_credential_stake.items()) == {}
    assert dict(gone.sis_ptr_stake.items()) == {}
