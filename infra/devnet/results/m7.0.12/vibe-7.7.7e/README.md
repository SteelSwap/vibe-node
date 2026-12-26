# Seed-7 scenario battery with M7.7.7e (VNODE-735)

This re-runs the M7.0.12 battery (`scenario.sh --all --seed 7`, see the
parent [README](../README.md) for the scenarios and the judge) on the
`conway` profile: k = 5, f = 0.05, 0.1 s slots, 500-slot epochs. It checks
M7.7.7e, where the legacy chain-sync follower streams the ImmutableDB and the
legacy block-fetch server streams ranges one block at a time. In the first
battery (run-b in the parent README) vibe-node failed all six scenarios, five
of them on NET-9. Elder asked for this re-run on 2026-12-26 and for the
evidence of what passes and what still fails.

The setup is the parent README's: two Haskell 11.2.4 block producers, plus
the node under test in pool 3's place. For each scenario the keyless Haskell
`haskell-subject` (the control) runs first, then vibe-node's keyless
`vibe-relay`, each on a fresh devnet. The run held the devnet lock in the
long slot. Each file here is the compact report a scenario prints
(`SCENARIO-REPORT`), holding both runs. Nothing here records the host or the
project's session label. Times in a report are seconds since the Unix epoch;
`events` are relative to the timeline's `begin`.

| What | Value |
|---|---|
| M7.7.7e head under test | `6e422c42` |
| Scenario runner | the files of `e1aa37e6` (`m7.0.12-devnet-scenarios`), byte for byte |
| `main` merged into the run tree | `7b2d762a` |
| Haskell image | `vibe-node/haskell-oracle:11.2.4` = `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` (pinned) |
| vibe image | `sha256:de42f5722b12b9ea41af85c02e27b3e493cd6bba65a55e024d17a263bdf35730`, built by the run from the run tree (its `org.opencontainers.image.revision` is the run tree's commit) |

The run tree was a throw-away local branch:
- the M7.7.7e branch at `c66313d0`, which sits on the M7.7.7d/8.15a PR's
  head `2503ba53`;
- the scenario runner's nine commits cherry-picked onto it (`59ed0021` to
  `e1aa37e6`);
- `main` at `7b2d762a` merged in, keeping `main`'s `pyproject.toml` plus the
  runner's `py310` ruff target for `scenarios.py`;
- the reviewed head `6e422c42` merged in last.

To rebuild it from public commits, check out `6e422c42` and merge
`7b2d762a`. Then take these from `e1aa37e6`:
- `infra/devnet/scenarios/docker-compose.scenarios.yml`;
- `infra/devnet/scripts/scenario.sh`;
- `packages/vibe-tools/src/vibe/tools/oracle/scenarios.py`;
- the `scenarios.py` entry of ruff's `per-file-target-version` in
  `pyproject.toml`.

Once M7.7.7e and the runner are both on `main`, `main` replaces all of
this.

## Summary (seed 7)

Rounds are the judged rounds of the vibe class over all windows. A settle
time is how long after each action every node first reported the same
head.

| Scenario | Haskell control | vibe-node (before: run-b) | vibe-node with M7.7.7e |
|---|---|---|---|
| `relay-steady` | **ok**: 298/298 rounds agreed, settled 1.7 s after start | fails: 0/180 (NET-9) | **ok**: 295/295 agreed, settled 4.4 s after start |
| `relay-late-join` | **ok**: 238/238, settled 1.5 s after the late start (+177.1 s) | fails: 0/120 (NET-9) | **ok**: 237/237, settled 3.6 s after the late start |
| `relay-restart` | **ok**: 281/281, settled 1.7, 2.0, 1.3 and 0.6 s after the start and the three restarts | fails: never settled (NET-9) | **ok**: 272/272, settled 4.7, 3.0, 2.3 and 3.6 s after them |
| `relay-isolate` | **ok**: 218/218, the relay fell 9 blocks behind, settled 0.9 s after the rejoin | fails: never settled (NET-9) | **ok**: 214/214, fell 6 blocks behind, settled 1.9 s after the rejoin |
| `relay-bridge` | **ok**: 334/334, producers never apart, 60 blocks crossed the bridge, settled 0.5 s after it ended | fails: producers apart 159 s of 180 s | **fails**: producers apart 144 s of 180 s, 18 blocks crossed, 304/331 agreed, no common head within 120 s of the bridge's end |
| `producer-partition` | **ok**: forked (depths 1 and 2), healed early | fails (NET-9; did not count) | **ok**: 208/208, the same fork, settled 1.8 s after the heal |

Every control passed, and every vibe result counts (`vibe_counts`: each
control exercised its effect).

- **The producers' logs:** in every vibe run they traced no hard
  namespace: no `ChainSync.Client.Exception` and no `InvalidBlock`.
  - **Warning and above:** there were three kinds.
    - In `producer-partition`, each producer traced one
      `InsecureLocalSocket.Permissions` at startup.
    - In `relay-bridge`, `haskell-node-1` traced 399
      `Forge.Loop.NoLedgerView` (below) and 4
      `BlockchainTime.CurrentSlotUnknown`.
  - Nothing else was traced at Warning or above.
- **vibe-node's log:** it started keyless every time.
  - In `relay-bridge` and `relay-restart` the follower checks were read
    from the full log: `ChainSync.Server.RollBack` once per new
    connection, and no `ChainFollower.FollowerNoLongerInMem`,
    `ImmutableTipNotOnMemChain` or `MsgNoBlocks`. In `relay-bridge`'s
    vibe log the only `ChainSync.Client.FoundIntersection` is with
    `haskell-node-1` (below).
  - The other four logs stayed on the host. For them only the judge's
    count is here, `tracebacks: 0`.

So M7.7.7e closes NET-9 end to end on the devnet. A Haskell node that
follows vibe-node from Origin, or reconnects to it, now takes its tip.

## What still fails

| Failure | Seen in | Cause | Owner |
|---|---|---|---|
| With vibe-node as their only path, the producers stayed apart for 144 s of the 180 s bridge, and the nodes ended on different tips. | `relay-bridge` | vibe-node's chain-sync client runs against the first peer that connects only (`node/peer_manager.py`, `_chain_sync_peer`, "Chain-sync (first peer only)"). The vibe log has exactly one `ChainSync.Client.FoundIntersection`, with `haskell-node-1`. With the h1-h2 link cut, `haskell-node-2`'s blocks never enter vibe-node, so they never reach h1. h2 stopped adopting h1's chain after slot 1234 (block 42), and from slot 1286 the two chains split. h2 forged on alone while h1, following vibe-node, last forged at slot 1800. From 30 s later (300 slots, 3k/f) h1 traced `Forge.Loop.NoLedgerView`: its tip was older than its ledger view's forecast range. The 18 blocks that crossed went from h1 through vibe-node to h2. Haskell runs a chain-sync client per upstream peer and picks bodies with the BlockFetch decision logic. | NET-7, CDB-12: M7.7.12 n2n-diffusion-wiring (S7), with the M7.7.12b thread model |
| At two of the three SIGTERM stops, vibe-node's event loop closed while tasks were still pending: `Task was destroyed but it is pending!` for `shared-block-processor`, `snapshot-loop` and `cs-server-*`. Two `RuntimeError: Event loop is closed` tracebacks came from a `Queue.get` closed with them. The relay restarted cleanly each time, and the scenario passed. | `relay-restart` | Shutdown cancels the legacy peer manager's and the snapshot loop's tasks after the loop stops, not before. Haskell's `ResourceRegistry` closes every thread it forked before the registry exits. | the legacy paths' deletion at M7.7.12 and M7.6.9; held off (milestones) |

vibe-node also settles later than the control after each start or restart:
2.3-4.7 s, against 0.6-2.0 s for the control. That is well inside the
judge's 120 s bound, so it is not a failure, and this run does not show
where the time goes.

## Reproduce

```bash
# On the run tree above: control then vibe, every scenario (long slot: builds the vibe image)
infra/devnet/devnet-run --purpose "m7.7.7e seed-7 battery" --duration 2h30m \
    -- infra/devnet/scripts/scenario.sh --all --seed 7
```
