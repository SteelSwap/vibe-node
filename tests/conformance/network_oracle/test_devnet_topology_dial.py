"""Devnet check for M7.2.10b: vibe-node dials exactly the roots of its topology.

On the devnet the vibe-node service (pool 3) runs with
``--topology /env/node-data/node3/topology.json``, whose local roots
``infra/devnet/scripts/init_env.py`` sets to ``haskell-node-1:3001`` and
``haskell-node-2:3001``. cardano-node 11.2.4 reads that file to the
``NetworkConfig`` trace recorded as the ``devnet-node3`` case of
``tests/conformance/vectors/node/topology/network_config.json``
(cardano-node ``cardano-node/src/Cardano/Node/Run.hs:366-376``).

This test reads the node's log, captured after the devnet has run for a while::

    docker compose -f infra/devnet/docker-compose.yml -p vibe-devnet \\
        logs --no-color --no-log-prefix vibe-node > vibe-node.log
    VIBE_DEVNET_VIBE_LOG=vibe-node.log uv run pytest -q \\
        tests/conformance/network_oracle/test_devnet_topology_dial.py

and checks that the logged ``NetworkConfig`` trace equals the recorded one and
that every outbound connection the node opened (``Peer <host:port> connecting``,
``vibe.cardano.node.peer_manager``) went to one of the two roots, both of them
completing the handshake. It is skipped while ``VIBE_DEVNET_VIBE_LOG`` is unset.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "tests/conformance/vectors/node/topology/network_config.json"
ROOTS = {"haskell-node-1:3001", "haskell-node-2:3001"}

_CONNECTING = re.compile(r"\bPeer (\S+) connecting\b")
_CONNECTED = re.compile(r"\bPeer (\S+) connected \(v\d+, magic \d+\)")
_NETWORK_CONFIG = re.compile(r"\bNetworkConfig: (\{.*\})\s*$")


def _log() -> str:
    path = os.environ.get("VIBE_DEVNET_VIBE_LOG")
    if not path:
        pytest.skip("VIBE_DEVNET_VIBE_LOG is not set (devnet log not captured)")
    return Path(path).read_text(errors="replace")


@pytest.mark.conformance
@pytest.mark.devnet  # reads a devnet log (m7.0.15)
def test_vibe_dials_exactly_its_topology_roots() -> None:
    log = _log()
    traces = [json.loads(m.group(1)) for m in map(_NETWORK_CONFIG.search, log.splitlines()) if m]
    golden = json.loads(GOLDEN.read_text())["cases"]["devnet-node3"]["traces"][-1]["data"]
    assert traces, "no NetworkConfig trace in the log"
    assert traces[0] == golden
    dialled = set(_CONNECTING.findall(log))
    connected = set(_CONNECTED.findall(log))
    assert dialled == ROOTS, dialled
    assert connected == ROOTS, connected
