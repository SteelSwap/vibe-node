# Smoke battery records (off-plan, VNODE-774)

One run of `infra/devnet/batteries/smoke.toml` through `infra/devnet/devnet-run`
(long slot, `conway` profile, commit `8880b571`), on 2026-12-28 from 23:22:28Z
to 23:25:29Z: `infra/devnet/scripts/battery.sh` on two Haskell 11.2.4 nodes
(image `sha256:9ae7695c...`, the pinned toolbox). The files are the runner's
own records, copied as written: `battery.json`, `steps.json`, `images.json`,
`env.json` and each step's `record.json` (the drivers' `output.log` and
`setup.log` stay on the host). Nothing here names the host, a path or an
address.

Every outcome is the one the manifest asks for, so this run is the pass. The
battery's exit is 1 because one step fails on purpose.

| # | Step | Kind | Verdict | What happened |
|---|---|---|---|---|
| 01 | `chain-at-20` | passive | pass | both Haskell nodes reported one tip, block 20 at slot 522 (`54a6ce33...`), over N2N chain-sync after 66 s; the needle `AddedToCurrentChain` counted 21 lines in each node's log over the window, `Exception` 0 |
| 02 | `tip-node-1` | read-only, group `tips` | pass | `cardano-cli query tip` on haskell-node-1: Conway, block 20 |
| 03 | `tip-node-2` | read-only, group `tips` | pass | the same on haskell-node-2, run concurrently with 02 (one start time, 23:24:13.615Z) |
| 04 | `wants-f-one` | passive, `requires = { f = 1 }` | void | refused before running: `env mismatch: f wants 1, /env has 0.05`; the battery went on |
| 05 | `deliberate-fail` | read-only | fail | the driver wrote a fail summary and exited 1 |
| 06 | `fresh-node-2` | destructive, `wipe_volumes = ["node2"]` | pass | the runner stopped and removed haskell-node-2's container and removed its `node2` volume; the driver started the service again on an empty volume |
| 07 | `agree-after-wipe` | passive | pass | the fresh haskell-node-2 resynced from haskell-node-1: one tip at block 30, slot 1258 (`b675d776...`) |
| 08 | `stop-node-2` | destructive | pass | `docker compose stop haskell-node-2` |
| 09 | `tip-node-2-after` | read-only | void | not run: `voided by stop-node-2: haskell-node-2 broke there` (`voided_by` = `stop-node-2`) |
| 10 | `tip-node-1-after` | read-only | pass | a step that needs only haskell-node-1 still ran: block 30 |

No container restarted during a passive step and haskell-node-1's tip never
stalled for the 120 s limit. The images did not change during the run, so
`images.json` has only its start entry.

## Re-runs after the review fixes (commit `732a886a`, 2026-12-29)

- Long slot, 01:52Z: the same ten outcomes and exit 1. The `node2` wipe now
  checks the name against every profile's volumes first; `node2` is declared,
  so step 06 wiped and passed as before.
- Short slot with a 60 s limit, 01:58Z: the slot's TERM reached the runner
  before the first step finished. Every step was recorded void "battery
  stopped: signal SIGTERM", `battery.json` was written with exit 2, and after
  the teardown no step process, container or volume of the run was left.

These two runs are summarised from the runner's printed table; their record
files stayed on the host and are not copied here.
