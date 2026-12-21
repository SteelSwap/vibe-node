"""Try to introspect the actual ChainDB TVar via /tmp socket if available.
   Falls back to reading the immutable DB tip + cache state."""
from __future__ import annotations
import json
from pathlib import Path
from vibe.cardano.storage.immutable import ImmutableDB

cache = json.loads(Path("/data/praos_state.cache.json").read_text())
db = ImmutableDB("/data/immutable", epoch_size=86400)

print(f"immutable tip_slot = {db._tip_slot}")
print(f"cache current_epoch = {cache['current_epoch']}")
print(f"freeze_boundary = 114272640")
print(f"persisted candidate = {cache['candidate_nonce']}")
print(f"persisted evolving = {cache['evolving_nonce']}")
print()

# Definitive answer: was the candidate frozen DURING epoch 1322 by a block
# at slot >= 114272640? If yes, then the volatile tip crossed freeze and
# we're seeing the persisted-frozen candidate. If immutable tip < freeze
# but candidate is frozen, then SOMETHING ELSE froze it (bug).
print("HYPOTHESIS CHECK:")
print(f"  immutable tip ({db._tip_slot}) past freeze (114272640)? {db._tip_slot >= 114272640}")
print(f"  If TRUE -> candidate freeze is legitimate (rule correct);")
print(f"            divergence is in the EVOLVING trajectory leading up to freeze.")
print(f"  If FALSE but candidate != evolving -> freeze fired EARLY (bug).")
