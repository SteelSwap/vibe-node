# 2026-12-28 — The node runs on the ported ChainDB, and the legacy storage is gone (M7.6.9d, VNODE-566)

**Previous entry:** [2026-12-28 — The whole UTxO, a chunk at a time, off the event loop](2026-12-28-m7-8-13c-lsq-traverse-worker.md)

## The problem

Since the first phases the node ran on storage of its own: a ChainDB with a greedy chain
walk, an Arrow UTxO store, a JSON nonce cache written next to the database, and a
`cred_stakes` replay at boot. The ported ChainDB, LedgerDB V2 and ChainSel had been built and
checked against Haskell piece by piece (M7.6.1 to M7.6.7), but the node did not call them.
Two power-loss findings showed what that cost. The nonce cache was empty after 19 of 20
cuts, because it was renamed into place with no fsync. And at seed 1414 the legacy relay
wedged at block 744: its initial selection kept the first of two same-slot siblings and
ignored the longer branch built on the other one.

## What changed

The cutover took four steps on one branch:

1. **The boot.** `_open_node` opens the ChainDB as Haskell's `runWith` does, through
   `openChainDB` over `openDBInternal`. That opens the ImmutableDB, the VolatileDB and the
   LedgerDB `initialize`, runs `initialChainSelection`, and starts the background threads
   as linked threads of the node's registry.
2. **The block path and the forge.** The block processors and the forge hand their blocks
   to `addBlockAsync`. The forge reads the forecast of the ledger state at `bcPrevPoint`.
3. **The servers.** Chain-sync, block-fetch and the N2C protocols read the ported follower
   and iterators. Local state-query answers from the node's own ledger.
4. **The deletion.** Every legacy storage module and the nonce cache are deleted, and so
   are the tests that only checked them. The six C2 gates now pass with no xfail, and the
   23 cutover entries are out of the divergence registry.

Each deleted test that checked something Haskell can observe has a ported equivalent that
checks the node's code against Haskell. The
[ChainDB and LedgerDB subsystem page](../subsystems/chaindb-ledgerdb.md) lists them.

## Checks

| Check | Result |
|---|---|
| The block differential, the node's ChainDB against db-analyser | `ExtLedgerState` byte for byte at slots 671, 1293 and 1812; every flipped-KES block rejected (EVID-MISS-1) |
| The chain-selection differential, forks and live captures | Haskell's tip and invalid set on every kind, `body_swap` included (CDB-01, CDB-08) |
| The six C2 gates | Pass, no xfail |
| Killcheck over a copy of the seed-1414 power-loss database | Restores block 748 (slot 22894) with Haskell's block 744; only block 749, never fsynced, is lost; verdict pass |
| SIGKILL invariant, 20 kills through `open_chain_db` | Every traced block is on disk |

## Held off

RUN-M1 stays open: no offline test checks the nonce of a fork switch after a restart. The
live check is the M7.0.14 rerun of the 50 power-loss cycles at seed 1414. The devnet checks
(an 11.2.4 node's `db/` opened in place, the snapshot cadence, a restart with more than k
volatile blocks) and the sqlite backend as the preview default are rows of the milestones
table.
