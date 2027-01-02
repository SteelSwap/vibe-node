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

## Run B (2026-12-28): the re-run on the Haskell-format stores

**Verdict: vibe fails. After one power cut it never recovers, and it sits
on a block that is on neither Haskell node's chain.** The Haskell control passed
50 of 50 cycles. vibe passed cycles 1 to 42. After the cut of cycle 43 it
restarted onto the losing sibling of a one-block fork and stayed there. It
failed to resync after cycles 43, 44, 45 and 46, waiting 600 s each time.
The run was stopped on purpose during cycle 47, after the four failed
cycles (see "What is missing" below). This is the held re-run of the 50 vibe cycles (caveat 3
above). It also gives the devnet evidence that M7.2.6 and M7.2.7 wait for:
the Haskell-format VolatileDB and ImmutableDB with `nodeCheckIntegrity`,
and `ValidateAllChunks` and `ValidateAll` after an unclean stop.

The run is the wrapper's first live run
(`VIBE_POWER_LOSS=1 ... pytest -s --require-oracles tests/integration/devnet/test_power_loss.py`),
at commit `aed12879`, with the killcycle defaults (sync 10-60 s,
`ARM_TIMEOUT_S=60`, `LAZYFS_WRITEBACK_S=30`, `RESTART_TIMEOUT_S=600`,
`FINAL_TIMEOUT_S=600`, the default weights) and seed 1414. It took two
holds of the devnet lock, one after the other: the control from 18:27 to
19:11 UTC, then vibe from 19:12 to 20:37 UTC. `run-b.meta.json` names every
file and every image by ID:

| Image | ID |
|---|---|
| `vibe-node/haskell-oracle:11.2.4` (pinned; the producers, and the chaos Haskell relay's base) | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` |
| `vibe-devnet-chaos-haskell:11.2.4` (built at `aed12879`) | `sha256:5bc965529c7bd5de283a9d0b75fd9f8f78f9e37ff6da004f44318f6c7f49ffc1` |
| `vibe-devnet-chaos-vibe:local` (built at `aed12879`) | `sha256:86e05ab7af11603fc58f09ea9c35dac101ae1ce6fa790377990a80de7338ce96` |
| `vibe-devnet-vibe-node:local` (built at `aed12879`) | `sha256:64462c72fc87dfe2c06c04ef8ee63a3cfafa20c80a20495e7261506487b88c13` |
| `vibe-devnet-init:11.2.4` (built at `aed12879`) | `sha256:2049e1802d54db356072c6fc303ae598b88df23a63df074245085b7fd54b0440` |

The teardown printed the two chaos images' IDs and revisions and tagged
each image `<repo>:aed12879e59a`. That confirms the wrapper's chaos-image
record live, which before this run had been checked only against the docker
stub.

| Run | Service | Cycles run | ok | Cuts (fault / timed / timed-fallback / died) | Cuts that dropped data | Un-fsynced bytes dropped (p50, max) | Lost adopted blocks | Restart to resync (p50, max, n) | Resync timeouts | Exit at the cut |
|---|---|---|---|---|---|---|---|---|---|---|
| run B | `haskell-relay` (control) | 50 of 50 | **yes** | 36 / 5 / 9 / 0 | 43 | 11,392, 46,067 | n/a | 3.5 s, 3.8 s, 50 | 0 | 1 in 35, 137 in 15 |
| run B | `vibe-relay` | 46 of 50 | **no** | 32 / 5 / 9 / 0 | 37 | 9,843, 36,363 | 264 (up to 18 a cut) | 3.4 s, 3.6 s, 42 | 4 (cycles 43-46) | 137 in 46 |

The control ended on both Haskell nodes' tip (slot 26214, block 857). In all
96 cycles the census passed with the clean-shutdown marker gone, the restart
traced `LastShutdownUnclean`, and no node stopped before its cut. vibe's
copy of what the volume held opened with the node's own storage code every
time (the killcheck verdict `pass` in 46 of 46). `ledger-snapshot` again
never fired; its 9 cycles were cut by the clock.

### What went wrong in cycle 43

At slot 22833 the two Haskell producers forged sibling blocks on block 743
(`f2f1b47c`): haskell-node-2 forged `d302fcec`, haskell-node-1 forged
`ed2cd84a`. Haskell-node-2 adopted its own block, then switched to
`ed2cd84a` by the Praos VRF tiebreak (`SwitchedToAFork`: equal block
numbers, a lower `tieBreakVRF`). haskell-node-2 then forged block 745 on
`ed2cd84a` (`run-b-fork-744.haskell.jsonl`, the producers' own traces; the
frozen traces stop at that successor). vibe followed the Haskell chain: its
tip before the cut was block 748 (`89549502`), and the cut lost block 749
(`e904c698`), both recorded on vibe's selected chain in cycle 43's line of
`run-b-vibe-relay.cycles.jsonl`. That blocks 745 to 749 descend from
`ed2cd84a` comes from the host logs at run time, which are not frozen here.

The cycle-43 cut was a `volatile-block` fault. It dropped 6,167
un-fsynced bytes, and with them block 749, the only adopted block lost. The
ImmutableDB tip was block 743. The VolatileDB still held both siblings and
blocks 745 to 748 on `ed2cd84a` (752 blocks in all). After the restart
(`run-b-vibe-relay.cycle-043.log`):

1. **Initial chain selection took a one-block dead end over the five-block
   Haskell chain.** Haskell's `initialChainSelection` (ChainSel.hs:135-217)
   builds every maximal chain from the ImmutableDB tip through the
   VolatileDB's successor map (`constructChains`, `maximalCandidates`) and
   keeps the best by `preferAnchoredCandidate`. On this database that is
   `ed2cd84a` to 748, five blocks, chosen on block number alone. vibe's
   legacy `initial_chain_selection` (`storage/chaindb.py`) walks greedily
   instead: at each block it takes one successor, the highest block number
   and then the highest slot, keeping the first of a tie in hash order. At
   block 743 the two siblings tie on block number and slot, and `d302…`
   sorts before `ed2c…`, so the walk took `d302fcec`. That block has no
   successor, and the walk stopped there ("chain walk from anchor found 1
   blocks (successors at anchor: 2)"). The fallback has no VRF tiebreak
   either, but here none was needed: the candidates differ in length.
2. **Chain-sync then never finds an intersection.** vibe resumed chain-sync
   from one known point, its tip `d302fcec` ("Resuming chain-sync from 1
   known points"). haskell-node-1 answered that there was no intersection,
   about once a second (19:51:45.227 and 19:51:46.236 in the frozen 10 s of
   log). The cycle 44, 45 and 46 lines of `run-b-vibe-relay.cycles.jsonl`
   record the node still at `d302fcec` before each of their cuts, the last
   at 20:26 UTC, so it stayed there until the harness stopped (the full host
   log, which repeats the answer throughout, is not frozen). Haskell's `findIntersection` offers
   `AF.selectPoints (mkOffsets k (AF.length ourFrag))` (ChainSync/Client.hs:1050-1061,
   2039-2043). The last offset is the fragment's length, which is the
   anchor point (AnchoredFragment.hs:389-391), so a Haskell node always
   offers the ImmutableDB tip too. Here that would have intersected at
   block 743, and vibe would have fetched the Haskell chain again. vibe's legacy point list
   (`node/run.py`, the "Resuming chain-sync" block) skips the offset equal
   to the fragment length, so it never offers the anchor.

Together the two differences hang the node for good. The first makes
vibe restart on a different tip from the one Haskell would select on the
same database: a chain-selection disagreement. The second means it can never
leave a tip the peers do not have. The node never stopped and needed a human to recover:
cycles 44 to 46 restarted it onto the same `d302fcec` each time.

Both are on the legacy live path that the C2 cutover replaces. The new
`chainsync_client.mk_offsets` follows Haskell (M7.7.8, NET-14). It goes live
in M7.7.12. The ported ChainSel `initialChainSelection` (M7.6.6) goes live in
the ChainDB cutover (M7.6.9). Neither is fixed here.

### Other observations

- **H2 still holds.** The praos nonce cache was unreadable after 36 of 46
  cuts and absent after 3. Every start logged `Discarding corrupt
  praos_state.cache.json`. The owner is M7.6.9 (VNODE-710).
- **H3, partly.** On a storage failure vibe now ends its threads. In cycle
  43 the addBlock runner's `FileSystemError` raised `ExceptionInLinkedThread`
  and the receive, serve and chain-selection threads stopped. But every
  vibe cut still exited 137 (killed), where cardano-node exited 1 by itself
  in 35 of 50 (VNODE-711).
- **The fault arming of `a12bd210` works.** Run B is the first devnet run
  after it. Every targeted `immutable-chunk` and `volatile-block` cut fired
  as a LazyFS fault: 36 in the control, 32 in vibe.

### What is missing

- **Cycles 47 to 50 and vibe's final comparison.** The run was stopped
  deliberately, by the coordinator's decision after the failure: the session
  coordinating the lane sent the harness a SIGTERM at 20:36:31 UTC, and
  `killcycle.sh` stopped during cycle 47's restart wait at 20:36:57 UTC
  (exit 143). Its exit trap wrote the partial `report.json`, marked
  aborted, and `devnet-run` tore the project down. The node had been stuck
  on `d302fcec` for 45 minutes by then. With four failed cycles already
  recorded, the missing four could not change the verdict. (The run's own
  agent first logged the signal as coming from an unknown sender; it was
  this stop.)
- **A Haskell-run initial chain selection over this VolatileDB.** The proof
  that Haskell picks `ed2cd84a` is its own `SwitchedToAFork` at slot 22833,
  the same select-view comparison, not a cardano-node restart on the same
  database. Before the stop, a copy of vibe's database as it stood stuck on
  block 744 was taken, with the run's genesis files, configuration and
  topology (no keys), vibe's full log and the per-cycle results. It is kept
  on the devnet host outside the run tooling's retention, not in the
  repository, for M7.6.9d's regression gate: the ported initial chain
  selection must select the Haskell chain from it. Haskell's own selection
  over the same database can be run on it there.

## Run C (2026-12-29): the re-run after the ChainDB cutover

**Verdict: vibe passes 50 of 50, and so does the Haskell control.** After
every power cut vibe reopened its database, resynced, and ended on both
Haskell nodes' tip (slot 29173, block 963, `b6e24bfe…`). Run B's failure
(the cycle-43 dead end) did not recur.

The run used run B's command, seed and killcycle defaults, at commit
`59c18a2b`. That commit is main `2ad6ef36` (the M7.6.9d cutover: the ported
`initialChainSelection` and the ChainDB on the Haskell-format stores) plus
the M7.6.9f fetched-block fix, so it has the node code of main `6dea3bd5`.
M7.7.12c (the N2N diffusion cutover) was not merged yet. The control's lane
started at 19:03 UTC, vibe's at 19:47 UTC, and the run ended at 20:38 UTC.
`run-c.meta.json` names every file and every image by ID:

| Image | ID |
|---|---|
| `vibe-node/haskell-oracle:11.2.4` (pinned; the producers, and the chaos Haskell relay's base) | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` |
| `vibe-devnet-chaos-haskell:11.2.4` (built at `59c18a2b`) | `sha256:b28ab873aded7c7558516242974bb1f3818af9b9bdfac90976537598cf958308` |
| `vibe-devnet-chaos-vibe:local` (built at `59c18a2b`) | `sha256:cf5565cba66d6add7287f5a34021ffe0f4ea9be348ffeaf91f31fff2e8c95669` |
| `vibe-devnet-vibe-node:local` (built at `59c18a2b`) | `sha256:361371ad4c796c9c970223d724c23c98c1073514e12f4244e3e0d2dcdc9489ce` |
| `vibe-devnet-init:11.2.4` (built at `59c18a2b`) | `sha256:29ee613cb2a02ea8a059163af248ad89fb185161f62273459eecfbe1a7827b98` |

| Run | Service | Cycles run | ok | Cuts (fault / timed / timed-fallback / died) | Cuts that dropped data | Un-fsynced bytes dropped (p50, max) | Lost adopted blocks | Restart to resync (p50, max, n) | Resync timeouts | Exit at the cut |
|---|---|---|---|---|---|---|---|---|---|---|
| run C | `haskell-relay` (control) | 50 of 50 | **yes** | 36 / 5 / 9 / 0 | 44 | 16,921, 52,871 | n/a | 3.5 s, 3.8 s, 50 | 0 | 1 in 30, 137 in 20 |
| run C | `vibe-relay` | 50 of 50 | **yes** | 36 / 5 / 9 / 0 | 46 | 11,905, 46,029 | 261 (up to 24 a cut) | 3.4 s, 6.4 s, 50 | 0 | 137 in 50 |

In all 100 cycles the census passed with the clean-shutdown marker gone, the
restart traced `LastShutdownUnclean`, and the node was running at its cut.
vibe's copy of what the volume held opened with the node's own storage code
every time (the killcheck verdict `pass` in 50 of 50). Every targeted
`immutable-chunk` and `volatile-block` cut fired as a LazyFS fault (36 in
each lane).

- **Lost adopted blocks are allowed.** The invariant is that the node
  reopens and re-converges with no intervention, not that it keeps blocks it
  never fsynced; each resync brought vibe back to the Haskell nodes' chain.
  The control's figure is n/a, as in runs A and B.
- **vibe resyncs a little slower.** Its p95 was 6.3 s against the control's
  3.7 s, and its mean 4.63 s against 3.5 s. The resync bar is 600 s.
- **H3 still holds in part (VNODE-711).** A storage fault now ends vibe's
  threads through the linked-thread registry: the tail of vibe's log shows
  `ExceptionInLinkedThread` from `ChainDB.copyToImmutableDBRunner` and
  `ChainDB.addBlockRunner` on a LazyFS `FsError`. But every vibe cut still
  exited 137 (killed), where cardano-node exited 1 by itself in 30 of 50.
- **`ledger-snapshot` still never fired.** Its 9 cycles were cut by the
  clock (`timed-fallback`), because the devnet's default snapshot policy
  writes no snapshot within a cycle. The C2 battery runs this lane on a
  devnet made with `init_env.py --ledgerdb-snapshots 100,0` (M7.0.6c) so
  those cuts can land.
- **What is left.** The same run on the C2 train, after M7.7.12c, as the C2
  battery's `power-loss-control` and `power-loss-vibe` steps.

## Run D (2026-12-30): the re-run on the C2 train

**Verdict: vibe passes 50 of 50, and so does the Haskell control, with
`ledger-snapshot` cuts landing as faults for the first time.** After every
power cut vibe reopened its database, resynced, and ended on both Haskell
nodes' tip.

The runs are the C2 battery's `power-loss-control` and `power-loss-vibe`
steps, as two batteries so that a devnet halt voids only one
(`c2-powerloss-control.toml` and `c2-powerloss-vibe.toml` at the run's
commit; on main the same two steps are in `batteries/c2.toml`). Both ran
through `devnet-run` at commit `bd82b818`, the m7.int.c2 re-cut of
2026-12-30, with seed 1414 and the killcycle defaults (vibe with
`RESTART_TIMEOUT_S=300` and `FINAL_TIMEOUT_S=300`). Each ran on its own
devnet, made with `init_env.py --ledgerdb-snapshots 100,0` (M7.0.6c). The
control's lock was taken at 06:22:53Z, vibe's at 06:59:22Z.

That commit has 48 of the 57 commits of M7.7.12c's PR #354, the N2N
diffusion cutover. The nine it lacks are docs-only status updates, merges
of main, the uplc pin restore, and `9c2d57e25`, which fixes vibe-core STM's
commit lock when an asynchronous exception lands inside a commit. A power
cut is a SIGKILL of the container and recovery is a fresh process, so an
in-process lock leak cannot carry across a cut: the verdict stands, but the
run did not exercise that fix. `run-d.meta.json` names every file and every
image by ID:

| Image | ID |
|---|---|
| `vibe-node/haskell-oracle:11.2.4` (pinned; the producers, and the chaos Haskell relay's base) | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` |
| `vibe-devnet-chaos-haskell:11.2.4` (built at `bd82b818`, both runs) | `sha256:171ad8a6619e4eb229014b1c7611283a7c057a42130d50ecf78e19508c353c77` |
| `vibe-devnet-chaos-vibe:local` (built at `bd82b818`, vibe's run) | `sha256:921433d733d8c165da6431f14474fbd4ef48da3b869247d23b0fb9dcf298b7e5` |

| Run | Service | Cycles run | ok | Cuts (fault / timed / timed-fallback / died) | Cuts that dropped data | Un-fsynced bytes dropped (p50, max) | Lost adopted blocks | Restart to resync (p50, max, n) | Resync timeouts | Exit at the cut |
|---|---|---|---|---|---|---|---|---|---|---|
| run D | `haskell-relay` (control) | 50 of 50 | **yes** | 45 / 5 / 0 / 0 | 44 | 29,399, 81,560 | 0 | 3.5 s, 3.8 s, 50 | 0 | 1 in 41, 137 in 9 |
| run D | `vibe-relay` | 50 of 50 | **yes** | 45 / 5 / 0 / 0 | 46 | 41,698, 89,352 | 363 | 3.4 s, 6.2 s, 50 | 0 | 137 in 50 |

By class, in both lanes: `immutable-chunk` 27 faults, `volatile-block` 9
faults, `ledger-snapshot` 9 faults, `timed` 5. In all 100 cycles the census
passed, the restart traced `LastShutdownUnclean`, the node was running at
its cut, and the check passed (50 of 50 in each lane). The control ended on
block 712 (slot 21500, `42dd9bed…`) and vibe on block 837 (slot 24413,
`e00688bf…`), each equal to both Haskell producers of its own devnet.

- **`ledger-snapshot` cuts now fire.** With the snapshot policy, all 9
  `ledger-snapshot` cycles in each lane were LazyFS faults, none
  `timed-fallback`. The cut Haskell relay's log has no
  `ImplausibleSnapshotPolicy` warning (the producers' logs were not kept).
- **Lost adopted blocks, both sides.** The measure M7.0.6c added counts the
  control too: 0 for the control, 363 for vibe over the 50 cuts. The
  invariant is reopening and re-converging without intervention, which both
  meet; the paired comparison of what each node loses is VNODE-806's.
- **H3 still holds in part (VNODE-711).** After LazyFS fires, the Haskell
  relay's store I/O fails (`FsError`, `FsOther` "Connection aborted" on an
  immutable chunk, `FsInvalidArgument` "Socket not connected" on
  `db/clean`), `ExceptionInLinkedThread ... UnexpectedFailure
  (FileSystemError ...)` reaches `Startup.DiffusionInit.DiffusionErrored`,
  and the process exits 1: in 41 of 50 cycles it stopped before the
  harness's kill. vibe was killed (137) in all 50, and the kept tail of its
  log has no error line. The harness polls every 0.2 s for LazyFS's kill
  line and sends SIGKILL right after (`killcycle.sh`), so 137 means vibe had
  not stopped within that window. No verdict differs: both reconverged in
  every cycle.
