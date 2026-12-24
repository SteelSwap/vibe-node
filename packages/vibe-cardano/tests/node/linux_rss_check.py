"""Linux check: ``read_resource_stats().rss`` is the kernel's current VmRSS (m7.2.11a).

The Haskell node's ``Mem.resident`` is ``rRSS``: field 24 (``rss``, in pages)
of ``/proc/self/stat`` times a fixed 4096 (``readResourceStatsInternal``,
trace-resources 0.2.4 ``src/Cardano/Logging/Resources/Linux.hs:105-133`` at
cardano-node commit ``ca412103``). The kernel fills that field and the
``VmRSS`` line of ``/proc/self/status`` from the same counters, and M7.0.13
showed on the devnet that ``VmRSS`` equals cardano-node's own ``Resources``
RSS for 361 of 361 pairs (``docs/development/preview-sync-benchmark.md``).
So vibe's figure is checked against ``VmRSS``, read just before and just after
it, within one page, over a few hundred samples while the process allocates
and frees memory.

Standard library only and Python 3.11 compatible, so it also runs as a script
in any Linux container with a ``python3``::

    PYTHONPATH=packages/vibe-cardano/src:packages/vibe-core/src \\
        python3 packages/vibe-cardano/tests/node/linux_rss_check.py

``test_resources.py`` runs :func:`check` on Linux hosts.
"""

from __future__ import annotations

import os
import sys

PAGE = 4096  # Haskell's fixed multiplier, Linux.hs:130


def _vmrss_bytes() -> int:
    with open("/proc/self/status", encoding="utf-8") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                value, unit = line.split()[1:3]
                assert unit == "kB", line
                return int(value) * 1024
    raise AssertionError("no VmRSS line in /proc/self/status")


def check(samples: int = 400) -> dict[str, int]:
    """Sample ``rss`` between two VmRSS reads ``samples`` times; return a summary.

    Raises ``AssertionError`` on the first sample outside the one-page bound.
    """
    from vibe.cardano.node.resources import read_resource_stats

    if os.sysconf("SC_PAGE_SIZE") != PAGE:
        raise RuntimeError("page size is not 4096: Haskell's fixed 4096 differs from VmRSS here")
    held: list[bytearray] = []
    max_diff = 0
    lo_rss = hi_rss = None
    for i in range(samples):
        # Allocate for the first half, then free: RSS moves by megabytes.
        if i < samples // 2:
            held.append(bytearray(256 * 1024))
            for j in range(0, len(held[-1]), PAGE):
                held[-1][j] = 1  # touch every page so it is resident
        elif held:
            held.pop()
        before = _vmrss_bytes()
        stats = read_resource_stats()
        after = _vmrss_bytes()
        assert stats is not None, "readResourceStats is Just on Linux"
        rss = stats.rss
        lo, hi = min(before, after), max(before, after)
        assert lo - PAGE <= rss <= hi + PAGE, (i, before, rss, after)
        max_diff = max(max_diff, max(lo - rss, rss - hi, 0))
        lo_rss = rss if lo_rss is None else min(lo_rss, rss)
        hi_rss = rss if hi_rss is None else max(hi_rss, rss)
    assert lo_rss is not None and hi_rss is not None
    return {
        "samples": samples,
        "min_rss": lo_rss,
        "max_rss": hi_rss,
        "max_outside_bracket": max_diff,
    }


if __name__ == "__main__":
    if not sys.platform.startswith("linux"):
        print("not Linux: nothing to check", file=sys.stderr)
        sys.exit(2)
    print(check())
