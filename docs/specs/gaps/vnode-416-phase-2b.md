# VNODE-416 Phase 2B — SNAP rotation + cred_stakes replay

**Status:** ~~in-progress~~ superseded. The M7.6.9d ChainDB cutover deleted what this page describes: the `cred_stakes` replay (`sync/replay.py`), the node kernel's stake journal (`node/kernel.py`, `consensus/journal.py`) and their tests (`tests/integration/test_replay_synthetic.py`, `tests/perf/bench_replay.py`). Stake, delegation and the snapshot ring are now the LedgerDB's `ExtLedgerState`, rolled back with the ledger states and rebuilt on start by `initialize`. The page is kept as the record of the design.
**Branch:** `m6.10-stake-recompute`
**Sibling docs:** [`docs/specs/gap-analysis.md`](../gap-analysis.md),
[`docs/specs/gaps/block_production.md`](block_production.md)

## What Phase 2B closes

* **Rollback rewinds delegation state and snapshot ring.** A bounded
  journal (`deque[StakeJournalEntry]`, maxlen=k) is appended after
  every successful live-block apply. On rollback,
  `NodeKernel.unwind_journal(n)` symmetrically reverses each entry —
  swapping `consumed_deltas` / `created_deltas` for
  `apply_utxo_deltas`, calling `apply_inverse_cert_delta` for the cert
  delta, and atomically restoring `stake_tvar` to the
  pre-rotation `PoolInfo` map if the entry triggered a SNAP rotation.
* **SnapShots(mark, set, go) ring rotation at the epoch boundary.**
  Replaces the Phase 2A mid-epoch utxo-sum recompute. Internal ordering
  matches Haskell NEWEPOCH: `promote_future_pool_params` →
  `apply_pending_rewards` → `take_mark_snapshot` (in an executor) →
  plausibility check → atomic publish → POOLREAP.
* **Inline UTxO mutation on the producer.** `peer_manager._process_block_inline`
  now decodes the body via `decode_block_body_from_array` when near-tip
  and passes it to `apply_adopted_block` for full UTxO mutation. Bulk
  sync still skips body decode.
* **Self-forged blocks marshal apply onto the asyncio main loop.** The
  forge thread builds a callback, schedules it via
  `loop.call_soon_threadsafe`, AND waits on a `threading.Event` before
  polling the next slot tick. This preserves the single-writer
  invariant and chain-order journal appends.
* **Foreground Tier 1 cred_stakes replay.**
  `vibe.cardano.sync.replay.replay_cred_stakes` walks the immutable DB
  from anchor → tip, accumulates UTxOs into a dict, and calls
  `LedgerDB.bulk_load_from_replay` ONCE at the end. Eliminates the
  O(N²) `pa.concat_tables`-per-block cost during catch-up.
* **PoolInfo TVar widening.** `stake_tvar` now holds
  `dict[bytes, PoolInfo]` (was `dict[bytes, int]`). Inbound header
  validation and forge_loop both consume the same 2-epoch-lagged VRF
  VKs sourced from `_snapshots.set`.
* **Forge interlock.** `NodeKernel.is_forge_ready` returns
  `_replay_complete AND _snapshots_rotated_since_bootstrap >= 2`.
  `forge_loop` polls this before every slot decision.

## Known residual gaps

| Subsystem | Gap | Magnitude | Tracking |
|---|---|---|---|
| Rewards | RUPD block-reward aggregation not implemented — `pending_rewards` only carries observed Conway cert deltas + withdrawals | Cumulative; bounded by Layer 3 ppm tolerance | gap-analysis.md / RUPD |
| Rewards | MIR (treasury / reserves → rewards) not applied | Small on Conway preview (MIR migrated to governance) | gap-analysis.md / MIR |
| POOLREAP | Pool deposit refunds NOT credited to reward accounts on retirement | Tiny on preview | gap-analysis.md / POOLREAP |
| Stake addressing | StakeRefPtr pointer-credential addresses dropped at `extract_stake_credential` | Rare on preview | gap-analysis.md / Pointer |
| Storage atomicity | `LedgerDB.apply_block` is not transactional; a mid-`_bulk_insert` raise leaves Arrow rows orphaned. Journal explicitly does NOT claim to fix this | Pre-existing; affects all block intake paths | gap-analysis.md / LedgerDB |
| Bulk sync | Bulk-sync (block_number < peer_tip - 1000) does NOT mirror UTxO or run apply_block on the inline path; Tier 1 replay rebuilds at startup | Deliberate perf trade-off | this doc |
| `_snapshots.go` | Computed but not yet published to readers (reserved for rewards) | none | this doc |
| n2c GetPoolDistr2 | NOT added to production `local_statequery.py`; no diagnostic encoder exists (the placeholder test was deleted in m7.0.3) | none | N2C system (M7) |
| TICKF lazy thunk | `ssStakeMarkPoolDistr` lazy thunk + TICKF forecast path not implemented; rotation is eager | one-block latency at the boundary | this doc |
| Replay foreground | Replay blocks the main loop for ~30-220 minutes on first boot (estimate from `tests/perf/bench_replay.py`). Operators schedule restarts overnight | Operational, not correctness | this doc |
| Bootstrap interlock | Forge gated for 2 epochs after Mithril bootstrap (~24h preview, ~10 days mainnet) | Explicit cost of correctness over a non-compliant oracle fallback | this doc |
| Pool re-registration | VRF VK rotation is via `psFutureStakePoolParams`. Other pool params (margin, pledge, reward_account) stored verbatim, not validated against per-era rules | Validation gap, not correctness gap | gap-analysis.md / POOL |
| Conway certs | Types 9, 10, 12 (vote-deleg, DRep, etc.) NOT applied. Types 7, 8, 11 ARE applied | Vote deleg doesn't affect PoolDistr but does affect GovernanceState | gap-analysis.md / Governance |
| forge_loop atomically() | Bare `TVar.value` reads outside the boundary slot are justified by wholesale-replace + GIL atomicity invariant | none | this doc |

## Layer 3 conformance bar

No test enforces this bar yet. The Phase 2B placeholder
(`tests/conformance/test_nespd_matches_haskell.py`) was a skip stub and was
deleted in m7.0.3; the ledger-state system owns its replacement, an
oracle-apply test comparing per-pool deltas vs Haskell's `GetPoolDistr2` with
the relaxed tolerance::

    max(1 lovelace, 100 ppm of pool stake)

This accommodates the residuals listed above. Any pool exceeding the
ppm bar opens `VNODE-NESPD-RESIDUAL-{poolid}` for triage.

## Explicit removal: n2c / Ogmios oracle

The Phase 2B design considered (and rejected) a Tier-3 n2c
`GetPoolDistr2` oracle as an emergency bootstrap path. That option is
removed for two independent reasons:

1. Adding `GetPoolDistr2` to `network/local_statequery.py` is
   non-trivial and out of scope for this PR.
2. Forging a block whose validity is not derived from our own
   ledger state violates challenge criterion #9.

A Haskell `GetPoolDistr2` cross-check may only ever be a test-side
oracle, never wired into `stake_tvar` or `forge_loop`. (The earlier
placeholder in `tests/diagnostics/` only exercised an encoder stub and was
deleted in m7.0.3.)

## Test layout

* **Layer 1 (CI merge gate, ~seconds)** —
  `packages/vibe-cardano/tests/consensus/test_snap_rotation.py`,
  `tests/node/test_cred_stakes_rollback.py`,
  `tests/ledger/test_conway_certs.py`,
  `tests/node/test_forge_interlock.py`,
  `tests/node/test_self_forge_apply.py`.
* **Layer 2 (CI merge gate, synthetic)** —
  `tests/integration/test_replay_synthetic.py`.
* **Layers 2-full, 3 and 3.5** — the container-only and diagnostic stubs
  were never wired up and were deleted in m7.0.3; their replacements are
  oracle-apply tests owned by the ledger-state system.
* **Layer 5 (perf gate via PR description)** —
  `tests/perf/bench_replay.py`.
