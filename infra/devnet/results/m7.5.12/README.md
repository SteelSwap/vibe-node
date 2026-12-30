# CEK timing gate results (M7.5.12, VNODE-578)

One run of `infra/devnet/scripts/cek_timing_gate.sh` through
`infra/devnet/devnet-run --exclusive` (both lock slots, nothing else on the
devnet host), 2026-12-29 (lock taken at 08:52:43Z),
`conway` profile. It is the same job as the failing
[m7.5.6 run](../m7.5.6/README.md), on the faster CEK machine of the uplc fork.

The shipped tree was #301's head `ef4d13fd` with `vendor/uplc` moved to
`795d0fd`, the head of theeldermillenial/uplc#26, as a local commit
(`48ec2ab7`, never pushed; the run's `revision` line names it). That uplc
commit's tree is identical to the tree of `8c88c5c`, the #26 merge on the
fork's `master` that vibe-node now pins (both `baf9e663…`), so the run measured
exactly the pinned code.

- `gate.console.txt`: the run's `cek_timing_gate:` lines, the golden it printed
  between `BEGIN golden` and `END golden`, and its table, with the terminal
  control sequences and the Docker build output removed. It names the vibe-node
  image and its revision, the oracle image, the hashes of the installed uplc
  files (each the same as the pin's copy, and the same as `8c88c5c`'s files),
  the harness and the devnet genesis files.
- The golden is byte for byte the m7.5.6 run's
  [`golden.json`](../m7.5.6/golden.json) (SHA-256 `289af343…`): the
  plutus 1.71.0.0 `uplc` of the pinned oracle image (`sha256:9e54dc2f…`) fitted
  each workload's iteration count to the devnet's `maxTxExUnits`
  (10,000,000,000 steps, 140,000,000 memory) and recorded its counting and
  restricting budgets at `n` and `n + 1`.

## Verdict: pass (exit 0)

CPython 3.14.11, 100 repetitions after one warm-up, at protocol versions 10
and 11. Every budget equals Haskell's, and every program one iteration longer
runs out, as in the m7.5.6 run. Every p99 is now under 250 ms:

| workload | PV 10 p99 | PV 11 p99 | m7.5.6 p99 (PV 10 / 11) | gate |
|---|---|---|---|---|
| `loop` | 130 ms | 121 ms | 465 / 478 ms | pass |
| `add-integer` | 121 ms | 120 ms | 471 / 493 ms | pass |
| `unconstr-data` | 136 ms | 137 ms | 490 / 515 ms | pass |
| `sha2-10KiB` | 9 ms | 6 ms | 24 / 25 ms | pass |
| `ed25519` | 3 ms | 3 ms | 8 / 17 ms | pass |
| `bls-miller-loop` | 10 ms | 10 ms | 11 / 10 ms | pass |

The three CEK-heavy workloads went from 465 to 515 ms to 120 to 137 ms p99 on
the same host.

## What this does not settle

This is the CEK (phase-2) share only, for one script that spends the whole
transaction budget. The rework plan's timing gate is 250 ms p99 for a whole
worst-case `applyTx` (phase 1 and phase 2) and a mean of at most 10 ms under
typical load. Both are still owed: full `applyTx` at M7.4.21 and M7.8.9, and
the timing column of the C2 differential. So M7.5.12 is `merged`, not
`verified`.
