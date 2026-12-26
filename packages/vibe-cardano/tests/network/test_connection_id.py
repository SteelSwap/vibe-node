"""``ConnectionId`` and ``SockAddr`` from Python socket addresses (m7.7.12d, row 507).

The Haskell hash and order are checked against Haskell's own answers in
``tests/conformance/network/test_peer_hash_vectors.py``; this file covers the
conversion from what a Python socket reports.
"""

from __future__ import annotations

import pytest

from vibe.cardano.network.connection_id import (
    ConnectionId,
    SockAddrInet,
    SockAddrInet6,
    SockAddrUnix,
    connection_id_from_sockets,
    sock_addr,
)

pytestmark = pytest.mark.unit


def test_ipv4_tuple() -> None:
    a = sock_addr(("192.0.2.1", 3001))
    assert a == SockAddrInet(3001, bytes([192, 0, 2, 1]))
    assert a.host_address == 0x010200C0  # network's HostAddress: ntohl of the octets, LE host


def test_ipv6_tuples() -> None:
    a = sock_addr(("2001:db8::7", 3001, 5, 2))
    assert a == SockAddrInet6(3001, 5, (0x2001, 0xDB8, 0, 0, 0, 0, 0, 7), 2)
    assert sock_addr(("2001:db8::7", 3001)) == SockAddrInet6(
        3001, 0, (0x2001, 0xDB8, 0, 0, 0, 0, 0, 7), 0
    )
    assert sock_addr(("fe80::1%lo0", 1, 0, 1)).groups[0] == 0xFE80  # a scoped host string


def test_unix_path_and_errors() -> None:
    assert sock_addr("node.socket") == SockAddrUnix("node.socket")
    with pytest.raises(TypeError):
        sock_addr(3001)


def test_connection_id_from_sockets_is_local_then_remote() -> None:
    cid = connection_id_from_sockets(("192.0.2.1", 40000), ("192.0.2.2", 3001))
    assert cid == ConnectionId(
        SockAddrInet(40000, bytes([192, 0, 2, 1])), SockAddrInet(3001, bytes([192, 0, 2, 2]))
    )
    assert str(cid) == "192.0.2.1:40000-192.0.2.2:3001"
    assert {cid: 1}[connection_id_from_sockets(("192.0.2.1", 40000), ("192.0.2.2", 3001))] == 1


def test_order_is_remote_first() -> None:
    """``Ord ConnectionId`` compares the remote address first (ConnectionId.hs:41-44)."""
    lo = connection_id_from_sockets(("192.0.2.9", 1), ("192.0.2.1", 1))
    hi = connection_id_from_sockets(("192.0.2.1", 1), ("192.0.2.9", 1))
    assert lo < hi and sorted([hi, lo]) == [lo, hi]
