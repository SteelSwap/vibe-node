"""Keep-alive and peer-sharing bytes from a live Haskell node, through vibe's codecs.

``tests/conformance/vectors/network/n2n_peer_sharing.jsonl`` is written by
``infra/ledger-oracle/scripts/n2n_peer_sharing_capture.py`` against a devnet
cardano-node with ``PeerSharing: true``: one initiator-only N2N connection,
keep-alive pings, then one ``MsgShareRequest``. Until a devnet run freezes that
file, every test here skips.

Checks, per captured message (Haskell: ``codecKeepAlive_v2``,
ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/KeepAlive/Codec.hs:37-84;
``codecPeerSharing`` with ``encodeRemoteAddress``,
ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:42-93 and
ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs:29-65):

* vibe decodes the node's bytes, and re-encoding the result gives the same bytes;
* the echoed cookie is the one sent;
* the shared peers are among the addresses the node was configured to share
  (``expected``), at most ``amount`` of them; this is what catches a
  byte-reversed IPv4 address.
"""

from __future__ import annotations

import ipaddress
import json
from pathlib import Path

import pytest

from vibe.cardano.network import keepalive, peersharing
from vibe.tools.conformance.divergences import require_frozen

pytestmark = [pytest.mark.conformance]

VECTORS = Path(__file__).parent / "vectors" / "network" / "n2n_peer_sharing.jsonl"


def _rows(kind: str) -> list[dict]:
    reason = "a devnet run captures it (the module docstring)"
    rows = [json.loads(x) for x in require_frozen(VECTORS, reason).read_text().splitlines() if x]
    picked = [r for r in rows if r["kind"] == kind]
    if not picked:
        pytest.skip(f"no {kind} rows in {VECTORS.name}")
    return picked


def test_capture_completed() -> None:
    rows = _rows("handshake")
    assert rows[0]["received_hex"].startswith("8301"), "the node refused the handshake"
    all_rows = [json.loads(x) for x in VECTORS.read_text().splitlines() if x]
    assert not [r for r in all_rows if r["kind"] == "closed"], "the node closed the connection"


def test_keep_alive_responses() -> None:
    for row in _rows("keep-alive"):
        sent = bytes.fromhex(row["sent_hex"])
        got = bytes.fromhex(row["received_hex"])
        assert keepalive.decode_client_message(sent) == keepalive.MsgKeepAlive(row["cookie"])
        msg = keepalive.decode_server_message(got)
        assert msg == keepalive.MsgKeepAliveResponse(row["cookie"])
        assert keepalive.encode_message(msg) == got


def test_share_peers_decode_and_reencode() -> None:
    for row in _rows("share-peers"):
        got = bytes.fromhex(row["received_hex"])
        msg = peersharing.decode_server_message(got)
        assert peersharing.encode_message(msg) == got
        assert len(msg.peers) <= row["amount"]
        if row["expected"]:
            allowed = {(ipaddress.ip_address(e["ip"]), e["port"]) for e in row["expected"]}
            shared = {(ipaddress.ip_address(p.ip), p.port) for p in msg.peers}
            assert shared <= allowed, f"shared {shared} not among the configured {allowed}"
