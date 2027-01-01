"""Tests for what is left of the pre-M7 handshake module: :func:`peer_sharing_enabled`.

The node-to-node handshake is the port in :mod:`vibe.cardano.network.handshake`
(``Ouroboros.Network.Protocol.Handshake``), run on the bearer before the mux
(m7.7.4b). Its version negotiation, ``acceptableVersion``, the server, the
client and simultaneous open are tested against the vendored Haskell in
packages/vibe-cardano/tests/network/n2n/test_n2n_handshake_golden.py and
packages/vibe-cardano/tests/network/n2n/test_n2n_handshake_on_bearer.py, and
against Haskell captures in tests/conformance/test_n2n_handshake_vectors.py.
The M7.7.12c cutover deleted the legacy channel runners
(``run_handshake_client``/``run_handshake_server``), ``negotiate_version`` and
the typed-protocol wrappers of this module with their tests; the segment
framing tests below only use the codec.

Test spec references (from test_specifications table):
- test_handshake_protocol_num_is_zero
"""

from __future__ import annotations

import pytest

from vibe.cardano.network.handshake.codec import (
    MAINNET_NETWORK_MAGIC,
    PREPROD_NETWORK_MAGIC,
    NodeToNodeVersionData,
    PeerSharing,
    build_version_table,
)
from vibe.cardano.network.handshake.node_to_node_version import DiffusionMode
from vibe.cardano.network.handshake.node_to_node_version import (
    NodeToNodeVersionData as PortedVersionData,
)
from vibe.cardano.network.handshake_protocol import peer_sharing_enabled


class TestPeerSharingEnabled:
    """The PeerSharing mini-protocol runs only when the agreed value is enabled.

    Haskell: ``nodeToNodeProtocols`` adds protocol 10 only for
    ``PeerSharingEnabled`` (vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:250-333).
    """

    @pytest.mark.parametrize(
        ("value", "enabled"), [(PeerSharing.ENABLED, True), (PeerSharing.DISABLED, False)]
    )
    def test_codec_version_data(self, value: PeerSharing, enabled: bool) -> None:
        vd = NodeToNodeVersionData(network_magic=MAINNET_NETWORK_MAGIC, peer_sharing=value)
        assert peer_sharing_enabled(vd) is enabled

    @pytest.mark.parametrize(
        ("value", "enabled"), [(PeerSharing.ENABLED, True), (PeerSharing.DISABLED, False)]
    )
    def test_ported_version_data(self, value: PeerSharing, enabled: bool) -> None:
        """The agreed data of the bearer handshake, what the node's listener and connector pass."""
        vd = PortedVersionData(
            network_magic=MAINNET_NETWORK_MAGIC,
            diffusion_mode=DiffusionMode.InitiatorAndResponderDiffusionMode,
            peer_sharing=value,
            query=False,
        )
        assert peer_sharing_enabled(vd) is enabled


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
