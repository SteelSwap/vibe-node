# Smoke battery records (off-plan, VNODE-774)

These are the records of one run of `infra/devnet/batteries/smoke.toml` through
`infra/devnet/devnet-run`. It ran in the long slot on the `conway` profile, at commit `ebc9879f`, on
2026-12-29 from 02:09:52Z to 02:12:26Z. The battery was
`infra/devnet/scripts/battery.sh` on two Haskell 11.2.4 nodes (image
`sha256:9ae7695c...`, the pinned toolbox). The run held both of the
host's suite slots. The files are the runner's own records, copied as
written: `battery.json`, `steps.json`, `images.json`, `env.json` and each
step's `record.json`. The drivers' `output.log` and `setup.log` stay on
the host. Nothing here names the host, a path or an address.

Every outcome is the one the manifest asks for, so this run is the pass. The
battery's exit is 1 because one step fails on purpose.

| # | Step | Kind | Verdict | What happened |
|---|---|---|---|---|
| 01 | `chain-at-20` | passive | pass | Both Haskell nodes reported one tip over N2N chain-sync after 73 s: block 21 at slot 595 (`f6b925e7...`). Over the window the needle `AddedToCurrentChain` counted 22 lines in each node's log, and `Exception` counted 0. |
| 02 | `tip-node-1` | read-only, group `tips` | pass | `cardano-cli query tip` on haskell-node-1: Conway |
| 03 | `tip-node-2` | read-only, group `tips` | pass | The same on haskell-node-2, run concurrently with 02 (both started at 02:11:10.040Z). |
| 04 | `start-tipmon` | passive, group `starts`, `starts = ["tipmon"]` | pass | Brought up tipmon (monitor profile) on its first start. The restart check left tipmon out of the group's window. |
| 05 | `tip-beside-start` | read-only, group `starts` | pass | A tip query on haskell-node-1, run concurrently with 04 (both started at 02:11:11.150Z), and not voided by tipmon's start. |
| 06 | `restart-tipmon` | state-changing, `starts = ["tipmon"]` | void | Refused before running, with the reason `would restart a running service: tipmon`. |
| 07 | `wants-f-one` | passive, `requires = { f = 1 }` | void | Refused before running, with the reason `env mismatch: f wants 1, /env has 0.05`. The battery went on. |
| 08 | `deliberate-fail` | read-only | fail | The driver wrote a fail summary and exited 1. |
| 09 | `fresh-node-2` | destructive, `wipe_volumes = ["node2"]` | pass | The runner stopped and removed the containers using `node2` (haskell-node-2, and tipmon, which mounts it), then removed the volume. The driver started haskell-node-2 again on an empty volume. |
| 10 | `agree-after-wipe` | passive | pass | The fresh haskell-node-2 resynced from haskell-node-1, to one tip at block 30, slot 1322 (`348204f9...`). |
| 11 | `stop-node-2` | destructive | pass | `docker compose stop haskell-node-2` |
| 12 | `tip-node-2-after` | read-only | void | Not run, with the reason `voided by stop-node-2: haskell-node-2 broke there` (`voided_by` = `stop-node-2`). |
| 13 | `tip-node-1-after` | read-only | pass | A step that needs only haskell-node-1 still ran. |

No container restarted during a passive step outside a `starts` service, and
haskell-node-1's tip never stalled for the 120 s limit.

## Earlier runs

The first run (commit `8880b571`, 2026-12-28, 23:22-23:25Z) had steps 01-03
and 07-13 only, and gave the same outcomes for them.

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
