"""Linux check: ``read_resource_stats().rss`` is Haskell's ``rRSS`` (m7.2.11a).

The Haskell node's ``Mem.resident`` is ``rRSS``: field 24 (``rss``, in pages)
of ``/proc/self/stat`` times a fixed 4096 (``readResourceStatsInternal``,
trace-resources 0.2.4 ``src/Cardano/Logging/Resources/Linux.hs:105-133`` at
cardano-node commit ``ca412103``). Two checks per sample, over a few hundred
samples while the process allocates and frees memory:

* **Haskell's figure, exactly.** vibe's ``rss`` lies between two independent
  reads of field 24 × 4096 taken just before and just after it, within one page.
* **The kernel's VmRSS, within the kernel's own error.** The kernel keeps a
  process's RSS in per-CPU counters (``mm->rss_stat``, three of them: anon, file
  and shmem pages). ``/proc/<pid>/status`` sums every CPU's part for ``VmRSS``
  (``task_mem``: ``get_mm_counter_sum``), but ``/proc/<pid>/stat`` reads only
  the global count (``do_task_stat``: ``get_mm_rss`` -> ``get_mm_counter`` ->
  ``percpu_counter_read_positive``), which trails the exact sum by less than one
  batch per CPU per counter, the batch being ``max(32, 2 × CPUs)``
  (``lib/percpu_counter.c``, ``compute_batch_value``). So field 24 can differ
  from ``VmRSS`` by that much, for vibe and for the Haskell node alike: a CI run
  measured vibe's figure 51 pages under both ``VmRSS`` reads around it, while it
  matched field 24. On kernels whose ``/proc/<pid>/status`` reads the global
  count as well, the two agree within a page, as M7.0.13 measured on the devnet
  (``docs/development/preview-sync-benchmark.md``).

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
RSS_COUNTERS = 3  # MM_FILEPAGES, MM_ANONPAGES, MM_SHMEMPAGES: get_mm_rss sums three


def _vmrss_bytes() -> int:
    with open("/proc/self/status", encoding="utf-8") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                value, unit = line.split()[1:3]
                assert unit == "kB", line
                return int(value) * 1024
    raise AssertionError("no VmRSS line in /proc/self/status")


def _stat_rss_bytes() -> int:
    """Field 24 of ``/proc/self/stat`` × 4096, read independently of vibe's reader."""
    with open("/proc/self/stat", encoding="ascii") as f:
        text = f.read()
    # Fields 3 onwards follow the ``(comm)`` field's closing parenthesis.
    return int(text[text.rindex(")") + 2 :].split()[24 - 3]) * PAGE


def kernel_slack_bytes() -> int:
    """How far ``/proc/self/stat``'s rss may trail ``VmRSS``: one batch per CPU per counter."""
    cpus = os.cpu_count() or 1  # configured CPUs: at least the online ones
    return RSS_COUNTERS * max(32, 2 * cpus) * cpus * PAGE


def check(samples: int = 400) -> dict[str, int]:
    """Sample ``rss`` between reads of field 24 and of VmRSS ``samples`` times; return a summary.

    Raises ``AssertionError`` on the first sample outside either bound.
    """
    from vibe.cardano.node.resources import read_resource_stats

    if os.sysconf("SC_PAGE_SIZE") != PAGE:
        raise RuntimeError("page size is not 4096: Haskell's fixed 4096 differs from VmRSS here")
    slack = kernel_slack_bytes()
    held: list[bytearray] = []
    max_off_stat = max_off_vmrss = 0
    lo_rss = hi_rss = None
    for i in range(samples):
        # Allocate for the first half, then free: RSS moves by megabytes.
        if i < samples // 2:
            held.append(bytearray(256 * 1024))
            for j in range(0, len(held[-1]), PAGE):
                held[-1][j] = 1  # touch every page so it is resident
        elif held:
            held.pop()
        vm_before = _vmrss_bytes()
        stat_before = _stat_rss_bytes()
        stats = read_resource_stats()
        stat_after = _stat_rss_bytes()
        vm_after = _vmrss_bytes()
        assert stats is not None, "readResourceStats is Just on Linux"
        rss = stats.rss
        where = (i, stat_before, rss, stat_after, vm_before, vm_after)
        lo, hi = min(stat_before, stat_after), max(stat_before, stat_after)
        assert lo - PAGE <= rss <= hi + PAGE, ("field 24", *where)
        vlo, vhi = min(vm_before, vm_after), max(vm_before, vm_after)
        assert vlo - slack <= rss <= vhi + slack, ("VmRSS", slack, *where)
        max_off_stat = max(max_off_stat, lo - rss, rss - hi)
        max_off_vmrss = max(max_off_vmrss, vlo - rss, rss - vhi)
        lo_rss = rss if lo_rss is None else min(lo_rss, rss)
        hi_rss = rss if hi_rss is None else max(hi_rss, rss)
    assert lo_rss is not None and hi_rss is not None
    return {
        "samples": samples,
        "min_rss": lo_rss,
        "max_rss": hi_rss,
        "max_outside_field24_bracket": max(max_off_stat, 0),
        "max_outside_vmrss_bracket": max(max_off_vmrss, 0),
        "vmrss_slack": slack,
    }


if __name__ == "__main__":
    if not sys.platform.startswith("linux"):
        print("not Linux: nothing to check", file=sys.stderr)
        sys.exit(2)
    print(check())
