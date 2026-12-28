# 2026-12-27 — The snapshot runner serves the LedgerDB's queue (M7.6.7c, VNODE-558)

**Previous entry:** [2026-12-26 — When the LedgerDB asks for a snapshot](2026-12-26-m7-6-4d-snapshot-policy.md)

## The problem

After M7.6.4d the LedgerDB could decide *when* to snapshot. Each time the immutable tip
moves, the ChainDB's `ledgerDbTaskWatcher` calls `tryTakeSnapshot`, which enqueues a
request. Nothing served the queue. The ChainDB's `launch_bg_tasks` started four of
Haskell's five threads, and `Internal.int_try_take_snapshot` raised `NotImplementedError`.
So a ChainDB opened by `open_chain_db` filled its one-request queue and then wrote nothing.
The 6.9d boot cannot use that ChainDB: the node would restart from genesis after every
crash (STOR-IV-1, CDB-04, CDB-18, RUN-8, STOR-IV-M4).

## What Haskell does

`launchBgTasks` (Background.hs:96-143) forks `snapshotRunner` fifth, as a thread linked to
`cdbRegistry`, and `cdbKillBgThreads` cancels it last. The runner (:347-400) loops forever
in `withSnapshotRequest`. For each request it:

1. copies to the ImmutableDB, because the LedgerDB assumes every snapshot is of an
   immutable block;
2. asks `cdbDelaySnapshots` and, if it is true, draws a delay of whole seconds in the
   queue's range from `cdbSnapshotDelayRNG` (`mkRandomSnapshotDelay`, :422-435);
3. traces `SnapshotRequestDelayed`;
4. runs `threadDelay`, then `writeSnapshots`.

`intTryTakeSnapshot` (Impl.hs:354-359) is the LedgerDB's `tryTakeSnapshot`, then
`tryServeSnapshotRequestNow` (:402-420). That serves the request at once, with no copy and
no delay.

## What changed

```mermaid
flowchart LR
    C["copyToImmutableDBRunner"] --> W["ledgerDbTaskWatcher:<br/>tryTakeSnapshot,<br/>garbageCollect"]
    W --> Q["SnapshotRequestQueue<br/>(one request)"]
    Q --> R["snapshotRunner (6.7c):<br/>copy, delay, trace,<br/>threadDelay, write"]
    I["intTryTakeSnapshot (6.7c)"] --> Q
```

- `storage/chain_db/background.py`: `snapshot_runner`, `mk_random_snapshot_delay` and
  `try_serve_snapshot_request_now`. The delay goes through the ChainDB's `IOLike`, the
  same one the GC schedule takes, so tests run the runner on a simulated clock.
  `launch_bg_tasks` forks `ChainDB.snapshotRunner` and cancels it last.
- `storage/chain_db/impl.py`: `int_try_take_snapshot` is Haskell's.
- `testing/sim_time.py`: one simulated clock shared by the LedgerDB (seconds), the
  ChainDB's `IOLike` (picoseconds) and the tracer.
- The two ChainDB test nits from the 6.7b review are fixed (see the table below).

The node still runs the legacy snapshot loop. The swap is 6.9d's.

## Verification

All expected values come from the Haskell source and Haskell's own tests.

- **Haskell's `LedgerSnapshots` model, through a real ChainDB.** `prop_ledgerSnapshots`
  adds blocks one at a time, waits until no snapshot is in flight, and checks
  `checkTestOutcome`. We run that loop over the frozen 11.2.4 devnet chain:
  - block 0 is in the ImmutableDB and the LedgerDB starts from db-analyser's snapshot;
  - blocks 1 to 108 go through chain selection, with all five threads on a simulated clock;
  - four policies, two of them with rate limits;
  - the snapshots taken equal `expectedSnapshots` (16 for interval 100), or are a subset
    of it when there is a rate limit;
  - each request is written exactly its traced delay later, and the delay is in the range;
  - the snapshots at 671 and 1293 carry db-analyser's header state, byte for byte.
- **`open_chain_db` itself**, on the real clock, with delays off and with a 0-0 range,
  follows the same model.
- **`intTryTakeSnapshot`.** Two ChainDBs over the same chain, one through
  `intTryTakeSnapshot` and one through the LedgerDB's own `tryTakeSnapshot` plus an
  immediate serve, leave byte-identical `ledger/` directories with the model's snapshots.
  `intTryTakeSnapshot` never copies and never traces a delay.
- **The runner alone.** On the TestBlock ChainDB with a seeded RNG, the tests cover:
  - delays in four ranges;
  - `cdbDelaySnapshots = False`;
  - floored and inverted ranges, and a missing RNG;
  - the order (copy, trace, delay, write), one request at a time;
  - the trace carrying the request's own time, not the time it is served;
  - `closeDB` inside a delay and while waiting;
  - a failing `writeSnapshots` reaching the registry owner as `ExceptionInLinkedThread`,
    with the queue freed.
- **Haskell's ChainDB state-machine traces.** The 886 `UpdateLedgerSnapshots` steps on an
  open ChainDB used to be skipped. They now run `intTryTakeSnapshot` and answer `Unit`, as
  Haskell's do. All 883 trace tests pass.
- **Planted mutants**, each caught by at least one test: no `threadDelay`; a delay that is
  always 0; the write before the delay; the copy after the write; the trace after the
  delay; the runner not cancelled at close; the runner not launched; and
  `intTryTakeSnapshot` without the serve, without `tryTakeSnapshot`, with a copy first, or
  doing nothing. The adversarial review planted four more that survived; the tests added
  for them now catch `intTryTakeSnapshot` serving before it takes, a swallowed write
  failure, the trace reading the clock instead of the request's time, and `int` instead
  of `floor`.

**What `closeDB` does with a request in flight**, as in Haskell:

- the runner is cancelled last and its request is abandoned, not written (vibe's
  `cancelThread` waits at most 1 s, a recorded
  [kernel gap](../../specs/gaps/block_production.md#kernel-cancelling-a-thread-waits-at-most-1-s));
- `withSnapshotRequest`'s `finally` frees the queue;
- nothing drains the queue, so a pending request stays unserved.

Still pending: the cadence and trim against a running 11.2.4 node's `ledger/`. That needs
the 6.9d boot.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The model test saw each slot requested twice. The second request completed without a `TookSnapshot`. | This is Haskell's behaviour. `garbageCollect slot` keeps the newest older state as the anchor (`prune`'s `splitAtMeasure`, V2/LedgerSeq.hs:285-290), so the next `tryTakeSnapshot` selects it again, and `takeSnapshot` skips a snapshot already on disk (V2/InMemory.hs:203-210). The test compares the set of requested slots with the snapshots taken. It counts `TookSnapshot`s, as Haskell's test does. |
| Review nit: no test pinned `waitForImmutableBlock`'s `>=` (Query.hs:517-519). | A target at the slot the copy reaches waits until the copy, then answers that slot. A `>` mutant is caught. |
| Review nit: the `switchTo` race regression relied on a `t.join(0.3)` window. | The copier's lock is wrapped, so the test waits until the copy has finished or met the `cdbChain` lock, with no time window. A `switchTo` that reads `cdbChain` outside the lock is caught. |
| A thread forked by the registry does not inherit `with_era_ledgers`' context variable, so the devnet ChainDB's background threads saw no era ledgers. | The model test's registry forks each thread in a copy of the opening context. The 6.9d boot must give the background threads the era ledgers too; that is noted for 6.9d. |
| Haskell's `cdbsSnapshotDelayRNG` has no default (a type error), and the `random` package's `StdGen` is not vendored. | We draw with `random.Random.randint` over the floored bounds. Recorded as a [storage gap](../../specs/gaps/storage.md#storage-chaindb-the-snapshot-delay-is-drawn-with-pythons-randomrandom-not-stdgen). |
| Review: a ChainDB opened without the RNG ran until its first delayed snapshot, hours after boot, then the runner's `ValueError` stopped the node. | `open_db_internal` with the background threads on, and `launch_bg_tasks`, refuse a missing RNG before anything is opened or forked, the run-time stand-in for `noDefault`. The TestBlock tests pass `random.Random(0)`, as Haskell's q-s-m passes `mkStdGen 0` (Test/Util/ChainDB.hs:153). |
| Review: `intTryTakeSnapshot`'s take-then-serve order was not pinned; a swap passed every test, because the test enqueued its request before the call. | The recording LedgerDB now enqueues from its own `tryTakeSnapshot`, and both the unit test and the devnet twin check that nothing is in flight when the call returns. |
| Review: no test showed a snapshot write failure reaching the registry owner. | A test whose `writeSnapshots` raises an `FsError` expects `ExceptionInLinkedThread` labelled `ChainDB.snapshotRunner`, the queue freed and the ChainDB closed. |
