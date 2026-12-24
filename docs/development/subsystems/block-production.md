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
| `NodeKernel.Forge` | `BlockContext`, `mkCurrentBlockContext`, `blockContextFromPrevHeader` | `vibe.cardano.forge.api` (contract), `vibe.cardano.forge.block_context` | 8.0b → 8.5a (call sites: 8.5) |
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

The forge still numbers blocks with its own bookkeeping (`forge/block.py`, `node/forge_loop.py`); swapping those call sites to `mk_current_block_context` is the rest of M7.8.5, and the devnet same-slot check (no `UnexpectedBlockNo` in the Haskell logs) is M7.8.15's.

## Test Strategy
The contract is checked field by field against the vendored Haskell records. The implementations are verified against Haskell: block-context table tests transcribed from `Forge.hs`, one per branch, plus the 460 Haskell-forged preview Conway blocks of the ImmutableDB fixture chunks 30380-30382 and the `Header_Conway` golden, where forging in each block's slot on its parent gives that block's own block number and previous hash (8.5a, `packages/vibe-cardano/tests/forge/test_block_context.py`), byte-identical forged blocks against `forgeShelleyBlock` (8.8), and the leadership schedule against `cardano-cli query leadership-schedule` plus devnet adoption by Haskell nodes (8.15).

## Phase Assignment
**Implementation Phase:** 5; repaired in M7 (lane M7.8b).
