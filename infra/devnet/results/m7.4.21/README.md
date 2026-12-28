# applyTx timing on the devnet host (M7.4.21)

One run of `infra/devnet/scripts/applytx_timing.sh` through `infra/devnet/devnet-run
--exclusive` (both slots, nothing else on the host), on 2026-12-28 from 17:53 to 17:56 UTC;
the harness itself ran for 46 s. This closes the M7.4.21 held-off row "`applyTx` timing on the
devnet host" (`docs/development/milestones.md`, S0/S4). It is a measurement, not a verdict:
both sides gave the frozen Haskell verdict on every timed case (0 differences each), and
nothing here changes a test. The run's Haskell-side check compared the stage, the error bytes
and an accepted transaction's TxId; the harness now also compares the mempool stage
(so a timed rejection must come from `applyTx`), which this run did not record.

## What was timed

The M7.4.21 gate corpus (`tests/conformance/differential/tx/corpus/`, 11,105 transactions):
at protocol versions 10 and 11, every case whose frozen Haskell verdict reaches `applyTx`
(accepted, or refused by `applyTx`), except the 20 `plutus_extra_redeemer` cases (PLU-1: the
verdict agrees, but the error payload's encoder is held for M7.8.10, so vibe cannot produce
its bytes). That is 8,206 cases per version, 4,230 accepted at PV 10 and 4,274 at PV 11, the
Plutus kinds included. Both sides judged the same bytes against the same states: the
devnet corpus threaded in order, every other case against the state before its base or the
ticked state (`tx_corpus.judge`). Each side first judged 250 generated cases untimed.

- **Haskell:** the pinned ledger oracle, `vibe-node/ledger-oracle:11.2.4-e7`, image ID
  `sha256:b6c7702c35b4dc253ff974958ed79f6a4be684693264bb46e2522add2fc8c173` (cardano-node
  11.2.4's libraries). One `apply_tx` request at a time, timed around the request: decode,
  `txMeasurePhase1`/`2`, `applyTx`, and for a rejection the `show` text and N2C encoding of
  the error, plus the JSON-lines round trip. The round trip alone (a request the oracle
  refuses at once) is the transport floor below.
- **vibe:** the library `MEMPOOL` path of `CorpusLibrarySink` at commit
  `f9545681e0cf49e2a4a3c5f1864980233a9eba8f`, in that commit's `devnet-tests` image
  (`sha256:d161ff32f27164e8f70e1912b23af003e35ea71b1ea46712a2fb4d8ebf01cb01`, CPython
  3.14.11): the Conway `Tx` decode, `apply_tx_with_full_validation`, and for a rejection
  `ApplyTxError.to_cbor`. "Total" is the span from the decode to the finished verdict (the
  three, plus the TxId), the span of `txdiff.run`'s timing column.

Percentiles are nearest-rank, in milliseconds per transaction.

## Results

| PV | Side | n | median | p90 | p99 | max | mean |
|---|---|---|---|---|---|---|---|
| 10 | Haskell (round trip) | 8,206 | 0.329 | 0.498 | 1.246 | 26.695 | 0.371 |
| 10 | Haskell transport floor | 2,000 | 0.078 | 0.102 | 0.129 | 0.262 | 0.082 |
| 10 | vibe total | 8,206 | 1.173 | 1.575 | 32.755 | 121.132 | 1.974 |
| 10 | vibe `apply_tx_with_full_validation` only | 8,206 | 0.953 | 1.268 | 32.570 | 120.880 | 1.747 |
| 10 | vibe decode only | 8,206 | 0.193 | 0.287 | 0.444 | 6.429 | 0.215 |
| 11 | Haskell (round trip) | 8,206 | 0.328 | 0.544 | 1.048 | 34.295 | 0.376 |
| 11 | Haskell transport floor | 2,000 | 0.072 | 0.090 | 0.125 | 0.187 | 0.074 |
| 11 | vibe total | 8,206 | 1.178 | 1.597 | 32.896 | 119.775 | 1.996 |
| 11 | vibe `apply_tx_with_full_validation` only | 8,206 | 0.960 | 1.298 | 32.701 | 119.541 | 1.769 |
| 11 | vibe decode only | 8,206 | 0.194 | 0.289 | 0.440 | 2.914 | 0.215 |

Per family and the five slowest cases of each side are in the summary JSON.

**What the numbers say.**

- vibe is slower. Per case, vibe's total over Haskell's round trip is 3.6 at the median and
  4.6 at p90, at both versions; Haskell's round trip still includes its transport floor.
- The tail is the reference-script kinds. 177 cases at PV 10 (176 at PV 11) take vibe over
  10 ms against one on Haskell's side. They are the generated transactions that carry up to the
  200 KiB of reference scripts the limit allows: at PV 10 vibe averages 53.7 ms on
  `ref_size_at_limit` (113.6 ms at worst), 35.4 ms on `ref_fee_minus_one` (121.1 ms) and
  30.0 ms on `ref_scripts_under_limit`, where Haskell averages 0.5 to 0.6 ms (1.2 ms at worst;
  at PV 11 0.6 to 1.2 ms on average, 1.7 ms at worst). The ledger record
  notes that vibe decodes those scripts from the UTxO in both the scripts-provided annotation
  and UTXOW (`getReferenceScripts`).
- Haskell's own maximum is its first `plutus_spend` case (26.7 ms at PV 10, 34.3 ms at PV 11);
  its other cases stay under 8 ms.

**What this is not.** The rework plan's timing gate ("The timing gate",
`docs/development/rework-plan.md`) asks for a worst-case transaction (maximum ex-units, size,
inputs and reference-script bytes) within 250 ms at p99, and a mean of at most 10 ms over the
preview/preprod transaction mix. This corpus is neither: it is the M7.4.21 gate corpus's mix.
These numbers are a reference point for that gate, not its result. The gate is in VNODE-515's
acceptance and the rework plan lists M7.4.21 among its measurement points, so it is not met
here; it is still to be measured, at the plan's later points with full `applyTx` (M7.8.9) and
at the C2 rehearsal (`m7.int.c2`).

## Files

| File | SHA-256 | What |
|---|---|---|
| `applytx-timing.summary.json` | `72c1c824dcb9a3ce799202be009e84941aa8d37de21229c1af5ed66b436c0fdc` | the harness's summary: images, vibe commit, the corpus files' SHA-256 and `corpus.meta.json`'s, the distributions per side and family, the slowest cases, the cases that differ (none) |
| `applytx-timing.per-case.jsonl.gz` | `251175f6fe99f69f37a161a8b1a0ed0656fde297eadf00294f0b2eafaa66d390` | 16,412 rows (8,206 per PV): `pv`, `n`, `kind`, `haskell_ns`, `vibe_decode_ns`, `vibe_apply_ns`, `vibe_total_ns` |

The summary was printed between the run's `=== APPLYTX-TIMING-JSON` markers and is stored
here re-indented, with sorted keys; the per-case file is the run's own bytes (its SHA-256 is
the one the summary records). Nothing here records the host.

Rerun (the numbers will differ, the verdicts must not):

```bash
infra/devnet/devnet-run --exclusive --purpose 'M7.4.21 applyTx timing' --duration 45m \
    -- infra/devnet/scripts/applytx_timing.sh
```
