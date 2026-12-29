# CEK timing gate results (m7.5.6, VNODE-479)

One run of `infra/devnet/scripts/cek_timing_gate.sh` through
`infra/devnet/devnet-run --exclusive` (both lock slots, nothing else on the
devnet host), devnet window 1, 2026-12-28, commit `df2c8ec1`, `conway` profile.

- `golden.json`: the Haskell side, as the run printed it between
  `BEGIN golden` and `END golden`. The plutus 1.71.0.0 `uplc` of the run's
  oracle image (`infra/plutus-oracle`, base image by digest, `uplc` binary by
  SHA-256; image ID `sha256:9e54dc2f…`) fitted each workload's iteration count
  to the devnet's `maxTxExUnits` (10,000,000,000 steps, 140,000,000 memory) and
  recorded its counting and restricting budgets at `n` and `n + 1`. Its SHA-256
  is the `golden.json` line of `gate.console.txt`.
- `gate.console.txt`: the run's `cek_timing_gate:` lines and its table, with the
  terminal control sequences removed. It names the vibe-node image and its
  revision, the oracle image, the hashes of the installed uplc files (each the
  same as the `vendor/uplc` pin's), the harness and the devnet genesis files.

## Verdict: FAIL (a p99 over 250 ms)

Every budget equals Haskell's, and every program one iteration longer runs
out, at protocol versions 10 and 11. So there is no budget disagreement. The
timing fails on three of the six workloads:

| workload | PV 10 p99 | PV 11 p99 | gate |
|---|---|---|---|
| `loop` | 465 ms | 478 ms | FAIL |
| `add-integer` | 471 ms | 493 ms | FAIL |
| `unconstr-data` | 490 ms | 515 ms | FAIL |
| `sha2-10KiB` | 24 ms | 25 ms | pass |
| `ed25519` | 8 ms | 17 ms | pass |
| `bls-miller-loop` | 11 ms | 10 ms | pass |

This is the CEK (phase-2) share only, for one script that spends the whole
transaction budget. The gate is 250 ms p99 for a whole worst-case `applyTx`
(rework plan, "The timing gate"), so the CEK share alone is about twice the
limit. The faster CEK is module M7.5.12 (VNODE-578). Decision D4 is approved:
M7.5.12 starts when this gate fails, with no further go. This run records the
failure and does not start it.
