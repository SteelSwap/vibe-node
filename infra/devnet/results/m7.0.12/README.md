# Devnet scenario results (m7.0.12)

These are runs of `infra/devnet/scripts/scenario.sh` through
`infra/devnet/devnet-run`, on the `conway` profile (k = 5, f = 0.05, 0.1 s
slots, 500-slot epochs). Two Haskell 11.2.4 block producers ran, plus the
node under test in pool 3's place: the keyless Haskell `haskell-subject`
(the control) or vibe-node's keyless `vibe-relay`. Each file is the compact
report a run prints (`SCENARIO-REPORT`), one per scenario and run:

- `control-a-*` are Haskell controls in the short slot (no image built);
- `run-b-*` are one long-slot hold: each scenario's control, then vibe, on
  fresh devnets, with the vibe image built from the run's commit;
- `control-c-producer-partition-seed7` is the partition control again after
  the early-heal fix.

Nothing here records the host or the project's session label. Times in a
report are seconds since the Unix epoch (`events` are relative to the
timeline's `begin`).

| Run | Commit | Images |
|---|---|---|
| control-a `producer-partition`, `relay-isolate` | `fe395075` | `vibe-node/haskell-oracle:11.2.4` = `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` (pinned) |
| control-a `relay-bridge` | `2d12221e` | the same |
| control-a `relay-late-join`, `relay-restart`, `relay-steady`; run-b (all six) | `9cfaa044` | the same; vibe `vibe-devnet-vibe-node:local` = `sha256:28c49f7affbf565dc2b2cd74e208e5fa9103850e7fc9c2d0599b3a2bd9c2060a`, built by run-b from `9cfaa044` |
| control-c `producer-partition` | `c0586e06` | the Haskell image above |

## Summary (seed 7)

| Scenario | Haskell control | Its effect | vibe (run-b) |
|---|---|---|---|
| `relay-steady` | **ok** in a and b: 298/298 and 299/299 rounds agreed, settled 1.6 s after start | n/a | **fails**: 0/180 rounds agreed, never settled (NET-9) |
| `relay-late-join` | **ok** in a and b (start at +177.1 s): 239/239 agreed, settled 1.5 s after the late start | n/a | **fails**: 0/120 agreed (NET-9) |
| `relay-restart` | **ok** in a and b: three restarts, settled 0.5-2.0 s after each, every judged window agreed | n/a | **fails**: never settled after the start or any restart (NET-9) |
| `relay-isolate` | a: **failed** (one stall-watchdog trip on the isolated relay, see below); b: **ok**, 218/218 agreed, settled 0.8 s after the rejoin | the relay fell 10 (a) and 13 (b) blocks behind | **fails**: never settled (NET-9); no lag measured, as vibe never reported a tip |
| `relay-bridge` | **ok** in a and b (cut 66.3-246.3 s): producers never apart, settled 0.5 s after the cut ended | 63 (a) and 50 (b) blocks crossed the bridge | **fails**: producers apart for 159 s of the 180 s bridge (47 forks), 24 blocks crossed; no common head at the end |
| `producer-partition` | a: **ok**, forked (depths 3 and 5), heal at the 15.9 s limit; b: ok but **not exercised** (no fork: the heal came at the limit, before any block on one side); c: **ok**, forked one block each side, healed early 5.1 s after the cut, settled 0.85 s later | a, c: a real fork | **fails** (never settled; NET-9), but does not count: its control in b was not exercised |

Every control's Haskell producers traced no `ChainSync.Client.Exception`
and no `AddBlockValidation.InvalidBlock`, and nothing else at Warning or
above. The control subject traced only its three startup warnings
(`ImplausibleSnapshotPolicy`, `InsecureLocalSocket.Permissions`,
`WarningDevelopmentNodeToNodeVersions`; four of each in `relay-restart`, one
per start), plus one `BlockchainTime.CurrentSlotUnknown` in control-a
`relay-isolate`. In the vibe runs the producers traced no hard namespace
either, and at Warning only `InsecureLocalSocket.Permissions` (one per
producer in `relay-bridge` and `relay-late-join`, a startup trace).
run-b's `producer-partition` report was written before the `vibe_counts`
change and still says `true`; by the rule now it does not count. vibe started keyless every time (`keyless_start`), with no Python
traceback. Every control converged at the end on the first independent probe
(`probe_tip.py`).

`partition_risk` for the seed-7 partition (15.9 s at most, 0.1 s slots,
f = 0.05, each side half the stake): 2.7 blocks per side on average; the
chance one side forges more than k = 5 is 0.056, both sides 0.0032.

## What the runs changed in the harness

- **control-a `producer-partition`** (at `fe395075`) forked, but healed at its
  limit: the early-heal condition read the monitor's samples with `docker
  exec cat`, and the run recorded no early heal. From `2d12221e` the runner
  copies the samples out with `docker cp` and counts its polls.
- **run-b `producer-partition`** then showed `polls: 0`: the timeline slept
  until the action's limit before the condition's loop began, so the heal
  could not come early, and this control did nothing. `c0586e06` waits for
  the earliest moment (`due_at`); control-c healed early on its first poll.
  The vibe result next to an unexercised control no longer counts
  (`vibe_counts` needs `exercised`).
- **control-a `relay-isolate`** failed one judge: the isolated Haskell relay
  saw no block for its 31 s cut plus the 24.7 s it took to reconnect, past
  the 60 s stall timeout (`chainStallWatchdog`, ChainWatchdog.hs:93-169).
  An isolated node stalls by design: from `9cfaa044` the watchdog is off
  from an isolation's cut until every node met again, and on everywhere
  else. Judged again with that rule, the same rounds pass; the run is the
  test fixture `tests/conformance/scenarios/recorded/relay-isolate-7-haskell/`.
  run-b's control passed with it live.

## vibe's failures (recorded, not fixed here)

| Failure | Seen in | Owner |
|---|---|---|
| The monitor's chain-sync follower intersects vibe at Origin, and the first header vibe then sends does not have genesis as its parent (`UnexpectedPrevHash`, a different recent hash on each reconnect). The follower never accepts a tip from vibe, so no round agrees and no settle is reached. vibe itself synced from both producers (its ChainDB adopted the chain). This matches the chain-sync server finding (FindIntersect answered at Origin, then headers from elsewhere): the m7.0.7 monitor runs saw the same server from `cardano-cli ping`. | every vibe run before m7.7.7e; fixed in its re-run | m7.7.7 chainsync-blockfetch-servers (NET-9, LIVE-6) |
| As the producers' only path, vibe did not carry their blocks: they were apart 159 s of 180 s and on different tips at the end. The producers traced nothing at the default configuration's filters about the link (their chain-sync client traces only at Warning and above). The same chain-sync server is the first suspect; the run does not show which side stops. | run-b `relay-bridge`; still in the m7.7.7e re-run | m7.7.12 n2n-diffusion-wiring (NET-7, CDB-12): the m7.7.7e server port did not fix it |

A vibe pass needs these fixed, then this battery (`scenario.sh --all --seed
7`) again in the long slot.

**Re-run with m7.7.7e (VNODE-735):** the seed-7 battery in the long slot,
with every control passing and every vibe result counted. vibe passes five of
six: `relay-steady`, `relay-late-join`, `relay-restart`, `relay-isolate` and
`producer-partition`. So the first row above is fixed by m7.7.7e's chain-sync
server. `relay-bridge` still fails (producers apart 144 s, 18 blocks across):
vibe's legacy peer manager runs chain-sync from its first connected peer
only, so with the producers cut apart the second producer's chain never
enters vibe. That is the second row's m7.7.12 branch (NET-7, CDB-12). The
reports and their reproduction are in
[`vibe-7.7.7e/`](vibe-7.7.7e/README.md).

**Re-run after the m7.7.12c cutover (VNODE-567): pending.** Since m7.7.12c
vibe runs a chain-sync and a block-fetch client for every peer it dials
(`node/static_peers.py`, `node/n2n_apps.py`), and one fetch decision over
every peer's candidate, so with the producers cut apart both producers'
chains enter vibe. The acceptance is `scenario.sh relay-bridge` passing
(NET-7) and `scenario.sh --all --seed 7` giving 6 of 6, against the 5 of 6
of the m7.7.7e re-run. The run, its reports and its reproduction go in a
`vibe-7.7.12c/` folder beside `vibe-7.7.7e/`, and this paragraph is replaced
by its result.

## Reproduce

```bash
# The controls (short slot, no image built)
infra/devnet/devnet-run --slot short --purpose "m7.0.12 relay-bridge control" --duration 15m \
    -- infra/devnet/scripts/scenario.sh relay-bridge --seed 7 --subject haskell
# Control then vibe, every scenario (long slot: builds the vibe image)
infra/devnet/devnet-run --purpose "m7.0.12 scenarios" --duration 2h30m \
    -- infra/devnet/scripts/scenario.sh --all --seed 7
```
