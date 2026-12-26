# 2026-12-25 — M7.8.15a: the forge's leadership step becomes Haskell's

**Previous entry:** [2026-12-22 — M7 rework, day two](2026-12-22-m7-rework-day-two.md)

Part a of module M7.8.15 (VNODE-579). It closes EPOCH-M4 and CRYPTO-15, closes the `TraceForgeEvent` half of TRACE-1, and does the node-path half of CPH-14 and FORGE-5. Those two stay open until the devnet KES-period run passes.

## What changed

Until now the forge loop did its own leadership step: its own KES key and `kes_update` loop, its own leader check, and its own log lines. Since this part the loop follows Haskell's step:

* `forge` calls `getIsLeaderProof` (`NodeKernel/Forge.hs:377-413`), which calls `checkShouldForge` (`Block/Forging.hs:163-209`, now `vibe.cardano.forge.forging`).
* `checkShouldForge` runs on the Praos `BlockForging` record of `praosSharedBlockForging` (`Shelley/Node/Praos.hs:59-92`, now `vibe.cardano.consensus.shelley.node_praos`).
* That record wraps the `HotKey` ported in M7.3.10.

The flowchart is in [Block Production](../subsystems/block-production.md#leadership-step-m7815a).

```mermaid
sequenceDiagram
  participant L as forge loop (per slot)
  participant C as checkShouldForge
  participant B as Praos BlockForging
  participant H as HotKey
  L->>C: slot, ticked view (nonce, sigma read now)
  C->>B: updateForgeState
  B->>H: evolve (slot div slotsPerKESPeriod)
  H-->>C: Updated KESInfo / UpdateFailed
  C->>C: checkIsLeader (only if Updated)
  C->>B: praosCheckCanForge (only if leader)
  C-->>L: ShouldForge / NotLeader / CannotForge / ForgeStateUpdateError
  L->>B: forgeBlock (header signed by HotKey.sign)
```

Every step logs Haskell's `TraceForgeEvent` text at Haskell's severity, with the `TraceLabelCreds` prefix `With label "Cardano", `. The label is `"Cardano"` because cardano-node wraps every era's forging in `hardForkBlockForging (const "Cardano")` (`Cardano/Node.hs:996`). The part's spec said `Shelley_Conway`, but that is the label of the per-era record, which the node never logs.

## Issues Encountered & Fixed

Every row is a new test that fails on the old loop. The behaviour was measured by running the old `forge_loop` against the same harness.

| Issue | Old behaviour (measured) | Haskell | Fix / test |
|---|---|---|---|
| Forging before the opcert's start period | The opcert starts at KES period 2, but the old loop clamped the period to 0 and forged in slots 101 and 105-116. Haskell's peers reject those headers with `KESBeforeStartOCERT`. | `praosCheckCanForge` gives `PraosCannotForgeKeyNotUsableYet` (`Praos.hs:697-717`) | `TraceNodeCannotForge` and no block; `test_forge_loop_hotkey.py::test_kes_key_not_yet_valid_forges_nothing` |
| Forging past `maxKESEvolutions`, then the thread ends | With 4 slots per KES period, the loop forged at relative periods 0-4 and would go to 63 before returning. Peers reject the headers with `KESAfterEndOCERT` once the period passes `maxKESEvolutions`. | `evolveKey` poisons the key at `kesEndPeriod` (`HotKey.hs:385-418`), and the node keeps running | `TraceForgeStateUpdateError` at Critical and the thread stays alive; `test_past_max_kes_evolutions_traces_and_keeps_running` |
| A pool that leaves the stake distribution keeps forging (EPOCH-M4) | After the switch at slot 105 the loop still forged at 106, 108, 112, 114 and 116-121, through both `stake_tvar` and `stake_distribution`. Peers reject those blocks with `VRFKeyUnknown`. | sigma is `maybe 0 individualPoolStake` (`Praos.hs:551-554`) | sigma is read every slot and is 0 when the pool is absent; `test_a_pool_that_leaves_the_distribution_stops_forging[...]` and `test_forge_leader_oracle.py` (600 oracle answers) |
| Our own forge log texts | `Elected leader for slot`, `Forged block #n at slot`, `orphaned (tip changed)` | `forHuman` texts and severities (`Tracing/Consensus.hs:1560-1761`) | `forge/trace.py`; `test_forge_trace.py` and `test_trace_order_of_a_forged_slot[...]` |
| No `checkShouldForge`, `BlockForging` or `TraceForgeEvent` port | The modules did not exist, and the new tests fail at import | `Block/Forging.hs`, `Shelley/Node/Praos.hs`, `Node/Tracers.hs` | `test_check_should_forge.py`, `test_praos_block_forging.py` (replays Haskell's `hotkey.json`) |

## What is still owed

* The devnet KES-period run, which closes CPH-14 and FORGE-5: Haskell nodes must log no `KESBeforeStartOCERT` or `KESAfterEndOCERT` for vibe headers, and vibe-node must keep running after its key expires. `tests/integration/devnet/test_forge_kes_period_live.py` reads that run's logs.
* The leadership schedule against `cardano-cli query leadership-schedule`, which waits on the PoolDistr port (M7.3.11).
* The rest of `forge`: the ledger-state forker (FORGE-1), the mempool snapshot (MEMP-5), and validating the forged block (FORGE-4). These are later parts of M7.8.15 and M7.8.8.
