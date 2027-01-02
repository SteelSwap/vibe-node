# M7.0.6c C2 battery tooling: one devnet run of the kill-cycle adapter and the tx-load step (VNODE-778)

These are the records of the `c2-rest` battery of the m7.int.c2 rehearsal. It
ran through `infra/devnet/devnet-run` on the devnet host, on the `conway`
profile, at the C2 train head of that day (commit `0b492999`), on 2026-12-30
from 06:40:34Z to 09:52:55Z. The battery was `infra/devnet/scripts/battery.sh`
with the C2 steps that were left to run after the earlier rehearsal batteries.
M7.0.6c's acceptance asks for one short devnet battery run of the kill-cycle
adapter and the tx-load step, with its summary committed. This is that run.

The files are the runner's own records: `battery.json`, `steps.json`,
`images.json`, `env.json` and, for the three steps kept here, each step's
`record.json` and `summary.json`. Two changes were made when copying them. The
session label in the project name is elided (`vibe-devnet-<session>-...`), and
the host's log directory is written `$DEVNET_LOG_DIR`. The drivers'
`output.log`, `setup.log`, the node logs and the records of the other steps
stay on the host. The rehearsal's own verdict, and the records of its other
steps, belong to the C2 train.

## Images

| Role | Image | ID |
|---|---|---|
| Haskell nodes (`haskell-node-1`, `haskell-node-2`) | `vibe-node/haskell-oracle:11.2.4` (pinned) | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` |
| vibe-relay | `vibe-devnet-vibe-node`, built from `0b49299961ae` by the run | not recorded |

`images.json` records the Haskell nodes by ID at the start. The run tagged the
vibe image it built as `vibe-devnet-vibe-node:0b49299961ae` at teardown,
without printing its ID, and that per-commit tag has since been retired by
`devnet-run`'s tag retention. So the vibe side is pinned only by the commit
it was built from. The tx-load step touches only the Haskell nodes. The kill
cycles drive vibe-relay.

## Steps kept here

| # | Step | Kind | Verdict | What happened |
|---|---|---|---|---|
| 02 | `chain-at-20` | passive | pass | Both Haskell nodes reached one tip at block 20 or later. This step is kept as the tx-load step's precondition. |
| 03 | `tx-load` | state-changing | pass | `battery_steps/tx_load.sh` (M7.0.6c) ran `scripts/tx_load.py` for 600 s at 2 tx/s, one chain of simple Conway payments per Haskell node (2 ADA each, fee 0.5 ADA), submitted over node-to-client LocalTxSubmission. Submitted 1,200, accepted 1,200, rejected 0, orphaned 0, errors 0, starved 0, and 1,190 confirmed on chain by the end (595 per node). Each node's chain was picked up from the node once (`resyncs` 1). No fork dropped a tx-load parent, so the orphan path was not exercised. |
| 09 | `kill-218-rerun` | destructive | pass | `battery_steps/killcycle_step.sh` (M7.0.6c, the kill-cycle adapter) ran `killcycle.sh` as a battery step on the battery's compose files: 100 process-kill cycles (SIGKILL) of vibe-relay, seed 2117046936, each after 10-60 s of sync (uniform, from the seed), each checked by `killcheck`. 100 checks passed, 0 failed, 0 errors, no resync timeout, no self-exit. `unlinked` (the M7.2.6c `parent_of` re-check) was 0 on every cycle, against a limit of 0. Restart to resync took 7.0-20.2 s (mean 9.0 s, p95 10.2 s). At the end, vibe-relay and both Haskell nodes were on one tip: block 3886, slot 115193, `fdd8f8a4...`. The adapter wrote `summary.json` from `report.json` and left vibe-relay running. |

The battery's exit is 1 because step 08, `scenarios-seed-7`, failed in this
run. Its `relay-restart` scenario's Haskell control failed (both producers
logged `Forge.Loop.NoLedgerView` 244 times), while vibe's run of it passed; the
other five scenarios passed on both sides. The seed-7 scenarios passed on their
rerun later that day. `steps.json` and `battery.json` list all nine
steps and their verdicts. Only 02, 03 and 09 are M7.0.6c's.

## Files

- `battery.json`, `steps.json`, `images.json`, `env.json`: the battery's records. `env.json` includes the ledger-snapshot policy `init_env.py --ledgerdb-snapshots` wrote (M7.0.6c): `Interval` 100, no delays.
- `02-chain-at-20/`, `03-tx-load/`: each step's `record.json` and `summary.json`. `03-tx-load/tx-load.json` is `tx_load.py`'s own summary.
- `09-kill-218-rerun/`: the step's `record.json`, `summary.json` and the adapter's `killcycle-step.json`. `killcycle/` holds `killcycle.sh`'s `report.json`, `final.json` and `cycles.jsonl`. The vibe log and adoption log stay on the host.

## Reproduce

```
infra/devnet/devnet-run --ref <commit> --purpose "M7.0.6c C2 tooling" --duration 4h -- \
    infra/devnet/scripts/battery.sh infra/devnet/batteries/c2.toml
```

`c2.toml` is the whole rehearsal battery. A short run of only these steps can
use a manifest with the `chain-at-20`, `tx-load` and `kill-218-rerun` entries
of `c2.toml`.
