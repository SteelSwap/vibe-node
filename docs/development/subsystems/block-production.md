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
| `NodeKernel.Forge` | `BlockContext`, `mkCurrentBlockContext`, `blockContextFromPrevHeader` | `vibe.cardano.forge.api` (contract), `vibe.cardano.forge.block_context`; called by `vibe.cardano.node.forge_loop.get_block_context` | 8.0b → 8.5a → 8.5b |
| `NodeKernel.Forge` | `forge`: one leadership check and forge per slot | `vibe.cardano.node.forge` | 8.15 |
| `Shelley.Ledger.Forge`, `Shelley.Node.Praos` | `forgeShelleyBlock`, `praosBlockForging`, `praosSharedBlockForging` | `vibe.cardano.forge.api` (contract), `vibe.cardano.forge.block` | 8.0b → 8.8a |
| `Shelley.Node.TPraos` | `shelleySharedBlockForging`, TPraos `mkHeader` | `vibe.cardano.forge.block` (records only) | 8.8a → 8.8b |
| `HardFork.Combinator.Forging`, `Cardano.Node` | `hardForkBlockForging` (`hardForkUpdateForgeState`, `hardForkCheckCanForge`, `hardForkForgeBlock`), `mkBlockForgings`, `blockForgingShelleyBased` | `vibe.cardano.consensus.hardfork.combinator.forging` | 8.8a |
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

## Block forging (M7.8.8a)
A forged block is now the one Haskell's forging code builds (finding FORGE-8, Praos eras). `forge.block.forge_shelley_block` ports `forgeShelleyBlock` (`Shelley/Ledger/Forge.hs:41-86`):

- the body is `mk_alonzo_block_body` over every transaction it is given, in order, at the era's `eraProtVerLow` (the `AlonzoBlockBody` pattern, cardano-ledger `Alonzo/BlockBody/Internal.hs:126-160`). There is no size limit and no selection here; the mempool snapshot the forge takes is already the prefix that fits;
- the header is the Praos `HeaderBody`, signed with the HotKey by `forgePraosFields` (`Shelley/Protocol/Praos.hs:97-120`). Its protocol version is the block config's `shelleyProtocolVersion`, which is the node's `cardanoProtocolVersion`: `ProtVer 11 6` for cardano-node 11.2.4, instead of the old fixed `(11, 0)`;
- the block is `mkShelleyBlock (SL.Block hdr body)`, asserted to pass `verifyBlockIntegrity`, and written to disk with `encodeDiskHfcBlock` (`[era tag, block]`).

The hand-built body (`_build_block_body`), the hand-built header (`_build_header_body`), the hard-coded `82 07 85` prefix, `DEFAULT_PROTOCOL_VERSION` and `DEFAULT_MAX_BLOCK_BODY_SIZE` are deleted, along with the self-referential `test_forge_parity.py`.

The era comes from the hard fork combinator, not a constant. `consensus.hardfork.combinator.forging` ports `hardForkBlockForging` (`HardFork/Combinator/Forging.hs:79-431`) and the Cardano assembly `mkBlockForgings` / `blockForgingShelleyBased` (`Cardano/Node.hs:975-1050`): one record per Shelley credential, labelled `"Cardano"`, over one HotKey shared by the per-era records (`Shelley_Babbage`, `Shelley_Conway`, and TPraos placeholders for Shelley..Alonzo).

```mermaid
flowchart LR
  T["TickedHardForkLedgerState<br/>(era of the ticked ledger)"] --> D{"hardForkForgeBlock"}
  TX["validated txs<br/>(HardForkValidatedGenTx)"] --> R["injectValidatedTxs:<br/>all in the ledger's era, or error"]
  R --> D
  L["OneEraIsLeader"] --> M["mustMatchNS IsLeader"]
  M --> D
  D -- "Byron: no record" --> E1["error: current era lacks block forging"]
  D -- "Shelley..Alonzo" --> E2["NotImplementedError (m7.8.8b)"]
  D -- "Babbage / Conway" --> F["forgeShelleyBlock<br/>(era TopLevelConfig, era ticked state)"]
  F --> B["HardForkBlock era block"]
  B --> W["encodeDiskHfcBlock: [era + 1, block]"]
```

`update_forge_state` evolves the shared HotKey to `slot div slotsPerKESPeriod` (`KESCouldNotEvolve` past the key's end is `ForgeStateUpdateFailed`), and `check_can_forge` is `praosCheckCanForge` (`PraosCannotForgeKeyNotUsableYet` before the opcert's start), both wrapped in their hard fork `NS` values with Haskell's error ordering and texts.

The forge loop is not yet the port of `forge` (M7.8.15). It calls the interim adapter `forge.block.forge_block`, which builds the era's `TopLevelConfig` from the Shelley genesis and `cardanoProtocolVersion` (both from the node's `CardanoProtocolParams`), a HotKey at the loop's KES evolution and a ticked state holding only the tip at `bcPrevPoint`. The era is `forge_loop.forge_era`: the tip's era tag, or the era the epoch-0 triggers reach on an empty chain. The fragment entry it stores is tagged with the forged block's era. See the gap entries "the TPraos eras cannot forge yet", "the interim forge adapter takes the era from the tip" and "`assert (verifyBlockIntegrity ...)` runs" in [the block-production gaps](../../specs/gaps/block_production.md).

Verified offline against Haskell-written blocks:

- **db-synthesizer, 1,125 Conway blocks** (`tests/conformance/vectors/network/n2n-servers/immutable`, two pools, forged by `db-synthesizer` from the vendored test credentials): the hard fork record built from `bulk-creds-k2.json` re-forges every block **byte for byte**. Per block it updates the forge state, passes `check_can_forge` with the block's own VRF certificate (the proof is re-derived from the credential and the genesis nonce), and forges at db-synthesizer's `ProtVer 11 0`. With the node's `ProtVer 11 6` instead, block 0 differs only in the protocol version's minor byte and the KES signature (`packages/vibe-cardano/tests/forge/test_forge_shelley_block_golden.py`);
- **preview, 434 Conway blocks** from the ImmutableDB fixture (the ones whose body the `AlonzoBlockBody` constructor writes; 240 carry transactions): `forge_shelley_block` over each block's own transactions, with a HotKey that checks it is asked to sign exactly the original header body and answers with the original signature, gives the block's exact disk bytes;
- the hard fork dispatch's branches against `Forging.hs` (`packages/vibe-cardano/tests/consensus/test_hfc_forging.py`), and the forge loop's forged headers (`ProtVer 11 6`, Conway tag) in `packages/vibe-cardano/tests/node/test_forge_loop_block_context.py`.

The devnet check, Haskell 11.2.4 nodes adopting vibe-forged Conway blocks with header `ProtVer 11 6`, is M7.8.15's.

## Test Strategy
The contract is checked field by field against the vendored Haskell records. The implementations are verified against Haskell: block-context table tests transcribed from `Forge.hs`, one per branch, plus the 460 Haskell-forged preview Conway blocks of the ImmutableDB fixture chunks 30380-30382 and the `Header_Conway` golden, where forging in each block's slot on its parent gives that block's own block number and previous hash (8.5a, `packages/vibe-cardano/tests/forge/test_block_context.py`); the same 460 blocks replayed one by one into the node's own ChainDB (at `k = 432` and `k = 1`), where before each block the forge loop's context and the header `forge_block` makes from it decode to that block's slot, block number and previous hash, after it the same slot gives its sibling, and an earlier slot gives `TraceBlockFromFuture`; the running forge loop, which forges siblings when the tip is in the forge slot and nothing when the tip is in a later one, and a sibling that wins the tiebreak, which the ChainDB adopts as a depth-1 switch and the loop applies with that rollback (8.5b, `packages/vibe-cardano/tests/node/test_forge_loop_block_context.py`, `packages/vibe-cardano/tests/forge/test_block.py`), byte-identical forged blocks against `forgeShelleyBlock` and the hard fork dispatch (8.8a, above), and the leadership schedule against `cardano-cli query leadership-schedule` plus devnet adoption by Haskell nodes (8.15).

## Phase Assignment
**Implementation Phase:** 5; repaired in M7 (lane M7.8b).
