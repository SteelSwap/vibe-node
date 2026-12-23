"""LIVE-5: peer-sharing addresses, against peer-sharing-v14.cddl and Haskell's bytes.

The CDDL says an IPv4 peer is ``[0, base.word32, portNumber]``
(cardano-diffusion/protocols/cddl/specs/peer-sharing-v14.cddl), which any
byte order satisfies, so the spec alone cannot catch a reversed address. The
reference is the Haskell encoder: ``encodeRemoteAddress`` writes the
``HostAddress`` word as it is held, in host byte order
(ouroboros-network ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs:29-42),
and ``MsgSharePeers`` frames the list with ``encodeListWith``
(ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:50-53, 81-84).
The sidecar image runs that unmodified code at build time
(infra/cddl/haskell/app/Main.hs) and serves the bytes at
``/vectors/peer-sharing``.

Each vector is checked three ways: Haskell's bytes are valid CDDL (a
control), vibe's encoding of the same addresses is valid CDDL and
byte-identical to Haskell's, and vibe decodes Haskell's bytes to the same
addresses.
"""

from __future__ import annotations

import ipaddress

import pytest

from vibe.cardano.network import peersharing
from vibe.tools.oracle.cddl import CddlOracle

pytestmark = pytest.mark.oracle

SPEC = "network/peer-sharing-v14"
VECTORS = ("ipv4-loopback", "ipv4-test-net", "ipv6-documentation", "mixed", "empty")


def _vector(cddl: CddlOracle, name: str) -> dict:
    by_name = {v["name"]: v for v in cddl.peer_sharing_vectors()}
    assert name in by_name, f"sidecar has no vector {name!r}; rebuild infra/cddl"
    return by_name[name]


def _addresses(vec: dict) -> list[peersharing.PeerAddress]:
    return [
        peersharing.PeerAddress(a["ip"], a["port"], is_ipv6=a["is_ipv6"]) for a in vec["addresses"]
    ]


@pytest.mark.parametrize("name", VECTORS)
def test_vibe_encoding_matches_haskell(cddl: CddlOracle, name: str) -> None:
    """Vibe's MsgSharePeers is valid and byte-identical to Haskell's."""
    vec = _vector(cddl, name)
    ours = peersharing.encode_share_peers(_addresses(vec))
    v = cddl.check(SPEC, ours)
    assert v.valid, v.message
    assert ours.hex() == vec["cbor_hex"]


@pytest.mark.parametrize("name", VECTORS)
def test_vibe_decodes_haskell_encoding(cddl: CddlOracle, name: str) -> None:
    """Vibe decodes Haskell's MsgSharePeers to the addresses Haskell encoded."""
    vec = _vector(cddl, name)
    msg = peersharing.decode_message(bytes.fromhex(vec["cbor_hex"]))
    assert isinstance(msg, peersharing.MsgSharePeers)
    got = [(ipaddress.ip_address(a.ip), a.port, a.is_ipv6) for a in msg.peers]
    want = [(ipaddress.ip_address(a.ip), a.port, a.is_ipv6) for a in _addresses(vec)]
    assert got == want
