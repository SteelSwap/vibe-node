# Tip-monitor results (m7.0.7)

Summaries written by `vibe.tools.oracle.tipmon` on the devnet: two
cardano-node 11.2.4 block producers (`haskell-node-1`, `haskell-node-2`) and
vibe-node as the keyless relay `vibe-uv-standin`. They come from runs of
`infra/devnet/scripts/tipmon-check.sh` through `infra/devnet/devnet-run`, on
the `conway` profile with `create-env`'s genesis: k = 5, f = 0.05, 0.1 s
slots. The ChainWatchdog horizon is therefore 300 slots (30 s), and the stall
timeout is 60 s.

Each `<run>-<phase>.summary.json` is `tipmon replay` over one phase of the
run's `samples.jsonl`, from `<phase>.start` to `<phase>.end` in
`<run>.events.json` (epoch seconds). Rounds before and after the phase are
used only as history and lookahead. Nothing here records the host.

| File | Phase | Result |
|---|---|---|
| `shakedown1-control` | 180 s normal running | control 180/180 agreed, max slot distance 0. vibe 0/180: `unreachable`, from a monitor bug fixed after this run (cardano-cli ping did not resolve the service name) |
| `shakedown1-partition` | haskell-node-2 off the network for 90 s, then 120 s | control 0/210, `diverged` from the first round after the disconnect (the tips differed within a second; by 9 s each side had forged its own block), max slot distance 774. It never healed. Both nodes then stopped forging (`TraceNoLedgerView`): the watchdog tripped on haskell-node-1 60 s after its last block (63.8 s into the partition) and on haskell-node-2 60 s after its last block |
| `shakedown1-stop-vibe` | vibe stopped, 90 s | control still diverged (permanent fork); vibe `unreachable` |
| `shakedown2-control` | 120 s normal running | control 118/118 agreed. vibe 0/118 with `parse`: cardano-cli ping printed no tip, because vibe's chain-sync server answers `MsgFindIntersect []` with `MsgIntersectFound` at Origin (NET-9/LIVE-6, m7.7.7) |
| `shakedown2-stop-vibe` | vibe stopped, 60 s | control 60/60 agreed; vibe 0/60, `unreachable` (connection refused, then DNS failure) |
| `shakedown2-freeze` | both Haskell nodes paused, 121 s | every round a failure (`timeout`, then `unreachable`: the paused nodes' socket backlog is full). The watchdog tripped on both nodes 60.246 s after their last block (4.9 s before the pause), against the computed stall timeout of 60 s |
