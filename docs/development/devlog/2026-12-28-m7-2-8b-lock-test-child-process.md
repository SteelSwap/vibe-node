# 2026-12-28 — The refused lock attempt exits, as the node does (M7.2.8b)

**Previous entry:** [2026-12-28 — The whole UTxO, a chunk at a time, off the event loop](2026-12-28-m7-8-13c-lsq-traverse-worker.md)

## The problem

M7.2.8's run-shell interop checks against cardano-node 11.2.4 ran on a Linux host with the Haskell
oracle image for the first time. `test_lock_excludes_a_haskell_node_both_ways` failed at its last step.
vibe got `DbLocked` while the Haskell node held `<db>/lock`, as it should. But after the node had
exited cleanly, vibe still could not take the lock within its 2 s.

## What Haskell does

`withLockDB_` (`DbLock.hs:51-91`) takes the lock on its own thread and waits at most the timeout for
it. On a timeout it raises `DbLocked` and leaves that thread blocked on the lock: the process is about
to exit on the exception, so the thread never matters. vibe's `with_lock_db_` does the same, and a test
just above checks that the "ChainDB lock" thread is left running.

## What went wrong

The test made the refused attempt in its own process and then kept going. When the Haskell node exited,
the orphaned lock thread took the lock on its own open file and held it. The test's final
`with_lock_db` then met a lock held by the same process and gave up after 2 s. The node code is
Haskell's. The test was not: in Haskell, nothing outlives a refused attempt in the same process.

```mermaid
sequenceDiagram
  participant T as test process
  participant L as orphaned lock thread
  participant H as cardano-node 11.2.4
  H->>H: holds db/lock
  T->>L: with_lock_db: flock on a thread
  T-->>T: DbLocked after 2 s (thread left blocked)
  H->>H: exits 0, lock released
  L->>L: flock succeeds, holds the lock
  T->>T: with_lock_db again: DbLocked (held by L)
```

## The fix

The refused attempt now runs in a child process that exits 3 on `DbLocked`, as a node exits. The
child also times its own wait (2 s ≤ wait < 3 s). After the Haskell node stops, the test process
takes the lock at once.

In the same branch, the VolatileDB `Truncate` log line in `node/run.py` names a `BlockCorruptedErr`
block by its hash in hex, as Haskell's trace shows a `HeaderHash` (`VolatileDB/Impl/Types.hs:80-82`).
`test_run_shell_logs_a_corrupted_block_hash_in_hex` flips one KES-signature byte of a Haskell-written
preview block and checks the line. It fails on the old code.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The lock-both-ways oracle test failed after the Haskell node's clean exit | The refused attempt runs in a child process that exits on `DbLocked` |
| The `Truncate` log line printed a bytes repr | It prints the hash in hex |
