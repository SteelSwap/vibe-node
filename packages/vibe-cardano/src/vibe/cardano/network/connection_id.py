"""The node's N2N peer type, ``ConnectionId SockAddr``, with Haskell's ``Ord`` and ``Hashable``.

Every per-peer registry of the block-fetch wiring (the fetch-client
registry, the keep-alive registry, the chain-sync handles) is keyed by the
initiator context's ``eicConnectionId``, and the fetch decision orders and
tie-breaks peers by this key:

* the decision lists peers in the key's ``Ord`` (``Map.toList``,
  ``blockfetch_state.fetch_decisions_for_state_snapshot``), and its stable
  ``sortBy`` keeps that order among ties;
* when two peers' G values are within 5%, ``comparePeerGSV`` orders them by
  ``hashWithSalt salt peer`` (``BlockFetch/DeltaQ.hs:38-67``).

So the key carries Haskell's ``Ord`` and Haskell's hash, checked against
the libraries themselves (``tests/conformance/network/test_peer_hash_vectors.py``,
the ``peer-hash-traces`` image).

Haskell (cardano-node 11.2.4's build plan):

* ``ConnectionId`` (ouroboros-network f4bf3dd0,
  ``ouroboros-network/framework/lib/Ouroboros/Network/ConnectionId.hs:22-46``):
  ``ConnectionId { localAddress, remoteAddress }``; ``Ord`` compares the
  remote address, then the local one; ``Hashable`` is hashable's generic
  default, ``(s `hashWithSalt` local) `hashWithSalt` remote`` (hashable
  1.5.1.0 ``Data/Hashable/Generic/Instances.hs``, the ``:*:`` and ``K1``
  instances; one constructor, so no constructor index).
* ``instance Hashable SockAddr`` (``framework/lib/Ouroboros/Network/Socket.hs:219-222``):
  an IPv4 address hashes ``(fromIntegral port :: Word16, hostAddress)``, an
  IPv6 one ``(port, hostAddress6)`` (the flow and scope are not hashed), a
  Unix one its path.
* ``SockAddr`` and its derived ``Ord`` (network 3.2.9.0
  ``Network/Socket/Types.hsc:1068-1080``): ``SockAddrInet < SockAddrInet6 <
  SockAddrUnix``, then field by field. ``HostAddress`` is a ``Word32`` that
  ``tupleToHostAddress`` builds with ``ntohl`` (Types.hsc:1300-1303), so it is
  in host byte order: on the little-endian hosts the node runs on (x86-64,
  arm64) the first octet is the low byte. Both the hash and the order of
  IPv4 peers follow that value. ``HostAddress6`` is four ``Word32`` of two
  16-bit groups each, independent of the host (Types.hsc:1309-1328).
* hashable 1.5.1.0 ``Data/Hashable/Class.hs``: ``Word16``/``Word32``/``Char``
  hash ``salt `hashInt` fromIntegral x`` (``defaultHashWithSalt``, :299-300);
  a tuple hashes left to right (:477-503); a list folds its elements, then
  hashes its length (:568-576). ``hashInt`` is
  :func:`~vibe.cardano.network.blockfetch_decision.hash_with_salt`.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from functools import total_ordering
from typing import Any

from vibe.cardano.network.blockfetch_decision import hash_with_salt

__all__ = [
    "ConnectionId",
    "SockAddrInet",
    "SockAddrInet6",
    "SockAddrUnix",
    "connection_id_from_sockets",
    "peer_hash_with_salt",
    "sock_addr",
]

type SockAddr = SockAddrInet | SockAddrInet6 | SockAddrUnix


def _hash_int(salt: int, x: int) -> int:
    """``hashInt salt x`` on a 64-bit ``Int`` (hashable ``LowLevel.hs``)."""
    return hash_with_salt(salt, x)


def _host_address(octets: bytes) -> int:
    """``tupleToHostAddress (b3, b2, b1, b0)`` on a little-endian host: ``ntohl`` of the big-endian word."""
    return int.from_bytes(octets, "little")


@total_ordering
@dataclass(frozen=True, slots=True, eq=True)
class SockAddrInet:
    """``SockAddrInet PortNumber HostAddress``: an IPv4 address and port.

    Attributes:
        port: the port number.
        octets: the four address bytes, first octet first (``192.0.2.1`` is
            ``b"\\xc0\\x00\\x02\\x01"``).
    """

    port: int
    octets: bytes

    @property
    def host_address(self) -> int:
        """The ``HostAddress`` ``Word32`` as Haskell holds it (host byte order, little-endian)."""
        return _host_address(self.octets)

    def _key(self) -> tuple[int, int, int]:
        return (0, self.port, self.host_address)

    def __lt__(self, other: object) -> bool:
        return _addr_key(self) < _addr_key(other)

    def hash_with_salt(self, salt: int) -> int:
        """``hashWithSalt s (fromIntegral p :: Word16, a)`` (Socket.hs:220)."""
        return _hash_int(_hash_int(salt, self.port & 0xFFFF), self.host_address)


@total_ordering
@dataclass(frozen=True, slots=True, eq=True)
class SockAddrInet6:
    """``SockAddrInet6 PortNumber FlowInfo HostAddress6 ScopeID``.

    Attributes:
        port: the port number.
        flow_info: ``sin6_flowinfo``.
        groups: the eight 16-bit groups of the address, first group first.
        scope_id: ``sin6_scope_id``.
    """

    port: int
    flow_info: int
    groups: tuple[int, int, int, int, int, int, int, int]
    scope_id: int

    @property
    def host_address6(self) -> tuple[int, int, int, int]:
        """``tupleToHostAddress6``: four ``Word32`` of two groups each (Types.hsc:1322-1328)."""
        g = self.groups
        return tuple((g[i] << 16) | g[i + 1] for i in range(0, 8, 2))  # type: ignore[return-value]

    def _key(self) -> tuple[Any, ...]:
        return (1, self.port, self.flow_info, self.host_address6, self.scope_id)

    def __lt__(self, other: object) -> bool:
        return _addr_key(self) < _addr_key(other)

    def hash_with_salt(self, salt: int) -> int:
        """``hashWithSalt s (fromIntegral p :: Word16, a)`` (Socket.hs:221): the flow and scope are not hashed."""
        s = _hash_int(salt, self.port & 0xFFFF)
        for w in self.host_address6:
            s = _hash_int(s, w)
        return s


@total_ordering
@dataclass(frozen=True, slots=True, eq=True)
class SockAddrUnix:
    """``SockAddrUnix String``.

    Attributes:
        path: ``sun_path``.
    """

    path: str

    def _key(self) -> tuple[Any, ...]:
        return (2, tuple(ord(c) for c in self.path))

    def __lt__(self, other: object) -> bool:
        return _addr_key(self) < _addr_key(other)

    def hash_with_salt(self, salt: int) -> int:
        """``hashWithSalt s p`` of the ``String`` (Socket.hs:222): each ``Char``, then the length."""
        s = salt
        for c in self.path:
            s = _hash_int(s, ord(c))
        return _hash_int(s, len(self.path))


def _addr_key(a: object) -> tuple[Any, ...]:
    if not isinstance(a, SockAddrInet | SockAddrInet6 | SockAddrUnix):
        raise TypeError(f"not a SockAddr: {type(a).__name__}")
    return a._key()


def sock_addr(addr: object) -> SockAddr:
    """A ``SockAddr`` from a Python socket address.

    ``(host, port)`` is IPv4 or IPv6 by the host's form; ``(host, port,
    flowinfo, scope_id)`` is IPv6; a ``str`` is a Unix path. An IPv4-mapped
    IPv6 host stays IPv6, as the kernel reports it.
    """
    if isinstance(addr, SockAddrInet | SockAddrInet6 | SockAddrUnix):
        return addr
    if isinstance(addr, str):
        return SockAddrUnix(addr)
    if isinstance(addr, tuple) and len(addr) in (2, 4):
        host = ipaddress.ip_address(str(addr[0]).split("%", 1)[0])
        port = int(addr[1])
        if isinstance(host, ipaddress.IPv4Address):
            return SockAddrInet(port, host.packed)
        flow, scope = (int(addr[2]), int(addr[3])) if len(addr) == 4 else (0, 0)
        p = host.packed
        groups = tuple(int.from_bytes(p[i : i + 2], "big") for i in range(0, 16, 2))
        return SockAddrInet6(port, flow, groups, scope)  # type: ignore[arg-type]
    raise TypeError(f"not a socket address: {addr!r}")


@total_ordering
@dataclass(frozen=True, slots=True, eq=True)
class ConnectionId:
    """``ConnectionId { localAddress, remoteAddress }`` (ConnectionId.hs:22-26).

    Ordered by the remote address, then the local one (ConnectionId.hs:41-44).
    """

    local_address: SockAddr
    remote_address: SockAddr

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, ConnectionId):
            return NotImplemented
        return (_addr_key(self.remote_address), _addr_key(self.local_address)) < (
            _addr_key(other.remote_address),
            _addr_key(other.local_address),
        )

    def hash_with_salt(self, salt: int) -> int:
        """The generic ``hashWithSalt``: the local address, then the remote one (ConnectionId.hs:46)."""
        return self.remote_address.hash_with_salt(self.local_address.hash_with_salt(salt))

    def __str__(self) -> str:
        return f"{_show(self.local_address)}-{_show(self.remote_address)}"


def _show(a: SockAddr) -> str:
    if isinstance(a, SockAddrInet):
        return f"{ipaddress.IPv4Address(a.octets)}:{a.port}"
    if isinstance(a, SockAddrInet6):
        packed = b"".join(g.to_bytes(2, "big") for g in a.groups)
        return f"[{ipaddress.IPv6Address(packed)}]:{a.port}"
    return a.path


def connection_id_from_sockets(sockname: object, peername: object) -> ConnectionId:
    """The ``ConnectionId`` of a connected socket: ``getsockname`` and ``getpeername``.

    Haskell: ``ConnectionId { localAddress, remoteAddress }`` as the
    connection manager builds it from the socket (``getLocalAddr``,
    ``getRemoteAddr`` of the snocket).
    """
    return ConnectionId(sock_addr(sockname), sock_addr(peername))


def peer_hash_with_salt(salt: int, peer: object) -> int:
    """``hashWithSalt salt peer`` for the node's peer types: a ``ConnectionId``, or an ``Int``.

    The ``peer_hash`` of :func:`~vibe.cardano.node.kernel_fetch.start_block_fetch_logic`.
    An ``int`` peer (the tests' peer type) keeps hashable's ``Int`` instance.

    Raises:
        TypeError: any other peer type.
    """
    if isinstance(peer, ConnectionId):
        return peer.hash_with_salt(salt)
    return hash_with_salt(salt, peer)
