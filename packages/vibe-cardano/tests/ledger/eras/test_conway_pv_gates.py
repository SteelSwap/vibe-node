"""PV-gate table at protocol versions 9-12 (Conway range plus the next major).

The expected table is transcribed from the Haskell definitions cited in
:mod:`vibe.cardano.ledger.eras.conway.era`; each row names the Haskell
function and line. The live-node check of the PV 11 behaviour is part of the
ledger oracle suites (m7.4.21+).
"""

from __future__ import annotations

import pytest

from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.eras.conway import era

PVS = (9, 10, 11, 12)

TABLE = {
    # name: expected truth values at PV 9, 10, 11, 12
    "hardfork_allegra_aggregated_rewards": (True, True, True, True),  # Shelley/Era.hs:232
    "hardfork_alonzo_allow_mir_transfer": (True, True, True, True),  # Shelley/Era.hs:244
    "hardfork_alonzo_validate_pool_account_address_net_id": (True, True, True, True),  # :251
    "hardfork_babbage_forgo_reward_prefilter": (True, True, True, True),  # Shelley/Era.hs:257
    "hardfork_conway_disallow_duplicated_vrf_keys": (False, False, True, True),  # :262
    "hardfork_conway_bootstrap_phase": (True, False, False, False),  # Conway/Era.hs:257
    "hardfork_conway_disallow_unelected_committee_from_voting": (False, False, True, True),  # :262
    "hardfork_conway_deleg_incorrect_deposits_and_refunds": (False, False, True, True),  # :266
    "babbage_check_disjoint_ref_inputs": (True, True, False, False),  # Babbage Utxo.hs:224-225
    "conway_tx_info_check_ref_inputs_disjoint": (False, False, True, True),  # TxInfo.hs:512
    "ppu_well_formed_checks_n_opt": (False, False, True, True),  # Conway PParams.hs:953
    # Alonzo Utxow.hs:296 (checkScriptIntegrityHash)
    "alonzo_script_integrity_mismatch_reports_expected_bytes": (False, False, True, True),
    "conway_deleg_preserve_incorrect_delegation": (True, False, False, False),  # Deleg.hs:291
    "restrict_pool_metadata_hash": (True, True, True, True),  # Shelley/SoftForks.hs:14
}


@pytest.mark.parametrize("name", sorted(TABLE))
def test_pv_gate_table(name):
    fn = getattr(era, name)
    assert tuple(fn(ProtVer(major, 0)) for major in PVS) == TABLE[name]


def test_every_gate_is_in_the_table():
    gates = {n for n in era.__all__ if callable(getattr(era, n)) and n != "hard_fork_state_update"}
    gates.discard("HardForkStateUpdate")
    assert gates == set(TABLE)


def test_hard_fork_state_update():
    # hardforkTransition (Conway/Rules/HardFork.hs:73-77)
    got = [era.hard_fork_state_update(ProtVer(m, 0)) for m in PVS]
    assert got == [
        era.HardForkStateUpdate.NONE,
        era.HardForkStateUpdate.UPDATE_DREP_DELEGATIONS,
        era.HardForkStateUpdate.POPULATE_VRF_KEY_HASHES,
        era.HardForkStateUpdate.NONE,
    ]
