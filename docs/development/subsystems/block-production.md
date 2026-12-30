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
| `Shelley.Ledger.Forge` | `forgeShelleyBlock` | `vibe.cardano.forge.api` (contract), `vibe.cardano.forge.block` | 8.0b → 8.8a |
| `Shelley.Node.Praos` | `praosBlockForging`, `praosSharedBlockForging` | `vibe.cardano.forge.block` (the per-era records the hard fork record holds, 8.8a); `vibe.cardano.consensus.shelley.node_praos` (the record the forge loop drives, whose `forgeBlock` is the interim adapter `forge.block.forge_block`, 8.15a) | 8.8a, 8.15a |
| `Shelley.Node.TPraos`, `Shelley.Protocol.TPraos` | `shelleyBlockForging`, `shelleySharedBlockForging`, TPraos `mkHeader` | `vibe.cardano.forge.block` | 8.8a → 8.8b |
| `Protocol.TPraos` | `TPraosParams`, `mkTPraosParams`, `TPraosConfig`, `TPraosIsLeader`, `forgeTPraosFields`, `TPraosCannotForge`, `tpraosCheckCanForge`, `Ticked TPraosState`, `checkIsLeader`, `meetsLeaderThreshold` (the tick and the state updates are 3.18's) | `vibe.cardano.consensus.protocol.tpraos` | 8.8b |
| `Rules.Overlay` (cardano-protocol-tpraos) | `OBftSlot`, `classifyOverlaySlot`, `lookupInOverlaySchedule` (the OVERLAY transition is 3.18's) | `vibe.cardano.protocol.tpraos.overlay` | 8.8b |
| `HardFork.Combinator.Forging`, `Cardano.Node` | `hardForkBlockForging` (`hardForkUpdateForgeState`, `hardForkCheckCanForge`, `hardForkForgeBlock`), `mkBlockForgings`, `blockForgingShelleyBased` | `vibe.cardano.consensus.hardfork.combinator.forging` | 8.8a |
| `Node.Tracers`, `Tracing.Consensus` | `TraceForgeEvent`, its texts, namespaces and severities | `vibe.cardano.forge.trace` | 8.15a |
| `Protocol.Ledger.HotKey` | KES key evolution and signing | `vibe.cardano.consensus.protocol.hotkey` | 3.10 |
| `NodeKernel` | `NodeKernel` record, `forkBlockForging` (one linked thread per credential) | `vibe.cardano.node.kernel_api` (contract) | 8.0b → 8.18 (8.18a: oracle files removed, RUN-14) |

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

The era comes from the hard fork combinator, not a constant. `consensus.hardfork.combinator.forging` ports `hardForkBlockForging` (`HardFork/Combinator/Forging.hs:79-431`) and the Cardano assembly `mkBlockForgings` / `blockForgingShelleyBased` (`Cardano/Node.hs:975-1050`): one record per Shelley credential, labelled `"Cardano"`, over one HotKey shared by the per-era records (`Shelley_Babbage`, `Shelley_Conway`, and the TPraos records for Shelley..Alonzo, which forge since M7.8.8b).

```mermaid
flowchart LR
  T["TickedHardForkLedgerState<br/>(era of the ticked ledger)"] --> D{"hardForkForgeBlock"}
  TX["validated txs<br/>(HardForkValidatedGenTx)"] --> R["injectValidatedTxs:<br/>all in the ledger's era, or error"]
  R --> D
  L["OneEraIsLeader"] --> M["mustMatchNS IsLeader"]
  M --> D
  D -- "Byron: no record" --> E1["error: current era lacks block forging"]
  D -- "Shelley..Alonzo" --> F2["forgeShelleyBlock, TPraos mkHeader<br/>(TPraosConfig, M7.8.8b)"]
  D -- "Babbage / Conway" --> F["forgeShelleyBlock, Praos mkHeader<br/>(era TopLevelConfig, era ticked state)"]
  F2 --> B
  F --> B["HardForkBlock era block"]
  B --> W["encodeDiskHfcBlock: [era + 1, block]"]
```

`update_forge_state` evolves the shared HotKey to `slot div slotsPerKESPeriod` (`KESCouldNotEvolve` past the key's end is `ForgeStateUpdateFailed`), and `check_can_forge` is `praosCheckCanForge` (`PraosCannotForgeKeyNotUsableYet` before the opcert's start), both wrapped in their hard fork `NS` values with Haskell's error ordering and texts.

`injectValidatedTxs` (`Forging.hs:341-366`) runs `rematchValidatedTxs` (M7.8.9c, `inject_txs.rematch_validated_txs`) over the mempool snapshot's validated transactions. Those were just revalidated against the very state the block is forged on, so anything but "all in the ledger's era" is Haskell's `error` and no block: a transaction that cannot be translated (any across the Byron boundary, or one whose bytes do not decode in the ledger's era) is `UNTRANSLATABLE_IMPOSSIBLE`, a batch that decodes again in the ledger's era is `APPLY_TXS_IMPOSSIBLE`, and a mixed batch is `rematchValidatedTxs`'s own error. Between Shelley-based eras the re-decode uses the real `GenTx` codecs; across Byron nothing is decoded. See the gap entry "the forge's validated transactions".

The forge loop is not yet the port of `forge` (M7.8.15). Once the leadership step below says `ShouldForge`, its record's `forgeBlock` calls the interim adapter `forge.block.forge_block`, which builds the era's `TopLevelConfig` from the Shelley genesis and `cardanoProtocolVersion` (both from the node's `CardanoProtocolParams`) and a ticked state holding only the tip at `bcPrevPoint`, and signs through the HotKey that `updateForgeState` evolved (M7.8.15a). The era is `forge_loop.forge_era`, carried in the loop's interim ticked ledger state: the tip's era tag, or the era the epoch-0 triggers reach on an empty chain. The fragment entry it stores is tagged with the forged block's era. See the gap entries "the TPraos eras forge as Haskell does, but the TPraos leader check is not wired into the hard fork yet", "the interim forge adapter takes the era from the tip" and "`assert (verifyBlockIntegrity ...)` runs" in [the block-production gaps](../../specs/gaps/block_production.md).

Verified offline against Haskell-written blocks:

- **db-synthesizer, 1,125 Conway blocks** (`tests/conformance/vectors/network/n2n-servers/immutable`, two pools, forged by `db-synthesizer` from the vendored test credentials): the hard fork record built from `bulk-creds-k2.json` re-forges every block **byte for byte**. Per block it updates the forge state, passes `check_can_forge` with the block's own VRF certificate (the proof is re-derived from the credential and the genesis nonce), and forges at db-synthesizer's `ProtVer 11 0`. With the node's `ProtVer 11 6` instead, block 0 differs only in the protocol version's minor byte and the KES signature (`packages/vibe-cardano/tests/forge/test_forge_shelley_block_golden.py`);
- **preview, 434 Conway blocks** from the ImmutableDB fixture (the ones whose body the `AlonzoBlockBody` constructor writes; 240 carry transactions): `forge_shelley_block` over each block's own transactions, with a HotKey that checks it is asked to sign exactly the original header body and answers with the original signature, gives the block's exact disk bytes;
- the hard fork dispatch's branches against `Forging.hs` (`packages/vibe-cardano/tests/consensus/test_hfc_forging.py`), and the forge loop's forged headers (`ProtVer 11 6`, Conway tag) in `packages/vibe-cardano/tests/node/test_forge_loop_block_context.py`.

The devnet check, Haskell 11.2.4 nodes adopting vibe-forged Conway blocks with header `ProtVer 11 6`, is M7.8.15's.

## TPraos-era forging (M7.8.8b)
The Shelley, Allegra, Mary and Alonzo records forge too (FORGE-8, TPraos eras). `forge_shelley_block` is one function for every Shelley-based era, as Haskell's is; the era picks two things:

| Era | Body (`mkBasicBlockBody & txSeqBlockBodyL .~ txs`) | Header (`mkHeader`) | `configSlotsPerKESPeriod` |
|---|---|---|---|
| Shelley, Allegra, Mary | `ShelleyBlockBody` pattern, 3 segments (`mk_shelley_block_body`, cardano-ledger `Shelley/BlockBody/Internal.hs:170-202`) | TPraos: `forgeTPraosFields` signs the 15-field `BHBody`, the `BHeader` pattern memoizes it (`Shelley/Protocol/TPraos.hs:99-125`) | `tpraosSlotsPerKESPeriod` (`TPraos.hs:80`) |
| Alonzo | `AlonzoBlockBody` pattern, 4 segments (`mk_alonzo_block_body`) | TPraos | `tpraosSlotsPerKESPeriod` |
| Babbage, Conway | `AlonzoBlockBody` pattern | Praos: `forgePraosFields`, `Header` (`Shelley/Protocol/Praos.hs:97-120`) | `praosSlotsPerKESPeriod` |

`vibe.cardano.consensus.protocol.tpraos` is the forging half of `Ouroboros.Consensus.Protocol.TPraos`: `TPraosParams` and `mk_tpraos_params` (`mkTPraosParams`, one value shared by the four eras, `Cardano/Node.hs:618-623`), `TPraosConfig` (the hard fork's `complete_consensus_config` builds it from the params and its `EpochInfo`, `ShelleyHFC.hs:265-270`), `TPraosIsLeader` (the nonce and leader certificates, and the genesis delegate's VRF key hash in the overlay schedule), `forge_tpraos_fields` and `tpraos_check_can_forge`. A TPraos record's `check_can_forge` runs Haskell's two guards in order: the key's start KES period after the wall-clock period (`TPraosCannotForgeKeyNotUsableYet`), then, in the overlay schedule, a delegate VRF key hash other than `forgingVRFHash`, the hash of the record's own VRF key (`TPraosCannotForgeWrongVRF`, `Shelley/Node/TPraos.hs:118-137`).

```mermaid
flowchart LR
  IL["TPraosIsLeader<br/>eta, leader, genVRFHash?"] --> FT["forgeTPraosFields<br/>issuer vk, VRF vk, eta, leader, opcert"]
  HK["HotKey (shared)"] --> FT
  BODY["era body:<br/>ShelleyBlockBody / AlonzoBlockBody"] --> BH["BHBody<br/>block no, slot, prev hash,<br/>bsize, bhash, ProtVer"]
  FT --> BH
  BH --> SIG["HotKey.sign<br/>(serialize' pvMajor body)"]
  SIG --> HDR["BHeader pattern<br/>(memoized at pvMajor)"]
  HDR --> BLK["mkShelleyBlock + assert verifyBlockIntegrity"]
```

Verified offline against Haskell's bytes:

- **the consensus golden TPraos blocks** (`golden/cardano/disk/Block_{Shelley,Allegra,Mary,Alonzo}` in ouroboros-consensus-cardano): their keys are the ledger examples' seeded keys (`Test/Cardano/Protocol/TPraos/Examples.hs`). From the seeds alone, `forge_tpraos_fields` with a real HotKey gives each golden header byte for byte, KES signature and both VRF certificates included, and the era's body constructor gives each golden body. `forge_shelley_block` over the golden's transaction gives the golden disk block except the header's body size, a placeholder (2345) in the example, which the forge writes as the body's actual size;
- **preview, 432 Alonzo blocks** from the ImmutableDB fixture chunks 00000 and 00001 (headers at `ProtVer 6 0` and `7 2`): all re-forged from their own transactions byte for byte, with the HotKey stand-in that checks the signed bytes;
- `tpraosCheckCanForge`'s guards and their order, and every TPraos era through the hard fork dispatch (`packages/vibe-cardano/tests/forge/test_forge_tpraos_golden.py`, `tests/forge/test_block.py`, `tests/consensus/test_hfc_forging.py`).

The TPraos leader check is ported as a library function, `tpraos_check_is_leader` (`checkIsLeader`, `Protocol/TPraos.hs:318-370`). It asks the overlay schedule (`lookupInOverlaySchedule` from the epoch's first slot, `firstSlotOfEpochOfSlot`; exact rationals; the genesis key by `Set.elemAt` over the sorted keys) and evaluates the VRF certificates on `mkSeed seedEta slot eta0` and `mkSeed seedL slot eta0` only where Haskell's lazy `rho` and `y` are forced: `y` in a Praos slot, `rho` only for a leader, neither in a non-active slot or another delegate's. A Praos slot leads when `meetsLeaderThreshold` holds for the raw 64-byte leader output. In an overlay slot only the genesis delegate whose key hash is our cold key's leads, with the delegate's registered VRF key hash and no leader-value check; a non-active slot leads nobody.

```mermaid
flowchart TD
  S["slot, eta0 = ticknStateEpochNonce<br/>firstSlot = firstSlotOfEpochOfSlot slot"] --> O{"lookupInOverlaySchedule<br/>firstSlot gkeys d f slot"}
  O -- "Nothing (Praos slot)" --> T{"meetsLeaderThreshold y<br/>(y = evalCertified (mkSeed seedL slot eta0))"}
  T -- "yes" --> L1["TPraosIsLeader rho y Nothing<br/>(rho = evalCertified (mkSeed seedEta slot eta0))"]
  T -- "no" --> N["Nothing"]
  O -- "Just NonActiveSlot" --> N
  O -- "Just (ActiveSlot gk)" --> G{"genDelegs gk = our cold key hash?"}
  G -- "yes" --> L2["TPraosIsLeader rho y (Just genVRFHash)"]
  G -- "no" --> N
```

Tests: the overlay tables worked from Haskell's formulas (d in 0, 1/2, 1 and 11/20, where a float `d` would pick another slot), the `ceiling (d * epochLength)` overlay count, the 600 seeded rows of the 11.2.4 Praos leader oracle reused as `d = 0` TPraos slots (their `mkInputVRF` hash XOR-anchors `mkSeed`; no Haskell TPraos or overlay oracle vector exists), the overlay delegate cases in epochs 1 and 3 (epoch 1's first slot, 100, is not a multiple of the overlay period 60, so the epoch-relative offset matters), and a `checkIsLeader` proof forged into a header in each TPraos era whose two certificates verify against their seeds (`tests/consensus/protocol/test_tpraos_check_is_leader.py`, `tests/forge/test_forge_tpraos_golden.py`).

Not in this module: what feeds the leader check in a running node (the TPraos `tickChainDepState` and the `TPraosLedgerView` forecast, so the hard fork's TPraos `tick` and `check` still raise), the hard fork `check`'s dispatch of a TPraos era to `tpraos_check_is_leader`, the replacement of `protocol._complete_consensus_config` (which raises for TPraos as the guard for those steps) by `basics.complete_consensus_config`, and the TPraos configs of `protocol_info_cardano` are TPraos validation, M7.3.18 (DEFER-LOW). Until then nothing in the running node makes a `TPraosIsLeader`: in a TPraos era the forge loop's ledger view and tick raise `NotImplementedError` before any leader check, and it logs "No leadership check at slot N (not ported)" and skips the slot. The interim adapter `forge_block`'s refusal of a non-`TPraosIsLeader` proof in a TPraos era is a guard for direct callers; the loop never reaches it. No target network is in a TPraos era, and preview forging stays off.

## Leadership step (M7.8.15a)
The per-slot leadership step follows `forge` → `getIsLeaderProof` → `checkShouldForge` (`NodeKernel/Forge.hs:72-149, 377-413`; `Block/Forging.hs:163-209`) with the Praos `BlockForging` of `praosSharedBlockForging` (`Shelley/Node/Praos.hs:59-92`). At start-up the loop builds the `HotKey` with `instantiatePraosCredentials maxKESEvo` (`maxKESEvo` is the Shelley genesis `maxKESEvolutions`, now `NodeConfig.max_kes_evolutions`) and the record around it, as `blockForgingShelleyBased` does (`Cardano/Node.hs:1009-1040`). Every slot then traces Haskell's `TraceForgeEvent`s in Haskell's order and exits early where Haskell does:

```mermaid
flowchart TD
  S["TraceStartLeadershipCheck"] --> BC{"getBlockContext"}
  BC -- "Left" --> X1["TraceSlotIsImmutable / TraceBlockFromFuture: exit"]
  BC -- "Right" --> T1["TraceBlockContext"]
  T1 --> F1["no forker at bcPrevPoint (FORGE-1): no TraceNoLedgerState / TraceLedgerState"]:::interim
  F1 --> LV{"getLedgerView: slot below maxFor, and NodeKernel.ledger_view(slot) (M7.3.11b)?"}
  LV -- no --> X2["TraceNoLedgerView: exit"]
  LV -- yes --> T2["TraceLedgerView"]
  T2 --> G["FORGE-6 gates 3, 4 (epoch boundary)"]:::interim
  G --> TK["InterimTickedLeaderView: the epoch nonce (interim) and the slot's ledger view"]:::interim
  TK --> U{"updateForgeState: HotKey.evolve (slot div slotsPerKESPeriod)"}
  U -- "UpdateFailed" --> X3["TraceForgeStateUpdateError: exit, loop keeps running"]
  U -- "Updated info" --> L{"checkIsLeader"}
  L -- "Nothing" --> X4["TraceNodeNotLeader: exit"]
  L -- "Just proof" --> C{"praosCheckCanForge"}
  C -- "Left reason" --> X5["TraceNodeCannotForge: exit"]
  C -- "Right" --> T3["TraceNodeIsLeader"]
  T3 --> FB["forgeBlock: forgeShelleyBlock (8.8a) through the interim forge_block, in the forge_era era, signed through the HotKey"]:::interim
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
* **Sigma is read afresh every slot**, by `meets_leader_threshold` from the slot's ledger view (`NodeKernel.ledger_view`, M7.3.11b), and is 0 for a pool absent from the distribution (EPOCH-M4). It used to keep its last value, so a retired pool kept forging headers Haskell rejects with `VRFKeyUnknown`.
* **The header is signed through the HotKey** (`HotKey.getOCert`, `HotKey.sign`, as `forgePraosFields` does); the loop no longer keeps its own KES key.
* **Logs** are Haskell's `TraceForgeEvent` texts, labelled `With label "Cardano", ` (`TraceLabelCreds`), with the namespace, slot and label in the record; see the gap entry "Forging — `TraceForgeEvent` is logged through stdlib logging". `NodeKernel.is_forge_ready`, which nothing called, is deleted.

The first slot evolves the key from evolution 0 to the current one: 61 evolutions took 23 ms on the local machine.

## Test Strategy
The contract is checked field by field against the vendored Haskell records. The implementations are verified against Haskell: block-context table tests transcribed from `Forge.hs`, one per branch, plus the 460 Haskell-forged preview Conway blocks of the ImmutableDB fixture chunks 30380-30382 and the `Header_Conway` golden, where forging in each block's slot on its parent gives that block's own block number and previous hash (8.5a, `packages/vibe-cardano/tests/forge/test_block_context.py`); the same 460 blocks replayed one by one into the node's own ChainDB (at `k = 432` and `k = 1`), where before each block the forge loop's context and the header `forge_block` makes from it decode to that block's slot, block number and previous hash, after it the same slot gives its sibling, and an earlier slot gives `TraceBlockFromFuture`; the running forge loop, which forges siblings when the tip is in the forge slot and nothing when the tip is in a later one, and a sibling that wins the tiebreak, which the ChainDB adopts as a depth-1 switch and the loop applies with that rollback (8.5b, `packages/vibe-cardano/tests/node/test_forge_loop_block_context.py`, `packages/vibe-cardano/tests/forge/test_block.py`), byte-identical forged blocks against `forgeShelleyBlock` and the hard fork dispatch (8.8a, above), and the leadership schedule against `cardano-cli query leadership-schedule` plus devnet adoption by Haskell nodes (8.15). The leadership step (8.15a) is checked against Haskell's own `HotKey` answers (`tests/conformance/vectors/consensus/hotkey/hotkey.json`, replayed through the Praos `BlockForging` and through `checkShouldForge`, `packages/vibe-cardano/tests/consensus/test_praos_block_forging.py`), against the 600 `checkIsLeader` oracle answers fed as the slot's ledger view through the interim leader check (`packages/vibe-cardano/tests/node/test_forge_leader_oracle.py`), with one table test per branch of `checkShouldForge` (`packages/vibe-cardano/tests/forge/test_check_should_forge.py`), the transcribed `TraceForgeEvent` texts (`packages/vibe-cardano/tests/forge/test_forge_trace.py`), and the running loop: no block before the opcert's start, none after `maxKESEvolutions` and the thread still alive, headers that verify at the HotKey's evolution, an absent pool never elected at `f < 1` and always at `f = 1`, and Haskell's trace order (`packages/vibe-cardano/tests/node/test_forge_loop_hotkey.py`). The devnet KES-period run (CPH-14, FORGE-5) is still owed.

## Phase Assignment
**Implementation Phase:** 5; repaired in M7 (lane M7.8b).
