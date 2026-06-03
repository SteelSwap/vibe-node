"""Replay performance benchmark (VNODE-416 Phase 2B).

Runs a 10,000-block slice through the production replay code path and
reports::

    median ms/block, p99 ms/block
    peak RSS over the slice
    final bulk_load_from_replay time

Acceptance thresholds (from the design):

    median <= 5.0 ms/block  -> 1.3M blocks ~= 110 min  (target)
    median <= 10.0 ms/block -> ~220 min            (acceptable; overnight)
    median > 10.0 ms/block  -> BLOCK on perf  (revisit concat amortisation)

The PR description MUST include the median, p99, peak RSS, and
bulk_load_from_replay time. CI does NOT auto-run this benchmark --
it requires the full immutable DB which is too large for hosted
runners.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time
from pathlib import Path


def _run_benchmark(
    chunk_dir: Path,
    block_count: int,
    epoch_length: int,
) -> dict[str, float]:
    """Replay ``block_count`` blocks and return timing stats.

    Placeholder until ImmutableDB chunk reading helpers are exposed
    for one-shot benchmark use. The harness will:

      1. Build a temporary ImmutableDB pointed at ``chunk_dir``.
      2. Construct a fresh NodeKernel + LedgerDB.
      3. Run replay_cred_stakes for the requested slice with
         instrumented per-block timing.
      4. Return median/p99/peak_rss + bulk_load_from_replay duration.
    """
    raise NotImplementedError(
        "Benchmark harness wiring is left to follow-up; see "
        "tests/conformance/test_nespd_matches_haskell.py for the "
        "container-only test that exercises the full path.",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--chunk-dir", type=Path,
        default=Path("/var/lib/vibe-node/immutable"),
    )
    parser.add_argument("--block-count", type=int, default=10_000)
    parser.add_argument("--epoch-length", type=int, default=432_000)
    args = parser.parse_args()

    t0 = time.monotonic()
    stats = _run_benchmark(args.chunk_dir, args.block_count, args.epoch_length)
    t1 = time.monotonic()
    print(f"bench_replay: total={t1 - t0:.1f}s")
    print(f"  median ms/block = {stats.get('median_ms', 'N/A')}")
    print(f"  p99 ms/block    = {stats.get('p99_ms', 'N/A')}")
    print(f"  peak RSS (MB)   = {stats.get('peak_rss_mb', 'N/A')}")
    print(f"  bulk_load (s)   = {stats.get('bulk_load_s', 'N/A')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
