# Tip-monitor acceptance (M7.0.7b, VNODE-643)

The acceptance pass of the chain-sync tip monitor (`vibe.tools.oracle.tipmon`,
`infra/devnet/README.md`, "The tip monitor"): a short-slot smoke run, then the
2.5 h long-slot pass, both of `infra/devnet/scripts/tipmon-check.sh` through
`infra/devnet/devnet-run` at `main` 738b5770, on the `conway` profile
(`create-env`'s genesis: k = 5, f = 0.05, 0.1 s slots; ChainWatchdog horizon
300 slots, 30 s; stall timeout 60 s). The monitor followed every node over N2N
chain-sync (the default `n2n` mode): two cardano-node 11.2.4 block producers
(`haskell-node-1`, `haskell-node-2`, the pinned
`vibe-node/haskell-oracle:11.2.4`) and vibe-node as the keyless relay
`vibe-uv-standin` (the `vibe-devnet-tests` image built from 738b5770).
`meta.json` names every image ID and every file here. Nothing here records the
host.

## The acceptance rule

From the VNODE-643 card and Elder's decisions (2026-12-24), as
`tipmon-check.sh` writes them to `acceptance.json`:

- **control** (2 h): the two Haskell nodes agree with no false divergence,
  including during block bursts. A control round that does not agree must be
  `diverged` with a proof of two chains (`same_slot` or `fork`), and no fork
  span may last over 30 s (the proven-fork bar, `SHORT_FORK_SECONDS`).
- **short fork and partition**: a fork (two blocks at one height) and a
  partition are reported as divergence.
- **stop-vibe**: stopping vibe is reported as a failure (`unreachable` or
  `timeout`), never agreement.
- **freeze**: pausing both Haskell nodes trips the stall watchdog.

Criterion 7 is scored by the window judgement (`--rule window`, the default):
both heads within 2160 slots of their common ancestor. The strict judgement
(every round on one chain) is reported beside it. The Haskell pair is the
control.

## Smoke (short slot, 06:34Z to 06:44Z)

`--slot short --require-image-commit`, so the run used only the images the
long-slot build of 738b5770 had tagged (vibe `sha256:1273f94b...`):

```bash
infra/devnet/devnet-run --slot short --require-image-commit --duration 15m -- \
    env WARMUP_SECONDS=90 CONTROL_SECONDS=360 AFTER_SECONDS=90 \
    infra/devnet/scripts/tipmon-check.sh control stop-vibe
```

| Phase | Control (window, strict) | vibe (window, strict) | Acceptance |
|---|---|---|---|
| control (360 s) | 360/360, 360/360 | 360/360, 360/360 | ok: no false divergence, no span |
| stop-vibe (90 s) | 90/90 | 0/90, every round `unreachable` | ok |

One fork was received in the control phase: block 82, two headers in slot
2169 (a slot battle). It settled before the next round, all three nodes on the
same block, so no round saw it (`short-fork/control: NOT ok`, see below).

## Run 1 (long slot, 07:08Z to 07:41Z): stopped, the devnet's chain halted

The partition phase passed (237 diverged control rounds, every one proven).
Thirteen minutes into the 2 h control the fresh devnet's chain halted: the
last block was 262 at slot 8745 (`run1-halted.summary.json`: every node's
`last_tip`, and the watchdog trips), and from slot 9046 both Haskell nodes
logged `TraceNoLedgerView` at every leadership check (seen in the nodes' logs
on the devnet host; the logs are not frozen here) (no block for the 300-slot
forecast horizon, so no node could forge again; `infra/devnet/README.md`,
"What the horizon means here"). Both Haskell pools had been forging (263
blocks over 8,633 slots, 0.030 a slot, as expected for two thirds of the
stake).
With vibe not forging, only the two Haskell pools (two thirds of the stake) forge, so a slot is empty with probability 0.95^(2/3), about 0.966, and a 300-slot gap follows a block with probability 0.966^300, about 3.5e-5: about a 1% chance over the first 13 minutes (8,745 slots) and about 8% over a 2 h control (72,000 slots of 0.1 s). This is Haskell's behaviour, not a vibe failure; the profile (k = 5, f = 0.05) is left as is, and the abort is a known cause, held in the milestones table. All three nodes stayed on the halted tip (control 1,370/1,371 and vibe
1,368/1,371 agreed, only start-up failures) and the watchdog tripped for all
three. The rest of the control would have measured agreement on a dead chain,
so the run was stopped by hand and run again. `run1-*` keep what it wrote.

## Run 2: the acceptance pass (long slot, 07:43Z to 10:04Z)

```bash
infra/devnet/devnet-run --duration 2h40m -- sh -c \
    'TIPMON_SUFFIX=p PARTITION_SECONDS=25 infra/devnet/scripts/tipmon-check.sh partition; \
     infra/devnet/scripts/tipmon-check.sh control stop-vibe freeze'
```

| Phase | Control pair | vibe | Acceptance |
|---|---|---|---|
| partition (25 s cut, 300 s recovery; its own devnet) | strict 3/325 (322 `diverged`: 319 `fork`, 3 `same_slot`); window 206/325 (119 `outside_window`) | with haskell-node-1 (its side) 325/325; with haskell-node-2 29/325 (296 `diverged`, all proven), as the control pair | ok: diverged and proven; not healed |
| control (2 h) | 7,199/7,199 (window and strict), max depth 154 slots, no span | 7,199/7,199 (window and strict) against both nodes | ok: 0 false divergence, longest span 0 s, `strict` true |
| stop-vibe (300 s) | 301/301 | 7,309/7,310 agreed before the stop; 0/290 from 10 s after it, every round `unreachable` | ok |
| freeze (181 s) | 5/181 (176 `timeout`) | `timeout`/`unreachable` | ok: haskell-node-1 and haskell-node-2 tripped at 60.005 s |

In the control phase each followed head advanced by several blocks at once
in about 300 rounds (301, 300 and 299: the `bursts` of 900 in
`run2.acceptance.json` is their sum over the three nodes), up to 4 blocks
between two rounds, and never switched forks; no
burst was a divergence. The summary lists 24 forks (21 inside the 2 h): two
headers at one block number, each a slot battle that settled before the next
round, so no round saw one and `short-fork/control` is `NOT ok`
(`proven_diverged_rounds: 0`). The fork reporting is shown by the partition
phase instead: 60 forks received (55 of them from the cut on; a phase
summary's `forks` also counts the context rounds before and after its
window, which is why the control phase lists 24 where 21 fell inside it) and
322 diverged rounds, every one proven,
3 of them `same_slot` (two blocks in one slot).

The partition did not heal within the 300 s recovery: haskell-node-2 stayed
on its own fork (block 89, slot 4226) while haskell-node-1 and vibe went on
(block 96, slot 4325). The README notes this (a partition longer than about
k = 5 blocks a side cannot heal); `healed: false` is reported, not part of
the check.

## Verdict

The pass meets the acceptance rule: the 2 h control has no false divergence
and no fork span at all, so it is well inside the 30 s proven-fork bar; vibe
agreed with both Haskell nodes in every judged round under both judgements;
the partition was reported as proven divergence, including same-slot forks;
stopping vibe was a failure in every round; the freeze tripped the watchdog.
The one `NOT ok` line, `short-fork/control`, is the round-visibility of
slot battles that settle within a second, which a 1 s round cannot catch by
design ("Rounds see heads"); each one is listed in `forks` (all 24 are two
headers in one slot). The VNODE-643 card's acceptance says "a short fork (two
blocks at one height) ... reported as divergence": Elder ruled on
2026-12-28 that a slot battle listed in `forks` but seen by no round meets
it (the M7.0.7 close-out; the gap, that no deeper-fork scenario was run, is
in `docs/specs/gap-analysis.md`, "the tip monitor's short fork"). The mutant test (Files, below) shows that one a round does see is reported as
`same_slot` divergence and passes the control. Note too that the control's
`ok` judges only the Haskell pair: vibe's criterion-7 score is its own class
(`vibe` in acceptance.json), 7,199/7,199 here. The `cli` and
`ping` modes were removed after this pass.

## Images

The smoke ran the image the build run tagged. `tipmon-check.sh` runs
`docker compose build vibe-uv-standin` (and `devnet-init`) at the start of
every invocation, so in the long slot it rebuilt both from the same commit;
the rebuilds have other image IDs (`meta.json`: `vibe_images`,
`toolbox_images`). All the vibe images carry revision 738b5770. The Haskell
image is the pinned `sha256:9ae7695c...` throughout.

## Files

`<run>-<phase>.summary.json` is `tipmon replay` over one phase of the run's
samples, from `<phase>.start` to `<phase>.end` in the run's `events.json`
(epoch seconds); `<run>.summary.json` is the whole run; `*.acceptance.json`
is `tipmon-check.sh`'s check. `run2-partition-heal.summary.json` is the second
half of the recovery. `run1-halted.summary.json` is run 1's last summary
before it was stopped. The `*.samples.jsonl.gz` files are the followed rounds
(format 2, with headers) of the smoke and of run 2; run 1's were not kept.
`tipmon replay` recomputes every smoke and run-2 phase summary from them,
under either `--rule`: name the nodes as
`--node haskell-node-1=haskell:n2n:tipmon-haskell-node-1:3001`, the same for
`haskell-node-2`, and `--node vibe-uv-standin=vibe:n2n:tipmon-vibe-uv-standin:3001`
(the target only labels the summary), and for the watchdog give a
`--genesis` with the numbers in the summary's `watchdog.horizon` (the devnet
genesis is not frozen). `tests/conformance/tipmon/test_tipmon_acceptance.py`
does that for every phase above and checks the result equals the committed
summary, then runs `tipmon-check.sh`'s control check on mutated run-2 rounds:
a fork that rounds see passes under 30 s and fails over it, and a head whose
header the monitor never received fails at once.
