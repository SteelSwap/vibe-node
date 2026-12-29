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
  byte-reversed IPv4 address;
* ``raw-request`` rows (``--raw-request-hex``): what the node did with
  peer-sharing bytes that are not one well-shaped CBOR item. vibe's server,
  framed by decoder, must do the same with the same SDUs: answer, close, or
  wait. Capture with ``--raw-request-hex 81000a`` (``MsgShareRequest 10``
  declared as a one-element list) and ``--raw-request-hex 8002,82000a``
  (``MsgDone`` declared as an empty list, then a request in a second SDU, which
  the restarted on-demand responder reads).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
from pathlib import Path

import pytest

from vibe.cardano.network import keepalive, peersharing
from vibe.cardano.network.peer_selection.governor.types import (
    make_public_peer_selection_state_var,
)
from vibe.cardano.network.peersharing_protocol import new_peer_sharing_api, run_peer_sharing_server
from vibe.core.protocols.agency import ProtocolError
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import ProtocolLimitFailure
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


class _Drained(Exception):
    """The test channel has no more SDUs: a live server would now wait."""


class _Sdus:
    def __init__(self, parts: list[bytes]) -> None:
        self.parts = list(parts)
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def recv(self) -> bytes:
        if not self.parts:
            raise _Drained
        return self.parts.pop(0)


async def _vibe_outcome(parts: list[bytes]) -> str:
    """What vibe's peer-sharing server does with ``parts``, as the capture names it.

    A run that ends on ``MsgDone`` while SDUs remain is restarted, as the mux
    restarts the on-demand responder when new ingress arrives (M7.7.4c).
    """
    chan = _Sdus(parts)
    # A node that shares nothing: the empty public peer-selection state.
    api = new_peer_sharing_api(make_public_peer_selection_state_var())
    try:
        while True:
            await run_peer_sharing_server(chan, api)
            if not chan.parts:
                break
    except _Drained:
        pass
    except CodecError, ProtocolLimitFailure, ProtocolError:
        return "closed"
    if not chan.sent:
        return "silent"
    return "share-peers" if chan.sent[0][:2] == b"\x82\x01" else "other"


def test_raw_requests_match_vibe() -> None:
    for row in _rows("raw-request"):
        parts = [bytes.fromhex(x) for x in row["sent_hex"]]
        assert asyncio.run(_vibe_outcome(parts)) == row["outcome"], row
