"""The N2C handshake byte for byte: vibe's pure server against a live cardano-node 11.2.4.

``tests/conformance/vectors/network/n2c_handshake.jsonl`` is a devnet capture
(module m7.8.1a, ``infra/ledger-oracle/scripts/n2c_handshake_capture.py`` via
``n2c_handshake_devnet.sh`` under the devnet lock): raw ``MsgProposeVersions``
bytes sent to a peerless 11.2.4 node over its Unix socket, one connection
each, and what the node did: a reply message (its bytes), the connection
ending with no reply (a decoder failure or the 5760-byte limit), or nothing
at all (input cut short: the local server runs with ``noTimeLimitsHandshake``,
cardano-diffusion/lib/Cardano/Network/Diffusion.hs:92-100).

For each row, :func:`vibe.cardano.network.handshake.server.run_n2c_handshake_server`
gets the same bytes and the node's table, ``local_responder_versions`` at the
capture's network magic, and must answer the same way: the same reply bytes,
or no reply for the same reason class.

Until the capture has run, the vectors are absent and every test here skips.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.network.handshake import server as srv
from vibe.cardano.network.node_to_client import versions as n2cv

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).parent / "vectors" / "network"
ROWS_PATH = VECTORS / "n2c_handshake.jsonl"
META_PATH = VECTORS / "n2c_handshake.meta.json"

ROWS = (
    [json.loads(x) for x in ROWS_PATH.read_text().splitlines() if x] if ROWS_PATH.exists() else []
)
META = json.loads(META_PATH.read_text()) if META_PATH.exists() else {}

needs_capture = pytest.mark.skipif(
    not ROWS or not META,
    reason="no n2c_handshake vectors yet: run infra/ledger-oracle/scripts/n2c_handshake_devnet.sh "
    "through infra/devnet/devnet-run and copy its output to tests/conformance/vectors/network/",
)


@needs_capture
def test_capture_is_complete() -> None:
    """Every row is an answer of a running 11.2.4 node."""
    assert "11.2.4" in META["node_version"]
    labels = [r["label"] for r in ROWS]
    assert len(labels) == len(set(labels))
    for r in ROWS:
        assert r["node_running"], r["label"]
        assert r["outcome"] in ("reply", "closed", "no_reply"), r["label"]


@needs_capture
@pytest.mark.parametrize("label", [r["label"] for r in ROWS] or ["none"])
def test_vibe_answers_like_haskell(label: str) -> None:
    """Same bytes in, same answer out."""
    row = next(r for r in ROWS if r["label"] == label)
    versions = n2cv.local_responder_versions(META["network_magic"], lambda v, b, d: None)
    run = srv.run_n2c_handshake_server(bytes.fromhex(row["proposal_hex"]), versions)
    if row["outcome"] == "reply":
        assert run.reply is not None, run.outcome
        assert run.reply.hex() == row["reply_hex"]
    elif row["outcome"] == "closed":
        assert run.reply is None
        assert isinstance(run.outcome, (srv.DecodeFailure, srv.ExceededSizeLimit)), run.outcome
    else:
        assert run.reply is None
        assert isinstance(run.outcome, srv.NeedMoreInput), run.outcome
