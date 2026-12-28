"""Ledger test configuration."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from vibe.cardano.testing.ram_dir import make_ram_dir, ram_root

# The child run of a ``fresh_heap`` test (``pytest_pyfunc_call`` below) has this set.
FRESH_HEAP_CHILD = "VIBE_FRESH_HEAP_CHILD"
_XDIST_ENV = ("PYTEST_XDIST_WORKER", "PYTEST_XDIST_WORKER_COUNT", "PYTEST_XDIST_TESTRUNUID")


@pytest.fixture
def ram_store_dir(tmp_path: Path) -> Iterator[Path]:
    """An empty directory on ``/dev/shm`` for a store liveness test, else ``tmp_path``.

    Only for tests of liveness, cancellation and lock ordering; durability, sync-ordering
    and power-loss tests keep ``tmp_path``. The split and the disk figures behind it are in
    ``vibe.cardano.testing.ram_dir`` (M7.8.16d, VNODE-761).
    """
    if ram_root() is None:
        yield tmp_path
        return
    path = make_ram_dir("vibe-store-test-")
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def pytest_configure(config):
    # The repo-wide ``oracle`` marker and --require-oracles policy arrive with
    # m7.0.3; registering the marker here too is harmless once that lands.
    config.addinivalue_line(
        "markers", "oracle: needs a live Haskell 11.2.4 oracle; skipped until m7.0.8"
    )
    config.addinivalue_line(
        "markers",
        "fresh_heap: run the test in a pytest process of its own, so a sweep that collects "
        "garbage after every run pays for its own heap, not a whole xdist worker's",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem: pytest.Function) -> bool | None:
    """Run a ``fresh_heap`` test as ``python -m pytest <its node id>`` in a child process.

    The store's injection sweeps (``test_state_store_masked_locks``) call ``gc.collect()``
    after every run, since the tracebacks hold SQLite cursors. A collection costs as much
    as the heap, and an xdist worker's heap holds everything it ran before: on CI the
    sweeps took about 45 minutes on one worker, against 7 minutes for the whole file run
    alone. The child runs the same test (same parameters, same timeout marker) in a fresh
    interpreter; its failure output is the parent's failure, its skip the parent's skip.
    """
    if pyfuncitem.get_closest_marker("fresh_heap") is None or os.environ.get(FRESH_HEAP_CHILD):
        return None
    cfg = pyfuncitem.config
    env = {k: v for k, v in os.environ.items() if k not in _XDIST_ENV}
    env[FRESH_HEAP_CHILD] = "1"
    mark = pyfuncitem.get_closest_marker("timeout")
    limit = float(mark.args[0]) if mark is not None and mark.args else 300.0
    cmd = [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider"]
    # ``-n 0`` rather than ``-p no:xdist``: the project's addopts carry
    # ``--dist worksteal``, which only parses while xdist is loaded.
    cmd += ["-n", "0", "-p", "no:randomly", pyfuncitem.nodeid]
    result = subprocess.run(
        cmd, cwd=cfg.rootpath, env=env, capture_output=True, text=True, timeout=limit
    )
    out = result.stdout + result.stderr
    if result.returncode != 0:
        pytest.fail(f"the fresh-heap run failed (exit {result.returncode}):\n{out[-8000:]}")
    if re.search(r"^1 passed\b", out, re.M) is None:
        if "skipped" in out:
            reason = [ln for ln in out.splitlines() if ln.startswith("SKIPPED")]
            pytest.skip(reason[0] if reason else "skipped in the fresh-heap run")
        pytest.fail(f"the fresh-heap run did not run the test:\n{out[-4000:]}")
    return True
