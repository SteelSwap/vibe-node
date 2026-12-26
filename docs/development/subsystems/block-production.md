# Block Production / Forge

## Overview
Block production when the node is elected slot leader, mirroring Haskell's `Ouroboros.Consensus.NodeKernel.Forge.forge`: once per slot, find the block to build on (`mkCurrentBlockContext`), take a ledger state at that point, tick the chain-dependent state, check leadership, update the forge state (evolve the KES key), take the mempool prefix that fits, forge the block and hand it to ChainDB, which validates and adopts it like any other block.

## Governing Specs
| Spec Source | Key Sections |
|-------------|-------------|
| Consensus + ledger specs combined | See [specs index](../../specs/index.md) |

## Haskell Package Structure
Intersection of ouroboros-consensus (leader check, header creation, the forging loop) and cardano-ledger (block body construction). For cardano-node 11.2.4 (ouroboros-consensus 5.5.0.0):

| Haskell module | Role | vibe module | M7 module |
|---|---|---|---|
| `Block.Forging` | the `BlockForging` record, `ForgeBlockArgs`, `ShouldForge`, `checkShouldForge` | `vibe.cardano.forge.api` (contract), `vibe.cardano.forge.forging` (`checkShouldForge`) | 8.0b → 8.15a |
| `NodeKernel.Forge` | `BlockContext`, `mkCurrentBlockContext`, `blockContextFromPrevHeader` | `vibe.cardano.forge.api` (contract), `vibe.cardano.forge.block_context`; called by `vibe.cardano.node.forge_loop.get_block_context` | 8.0b → 8.5a → 8.5b |
| `NodeKernel.Forge` | `forge`: one leadership check and forge per slot; `getIsLeaderProof` | `vibe.cardano.node.forge` (`getIsLeaderProof`, 8.15a); the rest of `forge` still in `vibe.cardano.node.forge_loop` | 8.15a → 8.15 |
| `Shelley.Node.Praos` | `praosBlockForging`, `praosSharedBlockForging` | `vibe.cardano.consensus.shelley.node_praos` (its `forgeBlock` is the interim `forge/block.forge_block` until 8.8) | 8.15a |
| `Shelley.Ledger.Forge` | `forgeShelleyBlock` | `vibe.cardano.forge.api` (contract), `vibe.cardano.forge.block` | 8.0b → 8.8 |
| `Node.Tracers`, `Tracing.Consensus` | `TraceForgeEvent`, its texts, namespaces and severities | `vibe.cardano.forge.trace` | 8.15a |
| `Protocol.Ledger.HotKey` | KES key evolution and signing | `vibe.cardano.consensus.protocol.hotkey` | 3.10 |
| `NodeKernel` | `NodeKernel` record, `forkBlockForging` (one linked thread per credential) | `vibe.cardano.node.kernel_api` (contract) | 8.0b → 8.18 |

## Contract (M7.8.0b)
The contract copies the Haskell records field by field, in order; `packages/vibe-cardano/tests/mempool/test_contract_haskell_records.py` checks them against the vendored Haskell sources.

| Haskell | Python | Notes |
|---|---|---|
| `BlockForging {forgeLabel, canBeLeader, updateForgeState, checkCanForge, forgeBlock, finalize}` | `BlockForging` Protocol | one per set of credentials; `finalize` forgets the KES key |
| `ForgeStateUpdateInfo` (`ForgeStateUpdated`, `ForgeStateUpdateFailed`, `ForgeStateUpdateSuppressed`) | same constructors | a failed KES evolution skips the slot; the node keeps running |
| `ShouldForge` (`ForgeStateUpdateError`, `CannotForge`, `NotLeader`, `ShouldForge`) | same constructors (sum type `ShouldForgeOutcome`) | |
| `ForgeBlockArgs {fbConfig, fbCurrentBlockNo, fbCurrentSlotNo, fbPerasCert, fbCurrentTickedLedgerState, fbTxs, fbIsLeader}` | `ForgeBlockArgs` | no `fbPerasCert`: Peras is NEW and the Haskell forge always passes `Nothing` |
| `BlockContext {bcBlockNo, bcPrevPoint}`, `mkCurrentBlockContext` | `BlockContext`, `mk_current_block_context` | a tip in the current slot gives a sibling block (same number, same predecessor) |
| `forgeShelleyBlock` | `forge_shelley_block` | body from the validated txs' original bytes |
| `MkBlockForging` | `MkBlockForging` | allocated in the forging thread, finalized when it ends |

```mermaid
sequenceDiagram
  participant BT as BlockchainTime
  participant F as forge (per slot)
  participant CDB as ChainDB
  participant BF as BlockForging
  participant MP as Mempool
  BT->>F: known slot change
  F->>CDB: getCurrentChain -> mkCurrentBlockContext
  F->>CDB: read-only forker at bcPrevPoint
  F->>F: forecast ledger view, tick ChainDepState
  F->>BF: updateForgeState, checkIsLeader, checkCanForge
  F->>MP: getSnapshotFor(slot, ticked) -> snapshotPartition
  F->>BF: forgeBlock(ForgeBlockArgs)
  F->>CDB: addBlockAsync -> blockProcessed
  alt block invalid
    F->>MP: removeTxsEvenIfValid(txids)
  end
```

## Block context (M7.8.5a)
`vibe.cardano.forge.block_context` ports `mkCurrentBlockContext` and `blockContextFromPrevHeader` (`Ouroboros/Consensus/NodeKernel/Forge.hs:184-261` at ouroboros-consensus 88ae3dbc) as pure functions over the current chain's `AnchoredFragment` of headers, which is anchored at the ImmutableDB tip. The contract stubs in `vibe.cardano.forge.api` call them.

```mermaid
flowchart TD
  S["mkCurrentBlockContext slot chain"] --> E{chain empty?}
  E -- "yes, AnchorGenesis" --> G["BlockContext expectedFirstBlockNo GenesisPoint<br/>(Cardano: Byron's BlockNo 0)"]
  E -- "yes, Anchor s h b" --> A{"s < slot?"}
  A -- yes --> AB["BlockContext (b+1) (s,h)"]
  A -- no --> IM["TraceSlotIsImmutable slot (s,h) b"]
  E -- "no, tip hdr" --> C{"slot hdr vs slot"}
  C -- LT --> P["blockContextFromPrevHeader hdr<br/>BlockContext (blockNo+1) (headerPoint hdr)"]
  C -- GT --> F["TraceBlockFromFuture slot (slot hdr)"]
  C -- EQ --> EBB{"headerIsEBB hdr?"}
  EBB -- yes --> P
  EBB -- no --> SIB["sibling: BlockContext (blockNo hdr) (headPoint of chain minus hdr)"]
```

The `Left` results are returned as the trace values; the forge (M7.8.15) traces them and skips the slot. `expectedFirstBlockNo` comes from the block type (`blk`, default the Cardano hard fork header), `headerIsEBB` from the header: `HardForkHeader` delegates to its era header, `ShelleyHeader` is never an EBB, the storage header answers itself, and a Byron-era header raises `ByronBlockNotSupported` (Byron is DEFER-LOW).

## Block context at the call sites (M7.8.5b)
The forge loop (`node/forge_loop.py`) now takes the block number and predecessor of every block it forges from `get_block_context(chain_db, slot)`, the port of `getBlockContext` (`Forge.hs:166-182`): `mk_current_block_context` over the ChainDB's current chain, once per slot, before the leadership check, as `forge` does (`Forge.hs:79-81`). `TraceSlotIsImmutable` and `TraceBlockFromFuture` are logged with Haskell's text at `Error` and the slot is skipped (`exitEarly`). `forge_block` takes the `BlockContext`: the header's block number is `bcBlockNo` (`fbCurrentBlockNo`, `Forge.hs:124`) and its previous hash is `bcPrevPoint`'s hash, null for `GenesisPoint` (`toShelleyPrevHash` of the ledger tip at `bcPrevPoint`, `Shelley/Ledger/Forge.hs:81-86`, `Shelley/Ledger/Block.hs:274-277`). The loop's own `prev_block_number` / `prev_header_hash` bookkeeping is gone, and the forecast bound (`TraceNoLedgerView`) is taken from `bcPrevPoint`'s slot, the tip of the ledger state Haskell forecasts from (`Forge.hs:91-100`), instead of the selected tip's.

So a node elected in the slot of the block at its tip now forges a **sibling** of that block (the same block number, on the same predecessor), where it used to forge a child in its parent's slot, which Haskell's envelope check rejects.

A sibling that wins the Praos tiebreak is a fork switch of depth 1: the ChainDB rolls the old tip back and adopts the sibling, as Haskell's chain selection does when it validates the candidate on a LedgerDB fork rolled back by `getRollback chainDiff` and commits it in `switchTo` (`ChainDB/Impl/ChainSel.hs:903-958, 1303-1309`). The forge loop therefore hands the switch's `rollback_depth` to the deferred `apply_adopted_block`, as the peer path does, so the rolled-back tip's journal entry (its UTxO, certificate and stake deltas) is unwound before the forged block is applied.

`current_chain(chain_db)` adapts the ChainDB the node runs today, whose fragment is a list of entries with no anchor and which keeps the ImmutableDB tip as an entry after a Mithril import or a restart. `mkCurrentBlockContext` reads only the head of the chain and the point before it, so the adapter returns `AF.anchorNewest 1` of the current chain:

```mermaid
flowchart TD
  F["fragment_tvar entries"] --> N{entries?}
  N -- none --> T{"ChainDB tip?"}
  T -- none --> G["Empty AnchorGenesis"]
  T -- yes --> ET["Empty (Anchor tip)"]
  N -- yes --> I{"newest is the ImmutableDB tip?"}
  I -- yes --> EI["Empty (Anchor newest)"]
  I -- no --> TWO{"two or more?"}
  TWO -- yes --> AN["Anchor second newest :> newest"]
  TWO -- no --> PR{"predecessor of the one entry"}
  PR -- "zero hash" --> PG["AnchorGenesis :> entry"]
  PR -- "ImmutableDB tip" --> PI["Anchor ImmutableDB tip :> entry"]
  PR -- "VolatileDB block" --> PV["Anchor that block :> entry"]
  PR -- "not stored" --> PX["Empty (Anchor entry): no block in its slot"]
```

The last case cannot happen on a consistent ChainDB; the adapter then refuses to forge in the entry's slot rather than guess the predecessor's slot. The adapter goes away once the ChainDB rework (M7.2) gives `get_current_chain` its Haskell type (`AnchoredFragment` of headers, `storage/chain_db/api.py`). The devnet same-slot check (no `UnexpectedBlockNo` or `UnexpectedSlotNo` in the Haskell logs across same-slot battles) is M7.8.15's.

## Leadership step (M7.8.15a)
The per-slot leadership step follows `forge` → `getIsLeaderProof` → `checkShouldForge` (`NodeKernel/Forge.hs:72-149, 377-413`; `Block/Forging.hs:163-209`) with the Praos `BlockForging` of `praosSharedBlockForging` (`Shelley/Node/Praos.hs:59-92`). At start-up the loop builds the `HotKey` with `instantiatePraosCredentials maxKESEvo` (`maxKESEvo` is the Shelley genesis `maxKESEvolutions`, now `NodeConfig.max_kes_evolutions`) and the record around it, as `blockForgingShelleyBased` does (`Cardano/Node.hs:1009-1040`). Every slot then traces Haskell's `TraceForgeEvent`s in Haskell's order and exits early where Haskell does:

```mermaid
flowchart TD
  S["TraceStartLeadershipCheck"] --> BC{"getBlockContext"}
  BC -- "Left" --> X1["TraceSlotIsImmutable / TraceBlockFromFuture: exit"]
  BC -- "Right" --> T1["TraceBlockContext"]
  T1 --> F1["no forker at bcPrevPoint (FORGE-1): no TraceNoLedgerState / TraceLedgerState"]:::interim
  F1 --> LV{"getLedgerView: slot below maxFor?"}
  LV -- no --> X2["TraceNoLedgerView: exit"]
  LV -- yes --> T2["TraceLedgerView"]
  T2 --> G["FORGE-6 gates 3, 4 (epoch boundary)"]:::interim
  G --> TK["InterimTickedLeaderView: epoch nonce, our sigma read now (0 if absent)"]:::interim
  TK --> U{"updateForgeState: HotKey.evolve (slot div slotsPerKESPeriod)"}
  U -- "UpdateFailed" --> X3["TraceForgeStateUpdateError: exit, loop keeps running"]
  U -- "Updated info" --> L{"checkIsLeader"}
  L -- "Nothing" --> X4["TraceNodeNotLeader: exit"]
  L -- "Just proof" --> C{"praosCheckCanForge"}
  C -- "Left reason" --> X5["TraceNodeCannotForge: exit"]
  C -- "Right" --> T3["TraceNodeIsLeader"]
  T3 --> FB["forgeBlock: interim forge_block, signed through the HotKey"]:::interim
  FB --> T4["TraceForgedBlock"]
  T4 --> A{"add_block_inline (unvalidated, FORGE-4)"}
  A -- "not adopted" --> X6["TraceDidntAdoptBlock"]
  A -- "adopted" --> T5["TraceAdoptedBlock"]
  classDef interim stroke-dasharray: 5 5
```

Dashed boxes are interim. FORGE-6 gate 1 (the initial peer-sync wait) still runs once before the first slot. `block_forging.finalize()` runs once when the thread ends (`forkLinkedWatcherAllocate ... finalize`, `NodeKernel.hs:539-570`).

What this changes on the node path:

* **Before the opcert's start period** the loop traces `TraceNodeCannotForge` (`PraosCannotForgeKeyNotUsableYet`) and forges nothing. It used to clamp the KES period to 0 and forge headers Haskell rejects with `KESBeforeStartOCERT`.
* **At `kesEndPeriod = start + maxKESEvolutions`** the HotKey is poisoned: the first slot traces `TraceForgeStateUpdateError` (`KESCouldNotEvolve`), every later one `KESKeyAlreadyPoisoned`, at Critical, and the loop keeps running. It used to evolve to relative period 63, forging headers Haskell rejects with `KESAfterEndOCERT` at 62 and 63, and then end the forge thread with one log line.
* **Sigma is read afresh every slot** and is 0 for a pool absent from the distribution (EPOCH-M4). It used to keep its last value, so a retired pool kept forging headers Haskell rejects with `VRFKeyUnknown`.
* **The header is signed through the HotKey** (`HotKey.getOCert`, `HotKey.sign`, as `forgePraosFields` does); the loop no longer keeps its own KES key.
* **Logs** are Haskell's `TraceForgeEvent` texts, labelled `With label "Cardano", ` (`TraceLabelCreds`), with the namespace, slot and label in the record; see the gap entry "Forging — `TraceForgeEvent` is logged through stdlib logging". `NodeKernel.is_forge_ready`, which nothing called, is deleted.

The first slot evolves the key from evolution 0 to the current one: 61 evolutions took 23 ms on the local machine.

## Test Strategy
The contract is checked field by field against the vendored Haskell records. The implementations are verified against Haskell: block-context table tests transcribed from `Forge.hs`, one per branch, plus the 460 Haskell-forged preview Conway blocks of the ImmutableDB fixture chunks 30380-30382 and the `Header_Conway` golden, where forging in each block's slot on its parent gives that block's own block number and previous hash (8.5a, `packages/vibe-cardano/tests/forge/test_block_context.py`); the same 460 blocks replayed one by one into the node's own ChainDB (at `k = 432` and `k = 1`), where before each block the forge loop's context and the header `forge_block` makes from it decode to that block's slot, block number and previous hash, after it the same slot gives its sibling, and an earlier slot gives `TraceBlockFromFuture`; the running forge loop, which forges siblings when the tip is in the forge slot and nothing when the tip is in a later one, and a sibling that wins the tiebreak, which the ChainDB adopts as a depth-1 switch and the loop applies with that rollback (8.5b, `packages/vibe-cardano/tests/node/test_forge_loop_block_context.py`, `packages/vibe-cardano/tests/forge/test_block.py`), byte-identical forged blocks against `forgeShelleyBlock` (8.8), and the leadership schedule against `cardano-cli query leadership-schedule` plus devnet adoption by Haskell nodes (8.15). The leadership step (8.15a) is checked against Haskell's own `HotKey` answers (`tests/conformance/vectors/consensus/hotkey/hotkey.json`, replayed through the Praos `BlockForging` and through `checkShouldForge`, `packages/vibe-cardano/tests/consensus/test_praos_block_forging.py`), against the 600 `checkIsLeader` oracle answers fed through the interim sigma and leader check (`packages/vibe-cardano/tests/node/test_forge_leader_oracle.py`), with one table test per branch of `checkShouldForge` (`packages/vibe-cardano/tests/forge/test_check_should_forge.py`), the transcribed `TraceForgeEvent` texts (`packages/vibe-cardano/tests/forge/test_forge_trace.py`), and the running loop: no block before the opcert's start, none after `maxKESEvolutions` and the thread still alive, headers that verify at the HotKey's evolution, an absent pool never elected at `f < 1` and always at `f = 1`, and Haskell's trace order (`packages/vibe-cardano/tests/node/test_forge_loop_hotkey.py`). The devnet KES-period run (CPH-14, FORGE-5) is still owed.

## Phase Assignment
**Implementation Phase:** 5; repaired in M7 (lane M7.8b).
