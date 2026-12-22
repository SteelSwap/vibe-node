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
| `Block.Forging` | the `BlockForging` record, `ForgeBlockArgs`, `ShouldForge`, `checkShouldForge` | `vibe.cardano.forge.api` (contract) | 8.0b → 8.15 |
| `NodeKernel.Forge` | `BlockContext`, `mkCurrentBlockContext` | `vibe.cardano.forge.api` (contract) | 8.0b → 8.5 |
| `NodeKernel.Forge` | `forge`: one leadership check and forge per slot | `vibe.cardano.node.forge` | 8.15 |
| `Shelley.Ledger.Forge`, `Shelley.Node.Praos` | `forgeShelleyBlock`, `praosBlockForging` | `vibe.cardano.forge.api` (contract), `vibe.cardano.forge.block` | 8.0b → 8.8 |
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

## Test Strategy
The contract is checked field by field against the vendored Haskell records. The implementations are verified against Haskell: block-context table tests transcribed from `Forge.hs` (8.5), byte-identical forged blocks against `forgeShelleyBlock` (8.8), and the leadership schedule against `cardano-cli query leadership-schedule` plus devnet adoption by Haskell nodes (8.15).

## Phase Assignment
**Implementation Phase:** 5; repaired in M7 (lane M7.8b).
