"""Inspect a pre-M7.6.9d nonce cache file to see the runtime state it recorded.

Usage: python - <cache file> < diagnose_live.py (the node writes no such file
since M7.6.9d; the nonces live in the LedgerDB's ledger state).
"""
from __future__ import annotations
import json, sys, time
from pathlib import Path

cache = json.loads(Path(sys.argv[1]).read_text())
print(f"Persisted cache last write tip-side:")
print(f"  current_epoch={cache['current_epoch']}")
print(f"  evolving = {cache['evolving_nonce']}")
print(f"  candidate= {cache['candidate_nonce']}")
print(f"  lab      = {cache['lab_nonce']}")
print(f"  ev==cand? {cache['evolving_nonce'] == cache['candidate_nonce']}")
print(f"  freeze boundary slot = {(cache['current_epoch']+1)*cache['epoch_length'] - cache['randomness_stabilisation_window']}")
print()

# Walk back: candidate=1491a979a3... matches what we see. When was it set?
# If reupdate fired for a block at slot S and computed candidate=evolving,
# then candidate would be evolving. But it isn't matching. So either:
#  - reupdate fired with FROZEN branch (slot+window >= first_next)
#  - OR persisted state is just stale (last extend was past freeze, no
#    fresh extend since)
#
# Tip from logs is 114280413 (past freeze) BUT cache last write
# corresponds to immutable tip 114269053 (before freeze).
# WAIT -- the cache is written from _ledger_seq.tip_state() in chaindb.
# So if chaindb's tip is at slot 114280413, the persisted state IS
# the post-114280413-apply state. And 114280413 > freeze boundary,
# so candidate IS frozen. Q.E.D.

print("KEY ARITHMETIC:")
for slot in (114269053, 114272639, 114272640, 114280413):
    rsw = cache['randomness_stabilisation_window']
    first_next = (cache['current_epoch']+1)*cache['epoch_length']
    print(f"  slot={slot} slot+rsw={slot+rsw} first_next={first_next} "
          f"inside_window={slot+rsw<first_next}")
