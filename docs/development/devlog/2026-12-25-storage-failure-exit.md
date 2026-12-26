# 2026-12-25 — A storage failure ends the node (M7.2.8b, VNODE-711)

**Previous entry:** [2026-12-22 — M7 rework, day two](2026-12-22-m7-rework-day-two.md)

## The problem

The M7.0.14 power-loss run A (`infra/devnet/results/m7.0.14/README.md`, caveat 2) cut the disk with LazyFS faults while a block was being appended to an ImmutableDB chunk or written to the VolatileDB. The Haskell 11.2.4 control stopped with exit status 1 on the `FsError` in 28 of 36 such cuts, and every restart traced `LastShutdownUnclean` and validated everything. vibe-node logged `Block process error: FsError ... Transport endpoint is not connected` and kept running until the harness killed it (exit 137 every time).

A node that runs on after its store failed keeps selecting and serving a chain its disk no longer holds. That touches criterion 8 (recovery from power loss without human intervention) and criterion 9 (agreement on validity and tip).

## What Haskell does

The ChainDB's background runners (`addBlockRunner`, `copyToImmutableDBRunner`, `snapshotRunner`) are forked with `forkLinkedThread` on the ChainDB's registry (`Storage/ChainDB/Impl/Background.hs:107-143`), and none of them catches anything. `copyToImmutableDB` says why: "This exception will make sure that we shut down the node and that the next time we start, validation will be enabled" (Background.hs:196-198). `toExitReason` then decides the `clean` marker: `DatabaseCorruption` leaves none, a full disk or missing permissions still exit 1 but write it (`exceptionRequiresRecovery`, Recovery.hs:66-74).

## What changed

```mermaid
flowchart LR
    W[VolatileDB write / chunk append / snapshot / forged-block store] -->|FsError, OSError| C{legacy catch-all}
    C -->|is_storage_failure| R[re-raise]
    C -->|anything else| L[log and drop, until M7.6.9]
    R --> T[linked task: ChainDB.addBlockRunner / ChainDB.snapshotRunner]
    T --> O[registry owner: ExceptionInLinkedThread]
    O --> X[exit 1, clean decided by toExitReason]
```

- The block processors and the ledger snapshot loop are now linked tasks of the node's registry (`NodeThreads.fork_linked_task`), under Haskell's runner labels. Before, they were plain tasks behind a logging wrapper, so a processor that died left a live node with no one storing blocks (KERN-1, in part).
- The legacy catch-alls (the two block processors, the inline copy to the ImmutableDB, the snapshot loop, the forge loop) re-raise a storage failure: anything `toExitReason` classifies as `DatabaseCorruption`, `DiskFull` or `InsufficientPermissions`, and any raw `OSError`.
- Everything else is still logged and dropped. That is a retained divergence, now recorded in the gap entry "Storage — the legacy block processor catches every non-storage exception", and M7.6.9 deletes it with the legacy path.

## Verification

The tests come from the Haskell sources at the pins and fail on the old code: each path lets the M7.0.14 `ENOTCONN` `FsError` out. The real receive thread delivers `ExceptionInLinkedThread "ChainDB.snapshotRunner"` to the registry owner. In a subprocess running the real run shell, a linked task that raises the `FsError` exits 1 within 2 s with no `clean`, and the next start opens with `ValidateAllChunks`/`ValidateAll`. An `ENOSPC` exits 1 and writes `clean`. One correction to the survey: it expected no `clean` after a full disk, but Haskell writes it (Recovery.hs:72-74), and the tests follow Haskell.

Still pending on the devnet: re-running M7.0.14 run A with the targeted cuts against vibe-node (expect exit 1 where the Haskell control exits 1, `TraceLastShutdownUnclean` and full validation on restart, and the tip agreeing with the Haskell relay afterwards), and checking that the compose restart policy brings the node back with no human action.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| A linked task still pending when the receive thread's loop closed could not be cancelled later, because a closed loop refuses the callback. | The receive thread cancels and awaits its remaining tasks before it closes its loop, as `asyncio.run` does. |
| The survey expected a full disk to leave no `clean` marker. | We followed Haskell: `DiskFull` exits 1 and writes `clean`. |
