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

## The verdict rule

These summaries were written before the verdict needed vibe, so their
`verdict` has only `vibe_agreed`, `control_agreed`, `watchdog_ok` and `ok`.
They are kept as recorded. The monitor now also writes `run`,
`vibe_observed` and `reasons` (`infra/devnet/README.md`, "The verdict needs
vibe"): `ok` is true only if a vibe node is monitored and every vibe node
reported a tip past genesis and agreed in every judged round, unless the run
is declared a Haskell-only control (`--haskell-control`, labelled `run: haskell-control`).
Every summary here is `ok: false` under both rules: vibe never answered with
a tip (`parse` or `unreachable` in every round), so under the current rule
each also fails with `vibe_observed: false`. None of these runs was a
Haskell-only control. Their `control` class is the Haskell pair, and the
`control` phase is normal running with vibe present.

## The window and strict rules (m7.0.7b follow-up)

The monitor's verdict is now decided by `--rule window` (criterion 7's own
wording: both heads within 2160 slots of their common ancestor, each node
judged from its first reachable round; the default, confirmed by Elder
2026-12-29) or `--rule strict` (every judged round on one chain, start-up
included; a diagnostic). Both are reported in `verdicts`
(`infra/devnet/README.md`, "The tip monitor").

Only the summaries of these runs are committed, not their `samples.jsonl`,
so they cannot be re-judged whole. The excerpts that are committed, as test
fixtures in `tests/conformance/tipmon/recorded/`, are sampled rounds
(`cli`/`ping`, no `"format"`, no headers): the window judgement needs the
followed chains' headers to find a common ancestor, so a sampled replay has
only the strict judgement (`verdict_rule: strict`, `window: null`), and
`tipmon replay --rule window` and `--rule strict` give the same summary:

| Fixture | Rounds | Either rule |
|---|---|---|
| `samples.jsonl` (shakedown control) | 88 | control 88/88 agreed; vibe 0/88 (`parse`); `ok: false` |
| `partition-samples.jsonl` (run B partition) | 49 | control 31/49 (`diverged` 18); vibe 0/49 (`parse`); `ok: false` |
| `burst-samples.jsonl` (run B control, the false divergence) | 26 | control 25/26 (`diverged` 1); vibe 0/26 (`parse`); `ok: false` |

What each run-B scenario gives under each rule, the window column read off
the recorded facts rather than re-judged (it holds for a followed run with
the same events):

| Scenario | Strict (as recorded, sampled rule) | Window |
|---|---|---|
| `run-b-partition` | control 301/319; `ok: false` | the fork's two sides were at most 109 slots apart and healed within 27.5 s, far within 2160 slots of the fork point: the control would agree. vibe reported no tip in any round, so the run still fails (vibe never reachable, or `vibe_observed: false` if it is followed at genesis) |
| `run-b-control` | control 7,058/7,059 (one sampled false divergence); `ok: false` | the burst is one chain, so the control would agree; vibe as above: fails |
| `run-b-stop-vibe` | control 301/301; vibe 0/301; `ok: false` | control agrees; vibe as above, and after the stop every vibe round is a failure: fails |
| `run-b-freeze` | every round a failure, two watchdog trips; `ok: false` | the paused nodes' failures come after their first reachable round, so they count; the watchdog trips: fails |

No run here passes under either rule, because vibe never answered with a
tip. The window rule's effect on a real run is measured by the m7.0.7b
acceptance pass (VNODE-643), whose followed samples replay under both rules.

## Run B: the verification run

One hold of the devnet lock, sampling with the monitor at commit `5dfe7f9f`:

```bash
infra/devnet/devnet-run --purpose "..." --duration 2h30m -- sh -c \
    'TIPMON_SUFFIX=p PARTITION_SECONDS=25 infra/devnet/scripts/tipmon-check.sh partition; \
     infra/devnet/scripts/tipmon-check.sh control stop-vibe freeze'
```

The summaries here are `tipmon replay` of run B's samples at this PR's final
agreement rule, which adds fork evidence (a match is void when the other node
was sampled at a different block of the tip's height). The live run's own
phase summaries, before that rule, differ only in the partition: 305/319, with
4 rounds (23.5-26.5 s after the disconnect) scored as `lookahead` agreement
while haskell-node-2 was still on its own fork. Those rounds are the fixture
`tests/conformance/tipmon/recorded/partition-samples.jsonl`.

The partition ran on a devnet of its own (`run-b-partition.*`). The control,
stop-vibe and freeze phases then ran on a second, fresh devnet (`run-b-*`,
`run-b.events.json`).

| File | Phase | Result |
|---|---|---|
| `run-b-partition` | haskell-node-2 off the network for 25 s, then 300 s | control 301/319 agreed. 18 rounds `diverged`, from 9.2 s to 26.5 s after the disconnect: each side forged its own blocks 53 to 55, then haskell-node-1 forged 56. Max slot distance 109. The fork healed after the node rejoined (25.2 s): at 27.5 s haskell-node-2 switched to haskell-node-1's chain. No watchdog trip. vibe 319/319 `parse` |
| `run-b-control` | 7,200 s of normal running | control 7,058/7,059 agreed (ratio 0.99986), max slot distance 49. One round `diverged`: a false divergence, see below. No Haskell watchdog trip. vibe 0/7,059, all `parse` (vibe never answers ping with a tip: NET-9/LIVE-6, m7.7.7); vibe's own watchdog tripped once, 60.2 s after the monitor started, before the phase |
| `run-b-stop-vibe` | `docker stop` of vibe-uv-standin, then 300 s | control 301/301 agreed, max slot distance 0. vibe 0/301, all `unreachable`: reported as a failure, never as agreement |
| `run-b-freeze` | both Haskell nodes paused (`docker pause`), 181 s | every round a failure: 9 `timeout`, then 136 `unreachable`. The watchdog tripped on both nodes 60.252 s after their last block (block 2605, 1.5 s before the pause), against the computed stall timeout of 60 s (`max 60 (2 x 30 s)`; horizon 300 slots = 30 s). The 0.25 s overshoot is the 1 s round |

The control's one diverged round (round 5672, 17:52:49 UTC) is a sampling
artefact, not a fork. Blocks 1973 to 1976 came within 1.5 s (slots
58390-58405). haskell-node-1 was read at 1973 and haskell-node-2 at 1974.
Both nodes' ChainDB traces show `AddedToCurrentChain` for the same chain,
1972 -> 1973 -> 1974 -> 1975 -> 1976. But haskell-node-2 passed 1973 between
two of its samples, and haskell-node-1 passed 1974, so neither tip was in the
other's sampled history. The rule compares sampled tips, not chains, and
this is the direction its error takes on a burst: a false divergence. The
26 rounds around it are the fixture
`tests/conformance/tipmon/recorded/burst-samples.jsonl`.

Run A, the first attempt at the 2 h control, recorded nothing usable: the
run was interrupted after about 2 h, and its samples lived
only in the monitor's volume, which the teardown removed. `tipmon-check.sh`
now copies them out every minute (5dfe7f9f).

The netem partition comes with m7.0.12; `docker network disconnect` stands in
for it here.

## Shakedowns

| File | Phase | Result |
|---|---|---|
| `shakedown1-control` | 180 s normal running | control 180/180 agreed, max slot distance 0. vibe 0/180: `unreachable`, from a monitor bug fixed after this run (cardano-cli ping did not resolve the service name) |
| `shakedown1-partition` | haskell-node-2 off the network for 90 s, then 120 s | control 0/210, `diverged` from the first round after the disconnect (the tips differed within a second; by 9 s each side had forged its own block), max slot distance 774. It never healed. Both nodes then stopped forging (`TraceNoLedgerView`): the watchdog tripped on haskell-node-1 60 s after its last block (63.8 s into the partition) and on haskell-node-2 60 s after its last block |
| `shakedown1-stop-vibe` | vibe stopped, 90 s | control still diverged (permanent fork); vibe `unreachable` |
| `shakedown2-control` | 120 s normal running | control 118/118 agreed. vibe 0/118 with `parse`: cardano-cli ping printed no tip, because vibe's chain-sync server answers `MsgFindIntersect []` with `MsgIntersectFound` at Origin (NET-9/LIVE-6, m7.7.7) |
| `shakedown2-stop-vibe` | vibe stopped, 60 s | control 60/60 agreed; vibe 0/60, `unreachable` (connection refused, then DNS failure) |
| `shakedown2-freeze` | both Haskell nodes paused, 121 s | every round a failure (`timeout`, then `unreachable`: the paused nodes' socket backlog is full). The watchdog tripped on both nodes 60.246 s after their last block (4.9 s before the pause), against the computed stall timeout of 60 s |
