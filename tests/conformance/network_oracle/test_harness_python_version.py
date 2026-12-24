"""The adversarial-peer harness parses on the devnet host's python3 (3.11+).

``mux_peer.py``, ``capture_mux_teardown.py`` (which imports it) and
``pcap_sdus.py`` run outside the project's environment, on whatever
``python3`` the devnet host ships, to record the Haskell node's teardown
behaviour (Mux.hs:637-660) and SDU framing. They promise 3.11 or later, so
each must parse with that grammar: no PEP 758 unparenthesised ``except A, B``
(3.14 only). pyproject.toml pins them to ruff's py311 target so the
formatter keeps the parentheses.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_HERE = Path(__file__).parent
_HARNESS = ("mux_peer.py", "capture_mux_teardown.py", "pcap_sdus.py")


@pytest.mark.parametrize("name", _HARNESS)
def test_harness_script_parses_as_python_3_11(name: str) -> None:
    ast.parse((_HERE / name).read_text(), filename=name, feature_version=(3, 11))
