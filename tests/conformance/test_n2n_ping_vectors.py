"""cardano-cli 11.2.4 ``ping`` against vibe's N2N listener: Haskell's client, vibe's server.

``tests/conformance/vectors/network/n2n_ping.json`` is frozen by
``tests/conformance/network_oracle/capture_n2n_ping.py`` (module m7.7.4b):
``cardano-cli ping`` from the 11.2.4 node image, run against vibe's real
listener (``run_n2n_server``, magic 42, peer sharing on), with every SDU on the
wire recorded both ways. Two kinds of Haskell evidence are in it:

* the **proposals** are Haskell-written bytes: ``cardano-ping``'s
  ``foldMapVersions`` table over ``[minBound .. maxBound]`` with
  ``InitiatorOnlyDiffusionMode``, ``PeerSharingDisabled``, ``query`` in query
  mode and ``PerasSupported`` from V16
  (vendor/ouroboros-network/cardano-diffusion/ping/Cardano/Network/Ping.hs:1240-1257),
  encoded by ``nodeToNodeHandshakeCodec``; so a 5-field V16 entry, which
  vibe's codec must decode;
* the **printed output** is Haskell's decode of vibe's reply bytes
  (``nodeToNodeHandshakeCodec``, ``nodeToNodeVersionDataCodec``, Ping.hs:1227-1235):
  the query table printed by ``LogNodeToNodeVersionData`` (:1285-1296), the
  keep-alive run after an accept, and the handshake RTT line ping logs only
  for a refusal it decoded (:1277-1281).

vibe's reply bytes are checked against bytes written by hand from the Haskell
encoders, and vibe's pure server must still give the recorded reply to the
recorded proposal. What a Haskell *server* answers to the same proposals is
the devnet capture (``capture_n2n_handshake.py``, ``test_n2n_handshake_vectors.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.network.handshake import api as hs
from vibe.cardano.network.handshake import codec as hc
from vibe.cardano.network.handshake import server as srv
from vibe.cardano.network.handshake.node_to_node_version import (
    DiffusionMode,
    NodeToNodeVersion,
    NodeToNodeVersionData,
    PeerSharing,
    PerasSupport,
    node_to_node_version_codec,
)
from vibe.cardano.network.handshake.node_to_node_versions import node_to_node_versions

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

PATH = Path(__file__).parent / "vectors" / "network" / "n2n_ping.json"
DOC = json.loads(PATH.read_text()) if PATH.exists() else {}
CASES = {c["label"]: c for c in DOC.get("cases", [])}

needs_capture = pytest.mark.skipif(
    not CASES,
    reason="no n2n_ping vectors: run tests/conformance/network_oracle/capture_n2n_ping.py "
    "under the docker lock",
)

#: cardano-node 11.2.4's git rev (the vendor/cardano-node pin).
NODE_REV = "206291115de9cc2c6661827e60748468062f421b"


def _vd(magic: int, io: bool, ps: int, query: bool, peras: bool | None = None) -> bytes:
    """``nodeToNodeCodecCBORTerm`` encodeTerm by hand (Version.hs:177-189); magic < 256."""
    m = bytes([magic]) if magic < 24 else b"\x18" + bytes([magic])
    out = (b"\x85" if peras is not None else b"\x84") + m
    out += (b"\xf5" if io else b"\xf4") + bytes([ps]) + (b"\xf5" if query else b"\xf4")
    if peras is not None:
        out += b"\xf5" if peras else b"\xf4"
    return out


def _ping_proposal(magic: int, query: bool) -> bytes:
    """``[0, {14: vd, 15: vd, 16: vd ++ [True]}]`` (Ping.hs:1240-1257, Codec.hs:119-125)."""
    return (
        b"\x82\x00\xa3"
        + b"\x0e"
        + _vd(magic, True, 0, query)
        + b"\x0f"
        + _vd(magic, True, 0, query)
        + b"\x10"
        + _vd(magic, True, 0, query, True)
    )


def _show(magic: int, mode: str, ps: str, query: bool) -> str:
    return (
        f"NodeToNodeVersionData {{networkMagic = NetworkMagic {magic}, diffusionMode = {mode}, "
        f"peerSharing = {ps}, query = {query}, perasSupport = PerasUnsupported}}"
    )


def _refused_15(remote_magic: int, query: bool) -> bytes:
    text = (
        "version data mismatch: "
        + _show(42, "InitiatorAndResponderDiffusionMode", "PeerSharingEnabled", False)
        + " /= "
        + _show(remote_magic, "InitiatorOnlyDiffusionMode", "PeerSharingDisabled", query)
    ).encode()
    assert 256 <= len(text) < 65536
    return b"\x82\x02\x83\x02\x0f\x79" + len(text).to_bytes(2, "big") + text


#: label -> (the proposal Haskell's ping writes, the reply Haskell's server rules give).
EXPECTED = {
    # MsgQueryReply with the local table (Server.hs:36-38): {14, 15} at magic 42,
    # InitiatorAndResponder, PeerSharingEnabled, query False.
    "query": (
        _ping_proposal(42, True),
        b"\x82\x03\xa2\x0e" + _vd(42, False, 1, False) + b"\x0f" + _vd(42, False, 1, False),
    ),
    # Refused 15 "version data mismatch: show local /= show remote" (Version.hs:145-148).
    "query-wrong-magic": (_ping_proposal(2, True), _refused_15(2, True)),
    # MsgAcceptVersion 15 with the agreed data: min mode, Enabled <> Disabled (Version.hs:134-144).
    "ping": (_ping_proposal(42, False), b"\x83\x01\x0f" + _vd(42, True, 0, False)),
    "ping-wrong-magic": (_ping_proposal(2, False), _refused_15(2, False)),
}


def _handshake_sdus(case: dict) -> tuple[bytes, bytes]:
    (conn,) = case["connections"]
    cli = [s for s in conn["sdus"] if s["from"] == "cli" and s["num"] == 0]
    vibe = [s for s in conn["sdus"] if s["from"] == "vibe" and s["num"] == 0]
    assert len(cli) == 1 and cli[0]["initiator_dir"]
    assert len(vibe) == 1 and not vibe[0]["initiator_dir"]
    return bytes.fromhex(cli[0]["payload_hex"]), bytes.fromhex(vibe[0]["payload_hex"])


@needs_capture
def test_capture_is_from_cardano_cli_11_2_4() -> None:
    assert NODE_REV in DOC["cardano_cli_version"]
    assert set(CASES) == set(EXPECTED)


@needs_capture
@pytest.mark.parametrize("label", sorted(EXPECTED))
def test_haskell_proposal_is_the_ping_table(label: str) -> None:
    """Haskell's bytes equal the table transcribed from Ping.hs, and vibe decodes them."""
    proposal, _ = _handshake_sdus(CASES[label])
    assert proposal == EXPECTED[label][0]
    msg, consumed = hc.decode_handshake_message(
        node_to_node_version_codec, hs.HandshakeState.StPropose, proposal
    )
    assert consumed == len(proposal)
    assert sorted(msg.versions) == list(NodeToNodeVersion)


@needs_capture
def test_haskell_v16_entry_decodes_with_five_fields() -> None:
    """The V16 proposal of a Haskell client decodes per node-to-node-version-data-v16.cddl."""
    from vibe.cardano.network.handshake.node_to_node_version import (
        node_to_node_version_data_codec,
    )

    proposal, _ = _handshake_sdus(CASES["query"])
    msg, _ = hc.decode_handshake_message(
        node_to_node_version_codec, hs.HandshakeState.StPropose, proposal
    )
    v16 = NodeToNodeVersion.NodeToNodeV_16
    assert node_to_node_version_data_codec.decode_data(v16, msg.versions[v16]) == (
        NodeToNodeVersionData(
            network_magic=42,
            diffusion_mode=DiffusionMode.InitiatorOnlyDiffusionMode,
            peer_sharing=PeerSharing.DISABLED,
            query=True,
            peras_support=PerasSupport.PerasSupported,
        )
    )


@needs_capture
@pytest.mark.parametrize("label", sorted(EXPECTED))
def test_vibe_reply_is_haskells(label: str) -> None:
    """Vibe's recorded reply equals the Haskell-derived bytes, and the pure server still gives it."""
    proposal, reply = _handshake_sdus(CASES[label])
    assert reply == EXPECTED[label][1]
    local = node_to_node_versions(42, lambda _v, d: d)
    assert srv.run_n2n_handshake_server(proposal, local).reply == reply


@needs_capture
def test_haskell_decodes_vibes_query_reply() -> None:
    """cardano-cli printed vibe's table: V14 and V15 with the node's data (Ping.hs:1280-1296)."""
    case = CASES["query"]
    assert case["exit_code"] == 0
    rows = [json.loads(x) for x in case["stdout"].splitlines() if x.strip()]
    tables = {k: v for r in rows for k, v in r.items() if k.startswith("NodeToNodeV_")}
    data = {
        "diffusionMode": "InitiatorAndResponderDiffusionMode",
        "networkMagic": 42,
        "peerSharing": "PeerSharingEnabled",
        "perasSupport": "PerasUnsupported",
        "query": False,
    }
    assert tables == {"NodeToNodeV_14": data, "NodeToNodeV_15": data}


@needs_capture
def test_haskell_accepts_vibes_accept_and_pings() -> None:
    """After vibe's MsgAcceptVersion, ping ran keep-alive on the mux: one cookie answered."""
    case = CASES["ping"]
    assert case["exit_code"] == 0
    (conn,) = case["connections"]
    keep_alive = [(s["from"], s["payload_hex"]) for s in conn["sdus"] if s["num"] == 8]
    # MsgKeepAlive [0, 0] / MsgKeepAliveResponse [1, 0] / MsgDone [2] (keep-alive.cddl).
    assert ("cli", "820000") in keep_alive
    assert ("vibe", "820100") in keep_alive


@needs_capture
@pytest.mark.parametrize("label", ["query-wrong-magic", "ping-wrong-magic"])
def test_haskell_reads_vibes_refusal(label: str) -> None:
    """Haskell's client decoded vibe's MsgRefuse as a message and failed the handshake.

    ``runHandshakeClientWithRTT`` returns ``Right (Left err, rtt)`` only for a
    reply that decoded and ended in a ``HandshakeProtocolError``; ping then
    logs the handshake RTT and throws (Ping.hs:1277-1281). A reply that did not
    decode, or a limit, is ``Left`` or an exception, with no RTT line.
    ``pingClients`` prints no error text, only the exit status (Ping.hs:1001-1020).
    """
    case = CASES[label]
    assert case["exit_code"] == 1
    lines = [json.loads(x) for x in case["stdout"].splitlines() if x.strip()]
    assert any("handshake rtt" in x for x in lines), case["stdout"]
    (conn,) = case["connections"]
    assert conn["closed_by"] == "vibe"
