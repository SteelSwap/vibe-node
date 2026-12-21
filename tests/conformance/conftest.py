"""Conformance fixtures: the Haskell oracle toolbox (cardano-node 11.2.4 binaries).

``oracle_toolbox`` runs the release binaries of ``infra/haskell-oracle`` with
``docker run --rm``. Tests that use it carry the ``oracle`` marker and are
never run in CI (plan §2.1). When docker or the image is missing they skip
with the reason below; under ``--require-oracles`` that skip is a
failure.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from vibe.tools.oracle.toolbox import DockerOracleToolbox

# Make helpers importable from tests in subdirectories.
_THIS_DIR = Path(__file__).parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))


@pytest.fixture(scope="session")
def oracle_toolbox() -> DockerOracleToolbox:
    """The Haskell oracle toolbox; skips when docker or the pinned image is absent."""
    tb = DockerOracleToolbox()
    if not tb.available():
        pytest.skip(
            f"Haskell oracle image {tb.image!r} not available: build infra/haskell-oracle "
            "or docker load it (docs/reference/testing.md, 'Haskell oracle toolbox')"
        )
    return tb
