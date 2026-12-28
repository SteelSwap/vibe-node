# 2026-12-28 — The kill checker opens the copy as the node does (M7.2.6c, VNODE-698)

**Previous entry:** [2026-12-28 — The whole UTxO, a chunk at a time, off the event loop](2026-12-28-m7-8-13c-lsq-traverse-worker.md)

## The problem

The devnet kill-cycle harness (`infra/devnet/scripts/killcycle.sh`) kills a vibe-node relay
and then runs `vibe.tools.devnet.killcheck` on a copy of the stopped node's database. The
checker must open that copy the way the node's restart opens it. The review of #218's
100-cycle run (VNODE-698 item 1) and of wave S2b found four ways it did not:

* The VolatileDB opened with `NoValidation`. After a kill the last shutdown was not clean, so
  the node opens it with `ValidateAll` (`ensureValidateAll`, ChainDB/Impl/Args.hs:162-175).
  Under `ValidateAll` every block is checked and a file is cut at the first bad block.
* The ImmutableDB chunk size came from Shelley's `10 * k`. The node takes it from the Byron
  genesis, as `nodeImmutableDbChunkInfo` does (HardFork/Combinator/Node/InitStorage.hs:21-28).
  The two are equal on every network and on the devnet, but nothing checked that.
* No Byron `BlockConfig` and no Byron codec. A Byron block in either store stopped the open
  with `NoByronStorageConfig`.
* `parent_of` read only the VolatileDB. Sometimes a run's first event follows a block that
  the trace never carried, and the restart has already copied that block to the ImmutableDB
  and garbage-collected its VolatileDB file. The replay then could not join the two runs.
  #218's run had 35 restarts left `unlinked`.

The module docstring also still said that `db-analyser` cannot read the database. That
stopped being true when the ImmutableDB cutover merged (#291).

## What changed

```mermaid
flowchart LR
    T[adoption trace] --> R[replay]
    R -- "prev not on the rebuilt chain" --> W[walk back]
    W --> V{VolatileDB<br/>get_block_info}
    V -- hit --> W
    V -- miss --> I{ImmutableDB<br/>hash to slot map}
    I -- hit: header at its point --> W
    I -- miss --> U[unlinked]
```

* `StorageParams` gained `vol_validation_policy`, which defaults to `ValidateAll`, and
  `byron_genesis`, read with the node's own reader. A new `--byron-genesis` flag sets it, and
  `killcycle.sh` passes the devnet's `/env/byron-genesis.json`.
* The ImmutableDB opens with `run.immutable_db_chunk_info`. This new function is now the body
  of `node_immutable_db_chunk_info`, so the node and the checker share one computation. The
  ImmutableDB also gets the Byron `BlockConfig`, built as `node_byron_block_config` builds it,
  and the Byron codec's epoch size. `_open_immutable_db` takes the epoch size as an optional
  argument because the checker registers no codec config. The VolatileDB gets the same Byron
  settings.
* `parent_of` checks the VolatileDB first, then the ImmutableDB. The ImmutableDB can only be
  looked up by point (`getBlockComponent`, ImmutableDB/Impl.hs:447-496). So the first time a
  lookup misses the VolatileDB, the checker streams the ImmutableDB's `GetHash` and `GetSlot`
  into a map from hash to slot. This reads only the secondary index. The checker then reads
  each block's header at its point. The stream starts at the oldest traced block that the
  ImmutableDB holds. A walk stops at the rebuilt chain, which is made of traced blocks, and
  the ImmutableDB holds a single chain. So every block a walk can use lies after that block.
  A walk that would go back past every traced block now ends `unlinked`, which keeps the
  earlier run's blocks required. The bound therefore never excuses a missing block. The
  output's `parent_links` counts how many links came from each store.

## Checks

All checks run on Haskell-written fixtures already in the repo, with no devnet:

| Check | Result |
|---|---|
| Haskell's preview chunks 00000-00001 (432 blocks). The trace skips blocks 200-204, which are in the ImmutableDB only | joined: resets 1, unlinked 0, `parent_links` = 5 from the ImmutableDB, pass |
| Haskell's preprod Byron chunks 00000-00002 without secondary indexes, chunk 00003 as a VolatileDB file. Shelley `k` = 7, Byron `k` = 2160 | pass: 35 blocks immutable, 11 volatile, tip at the last immutable row. Without `--byron-genesis` the copy does not open (the CLI too) |
| A flipped KES-signature byte in the SIGKILL fixture's VolatileDB file | `Truncate (BlockCorruptedErr)` at that block's offset, the blocks after it missing. With `NoValidation` nothing is truncated |
| Seven planted mutants: VolatileDB-only `parent_of`; `NoValidation`; Shelley chunk size; no Byron `BlockConfig` or no Byron codec, once per store | each fails a test |
| The SIGKILL fixture tests, now under `ValidateAll` | unchanged: real preview blocks pass the integrity check |

## Held off

The re-check over #218's run (seed 2117046936) needs the devnet: unlinked must fall from
35 to 0 at cycle 100 while resets stay at 49. It stays in the devnet checks row in the
milestones table.
