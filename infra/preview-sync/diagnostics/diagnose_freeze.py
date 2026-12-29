"""Directly test reupdate_praos_state freeze logic with a pre-M7.6.9d nonce cache.

Usage: python - <cache file> < diagnose_freeze.py (the node writes no such
file since M7.6.9d; the nonces live in the LedgerDB's ledger state).
"""
from __future__ import annotations
import json
import sys
from pathlib import Path

from vibe.cardano.consensus.praos_state import (
    NEUTRAL,
    PraosState,
    reupdate_praos_state,
    _stability_window,
)

cache = json.loads(Path(sys.argv[1]).read_text())
state = PraosState(
    epoch_nonce=bytes.fromhex(cache["epoch_nonce"]),
    evolving_nonce=bytes.fromhex(cache["evolving_nonce"]),
    candidate_nonce=bytes.fromhex(cache["candidate_nonce"]),
    lab_nonce=bytes.fromhex(cache["lab_nonce"]),
    last_epoch_block_nonce=bytes.fromhex(cache["last_epoch_block_nonce"]),
    current_epoch=cache["current_epoch"],
    epoch_length=cache["epoch_length"],
    security_param=cache["security_param"],
    active_slot_coeff=cache["active_slot_coeff"],
    randomness_stabilisation_window=cache["randomness_stabilisation_window"],
)

print(f"current_epoch={state.current_epoch}")
print(f"epoch_length={state.epoch_length}")
print(f"rsw={state.randomness_stabilisation_window}")
window = _stability_window(state.security_param, state.active_slot_coeff,
                           explicit=state.randomness_stabilisation_window)
print(f"computed window={window}")
first_next = (state.current_epoch + 1) * state.epoch_length
print(f"first_slot_next={first_next}")
freeze_slot = first_next - window
print(f"freeze_slot={freeze_slot}  (any slot >= this freezes candidate)")

# Test with a slot well before freeze:
test_slot = 114268000  # well before freeze
test_vrf = b"\xab" * 64
test_block_hash = b"\xcd" * 32
test_prev_hash = b"\xef" * 32

new_state = reupdate_praos_state(
    state=state, slot=test_slot, block_hash=test_block_hash,
    prev_hash=test_prev_hash, vrf_output=test_vrf,
)

print()
print(f"=== TEST: slot={test_slot} (slot+window={test_slot+window}, first_next={first_next}) ===")
print(f"in_window (cand should update)? {test_slot + window < first_next}")
print(f"before: evolving = {state.evolving_nonce.hex()[:16]}..")
print(f"before: candidate= {state.candidate_nonce.hex()[:16]}..")
print(f"after : evolving = {new_state.evolving_nonce.hex()[:16]}..")
print(f"after : candidate= {new_state.candidate_nonce.hex()[:16]}..")
print(f"candidate changed? {new_state.candidate_nonce != state.candidate_nonce}")
print(f"candidate == new evolving? {new_state.candidate_nonce == new_state.evolving_nonce}")

# Test with a slot AT freeze boundary:
test_slot2 = 114272640
new_state2 = reupdate_praos_state(
    state=state, slot=test_slot2, block_hash=test_block_hash,
    prev_hash=test_prev_hash, vrf_output=test_vrf,
)
print()
print(f"=== TEST: slot={test_slot2} (AT freeze boundary) ===")
print(f"in_window? {test_slot2 + window < first_next}")
print(f"candidate changed? {new_state2.candidate_nonce != state.candidate_nonce}")
