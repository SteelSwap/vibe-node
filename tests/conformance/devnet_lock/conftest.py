"""Fixtures for the devnet-lock tests (m7.0.6b); the harness is ``harness.py``."""

from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

import pytest
from devnet_lock.harness import Host


@pytest.fixture
def host(tmp_path: Path):
    h = Host(tmp_path)
    yield h
    # Leave no stub run behind, whatever the test did.
    for run in h.runs:
        run.release()
    for run in h.runs:
        try:
            run.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(run.proc.pid, signal.SIGKILL)
            run.proc.wait()
