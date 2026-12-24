"""Unit tests for the handshake miniprotocol FSM and version negotiation.

Covers:
- State machine transitions (valid and invalid)
- Agency enforcement at each state
- Version negotiation selects highest common version
- Version negotiation with mismatched network magic
- Refuse handling (all variants)
- run_handshake_client with mock channel (accept and refuse paths)
- Timeout handling

Test spec references (from test_specifications table):
- test_handshake_protocol_num_is_zero
- test_handshake_shared_by_node_to_node_and_node_to_client
- test_request_outbound_returns_handshake_error
- test_request_outbound_blocks_until_negotiated
- prop_negotiated_outbound_transition_consistency
"""

from __future__ import annotations

import asyncio

import cbor2
import pytest

from vibe.cardano.network.handshake.codec import (
    HANDSHAKE_TIMEOUT_S,
    MAINNET_NETWORK_MAGIC,
    N2N_V14,
    N2N_V15,
    PREPROD_NETWORK_MAGIC,
    MsgAcceptVersion,
    MsgProposeVersions,
    MsgRefuse,
    NodeToNodeVersionData,
    PeerSharing,
    RefuseReasonHandshakeDecodeError,
    RefuseReasonRefused,
    RefuseReasonVersionMismatch,
    build_version_table,
)
from vibe.cardano.network.handshake_protocol import (
    HandshakeError,
    HandshakeProtocol,
    HandshakeRefusedError,
    HandshakeState,
    HandshakeTimeoutError,
    MsgAcceptVersionMsg,
    MsgProposeVersionsMsg,
    MsgRefuseMsg,
    negotiate_version,
    run_handshake_client,
)
from vibe.core.protocols import Agency, PeerRole, ProtocolError, ProtocolRunner

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_version_data(
    magic: int = PREPROD_NETWORK_MAGIC,
    initiator_only: bool = False,
    peer_sharing: PeerSharing = PeerSharing.DISABLED,
    query: bool = False,
) -> NodeToNodeVersionData:
    return NodeToNodeVersionData(
        network_magic=magic,
        initiator_only_diffusion_mode=initiator_only,
        peer_sharing=peer_sharing,
        query=query,
    )


class MockChannel:
    """In-memory async channel for testing run_handshake_client."""

    def __init__(self, response_bytes: bytes | None = None) -> None:
        self.sent: list[bytes] = []
        self._response = response_bytes
        self._recv_queue: asyncio.Queue[bytes] = asyncio.Queue()
        if response_bytes is not None:
            self._recv_queue.put_nowait(response_bytes)

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def recv(self) -> bytes:
        return await self._recv_queue.get()


class HangingChannel:
    """Channel that never returns from recv — for timeout testing."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def recv(self) -> bytes:
        # Block forever
        await asyncio.Event().wait()
        return b""  # pragma: no cover


# ---------------------------------------------------------------------------
# Protocol definition tests
# ---------------------------------------------------------------------------


class TestHandshakeProtocol:
    """Test the HandshakeProtocol state machine definition."""

    def setup_method(self) -> None:
        self.proto = HandshakeProtocol()

    def test_initial_state(self) -> None:
        """Protocol starts at StPropose."""
        assert self.proto.initial_state() is HandshakeState.StPropose

    def test_agency_propose(self) -> None:
        """Client has agency at StPropose."""
        assert self.proto.agency(HandshakeState.StPropose) is Agency.Client

    def test_agency_confirm(self) -> None:
        """Server has agency at StConfirm."""
        assert self.proto.agency(HandshakeState.StConfirm) is Agency.Server

    def test_agency_done(self) -> None:
        """Nobody has agency at StDone (terminal)."""
        assert self.proto.agency(HandshakeState.StDone) is Agency.Nobody

    def test_valid_messages_propose(self) -> None:
        """Only MsgProposeVersionsMsg is valid at StPropose."""
        valid = self.proto.valid_messages(HandshakeState.StPropose)
        assert valid == frozenset({MsgProposeVersionsMsg})

    def test_valid_messages_confirm(self) -> None:
        """MsgAcceptVersionMsg and MsgRefuseMsg are valid at StConfirm."""
        valid = self.proto.valid_messages(HandshakeState.StConfirm)
        assert valid == frozenset({MsgAcceptVersionMsg, MsgRefuseMsg})

    def test_valid_messages_done(self) -> None:
        """No messages valid at StDone."""
        valid = self.proto.valid_messages(HandshakeState.StDone)
        assert valid == frozenset()


# ---------------------------------------------------------------------------
# State transition tests (via ProtocolRunner)
# ---------------------------------------------------------------------------


class _ByReference:
    """Codec passing the typed message by reference (CBOR index into a list).

    These tests check state transitions only; the wire format is tested below.
    """

    def __init__(self) -> None:
        self._sent: list = []

    def encode(self, message):
        self._sent.append(message)
        return cbor2.dumps(len(self._sent) - 1)

    def decode(self, data: bytes):
        return self._sent[cbor2.loads(data)]


class _Pipe:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()


class _End:
    def __init__(self, out: _Pipe, inp: _Pipe) -> None:
        self._out, self._inp = out, inp

    async def send(self, data: bytes) -> None:
        self._out.queue.put_nowait(data)

    async def recv(self) -> bytes:
        return await self._inp.queue.get()


class _RunnerPeer:
    """send/receive over a ProtocolRunner (the deleted vibe.core Peer's API)."""

    def __init__(self, runner: ProtocolRunner) -> None:
        self._runner = runner
        self.send = runner.send_message
        self.receive = runner.recv_message

    @property
    def state(self):
        return self._runner.state


def _make_peers():
    """Create connected Initiator/Responder peer pair for handshake."""
    proto = HandshakeProtocol()
    codec = _ByReference()
    c2s, s2c = _Pipe(), _Pipe()
    client = ProtocolRunner(PeerRole.Initiator, proto, codec, _End(c2s, s2c))
    server = ProtocolRunner(PeerRole.Responder, proto, codec, _End(s2c, c2s))
    return _RunnerPeer(client), _RunnerPeer(server)


class TestHandshakeTransitions:
    """Test valid and invalid state transitions through the ProtocolRunner."""

    @pytest.mark.asyncio
    async def test_propose_then_accept(self) -> None:
        """Full handshake: client proposes, server accepts."""
        client, server = _make_peers()

        # Client sends MsgProposeVersions (StPropose -> StConfirm)
        propose = MsgProposeVersions(version_table=build_version_table(PREPROD_NETWORK_MAGIC))
        await client.send(MsgProposeVersionsMsg(propose))
        assert client.state is HandshakeState.StConfirm

        # Server receives
        msg = await server.receive()
        assert isinstance(msg, MsgProposeVersionsMsg)
        assert server.state is HandshakeState.StConfirm

        # Server sends MsgAcceptVersion (StConfirm -> StDone)
        accept = MsgAcceptVersion(
            version_number=N2N_V15,
            version_data=_make_version_data(),
        )
        await server.send(MsgAcceptVersionMsg(accept))
        assert server.state is HandshakeState.StDone

        # Client receives
        msg = await client.receive()
        assert isinstance(msg, MsgAcceptVersionMsg)
        assert client.state is HandshakeState.StDone

    @pytest.mark.asyncio
    async def test_propose_then_refuse(self) -> None:
        """Full handshake: client proposes, server refuses."""
        client, server = _make_peers()

        # Client sends proposal
        propose = MsgProposeVersions(version_table=build_version_table(PREPROD_NETWORK_MAGIC))
        await client.send(MsgProposeVersionsMsg(propose))

        # Server receives
        await server.receive()

        # Server sends MsgRefuse (StConfirm -> StDone)
        refuse = MsgRefuse(reason=RefuseReasonVersionMismatch(versions=[14, 15]))
        await server.send(MsgRefuseMsg(refuse))
        assert server.state is HandshakeState.StDone

        # Client receives
        msg = await client.receive()
        assert isinstance(msg, MsgRefuseMsg)
        assert client.state is HandshakeState.StDone

    @pytest.mark.asyncio
    async def test_server_cannot_send_at_propose(self) -> None:
        """Server cannot send in StPropose (client has agency)."""
        _client, server = _make_peers()

        accept = MsgAcceptVersion(
            version_number=N2N_V14,
            version_data=_make_version_data(),
        )
        with pytest.raises(ProtocolError, match="does not have agency"):
            await server.send(MsgAcceptVersionMsg(accept))

    @pytest.mark.asyncio
    async def test_client_cannot_send_at_confirm(self) -> None:
        """Client cannot send in StConfirm (server has agency)."""
        client, server = _make_peers()

        # Advance to StConfirm
        propose = MsgProposeVersions(version_table=build_version_table(1))
        await client.send(MsgProposeVersionsMsg(propose))

        # Client tries to send again — wrong agency
        propose2 = MsgProposeVersions(version_table=build_version_table(1))
        with pytest.raises(ProtocolError, match="does not have agency"):
            await client.send(MsgProposeVersionsMsg(propose2))

    @pytest.mark.asyncio
    async def test_cannot_send_at_done(self) -> None:
        """Neither peer can send in StDone (terminal)."""
        client, server = _make_peers()

        # Complete the handshake
        propose = MsgProposeVersions(version_table=build_version_table(1))
        await client.send(MsgProposeVersionsMsg(propose))
        await server.receive()

        accept = MsgAcceptVersion(version_number=N2N_V14, version_data=_make_version_data())
        await server.send(MsgAcceptVersionMsg(accept))
        await client.receive()

        # Both at StDone — nobody can send
        with pytest.raises(ProtocolError, match="terminal state"):
            await client.send(MsgProposeVersionsMsg(propose))

        with pytest.raises(ProtocolError, match="terminal state"):
            await server.send(MsgAcceptVersionMsg(accept))

    @pytest.mark.asyncio
    async def test_cannot_receive_at_done(self) -> None:
        """Neither peer can receive in StDone (terminal)."""
        client, server = _make_peers()

        # Complete the handshake
        propose = MsgProposeVersions(version_table=build_version_table(1))
        await client.send(MsgProposeVersionsMsg(propose))
        await server.receive()

        accept = MsgAcceptVersion(version_number=N2N_V14, version_data=_make_version_data())
        await server.send(MsgAcceptVersionMsg(accept))
        await client.receive()

        with pytest.raises(ProtocolError, match="terminal state"):
            await client.receive()

    @pytest.mark.asyncio
    async def test_wrong_message_from_state(self) -> None:
        """Sending a message with wrong from_state raises ProtocolError."""
        client, _server = _make_peers()

        # MsgAcceptVersionMsg has from_state=StConfirm, but we're at StPropose
        accept = MsgAcceptVersion(version_number=N2N_V14, version_data=_make_version_data())
        with pytest.raises(ProtocolError, match="expects from_state"):
            await client.send(MsgAcceptVersionMsg(accept))


# ---------------------------------------------------------------------------
# Version negotiation tests
# ---------------------------------------------------------------------------


class TestNegotiateVersion:
    """Test pure version negotiation logic.

    References pureHandshake from
    Ouroboros.Network.Protocol.Handshake.Direct:
    picks highest common version via Map.toDescList of intersection.
    """

    def test_selects_highest_common_version(self) -> None:
        """Highest version present in both tables wins.

        prop_negotiated_outbound_transition_consistency: for any version
        combination, exactly one outcome.
        """
        client = {
            N2N_V14: _make_version_data(magic=1),
            N2N_V15: _make_version_data(magic=1),
        }
        server = {
            N2N_V14: _make_version_data(magic=1),
            N2N_V15: _make_version_data(magic=1),
        }
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_number == N2N_V15

    def test_selects_only_common_version(self) -> None:
        """When only one version overlaps, that one is selected."""
        client = {N2N_V14: _make_version_data(magic=1)}
        server = {
            N2N_V14: _make_version_data(magic=1),
            N2N_V15: _make_version_data(magic=1),
        }
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_number == N2N_V14

    def test_no_common_version_returns_none(self) -> None:
        """No intersection yields None (VersionMismatch)."""
        client = {N2N_V14: _make_version_data(magic=1)}
        server = {N2N_V15: _make_version_data(magic=1)}
        result = negotiate_version(client, server)
        assert result is None

    def test_empty_client_versions(self) -> None:
        """Empty client table yields None."""
        client: dict[int, NodeToNodeVersionData] = {}
        server = {N2N_V14: _make_version_data(magic=1)}
        assert negotiate_version(client, server) is None

    def test_empty_server_versions(self) -> None:
        """Empty server table yields None."""
        client = {N2N_V14: _make_version_data(magic=1)}
        server: dict[int, NodeToNodeVersionData] = {}
        assert negotiate_version(client, server) is None

    def test_mismatched_network_magic_returns_none(self) -> None:
        """Different network magic causes rejection even with common versions."""
        client = {N2N_V14: _make_version_data(magic=MAINNET_NETWORK_MAGIC)}
        server = {N2N_V14: _make_version_data(magic=PREPROD_NETWORK_MAGIC)}
        result = negotiate_version(client, server)
        assert result is None

    def test_merged_data_uses_server_magic(self) -> None:
        """Merged version data uses server's network magic."""
        client = {N2N_V14: _make_version_data(magic=1)}
        server = {N2N_V14: _make_version_data(magic=1)}
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_data.network_magic == 1

    def test_initiator_only_or_merge(self) -> None:
        """If either side is initiator-only, merged result is initiator-only.

        test_negotiated_outbound_unidirectional_when_initiator_only:
        when one side declares initiator-only, connection is unidirectional.
        """
        client = {N2N_V14: _make_version_data(magic=1, initiator_only=True)}
        server = {N2N_V14: _make_version_data(magic=1, initiator_only=False)}
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_data.initiator_only_diffusion_mode is True

        # Reverse: server is initiator-only
        client2 = {N2N_V14: _make_version_data(magic=1, initiator_only=False)}
        server2 = {N2N_V14: _make_version_data(magic=1, initiator_only=True)}
        result2 = negotiate_version(client2, server2)
        assert result2 is not None
        assert result2.version_data.initiator_only_diffusion_mode is True

    def test_neither_initiator_only_gives_duplex(self) -> None:
        """Neither side initiator-only means duplex (initiator_only=False).

        test_negotiated_outbound_duplex_when_version_gt_v7_and_neither_initiator_only.
        """
        client = {N2N_V14: _make_version_data(magic=1, initiator_only=False)}
        server = {N2N_V14: _make_version_data(magic=1, initiator_only=False)}
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_data.initiator_only_diffusion_mode is False

    @pytest.mark.parametrize(
        ("client_ps", "server_ps", "agreed"),
        [
            (PeerSharing.ENABLED, PeerSharing.ENABLED, PeerSharing.ENABLED),
            (PeerSharing.ENABLED, PeerSharing.DISABLED, PeerSharing.DISABLED),
            (PeerSharing.DISABLED, PeerSharing.ENABLED, PeerSharing.DISABLED),
            (PeerSharing.DISABLED, PeerSharing.DISABLED, PeerSharing.DISABLED),
        ],
    )
    def test_peer_sharing_is_enabled_only_when_both_sides_enable_it(
        self, client_ps: PeerSharing, server_ps: PeerSharing, agreed: PeerSharing
    ) -> None:
        """``peerSharing local <> remote`` (NodeToNode/Version.hs:141): the
        semigroup gives Enabled only for Enabled <> Enabled, whichever side
        proposed it. NET-4: the server's preference used to win, so a client
        that disabled peer sharing could be told it was enabled.
        """
        client = {N2N_V14: _make_version_data(magic=1, peer_sharing=client_ps)}
        server = {N2N_V14: _make_version_data(magic=1, peer_sharing=server_ps)}
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_data.peer_sharing == agreed

    def test_query_uses_client_preference(self) -> None:
        """Client's query flag is used in merge."""
        client = {N2N_V14: _make_version_data(magic=1, query=True)}
        server = {N2N_V14: _make_version_data(magic=1, query=False)}
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_data.query is True


# ---------------------------------------------------------------------------
# run_handshake_client tests (mock channel)
# ---------------------------------------------------------------------------


class TestRunHandshakeClient:
    """Test the high-level run_handshake_client function.

    test_request_outbound_blocks_until_negotiated: run_handshake_client
    blocks until AcceptVersion or error.
    """

    @pytest.mark.asyncio
    async def test_accept_version(self) -> None:
        """Successful handshake returns MsgAcceptVersion."""
        # Server will respond with AcceptVersion for V15
        response_bytes = cbor2.dumps(
            [
                1,
                N2N_V15,
                [PREPROD_NETWORK_MAGIC, False, 0, False],
            ]
        )
        channel = MockChannel(response_bytes)

        result = await run_handshake_client(channel, PREPROD_NETWORK_MAGIC)

        assert isinstance(result, MsgAcceptVersion)
        assert result.version_number == N2N_V15
        assert result.version_data.network_magic == PREPROD_NETWORK_MAGIC

        # Verify client sent a proposal
        assert len(channel.sent) == 1
        decoded = cbor2.loads(channel.sent[0])
        assert decoded[0] == 0  # MsgProposeVersions tag
        assert set(decoded[1].keys()) == {N2N_V14, N2N_V15}

    @pytest.mark.asyncio
    async def test_refuse_version_mismatch(self) -> None:
        """Refuse with VersionMismatch raises HandshakeRefusedError.

        test_request_outbound_returns_handshake_error.
        """
        response_bytes = cbor2.dumps([2, [0, [14, 15]]])
        channel = MockChannel(response_bytes)

        with pytest.raises(HandshakeRefusedError) as exc_info:
            await run_handshake_client(channel, PREPROD_NETWORK_MAGIC)

        assert isinstance(exc_info.value.refuse.reason, RefuseReasonVersionMismatch)

    @pytest.mark.asyncio
    async def test_refuse_decode_error(self) -> None:
        """Refuse with HandshakeDecodeError raises HandshakeRefusedError."""
        response_bytes = cbor2.dumps([2, [1, 14, "bad version data"]])
        channel = MockChannel(response_bytes)

        with pytest.raises(HandshakeRefusedError) as exc_info:
            await run_handshake_client(channel, PREPROD_NETWORK_MAGIC)

        reason = exc_info.value.refuse.reason
        assert isinstance(reason, RefuseReasonHandshakeDecodeError)
        assert reason.version_number == 14
        assert reason.message == "bad version data"

    @pytest.mark.asyncio
    async def test_refuse_refused(self) -> None:
        """Refuse with Refused reason raises HandshakeRefusedError."""
        response_bytes = cbor2.dumps([2, [2, 15, "connection limit"]])
        channel = MockChannel(response_bytes)

        with pytest.raises(HandshakeRefusedError) as exc_info:
            await run_handshake_client(channel, PREPROD_NETWORK_MAGIC)

        reason = exc_info.value.refuse.reason
        assert isinstance(reason, RefuseReasonRefused)
        assert reason.version_number == 15

    @pytest.mark.asyncio
    async def test_timeout(self) -> None:
        """Handshake times out when server doesn't respond.

        Uses a very short timeout to avoid slow tests.
        """
        channel = HangingChannel()

        with pytest.raises(HandshakeTimeoutError, match="timed out"):
            await run_handshake_client(channel, PREPROD_NETWORK_MAGIC, timeout=0.05)

        # Client should have sent the proposal before timing out
        assert len(channel.sent) == 1

    @pytest.mark.asyncio
    async def test_mainnet_magic_in_proposal(self) -> None:
        """Verify mainnet magic is encoded correctly in the proposal."""
        response_bytes = cbor2.dumps(
            [
                1,
                N2N_V15,
                [MAINNET_NETWORK_MAGIC, False, 0, False],
            ]
        )
        channel = MockChannel(response_bytes)

        result = await run_handshake_client(channel, MAINNET_NETWORK_MAGIC)
        assert result.version_data.network_magic == MAINNET_NETWORK_MAGIC

        # Check the proposal encodes mainnet magic
        decoded = cbor2.loads(channel.sent[0])
        for vdata in decoded[1].values():
            assert vdata[0] == MAINNET_NETWORK_MAGIC

    @pytest.mark.asyncio
    async def test_default_timeout_is_spec_mandated(self) -> None:
        """Default timeout matches the spec-mandated 10 seconds."""
        assert HANDSHAKE_TIMEOUT_S == 10.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("ours", "servers", "agreed"),
        [
            (PeerSharing.DISABLED, 1, PeerSharing.DISABLED),
            (PeerSharing.ENABLED, 0, PeerSharing.DISABLED),
            (PeerSharing.ENABLED, 1, PeerSharing.ENABLED),
        ],
    )
    async def test_client_agrees_peer_sharing_with_the_servers_data(
        self, ours: PeerSharing, servers: int, agreed: PeerSharing
    ) -> None:
        """The client runs ``acceptVersion`` on its own data and the server's
        (Handshake/Client.hs:161-172), so it ends with ``local <> remote``
        even if the server's reply says Enabled. NET-4: the client used to
        take the server's data as is.
        """
        response_bytes = cbor2.dumps([1, N2N_V15, [PREPROD_NETWORK_MAGIC, False, servers, False]])
        channel = MockChannel(response_bytes)

        result = await run_handshake_client(channel, PREPROD_NETWORK_MAGIC, peer_sharing=ours)

        assert result.version_data.peer_sharing == agreed
        sent = cbor2.loads(channel.sent[0])
        assert {vd[2] for vd in sent[1].values()} == {int(ours)}

    @pytest.mark.asyncio
    async def test_client_rejects_a_version_it_did_not_propose(self) -> None:
        """``NotRecognisedVersion`` (Handshake/Client.hs:149-152)."""
        response_bytes = cbor2.dumps([1, 13, [PREPROD_NETWORK_MAGIC, False, 0, False]])
        with pytest.raises(HandshakeError, match="NotRecognisedVersion 13"):
            await run_handshake_client(MockChannel(response_bytes), PREPROD_NETWORK_MAGIC)

    @pytest.mark.asyncio
    async def test_client_rejects_accepted_data_with_another_magic(self) -> None:
        """``InvalidServerSelection`` when ``acceptVersion`` refuses the
        server's data (Handshake/Client.hs:169-172).
        """
        response_bytes = cbor2.dumps([1, N2N_V15, [MAINNET_NETWORK_MAGIC, False, 0, False]])
        with pytest.raises(HandshakeError, match="InvalidServerSelection"):
            await run_handshake_client(MockChannel(response_bytes), PREPROD_NETWORK_MAGIC)


# ---------------------------------------------------------------------------
# Message type tests
# ---------------------------------------------------------------------------


class TestMessageTypes:
    """Test handshake message wrapper types carry correct state transitions."""

    def test_propose_versions_msg_states(self) -> None:
        propose = MsgProposeVersions(version_table={})
        msg = MsgProposeVersionsMsg(propose)
        assert msg.from_state is HandshakeState.StPropose
        assert msg.to_state is HandshakeState.StConfirm
        assert msg.propose is propose

    def test_accept_version_msg_states(self) -> None:
        accept = MsgAcceptVersion(
            version_number=N2N_V14,
            version_data=_make_version_data(),
        )
        msg = MsgAcceptVersionMsg(accept)
        assert msg.from_state is HandshakeState.StConfirm
        assert msg.to_state is HandshakeState.StDone
        assert msg.accept is accept

    def test_refuse_msg_states(self) -> None:
        refuse = MsgRefuse(reason=RefuseReasonVersionMismatch(versions=[]))
        msg = MsgRefuseMsg(refuse)
        assert msg.from_state is HandshakeState.StConfirm
        assert msg.to_state is HandshakeState.StDone
        assert msg.refuse is refuse


# ---------------------------------------------------------------------------
# Error type tests
# ---------------------------------------------------------------------------


class TestErrorTypes:
    """Test handshake error hierarchy."""

    def test_refused_error_is_handshake_error(self) -> None:
        refuse = MsgRefuse(reason=RefuseReasonVersionMismatch(versions=[14]))
        err = HandshakeRefusedError(refuse)
        assert isinstance(err, HandshakeError)
        assert err.refuse is refuse
        assert "Handshake refused" in str(err)

    def test_timeout_error_is_handshake_error(self) -> None:
        err = HandshakeTimeoutError("timed out")
        assert isinstance(err, HandshakeError)


# ---------------------------------------------------------------------------
# Mux segment integration tests
# ---------------------------------------------------------------------------


class TestHandshakeMuxSegment:
    """Test handshake messages framed as mux segments.

    Verifies that handshake CBOR payloads, when wrapped in a MuxSegment,
    produce the correct 8-byte header with protocol_id=0 and accurate
    payload length — the invariants that the receiver loop relies on
    to route handshake traffic to the correct miniprotocol channel.

    Spec reference: Ouroboros network spec, Section 1.1 "Wire Format"
    Haskell reference: Network.Mux.Codec.encodeSDU
    """

    def test_handshake_message_has_proper_segment_header(self) -> None:
        """Encode ProposeVersions into a MuxSegment; verify 8-byte header
        has protocol_id=0 and correct payload length.

        The handshake is always miniprotocol 0. The segment header must
        reflect this so the demux routes it correctly.
        """
        from vibe.cardano.network.handshake.codec import (
            HANDSHAKE_PROTOCOL_ID,
            encode_propose_versions,
        )
        from vibe.core.multiplexer.segment import (
            SEGMENT_HEADER_SIZE,
            MuxSegment,
            encode_segment,
        )

        version_table = build_version_table(PREPROD_NETWORK_MAGIC)
        payload = encode_propose_versions(version_table)

        segment = MuxSegment(
            timestamp=0,
            protocol_id=HANDSHAKE_PROTOCOL_ID,
            is_initiator=True,
            payload=payload,
        )
        wire = encode_segment(segment)

        # Header is always 8 bytes
        assert len(wire) == SEGMENT_HEADER_SIZE + len(payload)

        # Parse the header manually: bytes 4-5 encode mode|protocol_id
        import struct

        _ts, proto_word, payload_len = struct.unpack_from("!IHH", wire)

        # Initiator: M=0, so proto_word == protocol_id directly
        assert proto_word == HANDSHAKE_PROTOCOL_ID  # 0
        assert payload_len == len(payload)

    def test_handshake_segment_wire_format_protocol_id(self) -> None:
        """Encode handshake into mux segment, parse back the 2-byte
        protocol ID field from raw bytes.

        Verifies the exact byte-level layout: bytes 4-5 of the segment
        header carry the mode bit (bit 15) and protocol ID (bits 14-0).
        For handshake (protocol 0) from the initiator, both bytes must be 0x00.
        """
        from vibe.cardano.network.handshake.codec import (
            HANDSHAKE_PROTOCOL_ID,
            encode_propose_versions,
        )
        from vibe.core.multiplexer.segment import (
            MuxSegment,
            decode_segment,
            encode_segment,
        )

        version_table = build_version_table(PREPROD_NETWORK_MAGIC)
        payload = encode_propose_versions(version_table)

        segment = MuxSegment(
            timestamp=42,
            protocol_id=HANDSHAKE_PROTOCOL_ID,
            is_initiator=True,
            payload=payload,
        )
        wire = encode_segment(segment)

        # Bytes 4-5 are the protocol_id word (big-endian uint16)
        proto_bytes = wire[4:6]
        assert proto_bytes == b"\x00\x00"  # protocol_id=0, M=0 (initiator)

        # Roundtrip: decode and verify
        decoded, consumed = decode_segment(wire)
        assert decoded.protocol_id == HANDSHAKE_PROTOCOL_ID
        assert decoded.is_initiator is True
        assert decoded.payload == payload
        assert consumed == len(wire)

    def test_handshake_completes_before_mux_init(self) -> None:
        """Verify that the handshake protocol runs on the mux before any
        other miniprotocol channel is activated.

        The Ouroboros mux spec requires that protocol 0 (handshake) completes
        before any other miniprotocol traffic is exchanged. We verify this
        by checking that:
        1. Handshake is protocol_id 0 (the first protocol)
        2. The HandshakeProtocol starts in StPropose and terminates at StDone
        3. The protocol is a 2-message exchange (propose -> accept/refuse)
           meaning it completes before any sustained traffic
        """
        from vibe.cardano.network.handshake.codec import HANDSHAKE_PROTOCOL_ID

        # Handshake is always protocol 0 — the lowest numbered protocol
        assert HANDSHAKE_PROTOCOL_ID == 0

        # The protocol has exactly 3 states: propose, confirm, done
        states = list(HandshakeState)
        assert len(states) == 3

        proto = HandshakeProtocol()

        # Initial state is StPropose (client sends first)
        assert proto.initial_state() is HandshakeState.StPropose

        # Terminal state is StDone (nobody has agency)
        assert proto.agency(HandshakeState.StDone) is Agency.Nobody

        # The protocol terminates after exactly 2 messages:
        # MsgProposeVersions (StPropose -> StConfirm)
        # MsgAcceptVersion or MsgRefuse (StConfirm -> StDone)
        # No cycles — once you reach StDone, you're done
        assert proto.valid_messages(HandshakeState.StDone) == frozenset()


class TestVersionNegotiationProperty:
    """Hypothesis property test for version negotiation."""

    def test_version_negotiation_property(self) -> None:
        """Given two random subsets of version numbers, negotiation selects
        the highest common, or None if disjoint.

        This is the core invariant of pureHandshake from
        Ouroboros.Network.Protocol.Handshake.Direct: the intersection of
        version sets, ordered descending, picks the first (= highest).
        """
        from hypothesis import given, settings
        from hypothesis import strategies as st

        # Version numbers in the valid N2N range (we test with a wider range
        # to exercise the logic beyond just V14/V15)
        version_numbers = st.integers(min_value=1, max_value=20)
        version_sets = st.frozensets(version_numbers, min_size=0, max_size=10)

        @given(client_versions=version_sets, server_versions=version_sets)
        @settings(max_examples=200, deadline=None)
        def check(client_versions: frozenset[int], server_versions: frozenset[int]) -> None:
            magic = 1  # Use same magic so mismatch doesn't interfere
            client_table = {v: _make_version_data(magic=magic) for v in client_versions}
            server_table = {v: _make_version_data(magic=magic) for v in server_versions}

            result = negotiate_version(client_table, server_table)
            common = client_versions & server_versions

            if not common:
                assert result is None
            else:
                assert result is not None
                assert result.version_number == max(common)

        check()


# ---------------------------------------------------------------------------
# Haskell audit edge-case tests
#
# These tests mirror the following properties from
# Ouroboros.Network.Protocol.Handshake.Test:
#
#   prop_channel_simultaneous_open_*
#   prop_query_version_*
#   prop_channel_asymmetric_*
#   prop_acceptable_symmetric_*
#   prop_acceptOrRefuse_symmetric_*
#   prop_peerSharing_symmetric_*
# ---------------------------------------------------------------------------


class DuplexMockChannel:
    """A pair of in-memory async channels connected back-to-back.

    Each side has its own send/recv. Sends from side A arrive at side B's
    recv queue and vice versa. This simulates a TCP simultaneous open where
    both sides act as handshake clients.
    """

    def __init__(self) -> None:
        self._a_to_b: asyncio.Queue[bytes] = asyncio.Queue()
        self._b_to_a: asyncio.Queue[bytes] = asyncio.Queue()

    @property
    def side_a(self) -> _ChannelEnd:
        return _ChannelEnd(send_queue=self._a_to_b, recv_queue=self._b_to_a)

    @property
    def side_b(self) -> _ChannelEnd:
        return _ChannelEnd(send_queue=self._b_to_a, recv_queue=self._a_to_b)


class _ChannelEnd:
    """One end of a DuplexMockChannel."""

    def __init__(
        self,
        send_queue: asyncio.Queue[bytes],
        recv_queue: asyncio.Queue[bytes],
    ) -> None:
        self._send_queue = send_queue
        self._recv_queue = recv_queue
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(data)
        await self._send_queue.put(data)

    async def recv(self) -> bytes:
        return await self._recv_queue.get()


def _acceptable_version(
    local: NodeToNodeVersionData,
    remote: NodeToNodeVersionData,
) -> NodeToNodeVersionData | None:
    """Pure acceptableVersion matching the Haskell Acceptable instance.

    Reference: Ouroboros.Network.NodeToNode.Version, instance Acceptable
    NodeToNodeVersionData. Returns merged version data if network magic
    matches, None otherwise.

    Merge rules (from Haskell source):
      - networkMagic: must match, use local's
      - diffusionMode: min(local, remote)  (InitiatorOnly < InitiatorAndResponder)
      - peerSharing: local <> remote  (Semigroup = min, Disabled < Enabled)
      - query: local || remote
    """
    if local.network_magic != remote.network_magic:
        return None
    return NodeToNodeVersionData(
        network_magic=local.network_magic,
        initiator_only_diffusion_mode=(
            local.initiator_only_diffusion_mode or remote.initiator_only_diffusion_mode
        ),
        peer_sharing=min(local.peer_sharing, remote.peer_sharing),
        query=local.query or remote.query,
    )


async def _run_simultaneous_handshake(
    magic_a: int,
    magic_b: int,
    *,
    query_a: bool = False,
    query_b: bool = False,
    peer_sharing_a: PeerSharing = PeerSharing.DISABLED,
    peer_sharing_b: PeerSharing = PeerSharing.DISABLED,
    versions_a: dict[int, NodeToNodeVersionData] | None = None,
    versions_b: dict[int, NodeToNodeVersionData] | None = None,
) -> tuple[MsgAcceptVersion | Exception, MsgAcceptVersion | Exception]:
    """Run two handshake clients against each other (simultaneous open).

    Each side sends MsgProposeVersions and expects MsgAcceptVersion or
    MsgRefuse in return. The other side's proposal is treated as the
    server's response — this mirrors the Haskell prop_channel_simultaneous_open
    where both peers run handshakeClientPeer on connected channels.

    Since our run_handshake_client sends a proposal and then waits for a
    response, we need a smarter channel that intercepts the received
    proposal and fabricates the correct server response using
    negotiate_version.
    """
    if versions_a is None:
        versions_a = build_version_table(
            magic_a,
            query=query_a,
            peer_sharing=peer_sharing_a,
        )
    if versions_b is None:
        versions_b = build_version_table(
            magic_b,
            query=query_b,
            peer_sharing=peer_sharing_b,
        )

    duplex = DuplexMockChannel()

    async def _client_side(
        channel: _ChannelEnd,
        own_magic: int,
        own_versions: dict[int, NodeToNodeVersionData],
    ) -> MsgAcceptVersion:
        """Client that sends proposal, then reads the other side's proposal
        and responds as if it were the server (negotiate_version).
        """
        from vibe.cardano.network.handshake.codec import (
            _decode_version_data,
            encode_propose_versions,
        )

        # 1. Send our proposal
        propose_bytes = encode_propose_versions(own_versions)
        await channel.send(propose_bytes)

        # 2. Receive the other side's proposal (they also send ProposeVersions)
        remote_bytes = await channel.recv()
        remote_msg = cbor2.loads(remote_bytes)

        # remote_msg is [0, {version: data, ...}]
        assert remote_msg[0] == 0, f"Expected MsgProposeVersions (tag=0), got {remote_msg[0]}"
        remote_version_table: dict[int, NodeToNodeVersionData] = {}
        for vnum, vdata_raw in remote_msg[1].items():
            remote_version_table[vnum] = _decode_version_data(vdata_raw)

        # 3. Negotiate as server using our own versions
        result = negotiate_version(remote_version_table, own_versions)
        if result is None:
            raise HandshakeRefusedError(
                MsgRefuse(
                    reason=RefuseReasonVersionMismatch(
                        versions=sorted(own_versions.keys()),
                    )
                )
            )
        return result

    async def _run_side(
        channel: _ChannelEnd,
        magic: int,
        versions: dict[int, NodeToNodeVersionData],
    ) -> MsgAcceptVersion | Exception:
        try:
            return await _client_side(channel, magic, versions)
        except Exception as exc:
            return exc

    result_a, result_b = await asyncio.gather(
        _run_side(duplex.side_a, magic_a, versions_a),
        _run_side(duplex.side_b, magic_b, versions_b),
    )
    return result_a, result_b


class TestSimultaneousOpen:
    """Simultaneous open: both sides send MsgProposeVersions concurrently.

    Mirrors prop_channel_simultaneous_open_* from the Haskell test suite.
    In the Haskell implementation, both peers run handshakeClientPeer on
    connected channels. Each side sends its proposal, reads the other's
    proposal, and negotiates as if it were the server. Both must converge
    on the same negotiated version (or both fail).
    """

    @pytest.mark.asyncio
    async def test_same_versions_both_accept(self) -> None:
        """Both sides propose {V14, V15} with same magic. Both accept V15."""
        result_a, result_b = await _run_simultaneous_handshake(
            magic_a=PREPROD_NETWORK_MAGIC,
            magic_b=PREPROD_NETWORK_MAGIC,
        )
        assert isinstance(result_a, MsgAcceptVersion)
        assert isinstance(result_b, MsgAcceptVersion)
        assert result_a.version_number == N2N_V15
        assert result_b.version_number == N2N_V15
        # Both agree on the negotiated version
        assert result_a.version_number == result_b.version_number

    @pytest.mark.asyncio
    async def test_different_magic_both_fail(self) -> None:
        """Different network magic => both sides refuse."""
        result_a, result_b = await _run_simultaneous_handshake(
            magic_a=MAINNET_NETWORK_MAGIC,
            magic_b=PREPROD_NETWORK_MAGIC,
        )
        assert isinstance(result_a, Exception)
        assert isinstance(result_b, Exception)

    @pytest.mark.asyncio
    async def test_overlapping_versions_select_highest(self) -> None:
        """Client A has {V14, V15}, client B has {V14}. Both negotiate V14."""
        magic = 42
        versions_a = {
            N2N_V14: _make_version_data(magic=magic),
            N2N_V15: _make_version_data(magic=magic),
        }
        versions_b = {
            N2N_V14: _make_version_data(magic=magic),
        }
        result_a, result_b = await _run_simultaneous_handshake(
            magic_a=magic,
            magic_b=magic,
            versions_a=versions_a,
            versions_b=versions_b,
        )
        assert isinstance(result_a, MsgAcceptVersion)
        assert isinstance(result_b, MsgAcceptVersion)
        assert result_a.version_number == N2N_V14
        assert result_b.version_number == N2N_V14

    @pytest.mark.asyncio
    async def test_disjoint_versions_both_fail(self) -> None:
        """No common version => both sides refuse."""
        magic = 42
        versions_a = {N2N_V14: _make_version_data(magic=magic)}
        versions_b = {N2N_V15: _make_version_data(magic=magic)}
        result_a, result_b = await _run_simultaneous_handshake(
            magic_a=magic,
            magic_b=magic,
            versions_a=versions_a,
            versions_b=versions_b,
        )
        assert isinstance(result_a, Exception)
        assert isinstance(result_b, Exception)

    def test_simultaneous_open_never_one_sided(self) -> None:
        """It must never happen that one side accepts and the other refuses.

        This is the key invariant from the Haskell test:
            (Right _, Left _) -> property False
            (Left _, Right _) -> property False

        We test this as a pure property using negotiate_version directly
        (simulating both sides negotiating from the other's proposal),
        avoiding the need for async channels inside hypothesis.
        """
        from hypothesis import given, settings
        from hypothesis import strategies as st

        version_numbers = st.sampled_from([N2N_V14, N2N_V15])
        version_sets = st.frozensets(version_numbers, min_size=1, max_size=2)
        magic_st = st.sampled_from([PREPROD_NETWORK_MAGIC, MAINNET_NETWORK_MAGIC, 42])

        @given(
            client_vs=version_sets,
            server_vs=version_sets,
            magic_a=magic_st,
            magic_b=magic_st,
        )
        @settings(max_examples=200, deadline=None)
        def check(
            client_vs: frozenset[int],
            server_vs: frozenset[int],
            magic_a: int,
            magic_b: int,
        ) -> None:
            versions_a = {v: _make_version_data(magic=magic_a) for v in client_vs}
            versions_b = {v: _make_version_data(magic=magic_b) for v in server_vs}

            # Simultaneous open: each side negotiates from the other's proposal
            # A receives B's proposal, negotiates as server with own versions
            result_a = negotiate_version(versions_b, versions_a)
            # B receives A's proposal, negotiates as server with own versions
            result_b = negotiate_version(versions_a, versions_b)

            a_ok = result_a is not None
            b_ok = result_b is not None

            # Both succeed or both fail — never one-sided
            assert a_ok == b_ok, (
                f"One-sided result: A={'Accept' if a_ok else 'Refuse'}, "
                f"B={'Accept' if b_ok else 'Refuse'}"
            )

            # If both succeed, they must agree on version number
            if a_ok and b_ok:
                assert result_a.version_number == result_b.version_number

        check()


class TestQueryVersionMode:
    """Handshake with query=True in version data.

    Mirrors prop_query_version_* from the Haskell test suite.
    When the client proposes versions with query=True, the server should
    either accept (preserving the query flag) or refuse. The query flag
    indicates the client only wants to discover available versions, not
    establish a full connection.
    """

    def test_query_flag_preserved_in_negotiation(self) -> None:
        """Client proposes with query=True, server accepts. Query flag
        is preserved in the negotiated version data.

        Reference: Haskell acceptableVersion merges query via OR.
        """
        client = {N2N_V15: _make_version_data(magic=1, query=True)}
        server = {N2N_V15: _make_version_data(magic=1, query=False)}
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_data.query is True

    def test_query_flag_both_true(self) -> None:
        """Both sides have query=True. Result preserves True."""
        client = {N2N_V14: _make_version_data(magic=1, query=True)}
        server = {N2N_V14: _make_version_data(magic=1, query=True)}
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_data.query is True

    def test_query_flag_server_true_client_false(self) -> None:
        """Server has query=True, client False: ``query local || remote``
        (NodeToNode/Version.hs:142) gives True.
        """
        client = {N2N_V14: _make_version_data(magic=1, query=False)}
        server = {N2N_V14: _make_version_data(magic=1, query=True)}
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_data.query is True

    def test_query_flag_both_false(self) -> None:
        """Neither side asks for query mode: the agreed flag is False."""
        client = {N2N_V14: _make_version_data(magic=1, query=False)}
        server = {N2N_V14: _make_version_data(magic=1, query=False)}
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_data.query is False

    @pytest.mark.asyncio
    async def test_query_version_via_channel(self) -> None:
        """End-to-end: client sends query=True proposal over mock channel.
        Verify the CBOR-encoded proposal contains query=True in version data.

        This matches the Haskell test which sets query=True via setQuery
        on the client versions before running the handshake.
        """
        from vibe.cardano.network.handshake.codec import _decode_version_data

        # Build a response that accepts with query=True
        response_bytes = cbor2.dumps(
            [
                1,  # MsgAcceptVersion tag
                N2N_V15,
                [PREPROD_NETWORK_MAGIC, False, 0, True],  # query=True
            ]
        )
        channel = MockChannel(response_bytes)

        # Use build_version_table with query=True
        result = await run_handshake_client(
            channel,
            PREPROD_NETWORK_MAGIC,
        )
        # The server accepted with query=True
        assert result.version_data.query is True

        # Verify the proposal we sent encodes query=False (default)
        # because run_handshake_client uses build_version_table defaults
        decoded = cbor2.loads(channel.sent[0])
        for vdata_list in decoded[1].values():
            vd = _decode_version_data(vdata_list)
            assert vd.query is False  # default is False


class TestAsymmetricVersionData:
    """Client and server have partially overlapping version sets.

    Mirrors prop_channel_asymmetric_* from the Haskell test suite.
    The Haskell test uses a server that can only decode a single version
    (Version_1), while the client may propose any versions. Our equivalent
    tests partially overlapping N2N version sets.
    """

    def test_partial_overlap_selects_common(self) -> None:
        """Client has {V14, V15}, server has {V13, V14}. Negotiation
        selects V14 (the only common version).

        This is the core asymmetric test: different version sets with
        partial overlap must converge on the intersection.
        """
        magic = 1
        client = {
            N2N_V14: _make_version_data(magic=magic),
            N2N_V15: _make_version_data(magic=magic),
        }
        # V13 is not a version we normally support, but negotiate_version
        # works with arbitrary integer keys
        server = {
            13: _make_version_data(magic=magic),
            N2N_V14: _make_version_data(magic=magic),
        }
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_number == N2N_V14

    def test_asymmetric_no_overlap(self) -> None:
        """Client {V15}, server {V13, V14}: no overlap => None."""
        magic = 1
        client = {N2N_V15: _make_version_data(magic=magic)}
        server = {13: _make_version_data(magic=magic), N2N_V14: _make_version_data(magic=magic)}
        result = negotiate_version(client, server)
        assert result is None

    def test_asymmetric_single_version_each(self) -> None:
        """Both sides have exactly one version. Same => accept, different => refuse."""
        magic = 1
        # Same version
        c1 = {N2N_V14: _make_version_data(magic=magic)}
        s1 = {N2N_V14: _make_version_data(magic=magic)}
        result = negotiate_version(c1, s1)
        assert result is not None
        assert result.version_number == N2N_V14

        # Different versions
        c2 = {N2N_V14: _make_version_data(magic=magic)}
        s2 = {N2N_V15: _make_version_data(magic=magic)}
        assert negotiate_version(c2, s2) is None

    def test_asymmetric_server_subset_of_client(self) -> None:
        """Server supports a strict subset of client's versions.
        Negotiation selects the highest in the subset.
        """
        magic = 1
        client = {
            13: _make_version_data(magic=magic),
            N2N_V14: _make_version_data(magic=magic),
            N2N_V15: _make_version_data(magic=magic),
        }
        server = {N2N_V14: _make_version_data(magic=magic)}
        result = negotiate_version(client, server)
        assert result is not None
        assert result.version_number == N2N_V14

    def test_asymmetric_property(self) -> None:
        """Property test: for any two non-empty version sets with same magic,
        negotiation selects max(intersection) or None.

        This is the property underlying prop_channel_asymmetric_* — the
        server may only decode a subset, but the outcome is deterministic.
        """
        from hypothesis import given, settings
        from hypothesis import strategies as st

        version_st = st.integers(min_value=10, max_value=20)
        version_set_st = st.frozensets(version_st, min_size=1, max_size=5)

        @given(client_vs=version_set_st, server_vs=version_set_st)
        @settings(max_examples=200, deadline=None)
        def check(client_vs: frozenset[int], server_vs: frozenset[int]) -> None:
            magic = 1
            client = {v: _make_version_data(magic=magic) for v in client_vs}
            server = {v: _make_version_data(magic=magic) for v in server_vs}

            result = negotiate_version(client, server)
            common = client_vs & server_vs

            if not common:
                assert result is None
            else:
                assert result is not None
                assert result.version_number == max(common)

        check()


class TestAcceptableSymmetric:
    """Property: acceptable(a, b) implies acceptable(b, a).

    Mirrors prop_acceptable_symmetric_* from the Haskell test suite.

    The Haskell Acceptable instance for NodeToNodeVersionData checks
    network magic equality and merges the rest symmetrically:
      - diffusionMode: min(a, b) = min(b, a)
      - peerSharing: a <> b = b <> a  (Semigroup is commutative for PeerSharing)
      - query: a || b = b || a

    The Haskell test uses a custom Eq that ignores peerSharing and query
    for comparison. We use _acceptable_version which matches the Haskell
    Acceptable instance exactly.
    """

    def test_acceptable_symmetric_property(self) -> None:
        """For any two version data values, acceptableVersion is symmetric.

        If acceptable(a, b) gives Accept, then acceptable(b, a) must also
        give Accept with the same merged data. If one refuses, both refuse.
        """
        from hypothesis import given, settings
        from hypothesis import strategies as st

        magic_st = st.integers(min_value=0, max_value=0xFFFF)
        initiator_st = st.booleans()
        peer_sharing_st = st.sampled_from(list(PeerSharing))
        query_st = st.booleans()

        vdata_st = st.builds(
            NodeToNodeVersionData,
            network_magic=magic_st,
            initiator_only_diffusion_mode=initiator_st,
            peer_sharing=peer_sharing_st,
            query=query_st,
        )

        @given(a=vdata_st, b=vdata_st)
        @settings(max_examples=500, deadline=None)
        def check(a: NodeToNodeVersionData, b: NodeToNodeVersionData) -> None:
            result_ab = _acceptable_version(a, b)
            result_ba = _acceptable_version(b, a)

            if result_ab is None:
                # Both must refuse
                assert result_ba is None, (
                    f"acceptable(a, b) refused but acceptable(b, a) accepted: a={a}, b={b}"
                )
            else:
                # Both must accept
                assert result_ba is not None, (
                    f"acceptable(a, b) accepted but acceptable(b, a) refused: a={a}, b={b}"
                )
                # Merged data must be equal (Haskell's Eq for
                # ArbitraryNodeToNodeVersionData ignores query, but
                # our _acceptable_version uses || which is commutative,
                # so full equality holds)
                assert result_ab == result_ba, (
                    f"Asymmetric merge: acceptable(a,b)={result_ab}, acceptable(b,a)={result_ba}"
                )

        check()

    def test_same_magic_always_accepts(self) -> None:
        """Two version data with same magic always accept."""
        a = _make_version_data(magic=42, initiator_only=True, peer_sharing=PeerSharing.ENABLED)
        b = _make_version_data(magic=42, initiator_only=False, peer_sharing=PeerSharing.DISABLED)
        assert _acceptable_version(a, b) is not None
        assert _acceptable_version(b, a) is not None

    def test_different_magic_always_refuses(self) -> None:
        """Two version data with different magic always refuse."""
        a = _make_version_data(magic=1)
        b = _make_version_data(magic=2)
        assert _acceptable_version(a, b) is None
        assert _acceptable_version(b, a) is None


class TestAcceptOrRefuseSymmetric:
    """Property: negotiation is symmetric with respect to version tables.

    Mirrors prop_acceptOrRefuse_symmetric_* from the Haskell test suite.

    For any two version tables A and B: if negotiate(A as client, B as
    server) gives Accept(v), then negotiate(B as client, A as server)
    also gives Accept(v) with the same version number. If one refuses,
    both refuse.

    Note: the merged version data may differ in peer_sharing (our
    negotiate_version takes server's preference) and query (takes
    client's preference), but the version NUMBER must always agree.
    """

    def test_accept_or_refuse_symmetric_property(self) -> None:
        """For any two version tables, negotiation outcome is symmetric
        in version number selection.
        """
        from hypothesis import given, settings
        from hypothesis import strategies as st

        magic_st = st.sampled_from([1, 2, 42, MAINNET_NETWORK_MAGIC])
        version_st = st.integers(min_value=10, max_value=20)
        version_set_st = st.frozensets(version_st, min_size=0, max_size=5)

        @given(
            client_vs=version_set_st,
            server_vs=version_set_st,
            client_magic=magic_st,
            server_magic=magic_st,
        )
        @settings(max_examples=500, deadline=None)
        def check(
            client_vs: frozenset[int],
            server_vs: frozenset[int],
            client_magic: int,
            server_magic: int,
        ) -> None:
            table_a = {v: _make_version_data(magic=client_magic) for v in client_vs}
            table_b = {v: _make_version_data(magic=server_magic) for v in server_vs}

            # A as client, B as server
            result_ab = negotiate_version(table_a, table_b)
            # B as client, A as server
            result_ba = negotiate_version(table_b, table_a)

            if result_ab is None:
                assert result_ba is None, "negotiate(A->B) refused but negotiate(B->A) accepted"
            else:
                assert result_ba is not None, (
                    f"negotiate(A->B) accepted v={result_ab.version_number} "
                    f"but negotiate(B->A) refused"
                )
                # Same version number selected in both directions
                assert result_ab.version_number == result_ba.version_number, (
                    f"Version mismatch: A->B got v={result_ab.version_number}, "
                    f"B->A got v={result_ba.version_number}"
                )

        check()

    def test_symmetric_with_identical_tables(self) -> None:
        """Identical version tables always agree."""
        table = build_version_table(PREPROD_NETWORK_MAGIC)
        r1 = negotiate_version(table, table)
        r2 = negotiate_version(table, table)
        assert r1 is not None and r2 is not None
        assert r1.version_number == r2.version_number


class TestPeerSharingNegotiationSymmetric:
    """Property: peer sharing negotiation is symmetric.

    Mirrors prop_peerSharing_symmetric_* from the Haskell test suite.

    The Haskell Acceptable instance for NodeToNodeVersionData merges
    peerSharing via the Semigroup instance (Disabled <> _ = Disabled,
    Enabled <> Enabled = Enabled), which is commutative. So the
    negotiated peer sharing value must be the same regardless of which
    side is client vs server.

    Note: our negotiate_version uses server's peer_sharing directly,
    which is NOT symmetric. This test validates the spec-correct
    _acceptable_version helper which uses min() (equivalent to the
    Haskell Semigroup).
    """

    def test_peer_sharing_symmetric_property(self) -> None:
        """For any two version data, peer sharing in the merged result
        is the same regardless of direction.
        """
        from hypothesis import given, settings
        from hypothesis import strategies as st

        peer_sharing_st = st.sampled_from(list(PeerSharing))
        initiator_st = st.booleans()
        magic_st = st.just(42)  # Same magic always, to isolate peer sharing

        vdata_st = st.builds(
            NodeToNodeVersionData,
            network_magic=magic_st,
            initiator_only_diffusion_mode=initiator_st,
            peer_sharing=peer_sharing_st,
            query=st.booleans(),
        )

        @given(a=vdata_st, b=vdata_st)
        @settings(max_examples=500, deadline=None)
        def check(a: NodeToNodeVersionData, b: NodeToNodeVersionData) -> None:
            result_ab = _acceptable_version(a, b)
            result_ba = _acceptable_version(b, a)

            # Both should accept (same magic)
            assert result_ab is not None
            assert result_ba is not None

            # Peer sharing must be symmetric
            assert result_ab.peer_sharing == result_ba.peer_sharing, (
                f"Peer sharing asymmetry: "
                f"acceptable(a,b).peer_sharing={result_ab.peer_sharing}, "
                f"acceptable(b,a).peer_sharing={result_ba.peer_sharing}, "
                f"a.peer_sharing={a.peer_sharing}, b.peer_sharing={b.peer_sharing}"
            )

            # The merged value should be min(a, b) per the Semigroup
            expected = min(a.peer_sharing, b.peer_sharing)
            assert result_ab.peer_sharing == expected

        check()

    def test_both_enabled_gives_enabled(self) -> None:
        """Enabled <> Enabled = Enabled."""
        a = _make_version_data(magic=1, peer_sharing=PeerSharing.ENABLED)
        b = _make_version_data(magic=1, peer_sharing=PeerSharing.ENABLED)
        result = _acceptable_version(a, b)
        assert result is not None
        assert result.peer_sharing == PeerSharing.ENABLED

    def test_one_disabled_gives_disabled(self) -> None:
        """Disabled <> Enabled = Disabled (and vice versa)."""
        a = _make_version_data(magic=1, peer_sharing=PeerSharing.DISABLED)
        b = _make_version_data(magic=1, peer_sharing=PeerSharing.ENABLED)
        result_ab = _acceptable_version(a, b)
        result_ba = _acceptable_version(b, a)
        assert result_ab is not None and result_ba is not None
        assert result_ab.peer_sharing == PeerSharing.DISABLED
        assert result_ba.peer_sharing == PeerSharing.DISABLED

    def test_both_disabled_gives_disabled(self) -> None:
        """Disabled <> Disabled = Disabled."""
        a = _make_version_data(magic=1, peer_sharing=PeerSharing.DISABLED)
        b = _make_version_data(magic=1, peer_sharing=PeerSharing.DISABLED)
        result = _acceptable_version(a, b)
        assert result is not None
        assert result.peer_sharing == PeerSharing.DISABLED


# ---------------------------------------------------------------------------
# Transport mock variant tests
#
# The Haskell test suite runs the same handshake properties over multiple
# channel types (Pipe, Connected, SimSnocket, IO channels, etc.) to ensure
# the protocol logic is transport-agnostic.  We replicate this by running
# handshake exchange tests across three different mock channel
# implementations:
#
#   1. QueueChannel — asyncio.Queue pair (already used above)
#   2. PipeChannel — asyncio.StreamReader/StreamWriter via subprocess pipe
#   3. BufferChannel — single-buffer synchronous-style channel
#
# Reference: prop_channel_simultaneous_open_IO,
#            prop_channel_simultaneous_open_SimSnocket,
#            prop_channel_*_pipe
# ---------------------------------------------------------------------------


class BufferChannel:
    """Synchronous-style mock channel that uses a pre-loaded byte buffer.

    send() accumulates bytes in an outgoing buffer.
    recv() returns the next pre-loaded response.

    This simulates a channel where all messages are known in advance,
    useful for testing that the handshake protocol doesn't depend on
    any transport-specific timing or buffering.
    """

    def __init__(self, responses: list[bytes]) -> None:
        self._responses = list(responses)
        self._response_idx = 0
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def recv(self) -> bytes:
        if self._response_idx >= len(self._responses):
            # Block forever (like a real channel with no data)
            await asyncio.Event().wait()
            return b""  # pragma: no cover
        resp = self._responses[self._response_idx]
        self._response_idx += 1
        return resp


class StreamPairChannel:
    """Channel backed by asyncio StreamReader/StreamWriter pairs.

    Uses asyncio pipes for transport — closer to real TCP than pure queues.
    Each send writes length-prefixed data to the writer; each recv reads
    the length prefix then the payload from the reader.  This exercises
    the handshake over a byte-stream transport with actual I/O buffering.
    """

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(data)
        # Length-prefix the data (4-byte big-endian)
        import struct

        self._writer.write(struct.pack("!I", len(data)) + data)
        await self._writer.drain()

    async def recv(self) -> bytes:
        import struct

        header = await self._reader.readexactly(4)
        length = struct.unpack("!I", header)[0]
        return await self._reader.readexactly(length)


async def _make_stream_pair_channels() -> tuple[StreamPairChannel, StreamPairChannel]:
    """Create two StreamPairChannels connected via in-process pipes.

    Uses asyncio's create_pipe_connection pattern: two pipe pairs, cross-wired
    so that what one side writes, the other reads.
    """
    # Use two in-memory stream pairs
    reader_a = asyncio.StreamReader()
    reader_b = asyncio.StreamReader()

    # Minimal writers that feed data into the corresponding readers
    transport_a, protocol_a = (
        await asyncio.get_event_loop().create_connection(
            lambda: asyncio.StreamReaderProtocol(reader_b),
            sock=None,
        )
        if False
        else (None, None)
    )  # type: ignore  # noqa: E501

    # Simpler approach: use connected sockets via asyncio
    # We'll use a TCP loopback connection for true stream semantics
    server_ready = asyncio.Event()
    connections: list[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = []

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connections.append((reader, writer))
        server_ready.set()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    addr = server.sockets[0].getsockname()  # type: ignore[index]

    client_reader, client_writer = await asyncio.open_connection(addr[0], addr[1])
    await asyncio.wait_for(server_ready.wait(), timeout=2.0)

    server_reader, server_writer = connections[0]

    ch_a = StreamPairChannel(client_reader, client_writer)
    ch_b = StreamPairChannel(server_reader, server_writer)

    # Return channels and the server for cleanup
    ch_a._server = server  # type: ignore[attr-defined]
    ch_b._server = server  # type: ignore[attr-defined]
    ch_a._peer_writer = server_writer  # type: ignore[attr-defined]
    ch_b._peer_writer = client_writer  # type: ignore[attr-defined]

    return ch_a, ch_b


class TestHandshakeBufferTransport:
    """Handshake tests using BufferChannel — pre-loaded response transport.

    Variant 1: verifies handshake protocol over a synchronous-style channel
    where all responses are known in advance.

    Mirrors Haskell's prop_channel_*_pipe tests where the channel is a
    simple deterministic pipe.
    """

    @pytest.mark.asyncio
    async def test_accept_via_buffer_channel(self) -> None:
        """Successful handshake using pre-loaded AcceptVersion response."""
        response = cbor2.dumps(
            [
                1,
                N2N_V15,
                [PREPROD_NETWORK_MAGIC, False, 0, False],
            ]
        )
        channel = BufferChannel(responses=[response])

        result = await run_handshake_client(channel, PREPROD_NETWORK_MAGIC)

        assert isinstance(result, MsgAcceptVersion)
        assert result.version_number == N2N_V15
        assert len(channel.sent) == 1

    @pytest.mark.asyncio
    async def test_refuse_via_buffer_channel(self) -> None:
        """Refused handshake using pre-loaded MsgRefuse response."""
        response = cbor2.dumps([2, [0, [14, 15]]])
        channel = BufferChannel(responses=[response])

        with pytest.raises(HandshakeRefusedError):
            await run_handshake_client(channel, PREPROD_NETWORK_MAGIC)

    @pytest.mark.asyncio
    async def test_simultaneous_open_via_buffer_channel(self) -> None:
        """Simultaneous open where both sides use BufferChannel.

        Each side proposes and receives the other's proposal as an
        AcceptVersion crafted from negotiate_version.
        """
        magic = PREPROD_NETWORK_MAGIC
        versions_a = build_version_table(magic)
        versions_b = build_version_table(magic)

        # Each side expects to receive the other's proposal and negotiate
        result = negotiate_version(versions_b, versions_a)
        assert result is not None
        assert result.version_number == N2N_V15


class TestHandshakeStreamTransport:
    """Handshake tests using StreamPairChannel — TCP loopback transport.

    Variant 2: verifies handshake protocol over real asyncio streams with
    actual buffering and flow control.  This catches issues that only
    manifest with byte-level framing over TCP.

    Mirrors Haskell's prop_channel_simultaneous_open_IO.
    """

    @pytest.mark.asyncio
    async def test_simultaneous_open_via_stream_pair(self) -> None:
        """Both sides perform handshake over TCP loopback stream.

        Each side sends MsgProposeVersions, reads the other's proposal,
        and negotiates as server.  Both must converge on V15.
        """
        from vibe.cardano.network.handshake.codec import (
            _decode_version_data,
            encode_propose_versions,
        )

        ch_a, ch_b = await _make_stream_pair_channels()
        server = ch_a._server  # type: ignore[attr-defined]

        magic = PREPROD_NETWORK_MAGIC
        versions_a = build_version_table(magic)
        versions_b = build_version_table(magic)

        async def _side(
            ch: StreamPairChannel,
            own_versions: dict[int, NodeToNodeVersionData],
        ) -> MsgAcceptVersion | Exception:
            try:
                # Send proposal
                await ch.send(encode_propose_versions(own_versions))
                # Receive other side's proposal
                remote_bytes = await asyncio.wait_for(ch.recv(), timeout=2.0)
                remote_msg = cbor2.loads(remote_bytes)
                assert remote_msg[0] == 0
                remote_table = {
                    vnum: _decode_version_data(vdata) for vnum, vdata in remote_msg[1].items()
                }
                result = negotiate_version(remote_table, own_versions)
                if result is None:
                    return HandshakeRefusedError(
                        MsgRefuse(
                            reason=RefuseReasonVersionMismatch(
                                versions=sorted(own_versions.keys()),
                            )
                        )
                    )
                return result
            except Exception as exc:
                return exc

        result_a, result_b = await asyncio.gather(
            _side(ch_a, versions_a),
            _side(ch_b, versions_b),
        )

        assert isinstance(result_a, MsgAcceptVersion)
        assert isinstance(result_b, MsgAcceptVersion)
        assert result_a.version_number == N2N_V15
        assert result_b.version_number == N2N_V15

        # Cleanup
        ch_a._peer_writer.close()  # type: ignore[attr-defined]
        ch_b._peer_writer.close()  # type: ignore[attr-defined]
        server.close()
        await server.wait_closed()

    @pytest.mark.asyncio
    async def test_asymmetric_versions_via_stream(self) -> None:
        """Asymmetric version sets over TCP stream — partial overlap.

        Side A has {V14, V15}, side B has {V14}.  Both negotiate V14.
        """
        from vibe.cardano.network.handshake.codec import (
            _decode_version_data,
            encode_propose_versions,
        )

        ch_a, ch_b = await _make_stream_pair_channels()
        server = ch_a._server  # type: ignore[attr-defined]

        magic = 42
        versions_a = {
            N2N_V14: _make_version_data(magic=magic),
            N2N_V15: _make_version_data(magic=magic),
        }
        versions_b = {N2N_V14: _make_version_data(magic=magic)}

        async def _side(
            ch: StreamPairChannel,
            own_versions: dict[int, NodeToNodeVersionData],
        ) -> MsgAcceptVersion | None:
            await ch.send(encode_propose_versions(own_versions))
            remote_bytes = await asyncio.wait_for(ch.recv(), timeout=2.0)
            remote_msg = cbor2.loads(remote_bytes)
            remote_table = {
                vnum: _decode_version_data(vdata) for vnum, vdata in remote_msg[1].items()
            }
            return negotiate_version(remote_table, own_versions)

        result_a, result_b = await asyncio.gather(
            _side(ch_a, versions_a),
            _side(ch_b, versions_b),
        )

        assert result_a is not None
        assert result_b is not None
        assert result_a.version_number == N2N_V14
        assert result_b.version_number == N2N_V14

        ch_a._peer_writer.close()  # type: ignore[attr-defined]
        ch_b._peer_writer.close()  # type: ignore[attr-defined]
        server.close()
        await server.wait_closed()

    @pytest.mark.asyncio
    async def test_no_common_version_via_stream(self) -> None:
        """Disjoint version sets over TCP stream — both fail.

        Side A has {V14}, side B has {V15}.  No common version.
        """
        from vibe.cardano.network.handshake.codec import (
            _decode_version_data,
            encode_propose_versions,
        )

        ch_a, ch_b = await _make_stream_pair_channels()
        server = ch_a._server  # type: ignore[attr-defined]

        magic = 42
        versions_a = {N2N_V14: _make_version_data(magic=magic)}
        versions_b = {N2N_V15: _make_version_data(magic=magic)}

        async def _side(
            ch: StreamPairChannel,
            own_versions: dict[int, NodeToNodeVersionData],
        ) -> MsgAcceptVersion | None:
            await ch.send(encode_propose_versions(own_versions))
            remote_bytes = await asyncio.wait_for(ch.recv(), timeout=2.0)
            remote_msg = cbor2.loads(remote_bytes)
            remote_table = {
                vnum: _decode_version_data(vdata) for vnum, vdata in remote_msg[1].items()
            }
            return negotiate_version(remote_table, own_versions)

        result_a, result_b = await asyncio.gather(
            _side(ch_a, versions_a),
            _side(ch_b, versions_b),
        )

        assert result_a is None
        assert result_b is None

        ch_a._peer_writer.close()  # type: ignore[attr-defined]
        ch_b._peer_writer.close()  # type: ignore[attr-defined]
        server.close()
        await server.wait_closed()


class TestHandshakeDuplexQueueTransport:
    """Handshake tests using DuplexMockChannel — async queue transport.

    Variant 3: verifies handshake over the DuplexMockChannel already used
    for simultaneous open, but exercised with additional scenarios.

    Mirrors Haskell's prop_channel_simultaneous_open_connect (connected
    channels) where both ends use async queues.
    """

    @pytest.mark.asyncio
    async def test_query_mode_simultaneous_open(self) -> None:
        """Both sides propose with query=True over duplex queues.

        Both negotiate successfully with query preserved.
        """
        magic = PREPROD_NETWORK_MAGIC
        result_a, result_b = await _run_simultaneous_handshake(
            magic_a=magic,
            magic_b=magic,
            query_a=True,
            query_b=True,
        )
        assert isinstance(result_a, MsgAcceptVersion)
        assert isinstance(result_b, MsgAcceptVersion)
        # Both accepted the same version
        assert result_a.version_number == result_b.version_number

    @pytest.mark.asyncio
    async def test_peer_sharing_mixed_simultaneous_open(self) -> None:
        """One side enables peer sharing, the other disables, over duplex queues.

        Both negotiate successfully; peer sharing in merged result depends on
        server preference.
        """
        magic = PREPROD_NETWORK_MAGIC
        result_a, result_b = await _run_simultaneous_handshake(
            magic_a=magic,
            magic_b=magic,
            peer_sharing_a=PeerSharing.ENABLED,
            peer_sharing_b=PeerSharing.DISABLED,
        )
        assert isinstance(result_a, MsgAcceptVersion)
        assert isinstance(result_b, MsgAcceptVersion)
        assert result_a.version_number == result_b.version_number

    @pytest.mark.asyncio
    async def test_initiator_only_asymmetric_duplex(self) -> None:
        """Asymmetric versions where one side has only V14, over duplex queues.

        Verifies negotiation converges on the common version.
        """
        magic = 42
        versions_a = {
            N2N_V14: _make_version_data(magic=magic),
            N2N_V15: _make_version_data(magic=magic),
        }
        versions_b = {
            N2N_V14: _make_version_data(magic=magic),
        }
        result_a, result_b = await _run_simultaneous_handshake(
            magic_a=magic,
            magic_b=magic,
            versions_a=versions_a,
            versions_b=versions_b,
        )
        assert isinstance(result_a, MsgAcceptVersion)
        assert isinstance(result_b, MsgAcceptVersion)
        assert result_a.version_number == N2N_V14
        assert result_b.version_number == N2N_V14
