# 2026-12-26 — When the LedgerDB asks for a snapshot (M7.6.4d, VNODE-730)

**Previous entry:** [2026-12-26 — A Haskell database opens in place](2026-12-26-m7-6-4c-cardano-snapshot-codec.md)

## The problem

After 6.4a-c the V2 LedgerDB could read and write Haskell's snapshots and open a Haskell
database in place. It could not decide *when* to write one: `try_take_snapshot` and
`snapshot_request_queue` raised `NotImplementedError`, and `LedgerDbArgs` held a
placeholder for the policy. A node that snapshots at other slots than Haskell, or keeps a
different number, restarts from a different state after a crash and replays a different
stretch of the chain. It also does not produce the snapshots a Mithril signer expects at
each epoch boundary (CDB-07, RUN-10, RUN-11).

## What Haskell does

`mkLedgerDb` turns `lgrSnapshotPolicyArgs` into a `SnapshotPolicy` with
`defaultSnapshotPolicy k` and traces `ConfiguredSnapshotPolicy`. It then creates a
`SnapshotRequestQueue` that holds one request (V2.hs:109-145). Each time the immutable
tip moves, the ChainDB's `ledgerDbTaskWatcher` calls `tryTakeSnapshot` and then
`garbageCollect` (Background.hs:321-341). `implTryTakeSnapshot` (V2.hs:357-441) selects the
immutable states to snapshot, duplicates their handles and enqueues a request. Nothing is
written there. A background `snapshotRunner` waits for the request, sleeps a random delay,
and runs its `writeSnapshots`.

The selector (Snapshots.hs:792-861) picks, for each `offset + n * interval`, the newest
immutable state before it. The default policy is Mithril's: `40 k` slots, offset 0, at
least 10 minutes between snapshots, a delay of 5 minutes to 6 hours, and 2 kept.

## What changed

```mermaid
flowchart LR
    A["LedgerDbArgs<br/>lgr_snapshot_policy_args<br/>(default: Mithril)"] --> P["mk_ledger_db:<br/>default_snapshot_policy k,<br/>ConfiguredSnapshotPolicy,<br/>new_snapshot_request_queue"]
    P --> T["try_take_snapshot<br/>(implTryTakeSnapshot)"]
    T --> Q["SnapshotRequestQueue<br/>one request"]
    Q --> R["snapshotRunner<br/>(M7.6.7c, not yet)"]
```

- `storage/ledger_db/snapshot_policy.py`: `SnapshotPolicyArgs` and its parts,
  `mithrilSnapshotPolicyArgs`, `resolveSnapshotInterval`, `defaultSnapshotPolicy`,
  `SnapshotPolicyInfo`, `snapshotPolicyMismatches`, `sanityCheckSnapshotPolicyArgs` with
  the snapshot `SanityCheckIssue`s and their texts, `SnapshotRequest`, the queue and its
  four operations (on `vibe.core.stm`, so a ResourceRegistry cancel interrupts the
  server's wait), and the three trace constructors.
- `v2/impl.py`: `mk_ledger_db` builds the policy, traces it with the slot length of the
  tip's era (from the `hardForkSummary`) and makes the queue; `try_take_snapshot` and
  `snapshot_request_queue` are Haskell's.
- `args.py`: `lgr_snapshot_policy_args` is typed and defaults to
  `defaultSnapshotPolicyArgs`, as Haskell's `defaultArgs`.
  `snapshot_policy_args_from_config` converts the node configuration's resolved policy.
- `consensus/ledger/snapshot.py`: `cardano_snapshot_get_tip` matches `Origin` by type
  and raises on any other shape. Before, a tip without a `slot` read as `Origin` (the
  review nit in the milestones table).

The node does not run any of this yet. It still runs the legacy snapshot loop until 6.9.
The thread that serves the queue is 6.7c's.

## Verification

All expectations come from the Haskell source and Haskell's own tests. No oracle is
needed, because the policy is pure configuration logic.

- The eight `SnapshotPolicySanityCheck` properties, as fixed cases at and around each
  boundary, and the `displayException` texts.
- `ChainDB.LedgerSnapshots`'s model. Blocks go in one at a time, and each move of the
  immutable tip runs `try_take_snapshot`, serves the request at once, then
  `garbage_collect`, as the watcher does. Without a rate limit the snapshots taken equal
  the test's `expectedSnapshots` on five interval and offset pairs. With one they are a
  subset, at least the limit apart. Both are strictly increasing, and
  `min (taken, num)` stay on disk.
- The selector's boundaries (`39 → 40` selects 39, `40 → 41` does not), the offset, the
  rate-limit check `t >= limit`, `DisableSnapshots`, and the queue: one request, dropped
  while busy, freed when the server raises, a dropped request's handles closed.
- The db-synthesizer devnet database's open now traces `ConfiguredSnapshotPolicy` after
  `initialize`'s events. Its policy has both mismatches, because the Mithril default on
  0.1 s slots with k = 5 is a 20 s interval.

Still pending: the cadence and trim against a running Haskell node's `ledger/`. That
needs the runner (6.7c) and the cutover (6.9).

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The ChainDB test `test_bg_tasks_over_the_real_ledger_db_survive_the_watcher` was a strict xfail on `NotImplementedError` from `tryTakeSnapshot`; it passes now. | The marker is removed; the watcher only enqueues, then garbage-collects. |
| The open-in-place tests listed the snapshot trace exactly and had no `ConfiguredSnapshotPolicy`. | Haskell traces it in `mkLedgerDb`, after `initialize`; the expected lists include it, and the first test checks its interval and mismatches. |
| Review: the config-converter test checked only the interval and the count, so an offset hard-coded to 0 survived (6.9d carries the configured offset, rate limit and delay range through it, POM.hs:519-536). | The test sets every field to a non-default value and asserts each one. |
| Review: `SnapshotPolicyInfo`'s slot length is `None` on a test ledger with no hard-fork history, where Haskell's field is a strict `SlotLength`. | Recorded on the [LedgerDB spec page](../../specs/storage/ledgerdb.md) as a vibe-only case; the Cardano ledger always has the hard-fork summary. |

## Close-outs in the same wave

Four other modules' status files moved in this wave, each re-checked offline.

- **M7.6.2 (Fragment.Diff and ChainDB Paths, VNODE-520, CDB-08) is verified.** All 950
  Paths cases that Haskell's own `Impl/Paths.hs` answered (ouroboros-consensus 5.5.0.0:
  300 `isReachable`, 150 `isReachable` on inputs `ReachableSetup` never makes, 300
  `computePath`, 200 `maximalCandidates`) replay with Haskell's answer, and a deliberately
  wrong runner is caught on every one of them.
- **M7.2.10 (the topology reader, VNODE-588, the topology half of RUN-12) is verified** on
  the 89 topologies the 11.2.4 binary read (39 with traces, 50 refusals; 47 of the 50
  refusal texts exact, the 3 aeson syntax texts strict xfails for M7.2.10c) and on the
  devnet's local roots: 11.2.4 reads pool 3's topology to `haskell-node-1:3001` and
  `haskell-node-2:3001`, and vibe dials exactly those two. The 2026-12-25 devnet log check
  is a recorded run; its log is not in the repository, so that test skips offline.
- **M7.2.1 (ImmutableDB chunks and indexes, VNODE-444, STOR-IV-16) is verified.** It
  gains the last check of its brief: in preprod's first chunk, as cardano-node 11.2.4
  wrote it, the genesis EBB's secondary entry reads as `EBB (EpochNo 0)` the way
  `validateChunk` reads it, maps through `chunkSlotForBoundaryBlock` to relative slot 0,
  and Haskell's primary index fills relative slot 0 with that 56-byte entry. BHFC-14
  waits for PR #291.
- **M7.7.7 (the chain-sync and block-fetch servers, VNODE-484) gets its status file, as
  merged.** Its four parts landed in PRs #250 (the LIVE-6 interim), #272 (7.7.7b and
  7.7.7c, the library servers replaying Haskell's 20 chain-sync and 16 block-fetch
  scripts), #277 (7.7.7d) and #283 (7.7.7e). The seed-7 battery with 7.7.7e passed 5 of 6
  scenarios, every Haskell control passed, and no vibe run made the producers trace
  `ChainSync.Client.Exception` or `InvalidBlock`; `relay-bridge` waits for NET-7
  (M7.7.12). It is verified only once the servers go live at M7.7.12 and the 7.7.7d
  Haskell-log soak has run.
