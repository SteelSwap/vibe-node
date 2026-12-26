# Architecture Overview

!!! note "Under Construction"
    Architecture documentation will be built incrementally as the node takes shape. Each major subsystem gets its own design doc with rationale, alternatives considered, and conformance testing approach.

## High-Level Components

```mermaid
graph TB
    NET[Networking Layer] --> CS[Chain Sync]
    NET --> BF[Block Fetch]
    NET --> TX[Tx Submission]
    NET --> KA[Keep-Alive]
    CS --> LEDGER[Ledger State]
    BF --> LEDGER
    TX --> LEDGER
    LEDGER --> CONSENSUS[Consensus / Ouroboros Praos]
    CONSENSUS --> FORGE[Block Production]
    LEDGER --> STORE[Storage]
```

## Threads and the NodeKernel

Haskell's node runs every long-lived thread inside one resource registry, created near the top of `Ouroboros.Consensus.Node.runWith` (`withRegistry`, `Node.hs:481-483`). `initNodeKernel` forks its threads there with `forkLinkedThread` (`NodeKernel.blockForging`, `NodeKernel.blockFetchLogic`, `NodeKernel.GSM`, ...) and the mempool forks its ledger-sync watcher with `forkLinkedWatcher`. A linked thread that dies re-throws its exception in the thread that made the registry; `runWith` traces it on the consensus error tracer and rethrows it, the registry closes (other threads cancelled, resources freed newest first) and cardano-node exits with status 1 (`Cardano.Node.Handlers.TopLevel`).

vibe mirrors this with `vibe.core.resource_registry` ([reference](../node-reference/core/stm.md#resource-registry-thread-supervisor)):

```mermaid
graph TD
    MAIN["main thread: with_registry()"] -->|fork_linked_thread| FORGE["forging thread per credential"]
    MAIN -->|fork_linked_watcher| SYNC["mempool ledger-sync watcher"]
    MAIN -->|fork_linked_thread| CHAINSEL["ChainSel runner"]
    MAIN -->|fork_linked_thread| NET["network threads (asyncio loops)"]
    NET -->|fork_linked_task| TASKS["mini-protocol tasks"]
    FORGE -. "exception" .-> MAIN
    SYNC -. "exception" .-> MAIN
    CHAINSEL -. "exception" .-> MAIN
    NET -. "exception" .-> MAIN
    TASKS -. "exception" .-> MAIN
    MAIN -->|"close: cancel threads, free resources, exit 1"| EXIT["process exit"]
```

The registry is implemented (plan module 8.16). The node's start-up in `vibe.cardano.node.run` still starts its receive, serve and ChainSel threads directly as daemon threads; they move onto the registry in the runtime's thread section once plan module 2.8 has created it, and the NodeKernel record that holds the registry is plan module 8.18.

## The Extended Ledger State and Block Application

Haskell's LedgerDB stores, snapshots and rolls back one value per block, the
`ExtLedgerState`: the hard fork ledger telescope, the `HeaderState` (tip plus
the protocol telescope) and the `PerasState`. ChainSel applies a block to it
with `tickThenApply` (`Ouroboros.Consensus.Ledger.Extended`), whose order is
tick, ledger rules, header. vibe has the same value and the same functions
(`vibe.cardano.consensus.ledger.extended`, module 3.13b):

```mermaid
graph LR
    EXT["ExtLedgerState<br/>(ledger telescope, HeaderState, PerasState)"] --> TICK["apply_chain_tick<br/>HFC ledger tick, protocol_ledger_view,<br/>HFC protocol tick"]
    TICK --> LED["HFC ledger: era match,<br/>era_ledger(era) rules"]
    LED --> HDR["validate_header<br/>(envelope, HFC update)"]
    HDR --> NEW["new ExtLedgerState"]
    REG["era_ledger registry<br/>(empty until m7.4.25)"] -.-> LED
```

Haskell picks each era's ledger instance by type; vibe looks it up in the
`era_ledger` registry of `consensus.hardfork.combinator.ledger`, which the
ledger glue (module 4.25) fills. Until then the library runs only in tests,
over a reapply-only placeholder, and nothing on a live path calls it before the
ChainDB cutover (module 6.9).

## The ChainDB: ImmutableDB, VolatileDB, LedgerDB

Haskell's ChainDB is one environment (`ChainDbEnv`, `Ouroboros.Consensus.Storage.ChainDB.Impl.Types`) over three databases and the selected chain, `cdbChain`, whose anchor is always the ImmutableDB's tip. vibe's new ChainDB has the same shape (`vibe.cardano.storage.chain_db.types.ChainDbEnv`, module 6.7a): the followers and iterators work on views of it, its queries are `chain_db/query.py` and its two storage threads are `chain_db/background.py`.

```mermaid
graph TD
    SEL["ChainSel (6.6)"] -->|"write cdbChain"| ENV
    subgraph ENV["ChainDbEnv"]
        CHAIN["cdbChain<br/>(InternalChain, anchored at the ImmutableDB tip)"]
        INV["cdbInvalid"]
        FOL["followers (FollowerEnv view)"]
        ITS["iterators (IteratorEnv view)"]
    end
    CHAIN --> COPY["copyToImmutableDBRunner<br/>(linked thread)"]
    COPY -->|"appendBlock (selected chain only)"| IMM["ImmutableDB"]
    COPY -->|"scheduleGC: now + 60 s, rounded to 10 s"| GC["gcScheduleRunner<br/>(linked thread)"]
    GC -->|"garbageCollect slot"| VOL["VolatileDB"]
    GC -->|"forget older invalid blocks"| INV
    COPY -->|"LedgerDbTasksTrigger"| LDB["LedgerDB (6.3, 6.4)"]
    Q["queries (Query.hs)"] --> CHAIN
    Q --> IMM
    Q --> VOL
    Q --> LDB
```

The running node still uses the legacy ChainDB until the cutover (module 6.9).

## Design Principles

- **Correctness first.** The Haskell node is the oracle. If we disagree, we're wrong.
- **Stream everything.** Minimize memory by processing data incrementally.
- **Python until proven otherwise.** Reach for Rust/C extensions only when profiling demands it.
- **Test at the boundary.** Conformance tests against the Haskell node are the gold standard.
