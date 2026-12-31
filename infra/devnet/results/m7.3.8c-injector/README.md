# Prepared-chain injector: two-victim smoke (M7.3.8c, M7.3.5, M7.3.9b(b), M7.3.13c)

The smoke of `infra/devnet/batteries/injector.toml` (see
`infra/devnet/README.md`, "Prepared-chain injector"): every case of
`tests/conformance/vectors/injector/cases.json` against a fresh Haskell
11.2.4 victim and then against a fresh vibe-node victim, on the second devnet
host, through `devnet-run --exclusive` with both runner locks held, on
2026-12-29.

| Run | Commit | UTC | Cases | Step result |
|---|---|---|---|---|
| 1 | `4cf36c7d` | 19:55-20:10 | all 36 | 33 pass, 2 expected-before-C2, 0 void, 1 fail (`fork_beyond_k`: the Haskell check) |
| 2 | `1181a449` | 20:15-20:17 | `fork_beyond_k` | 1 pass |

Run 1 measured Haskell's answer on `fork_beyond_k`: it kept block 7, as
expected, but logged `NoMoreIntersection`, not the frozen
`RolledBackPastIntersection`. Haskell is the oracle, so `1181a449` changed the
case's expectation (the source is cited below) and run 2 ran that case again on
both victims. `summary.json` is the judge (`vibe.tools.devnet.injector.judge`)
over run 1's results with `fork_beyond_k` taken from run 2:
**34 pass, 2 expected-before-C2, 0 void, 0 fail**. `runs.json` keeps each
run's own step verdict, counts, images and compose files.

Images (`images.json`): both runs' Haskell victims are cardano-node 11.2.4
of the pinned `vibe-node/haskell-oracle:11.2.4`
(`sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38`)
inside the toolbox image `vibe-devnet-init:11.2.4` built from the shipped
commit (run 1 `sha256:d0d336495419...`, run 2 `sha256:2c094e546a74...`); the
vibe victims are `vibe-devnet-vibe-node` built from the shipped commit (run 1
`sha256:96999ffe9d4e...`, run 2 `sha256:eaf6fc893732...`). Both commits are
on branch `m7.3.8c-prepared-chain-injector`, with main's fetched-block fix
(M7.6.9d, `59c18a2b`) merged in at `63a58b59`.

## Haskell: every case as frozen, one expectation corrected

Haskell's check passed on all 36 cases with the run-2 expectation. The six
M7.3.5 tie cases (new in `a4aae8eb`) and the M7.3.8c prepared chains ran
live for the first time.

* `fork_beyond_k` (expectation changed). The victim synced blocks 0-7 from
  genesis, so its ChainSync candidate fragment still held block 0, and the
  injector's `MsgRollBackward` to block 0 was accepted
  (`ChainSync.Client.RolledBack`); `RolledBackPastIntersection`
  (ouroboros-consensus MiniProtocol/ChainSync/Client.hs:1555-1590) only fires
  for a point off that fragment. On the fork's first header, `checkTime`
  found the candidate no longer intersects the node's chain within k
  (`NoLongerIntersects`, Client.hs:1476-1515), `findIntersectionTop` got
  `MsgIntersectNotFound` (Client.hs:1000-1081), and the client terminated:
  `ChainSync.Client.Termination ... NoMoreIntersection (Tip (SlotNo 99) ...
  (BlockNo 7)) (Tip (SlotNo 138) ... (BlockNo 8))` (the constructor,
  Client.hs:2213-2218). The tip stayed at block 7.
* `aligned_valid_flags_dup` (observe, VNODE-679): Haskell kept block 4 and
  logged `replicate takes a nonnegative integer argument` twice (the lazy
  `alignedValidFlags` error, cardano-ledger
  Alonzo/BlockBody/Internal.hs:277-291).
* The ties (M7.3.5, `comparePraos`, Praos/Common.hs:125-168, with Conway's
  `RestrictedVRFTiebreaker 5`): `tie_vrf_switch_lower` switched to block 6
  and `tie_vrf_keep_lower` kept it (4 slots apart, the lower VRF);
  `tie_outside_window_keep_first` kept block 5 and `_rev` kept 6' (22 slots
  apart, first seen stays); `tie_same_slot_higher_issue_no` switched to 5^
  and `tie_same_slot_lower_issue_no` kept it (the higher opcert issue
  number).

## vibe: the same verdict and tip on 34, two expected before C2

`pass` compares the verdict (adopted or rejected) and the tip, not the
stage or the wording (`compare()` in `injector.py`).

* `expected-before-C2` (both `header`-stage cases, as the branch expected):
  `dup_header_repeat` (vibe adopted block 5 with no rejection logged;
  Haskell's ChainSync client refused the repeated header with
  `UnexpectedBlockNo`, same tip) and `wrong_era_header` (vibe adopted block 5
  from a Conway header in the Babbage envelope; Haskell refused it with
  `HardForkEnvelopeErrWrongEra` and stayed at block 4). vibe's live
  ChainSync client does not run the envelope checks until C2 (PC-C,
  milestones.md M7.7.13).
* `aligned_valid_flags_dup` (observe): vibe also kept block 4, closing the
  block-fetch connection on `DecoderFailure ... alignedValidFlags:
  Seq.replicate -1 (indices [0, 0])`. Same verdict and tip as Haskell;
  Haskell's block value fails lazily during validation, vibe's strictly at
  decode.
* Every tie case and every fork case: the same tip as Haskell. On
  `fork_beyond_k` vibe kept block 7 with no rejection logged (no
  `NoMoreIntersection` trace of its own).
* Stage differences inside `pass` (same verdict and tip): vibe rejects the
  header mutants after fetching the block (ChainDB `InvalidBlock:
  ExtValidationErrorHeader ...`), where Haskell refuses the header in
  ChainSync before any fetch. The constructor is Haskell's for every header
  mutant but one: `rs_prev_hash` (block 5 naming block 3 as its parent) is
  `UnexpectedPrevHash` in Haskell, whose ChainSync client checks it against
  the candidate's tip, block 4, and `UnexpectedBlockNo (expected 4, actual
  5)` in vibe, whose ChainDB validates it on top of the block it names. C2
  brings the ChainSync-side check to vibe;
  `body_swap`, `rs_body_hash` and `wrong_era_block`, which Haskell's
  block-fetch client refuses with `BlockFetchProtocolFailureInvalidBody`,
  vibe rejects at the ledger (`ExtValidationErrorLedger`, the body check
  CPH-M1 is not on vibe's receive path yet, M7.7.9); `rs_block_size` is
  `BlockSizeTooLarge` in Haskell's envelope and `WrongBlockBodySizeBBODY` in
  vibe's ledger.

## Review after the run: one case void under the corrected judge

The run loop of `4cf36c7d` and `1181a449` started its 3 s settle window as
soon as the victim was on the expected tip, whatever the phase. Where the
expected tip is an earlier phase's tip, the run could stop before the
victim had weighed the later phases:

* `dup_rollback_reserve` (three phases: blocks 0-5, a rollback to block 3,
  blocks 4-5 again). Haskell's run ended in phase 1 of 0-2, so it never saw
  blocks 4 and 5 served again; vibe's reached phase 2. Both kept block 5,
  but Haskell's answer does not cover the case. Under the corrected judge
  (`reach()` in `compare()`) the case is **void**.
* The four keep cases (`tie_vrf_keep_lower`,
  `tie_outside_window_keep_first`, `_rev`, `tie_same_slot_lower_issue_no`)
  and `fork_shorter_depth3` reached their last phase on both victims, and
  the fork's headers went out (`headers_sent`), but each run stopped about
  1 s after the fork was revealed (the keep runs are about 2 s shorter
  than the switch runs, on both victims). In the switch cases both victims
  switched within about 0.2 s of the reveal, so the keep verdicts stand,
  with that margin.

The run loop now settles only on the last phase with nothing held back
(`finished()`), and the judge voids a run that missed the last phase, or a
vibe run that agrees with Haskell without having been served the crafted
header Haskell was served. `summary.json` stays as the judge wrote it on
the day; re-judged with the current judge the same results give **33 pass,
2 expected-before-C2, 1 void, 0 fail**
(`packages/vibe-tools/tests/devnet/test_injector.py::test_the_frozen_smoke_rejudged`).
The judged N5 run uses the corrected loop.

## Re-judged with a pending module (M7.3.8g)

The C2 battery showed that the C2 train does not fix `dup_header_repeat`:
only the ChainSync client's header validation (M7.7.13, VNODE-574) can
refuse the repeated header, since the block itself is already in the
ChainDB. The case now names `pending = "M7.7.13"` in `cases.json`, and the
judge reports a vibe adoption there as `expected-pending` until it is run
with `--landed M7.7.13`. These records, unchanged, re-judged with the case
file (`judge --cases tests/conformance/vectors/injector/cases.json`):

| Judge flags | pass | expected-before-C2 | expected-pending | void | fail | exit |
|---|---|---|---|---|---|---|
| (default) | 33 | 1 (`wrong_era_header`) | 1 (`dup_header_repeat`) | 1 | 0 | 2 |
| `--after-c2` | 33 | 0 | 1 (`dup_header_repeat`) | 1 | 1 (`wrong_era_header`) | 1 |
| `--after-c2 --landed M7.7.13` | 33 | 0 | 0 | 1 | 2 | 1 |

The void is `dup_rollback_reserve`, as above. `wrong_era_header` fails under
`--after-c2` because these are pre-C2 vibe records; the C2 battery measured
vibe refusing it. `summary.json` is not rewritten
(`test_the_frozen_smoke_rejudged_with_the_pending_modules`).

## Files

* `summary.json`, `marks.json`: the merged judge.
* `runs.json`: per run the commit, times, step verdict, counts, cases,
  images and compose-file hashes.
* `images.json`: both runs' image IDs.
* `cases/<victim>/<case>.json`: each victim's `result.json` (outcome, check,
  observed tip and needles). `victim.log` and `events.jsonl` stayed on the
  host.

This is the smoke, not the judged N5 run (window 9); vibe's verdicts on
header-stage cases are final only after C2.
