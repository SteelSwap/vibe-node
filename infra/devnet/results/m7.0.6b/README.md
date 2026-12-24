# M7.0.6b live check: the long and the short devnet slot side by side

Plane VNODE-642. Run on the devnet host on 2026-12-24 (UTC), through
`infra/devnet/devnet-run` only, from commit `0cb0d7c3548a` of branch
`m7.0.6b-devnet-short-slot`. Both locks were free when the check started.
Every run was keyless (two Haskell 11.2.4 block producers, no vibe-node). The
files here are excerpts of each run's console output: the lock lines, the
checks and the timestamps. The compose progress output is left out, and the
lock directory is written as `$VIBE_DEVNET_DIR`.

| # | Time (UTC) | Run | Slot | File | Result |
|---|---|---|---|---|---|
| 1 | 02:50:52 to about 02:55:30 | smoke, then held until the marker of run 4 | long | `run-long.log` | smoke ok; 2 containers up after the smoke (02:52:11) and still 2 after the short runs (02:55:26); exit 0 |
| 2 | 02:52:06 to 02:53:14 | `smoke.sh` with `TIMEOUT=420`, `--duration 10m` | short | `run-smoke.log` | smoke ok, all five checks; exit 0 |
| 3 | 02:53:33 to 02:54:44 | overrun: two Haskell nodes, then a loop that ignores TERM; `VIBE_DEVNET_SHORT_MAX=60`, `VIBE_DEVNET_SHORT_GRACE=10` | short | `run-overrun.log` | stopped at the limit: TERM at 60 s, KILL 10 s later (exit 137), then the normal teardown |
| 4 | 02:55:02 to 02:56:55 | two Haskell nodes; sets a marker that ends run 1, then counts its own containers every 5 s for 90 s | short | `run-s3.log` | 2 containers before, during and after run 1's teardown (from about 02:55:26); exit 0 |

What it shows:

1. **Two devnets at once.** The long run held `LOCK` and the short runs held
   `short/LOCK` at the same time. Each `HOLDER` line names its own run, and
   the short one also says `slot=short`. Both smoke checks passed on their own
   devnets: tips agreed, both pools forged, the era was Conway and the
   header protocol version was 11.6.
2. **The short slot's sweeps leave the long devnet alone.** Three short runs
   each swept at start and at teardown while the long devnet was up. The long
   run counted its containers after its smoke and again after all three: 2
   and 2. Its node still answered `query tip` (block 86, epoch 4).
3. **The long slot's teardown leaves a short devnet alone.** Run 1 ended
   while run 4's devnet was up. Its teardown ran `compose down` and the long
   sweep (every `^vibe-devnet-` name). Run 4 counted 2 containers at every
   5-second sample through that teardown and at its end.
4. **The limit is enforced.** The overrun run's command ignored TERM, so the
   KILL after the grace stopped it 70 s after it started. The teardown then
   removed its devnet and freed the short slot (`short/HOLDER` empty), while
   the long run went on.
5. **No builds in the short slot.** Every short run used the images already on
   the host, and the log names each one with its image ID:
   `vibe-devnet-init:11.2.4` = `sha256:538ec180…` and the pinned
   `vibe-node/haskell-oracle:11.2.4` = `sha256:9ae7695c…`.

**Leftovers.** At 02:57:08 the host had no container, volume or network
named `vibe-devnet-*` or `vibe-devshort-*`. Both `HOLDER` and both `QUEUE`
files were empty, no run directory of these runs was left in `runs/` or
`short/runs/`, and the marker file was gone.

The same properties, plus the m7.0.6 `host-run.sh` that older branches ship,
the `--exclusive` ordering and the preflight hook, are covered without Docker
by `tests/conformance/devnet_lock/`. `--exclusive` and `VIBE_DEVNET_PREFLIGHT`
were not run live in this check.

## Re-check after the adversarial review

The review (commit `a0537dd0c367`) changed the short-slot docker wrapper, the
queue wait, which descriptors a command inherits and the preflight's output.
One more short-slot run checked the wrapper against the real compose file and
`smoke.sh` on the devnet host, on 2026-12-24 (UTC), with both locks free at
the start (`run-review-recheck.log`; image creation times are left out of
the excerpt):

| Time (UTC) | Run | Slot | Result |
|---|---|---|---|
| 04:42:55 to 04:44:17 | a command that checks it holds no lock descriptor, starts a detached `docker run -d` container without a name, tries `docker compose -p vibe-devnet-recheck`, then runs `smoke.sh` with `TIMEOUT=420` | short | no lock descriptor in the command; the container was named `<project>-run-...`; the other project was refused; smoke ok, all five checks; exit 0 |

**Leftovers.** At 04:44:39 the host had no container, volume or network
named `vibe-devnet-*` or `vibe-devshort-*` (the detached container was
removed by the teardown's sweep), both `HOLDER` and `QUEUE` files were empty
and both run directories were empty.
