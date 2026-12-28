# 2026-12-28 — The store's lock tests stop timing the disk (M7.8.16d, VNODE-761)

**Previous entry:** [2026-12-26 — A failure survives the cancel that arrives while it is cleaned up](2026-12-26-m7-8-16c-in-flight-exception.md)

## The problem

Under a loaded test suite on the devnet host, the ledger state store's lock tests failed in
three ways that read like lock bugs: the masked-lock stress shards reported `HUNG` (a run
not ending within 10 s) and `OVER-BOUND` (3.46 s from a failure to the exit against the
2 s bound), the lease-finaliser tests saw "finaliser never ran", and the throw-at-every-point
sweeps saw "the next tip flush: blocked for 5.0 s (a lock left held?)".

## What we measured

* Every stuck frame in the `HUNG` reports was a sqlite sync: a store's open, a flush's
  `COMMIT`, a `close`. The store runs `synchronous=FULL`, and opening a new store autocommits
  its 13 schema statements, so the open alone pays 13 `fsync` calls.
* On that disk, under the suite's load, an `fsync` took 0.44 s at the median, 0.77 s at p90
  and 1.36 s at most.
* A probe ran the maintenance-loop sweep in 8 copies on the disk and 8 on `/dev/shm`, waiting
  120 s instead of 5 s and dumping every thread's stack at 5 s. 3 disk copies failed; in all
  three the flush returned (after 5.55, 7.25 and 7.63 s), its thread in the `COMMIT`, with
  no lock held. All 8 RAM copies passed.
* Unloaded, the close-waits phase's worst exit in 50 runs took 0.111 s: the path does not
  wait out the registry's 1 s cancel grace.

## What changed

The tests whose bounds are about threads and locks now put their store on `/dev/shm`
(`vibe.cardano.testing.ram_dir`, the ledger conftest's `ram_store_dir` fixture), falling
back to `tmp_path` where there is no RAM filesystem (macOS). That is the stress shards, the
cancellation and driver-review tests that check a lock with a bounded wait, the masked-lock
sweep of the maintenance loop, and the LedgerDB V2 state machine over the sqlite store.
Durability, sync-ordering and power-loss tests stay on the real disk. No bound was widened.

## Checks

| Check | Result |
|---|---|
| Full suite on the devnet host (`-n 8`) | All 8 first-round tests pass under load |
| A stranded-lock mutant (`MaskedLock` keeps its lock when a throw lands at the body's start), stress test on `/dev/shm` | All 3 shards fail `HUNG` |
| Disk against RAM probe, the maintenance-loop sweep, 8 copies each | Disk 3 of 8 slow (the flush returned after 5.55-7.63 s, no lock held); RAM 8 of 8 pass |

## Held off

Opening a store costs 13 syncs where Haskell's LedgerDB V2 open writes nothing (`loadSnapshot`,
V2/InMemory.hs:231-275). One transaction around the schema would cost one; that is left to
Elder (milestones, "Held off", S2/S6/S7/S8).
