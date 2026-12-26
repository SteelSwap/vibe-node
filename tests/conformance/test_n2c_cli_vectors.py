"""cardano-cli 11.2.4 against vibe's N2C listener and against a live 11.2.4 node.

Module m7.8.1c (EVID-1). Haskell's own client, ``cardano-cli`` 11.7.0.0 from
the 11.2.4 release (git rev ``NODE_GIT_REV``), runs the same commands
(``infra/ledger-oracle/scripts/n2c_cli_capture.py`` ``CASES``) twice:

* the **vibe half**, ``vectors/network/n2c_cli_vibe.json``
  (``tests/conformance/network_oracle/capture_n2c_cli.py``, docker lock):
  against vibe's real listener, ``run_n2c_server`` at magic 42 with no chain;
* the **Haskell half**, ``vectors/network/n2c_cli_haskell.json``
  (``infra/ledger-oracle/scripts/n2c_cli_devnet.sh``, devnet lock): against a
  peerless cardano-node 11.2.4 at magic 42.

Both put the same recording relay (``unix_tcp_relay.py``) on
``/ipc/node.socket`` in the same image, so cardano-cli sees the same
``AF_UNIX`` address and speaks N2C (Ping.hs:1161). Each case holds the exit
code, stdout, stderr, every SDU both ways and who ended the connection.

Two kinds of Haskell evidence are in the vibe half on its own: the
**proposals** are Haskell-written bytes, and the **printed output** is
Haskell's decode of vibe's replies (the client re-checks an accept,
``handshakeClientPeer'``, ouroboros-network/framework/lib/Ouroboros/Network/
Protocol/Handshake/Client.hs:144-170). The proposals equal rows of m7.8.1a's
raw capture of a live 11.2.4 node (``vectors/network/n2c_handshake.jsonl``),
so vibe's wire replies are checked against the node's bytes now, and
``submit-wrong-magic``'s stderr against the toolbox recording of the same
command against an 11.2.4 node. The cross-half tests skip until the Haskell
half is captured.

Paths are under vendor/ at the 11.2.4 pins (ouroboros-network f4bf3dd0):
``cardano-diffusion/ping/Cardano/Network/Ping.hs`` (``Ping.hs``),
``cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs``
(``Version.hs``), ``ouroboros-network/framework/lib/Ouroboros/Network/Protocol/
Handshake/Codec.hs`` (``Codec.hs``).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from helpers import CLI_VERSION, NODE_GIT_REV, REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "infra" / "ledger-oracle" / "scripts"))

import n2c_cli_capture as capture  # noqa: E402

from vibe.cardano.network.handshake import server as srv  # noqa: E402
from vibe.cardano.network.node_to_client import versions as n2cv  # noqa: E402
from vibe.cardano.network.node_to_client.version import (  # noqa: E402
    NodeToClientVersionData,
    node_to_client_version_codec,
)

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).parent / "vectors" / "network"
TOOLBOX = Path(__file__).parent / "toolbox" / "recorded"


def _load(name: str) -> dict:
    path = VECTORS / name
    return json.loads(path.read_text()) if path.exists() else {}


VIBE = _load("n2c_cli_vibe.json")
HASKELL = _load("n2c_cli_haskell.json")
VIBE_CASES = {c["label"]: c for c in VIBE.get("cases", [])}
HASKELL_CASES = {c["label"]: c for c in HASKELL.get("cases", [])}
RAW_ROWS = {
    r["label"]: r
    for r in (
        json.loads(x)
        for x in (VECTORS / "n2c_handshake.jsonl").read_text().splitlines()
        if x.strip()
    )
}

needs_vibe = pytest.mark.skipif(
    not VIBE_CASES,
    reason="no n2c_cli_vibe vectors: run tests/conformance/network_oracle/capture_n2c_cli.py "
    "under the docker lock",
)
needs_both = pytest.mark.skipif(
    not VIBE_CASES or not HASKELL_CASES,
    reason="no n2c_cli_haskell vectors yet: run infra/ledger-oracle/scripts/n2c_cli_devnet.sh "
    "through infra/devnet/devnet-run and copy n2c_cli_haskell.json to "
    "tests/conformance/vectors/network/",
)

LABELS = list(capture.CASES)
#: The command whose LocalStateQuery part is not compared (m7.8.12/13): the
#: vibe half runs with no ledger, so only the handshake is asserted.
HANDSHAKE_ONLY = {"query-tip"}

#: label -> the m7.8.1a row of a live 11.2.4 node with the same proposal bytes.
RAW_ROW_OF = {
    "ping-query": "query",
    "ping-query-text": "query",
    "ping-query-wrong-magic": "wrong-magic-query",
    "ping-handshake": "v23",
    "ping-handshake-wrong-magic": "wrong-magic",
    "query-tip": "v23",
}

#: label -> (network magic, query) the client proposes.
PROPOSED = {
    "ping-query": (42, True),
    "ping-query-text": (42, True),
    "ping-query-wrong-magic": (2, True),
    "ping-handshake": (42, False),
    "ping-handshake-wrong-magic": (2, False),
    "query-tip-wrong-magic": (43, False),
    "submit-wrong-magic": (43, False),
    "query-tip": (42, False),
}

V23 = 23 | 1 << 15  # nodeToClientVersionCodec, Version.hs:84-91


def _vdata(magic: int, query: bool) -> bytes:
    """``TList [TInt magic, TBool query]`` (Version.hs:140-142), magic < 256."""
    m = bytes([magic]) if magic < 24 else b"\x18" + bytes([magic])
    return b"\x82" + m + (b"\xf5" if query else b"\xf4")


def _proposal(magic: int, query: bool) -> bytes:
    """``MsgProposeVersions`` ``[0, {32791: data}]`` (Codec.hs:119-125, Ping.hs:1261-1270)."""
    return b"\x82\x00\xa1\x19\x80\x17" + _vdata(magic, query)


def _show(magic: int, query: bool) -> str:
    """Derived ``Show NodeToClientVersionData``; ``NetworkMagic`` shows via ``Quiet``."""
    return f"NodeToClientVersionData {{networkMagic = NetworkMagic {magic}, query = {query}}}"


def _refused(remote_magic: int, remote_query: bool) -> bytes:
    """``MsgRefuse (Refused NodeToClientV_23 text)`` (Codec.hs:142-145, :257-261).

    ``acceptableVersion local remote`` with the node's ``local`` data first
    (``query = False``, ``stdVersionDataNTC``), Version.hs:123-132.
    """
    text = (
        f"version data mismatch: {_show(42, False)} /= {_show(remote_magic, remote_query)}"
    ).encode()
    assert 24 <= len(text) < 256
    return b"\x82\x02\x83\x02\x19\x80\x17\x78" + bytes([len(text)]) + text


def _handshake_sdus(case: dict) -> tuple[dict, dict]:
    """The one client and the one server SDU of mini-protocol 0."""
    (conn,) = case["connections"]
    cli = [s for s in conn["sdus"] if s["from"] == "cli" and s.get("num") == 0]
    server = [s for s in conn["sdus"] if s["from"] == "server" and s.get("num") == 0]
    assert len(cli) == 1 and len(server) == 1, conn["sdus"]
    return cli[0], server[0]


def _wire(case: dict) -> tuple[bytes, bytes]:
    cli, server = _handshake_sdus(case)
    return bytes.fromhex(cli["payload_hex"]), bytes.fromhex(server["payload_hex"])


def _local() -> object:
    return n2cv.local_responder_versions(42, lambda v, b, d: None)


_RTT_JSON = re.compile(r'("(?:network_rtt|handshake rtt)":)[-+0-9.eE]+')
_RTT_TEXT = re.compile(r"((?:network|handshake) rtt:\s*)[0-9.]+s")
#: A GHC unit id in a CallStack: ``<package>-<version>-<hash>``. The hash is a
#: build hash (the platform is in it), not behaviour; source positions stay.
_UNIT_ID = re.compile(r"\b([A-Za-z][A-Za-z0-9-]*?-\d+(?:\.\d+)+)-[A-Za-z0-9]{22}\b")


def scrub(text: str) -> str:
    """Scrub, the same way on both halves, only what is timing or a build hash."""
    text = _RTT_JSON.sub(r"\1<rtt>", text)
    text = _RTT_TEXT.sub(r"\1<rtt>s", text)
    return _UNIT_ID.sub(r"\1-<unit>", text)


def test_scrub_keeps_everything_but_rtts_and_unit_ids() -> None:
    line = '{"handshake rtt":1.3193e-2,"host":"/ipc/node.socket","network_rtt":2.9e-5}'
    assert scrub(line) == '{"handshake rtt":<rtt>,"host":"/ipc/node.socket","network_rtt":<rtt>}'
    assert scrub("x, network rtt: 0.012s") == "x, network rtt: <rtt>s"
    stack = "Run.hs:56:5 in cardano-cli-11.7.0.0-F7vHA5ed7B0GVVEjjIZLDa:Cardano.CLI.Run"
    assert scrub(stack) == "Run.hs:56:5 in cardano-cli-11.7.0.0-<unit>:Cardano.CLI.Run"
    assert scrub("NetworkMagic 42 /= NetworkMagic 43") == "NetworkMagic 42 /= NetworkMagic 43"


def test_tx_envelope_is_the_toolboxs() -> None:
    """Both halves submit the envelope the toolbox recording was made with."""
    from vibe.tools.oracle.toolbox import text_envelope_tx

    tx = b"\x84\xa0\xa0\xf5\xf6"
    assert capture.tx_envelope(tx) == text_envelope_tx(tx, "conway")


# ---------------------------------------------------------------------------
# The vibe half
# ---------------------------------------------------------------------------


@needs_vibe
def test_vibe_capture_is_cardano_cli_11_2_4() -> None:
    assert NODE_GIT_REV in VIBE["cardano_cli_version"]
    assert CLI_VERSION in VIBE["cardano_cli_version"]
    assert VIBE["network_magic"] == capture.MAGIC
    assert [(c["label"], c["args"]) for c in VIBE["cases"]] == list(capture.CASES.items())
    for case in VIBE["cases"]:
        assert case["server_running"], case["label"]
        assert len(case["connections"]) == 1, case["label"]


@needs_vibe
@pytest.mark.parametrize("label", LABELS)
def test_cli_proposal_is_the_one_version_table(label: str) -> None:
    """cardano-cli proposes ``NodeToClientV_23`` only, on the initiator direction.

    ``ping``: ``foldMapVersions`` over ``[minBound .. maxBound]`` with
    ``query = mode == query`` (Ping.hs:1261-1270); the enum has one
    constructor at the pin (Version.hs:70-74). ``query tip`` and
    ``transaction submit`` propose the same single row with ``query = False``.
    """
    cli, _ = _handshake_sdus(VIBE_CASES[label])
    assert cli["initiator_dir"]
    assert bytes.fromhex(cli["payload_hex"]) == _proposal(*PROPOSED[label])


@needs_vibe
@pytest.mark.parametrize("label", sorted(RAW_ROW_OF))
def test_vibe_wire_reply_is_the_11_2_4_nodes(label: str) -> None:
    """The same Haskell-written proposal got the same bytes from a live 11.2.4 node."""
    proposal, reply = _wire(VIBE_CASES[label])
    row = RAW_ROWS[RAW_ROW_OF[label]]
    assert proposal.hex() == row["proposal_hex"]
    assert row["outcome"] == "reply"
    assert reply.hex() == row["reply_hex"]


@needs_vibe
@pytest.mark.parametrize("label", ["query-tip-wrong-magic", "submit-wrong-magic"])
def test_vibe_wire_refusal_for_magic_43(label: str) -> None:
    """No raw row proposes magic 43: the bytes are transcribed from Version.hs and Codec.hs."""
    _, reply = _wire(VIBE_CASES[label])
    assert reply == _refused(43, False)


@needs_vibe
@pytest.mark.parametrize("label", LABELS)
def test_vibe_reply_is_one_responder_sdu(label: str) -> None:
    """The reply is one SDU on mini-protocol 0 with the responder bit set.

    ``runHandshakeServer`` sends over ``bearerAsChannel bearer
    handshakeProtocolNum ResponderDir`` (network-mux/src/Network/Mux/Types.hs:507-530;
    the direction bit, Codec.hs:39-53 of network-mux).
    """
    _, server = _handshake_sdus(VIBE_CASES[label])
    assert server["initiator_dir"] is False


@needs_vibe
@pytest.mark.parametrize("label", LABELS)
def test_pure_server_gives_the_recorded_reply(label: str) -> None:
    """The pure server, fed the recorded cardano-cli proposal, writes the recorded reply.

    And where the Haskell half is captured, that is the 11.2.4 node's reply too.
    """
    proposal, reply = _wire(VIBE_CASES[label])
    assert srv.run_n2c_handshake_server(proposal, _local()).reply == reply
    if label in HASKELL_CASES:
        assert _wire(HASKELL_CASES[label])[1] == reply


@needs_vibe
def test_haskell_client_decodes_vibes_query_reply() -> None:
    """``MsgQueryReply`` printed by ``LogNodeToClientVersionData`` in ``WithHost``.

    JSON: ``object [show version .= versionData]`` plus ``"host" .= show
    host`` (Ping.hs:508-509, :1426-1432); the data's ``ToJSON``
    (cardano-diffusion/orphan-instances/Cardano/Network/OrphanInstances.hs:97-101).
    Text: ``show host ++ ", "`` padded to 47, then ``show version``, ``show
    networkMagic`` and ``show query`` (Ping.hs:462-473, :1420-1424). The
    data are the node's own (``query = False``), not the client's.
    """
    q = VIBE_CASES["ping-query"]
    assert (q["exit_code"], q["stderr"]) == (0, "")
    assert [json.loads(x) for x in q["stdout"].splitlines()] == [
        {"NodeToClientV_23": {"networkMagic": 42, "query": False}, "host": capture.SOCKET}
    ]
    t = VIBE_CASES["ping-query-text"]
    assert (t["exit_code"], t["stderr"]) == (0, "")
    host = f"{capture.SOCKET}, ".ljust(47)
    assert t["stdout"] == host + "NodeToClientV_23 NetworkMagic 42 False\n"


@needs_vibe
def test_haskell_client_accepts_vibes_accept() -> None:
    """Haskell's client re-checked vibe's ``MsgAcceptVersion`` and agreed V23.

    An unknown number would be ``NotRecognisedVersion``, data that do not
    decode ``HandshakeDecodeError``, data ``acceptableVersion`` refuses
    ``InvalidServerSelection`` (Client.hs:144-170); each is a non-zero exit.
    N2C ``ping`` mode then does nothing more (Ping.hs:1389); the RTT lines
    and ``negotiated_versions`` (``toJSON NodeToClientV_23 = 23``,
    OrphanInstances.hs:84-86, Ping.hs:1441-1444) are printed.
    """
    case = VIBE_CASES["ping-handshake"]
    assert (case["exit_code"], case["stderr"]) == (0, "")
    assert scrub(case["stdout"]).splitlines() == [
        '{"host":"/ipc/node.socket","network_rtt":<rtt>}',
        '{"handshake rtt":<rtt>,"host":"/ipc/node.socket"}',
        '{"host":"/ipc/node.socket","negotiated_versions":23}',
    ]
    (conn,) = case["connections"]
    assert conn["closed_by"] == "client"


@needs_vibe
@pytest.mark.parametrize("label", ["ping-query-wrong-magic", "ping-handshake-wrong-magic"])
def test_haskell_client_reads_vibes_refusal(label: str) -> None:
    """A decoded ``MsgRefuse``: the handshake RTT is logged, then ``HandshakeException``.

    ``Right (Left err, rtt)`` is only a reply that decoded (Ping.hs:1279-1281);
    ``pingClients`` exits with ``exitFailure`` (Ping.hs:1019-1020). The server
    ends the connection: the connection handler returns after the refusal
    (ouroboros-network/framework/lib/Ouroboros/Network/ConnectionHandler.hs:443-445).
    """
    case = VIBE_CASES[label]
    assert (case["exit_code"], case["stderr"]) == (1, "")
    lines = [json.loads(x) for x in case["stdout"].splitlines()]
    assert any("handshake rtt" in x for x in lines), case["stdout"]
    assert not any("negotiated_versions" in x for x in lines)
    (conn,) = case["connections"]
    assert conn["closed_by"] == "server"


@needs_vibe
def test_refusal_text_is_local_then_remote() -> None:
    """``acceptableVersion local remote``: the node's data before ``/=`` (Version.hs:130-132)."""
    stderr = VIBE_CASES["query-tip-wrong-magic"]["stderr"]
    assert VIBE_CASES["query-tip-wrong-magic"]["exit_code"] == 1
    text = _refused(43, False)[9:].decode()
    assert stderr == f'\ncardano-cli: HandshakeError (Refused NodeToClientV_23 "{text}")'
    local, remote = text.split(" /= ")
    assert "NetworkMagic 42" in local and "NetworkMagic 43" in remote


@needs_vibe
def test_submit_refusal_matches_toolbox_recording() -> None:
    """Byte for byte what the same cardano-cli printed against an 11.2.4 node.

    And the toolbox does not take the handshake refusal for a ledger verdict.
    """
    from vibe.tools.oracle.toolbox import is_ledger_rejection

    case = VIBE_CASES["submit-wrong-magic"]
    recorded = (TOOLBOX / "submit-handshake-refused.stderr.txt").read_text()
    assert case["exit_code"] == 1
    assert case["stderr"] == recorded
    assert is_ledger_rejection(case["stderr"]) is False


@needs_vibe
def test_query_tip_handshake_is_accepted() -> None:
    """``query tip`` agreed V23 and went on to LocalStateQuery (mini-protocol 7).

    Only the handshake is asserted: the vibe half runs with no ledger, so
    the query itself never completes (m7.8.12/13 own LocalStateQuery).
    """
    case = VIBE_CASES["query-tip"]
    proposal, reply = _wire(case)
    assert reply == b"\x83\x01\x19\x80\x17" + _vdata(42, False)
    assert "HandshakeError" not in case["stderr"]
    (conn,) = case["connections"]
    assert any(s["from"] == "cli" and s.get("num") == 7 for s in conn["sdus"])


# ---------------------------------------------------------------------------
# The two halves together (skipped until the Haskell half is captured)
# ---------------------------------------------------------------------------


@needs_both
def test_haskell_capture_is_11_2_4() -> None:
    assert "11.2.4" in HASKELL["node_version"] and NODE_GIT_REV in HASKELL["node_version"]
    assert NODE_GIT_REV in HASKELL["cardano_cli_version"]
    assert [(c["label"], c["args"]) for c in HASKELL["cases"]] == list(capture.CASES.items())
    for case in HASKELL["cases"]:
        assert case["server_running"], case["label"]
        assert len(case["connections"]) == 1, case["label"]
        assert not case["timed_out"], case["label"]


@needs_both
@pytest.mark.parametrize("label", [x for x in LABELS if x not in HANDSHAKE_ONLY])
def test_cli_sees_the_same_from_vibe_and_haskell(label: str) -> None:
    """Exit code, stdout and stderr equal after scrubbing only RTTs and unit ids.

    Who ended the connection is compared where Haskell fixes the order: a
    version query is held 20 s by the server (ConnectionHandler.hs:475-479)
    and an accepted N2C ping leaves the server's mux running
    (ConnectionHandler.hs:446-474), so the client ends first. After a
    refusal both sides close at once and the order is a race.
    """
    v, h = VIBE_CASES[label], HASKELL_CASES[label]
    assert v["exit_code"] == h["exit_code"]
    assert scrub(v["stdout"]) == scrub(h["stdout"])
    assert scrub(v["stderr"]) == scrub(h["stderr"])
    if label in ("ping-query", "ping-query-text", "ping-handshake"):
        assert v["connections"][0]["closed_by"] == h["connections"][0]["closed_by"] == "client"


@needs_both
@pytest.mark.parametrize("label", LABELS)
def test_cli_proposals_are_the_same(label: str) -> None:
    """Same binary, same arguments: a difference means the capture is wrong, not vibe."""
    assert _wire(VIBE_CASES[label])[0] == _wire(HASKELL_CASES[label])[0]


@needs_both
@pytest.mark.parametrize("label", LABELS)
def test_replies_are_byte_identical(label: str) -> None:
    """The reply SDU: payload and direction bit."""
    (_, vs), (_, hs) = _handshake_sdus(VIBE_CASES[label]), _handshake_sdus(HASKELL_CASES[label])
    assert (vs["payload_hex"], vs["initiator_dir"]) == (hs["payload_hex"], hs["initiator_dir"])


@needs_both
def test_query_tip_haskell_half_has_no_handshake_error() -> None:
    case = HASKELL_CASES["query-tip"]
    assert case["exit_code"] == 0, case["stderr"]
    assert "HandshakeError" not in case["stderr"]


# ---------------------------------------------------------------------------
# The checks discriminate
# ---------------------------------------------------------------------------


class _FakeBearer:
    def __init__(self, proposal: bytes) -> None:
        self.proposal = proposal
        self.written: list = []

    async def read_segment(self):  # noqa: ANN201
        from vibe.core.multiplexer.segment import MuxSegment

        return MuxSegment(timestamp=0, protocol_id=0, is_initiator=True, payload=self.proposal)

    async def write_segment(self, segment) -> None:  # noqa: ANN001
        self.written.append(segment)


def _bearer_reply(proposal: bytes) -> bytes:
    """The SDU ``run_handshake_server_on_bearer`` writes, without its timestamp."""
    import asyncio

    from vibe.core.multiplexer.segment import encode_segment

    bearer = _FakeBearer(proposal)
    asyncio.run(
        srv.run_handshake_server_on_bearer(
            bearer, lambda d: srv.run_n2c_handshake_server(d, _local())
        )
    )
    (segment,) = bearer.written
    return encode_segment(segment)[4:]


def _haskell_reply(raw_label: str) -> bytes:
    return bytes.fromhex(RAW_ROWS[raw_label]["reply_hex"])


def test_bearer_reply_is_haskells_sdu() -> None:
    """Responder bit, mini-protocol 0, the node's reply bytes (n2c_handshake.jsonl ``query``)."""
    reply = _haskell_reply("query")
    assert (
        _bearer_reply(_proposal(42, True)) == b"\x80\x00" + len(reply).to_bytes(2, "big") + reply
    )


def test_mutants_are_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each mutant of the port makes a comparison with Haskell's bytes fail."""
    local = _local()

    def reply(magic: int, query: bool) -> bytes | None:
        return srv.run_n2c_handshake_server(_proposal(magic, query), local).reply

    # Unmutated, against the live 11.2.4 node's bytes.
    assert reply(2, True) == _haskell_reply("wrong-magic-query")
    assert reply(42, False) == _haskell_reply("v23")
    with monkeypatch.context() as m:
        # acceptableVersion's arguments swapped: remote shown before local.
        orig = NodeToClientVersionData.acceptable_version
        m.setattr(NodeToClientVersionData, "acceptable_version", lambda s, r: orig(r, s))
        assert reply(2, True) != _haskell_reply("wrong-magic-query")
        assert reply(2, False) != _haskell_reply("wrong-magic")
    with monkeypatch.context() as m:
        # The table at a fictitious V22: the number vibe writes back.
        from vibe.cardano.binary.term import Term, TermKind

        m.setattr(
            type(node_to_client_version_codec),
            "encode_term",
            lambda self, v: Term(TermKind.INT, 22 | 1 << 15),
        )
        assert reply(42, False) != _haskell_reply("v23")
        assert reply(42, True) != _haskell_reply("query")
    with monkeypatch.context() as m:
        # The reply SDU written on the initiator direction.
        import vibe.core.multiplexer.segment as seg

        real = seg.MuxSegment

        def initiator(**kw):  # noqa: ANN003, ANN202
            return real(**{**kw, "is_initiator": True})

        m.setattr(seg, "MuxSegment", initiator)
        good = _haskell_reply("query")
        assert _bearer_reply(_proposal(42, True)) != (
            b"\x80\x00" + len(good).to_bytes(2, "big") + good
        )


def test_relay_records_unix_to_unix_with_half_close(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """The Haskell half's relay mode (``unix:`` in, ``unix:`` out, ``--record``).

    A harness check, not Haskell evidence: bytes pass both ways unchanged, the
    client's end of stream reaches the server as a half-close (the server can
    still answer), and the record says the client ended first.
    """
    import socket
    import subprocess
    import tempfile
    import time

    work = Path(tempfile.mkdtemp(prefix="relay-"))
    server_path, relay_path, record = work / "s", work / "r", work / "rec"
    srv_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv_sock.bind(str(server_path))
    srv_sock.listen(1)
    relay = subprocess.Popen(
        [
            sys.executable,
            str(REPO_ROOT / "tests/conformance/network_oracle/unix_tcp_relay.py"),
            str(relay_path),
            f"unix:{server_path}",
            "--record",
            str(record),
        ]
    )
    try:
        for _ in range(100):
            if relay_path.exists():
                break
            time.sleep(0.05)
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.connect(str(relay_path))
        client.sendall(b"ping")
        client.shutdown(socket.SHUT_WR)
        conn, _ = srv_sock.accept()
        got = b""
        while chunk := conn.recv(16):
            got += chunk
        conn.sendall(b"pong")
        conn.close()
        back = b""
        while chunk := client.recv(16):
            back += chunk
        client.close()
        for _ in range(100):
            if (record / "conn-0.json").exists():
                break
            time.sleep(0.05)
        rec = json.loads((record / "conn-0.json").read_text())
    finally:
        relay.terminate()
        relay.wait(timeout=10)
        srv_sock.close()
    assert (got, back) == (b"ping", b"pong")
    assert (rec["up_hex"], rec["down_hex"]) == (b"ping".hex(), b"pong".hex())
    assert (rec["closed_by"], rec["error"]) == ("client", None)
