"""CDDL lane fixtures: the CDDL sidecar (``infra/cddl``).

``cddl`` is a client for ``$VIBE_CDDL_ORACLE_URL``. Every test here carries
the ``oracle`` marker: without the variable the fixture skips (CI never runs
the sidecar), and under ``--require-oracles`` that skip is a failure. Start
the sidecar with ``docker compose -f infra/cddl/compose.yml up -d --build``
(docs/reference/testing.md, "CDDL lane").
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from vibe.tools.oracle.cddl import CddlOracle, cddl_oracle_from_env

# Make cddl_helpers importable from the test modules here.
_THIS_DIR = Path(__file__).parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))


@pytest.fixture(scope="session")
def cddl() -> Iterator[CddlOracle]:
    """The CDDL sidecar; skips when ``VIBE_CDDL_ORACLE_URL`` is unset."""
    client = cddl_oracle_from_env()
    if client is None:
        pytest.skip(
            "VIBE_CDDL_ORACLE_URL is not set: start infra/cddl "
            "(docs/reference/testing.md, 'CDDL lane')"
        )
    with client:
        client.check_tools()
        yield client
