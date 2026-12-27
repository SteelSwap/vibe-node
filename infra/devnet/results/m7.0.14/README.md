# Power-loss results (m7.0.14)

These are runs of `infra/devnet/scripts/killcycle.sh MODE=power-loss` through
`infra/devnet/devnet-run`, on the `conway` profile (k = 5, f = 0.05, 0.1 s
slots). Two Haskell 11.2.4 block producers ran, plus the relay under test on
LazyFS (`infra/devnet/chaos/`). Each run has three files:

- `<run>-<service>.report.json` is the harness's `report.json`;
- `<run>-<service>.cycles.jsonl` has one line per cycle;
- `<run>-<service>.final.json` is the final tip comparison.

The project name's session label is replaced with `<session>`. Nothing here
records the host; the load averages are the only host figures.

The images were built by the runs from commits `7e4f87fb` (shakedown) and
`36d40437` (run A):

| Image | ID |
|---|---|
| `vibe-devnet-chaos-haskell:11.2.4` (target `haskell`, FROM the pinned oracle image) | `sha256:b6a015d2a0269ccec33eb1d729611ca366b1fc57d33f0a85e552fa3cb6b6d565` |
| `vibe-devnet-chaos-vibe:local` (target `vibe`) | `sha256:af3d98c377082b3410f4e91eecf7422bb7479ffc16cb940030e2aecd7bc16606` |

These IDs were read by hand. Runs from the VNODE-482 wrapper change on
record them in the console: the teardown prints each chaos image's full ID
and revision (`infra/devnet/lib/host-run.sh`, `show_chaos_images`).

`/usr/local/share/lazyfs/SOURCES` lists LazyFS `3edad01a`, toml11 `dcfe39a7`
and spdlog `76fb40d9`. fuse3 is version 3.17.2-3.

## Summary

| Run | Service | Seed | Cycles | ok | Cuts (fault / timed / timed-fallback / died) | Cuts that dropped data | Un-fsynced bytes dropped (p50, max) | Lost adopted blocks | Restart to resync (p50, max) |
|---|---|---|---|---|---|---|---|---|---|
| shakedown | `haskell-relay` | 14 | 5 | **yes** | 1 / 1 / 3 / 0 | 5 | 19,867, 33,284 | n/a | 3.4 s, 3.4 s |
| run A | `haskell-relay` (control) | 1414 | 50 | **yes** | 36 / 5 / 9 / 0 | 46 | 14,867, 43,222 | n/a | 3.5 s, 4.0 s |
| run A | `vibe-relay` | 1414 | 20 | **yes** | 13 / 2 / 5 / 0 | 18 | 15,916, 30,738 | 104 | 3.4 s, 4.2 s |

In run A the control and vibe ran in one hold of the devnet lock, one after
the other, on the same devnet, with the same seed, so the first 20 cycles
have the same sync times and file classes. In every cycle of all three runs:

- the census passed: the clean-shutdown marker was gone;
- for vibe, the copy of what the volume held opened with the node's storage
  code;
- the restart traced `LastShutdownUnclean`;
- the node resynced past its pre-cut tip;
- at the end the node was running, on the same tip as both Haskell nodes.

No node stopped before its cut. vibe ran with `RESTART_TIMEOUT_S=300` and
`FINAL_TIMEOUT_S=300`. Everything else used the defaults: sync 10-60 s,
`ARM_TIMEOUT_S=60`, `LAZYFS_WRITEBACK_S=30`, and weights
`immutable-chunk=3,volatile-block=3,ledger-snapshot=2,timed=2`.

Run A's control, by class:

| Class | fault | timed | timed-fallback |
|---|---|---|---|
| `immutable-chunk` | 27 | | |
| `volatile-block` | 9 | | |
| `ledger-snapshot` | | | 9 |
| `timed` | | 5 | |

## What the control shows

The Haskell control recovered every time, and it did real recovery work. Its
log has `ChainDB.LastShutdownUnclean` and a full chunk validation after each
start (`ChunkValidation.StartedValidatingChunk` and `ValidatedChunk` for
every chunk). It has `InvalidPrimaryIndex` followed by `RewritePrimaryIndex`
where a cut had left a primary index behind its chunk, and a ledger replay
(`ReplayFromGenesis`, `LedgerReplay`). After 28 of its 36 targeted cuts,
cardano-node stopped by itself with exit 1: its ChainDB got an `FsError` when
LazyFS went away (`DiffusionErrored ... FileSystemError`). In the other 8 the
kill came first (exit 137), as it did for every timed cut. Most cuts dropped data, 46 of 50, up to 43 KB of
chunk, index and volatile-block pages each. The other 4 came just after a
writeback checkpoint.

**`ledger-snapshot` never fired on either node.** Haskell's default snapshot
policy (`defaultSnapshotPolicyArgs`, `LedgerDB/Snapshots.hs:658-680`: a
10-minute rate limit and a 5 minute to 6 hour write delay) writes no
snapshot within a 60 s arm window on this devnet, and the node traces
`ImplausibleSnapshotPolicy` for it. vibe writes its snapshot every 2,000 slots
(200 s). Those cycles were cut by the clock (`timed-fallback`). A devnet
snapshot policy that writes often enough to aim at is a held-off item.

## What vibe shows, and the caveats

vibe passed the same invariant, but the result is about the chain it
follows. It does not show that its recovered state is right:

1. **The nonce cache does not survive a cut.** `praos_state.cache.json` is
   written to a temporary file and renamed into place, without `fsync`. The
   rename reaches the volume at once and the data does not, so after 19 of
   20 cuts the file was empty (the census shows `praos-cache` among the
   un-fsynced files). vibe logged `Discarding corrupt praos_state.cache.json
   ... will re-bootstrap from ImmutableDB` on every such start. After one
   restart a fork switch of depth 1 came at once. The LedgerSeq was empty
   (`LedgerSeq.RollbackOverflow ... seq_len=0`, then `nonce CANNOT be
   recomputed`), so the nonce state after that restart is not known to be
   right. Haskell has no such file: its nonces are in the ledger states that
   the LedgerDB replays on open. This is a verdict risk once header
   validation applies on the live path (C2). The owner is the LedgerDB V2
   cutover (M7.6.9), which retires the cache.
2. **vibe does not stop when its storage fails.** After a targeted cut, vibe
   logged `Block process error: FsError ... Transport endpoint is not
   connected` and kept running until the kill (exit 137 every time). Haskell
   stopped (exit 1). The owner is runtime: ChainDB failures must be fatal, as
   Haskell's `ChainDbFailure` is.
3. **The stores are still the legacy ones.** vibe's ImmutableDB was the legacy
   layout, and `ValidateAll` after an unclean stop is logged but not applied.
   That waits for m7.2.7 (#230) and m7.3.8, so these cycles mostly exercise
   the legacy store. The 104 lost adopted blocks, up to 12 a cut, were fetched
   again from the Haskell nodes.

## AppArmor profile smoke (2026-12-26)

The relays' `apparmor=unconfined` was replaced by the narrow
`vibe-devnet-lazyfs` profile (`infra/devnet/chaos/apparmor/`), installed on
the devnet host from commit `7b2d762a`. A short-slot run at `704ddce6`,
`MODE=power-loss SERVICE=haskell-relay CYCLES=2 SEED=14 MIN_S=10 MAX_S=30`,
on the chaos images above:

| Cycle | Class | Cut | Exit | Census | `LastShutdownUnclean` | Restart to resync |
|---|---|---|---|---|---|---|
| 1 | ledger-snapshot | timed-fallback | 137 | pass | traced | 3.7 s |
| 2 | timed | timed | 137 | pass | traced | 3.6 s |

`ok: true`, no failures. Both cuts dropped un-fsynced data (6,414 and 19,160
bytes), so the LazyFS mount was live under the profile. At the end the relay
was running and converged on the Haskell tip (slot 1920, block 51). Docker
refuses to start a container whose named profile is not loaded, so the run
also shows the profile was in force.
