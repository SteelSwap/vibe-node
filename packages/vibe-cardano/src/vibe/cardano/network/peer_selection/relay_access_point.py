"""``LedgerRelayAccessPoint`` and its CBOR: ``Ouroboros.Network.PeerSelection.RelayAccessPoint``.

Haskell, ouroboros-network f4bf3dd0, ``R`` =
vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/RelayAccessPoint.hs:

* ``data LedgerRelayAccessPoint`` (R:182-188): a relay as the ledger registers
  it, with its domain or address and port;
* ``instance ToCBOR LedgerRelayAccessPoint`` (R:245-267) and
  ``instance FromCBOR LedgerRelayAccessPoint`` (R:269-295).

The leaves are cardano-binary's (cardano-base c42ce806,
vendor/cardano-base/cardano-binary/src/Cardano/Binary): a ``DNS.Domain`` is a
``ByteString`` (``encodeBytes``/cborg ``decodeBytes``, definite only); the port
is ``toCBOR . toInteger`` on the way out and ``fromIntegral @Int <$> fromCBOR``
on the way in, so an ``Int`` wraps modulo 2^16; the IP is ``toCBOR`` of
iproute's ``fromIPv4``/``fromIPv6``, an ``[Int]``, which cardano-binary writes
and reads as an *indefinite* list (ToCBOR.hs:684-686, FromCBOR.hs:204-208,
415-416). iproute is not vendored: ``fromIPv4`` is the four octets and
``fromIPv6`` the eight 16-bit groups (gap entry "LocalStateQuery Shelley
results whose leaf codecs come from libraries outside the pins",
docs/specs/gaps/miniprotocols_n2c.md).

Python representation: a ``DNS.Domain`` is ``bytes``, a ``PortNumber`` an
``int`` in ``0 .. 65535``, an ``IP`` an :class:`ipaddress.IPv4Address` or
:class:`ipaddress.IPv6Address`.
"""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address

from vibe.cardano.binary.decoder import decode_list
from vibe.cardano.binary.decoding import MIN_VERSION, Decoder
from vibe.cardano.binary.encoder import Encoder

__all__ = [
    "LedgerRelayAccessAddress",
    "LedgerRelayAccessDomain",
    "LedgerRelayAccessPoint",
    "LedgerRelayAccessSRVDomain",
    "decode_ledger_relay_access_point",
    "encode_ledger_relay_access_point",
]

_PORT_MOD = 1 << 16


@dataclass(frozen=True, slots=True)
class LedgerRelayAccessDomain:
    """``LedgerRelayAccessDomain !DNS.Domain !Socket.PortNumber`` (R:183)."""

    domain: bytes
    port: int


@dataclass(frozen=True, slots=True)
class LedgerRelayAccessSRVDomain:
    """``LedgerRelayAccessSRVDomain !DNS.Domain``: an SRV domain as registered (R:184-185)."""

    domain: bytes


@dataclass(frozen=True, slots=True)
class LedgerRelayAccessAddress:
    """``LedgerRelayAccessAddress !IP.IP !Socket.PortNumber`` (R:186)."""

    ip: IPv4Address | IPv6Address
    port: int


type LedgerRelayAccessPoint = (
    LedgerRelayAccessDomain | LedgerRelayAccessSRVDomain | LedgerRelayAccessAddress
)
"""Haskell ``LedgerRelayAccessPoint`` (R:182-188)."""


# ---------------------------------------------------------------------------
# iproute fromIPv4/fromIPv6 and toIPv4/toIPv6 (not vendored; see the module docstring)
# ---------------------------------------------------------------------------


def _from_ipv4(ip: IPv4Address) -> list[int]:
    """The four octets of iproute ``fromIPv4``, most significant first."""
    return list(ip.packed)


def _from_ipv6(ip: IPv6Address) -> list[int]:
    """The eight 16-bit groups of iproute ``fromIPv6``, most significant first."""
    p = ip.packed
    return [int.from_bytes(p[i : i + 2], "big") for i in range(0, 16, 2)]


def _to_ip(d: Decoder, parts: list[int], count: int, bits: int) -> int:
    """The iproute ``toIPv4``/``toIPv6`` of ``parts``: ``count`` values of ``bits`` bits each.

    Haskell's ``IP`` fields are lazy (R:197-206), so a wrong-sized list there
    is an ``error`` only when the address is used; vibe fails at decode
    (gap entry).
    """
    if len(parts) != count or any(not 0 <= p < 1 << bits for p in parts):
        d.fail(f"LedgerRelayAccessPoint: not {count} {bits}-bit address parts: {parts}")
    value = 0
    for p in parts:
        value = (value << bits) | p
    return value


def _encode_ints(e: Encoder, xs: list[int]) -> None:
    """cardano-binary ``toCBOR :: [Int]``: ``encodeListLenIndef``, each ``encodeInt``, ``encodeBreak``."""
    e.encode_list_len_indef()
    for x in xs:
        e.encode_int(x)
    e.encode_break()


def _decode_ints(d: Decoder) -> list[int]:
    """cardano-binary ``fromCBOR :: [Int]`` = ``decodeListWith decodeInt``: indefinite only."""
    return d.enforce_decoder_version(  # type: ignore[attr-defined, no-any-return]
        MIN_VERSION, lambda d: decode_list(d, lambda d: d.decode_int())
    )


# ---------------------------------------------------------------------------
# ToCBOR / FromCBOR LedgerRelayAccessPoint (R:245-294)
# ---------------------------------------------------------------------------


def encode_ledger_relay_access_point(e: Encoder, r: LedgerRelayAccessPoint) -> None:
    """``toCBOR`` (R:245-267): ``[0, port, domain]``, ``[1, port, ipv4]``, ``[2, port, ipv6]``, ``[3, domain]``.

    ``serialise' = toCBOR . toInteger`` writes the port as an ``Integer``.
    """
    match r:
        case LedgerRelayAccessDomain(domain, port):
            e.encode_list_len(3)
            e.encode_word8(0)
            e.encode_integer(port)
            e.encode_bytes(domain)
        case LedgerRelayAccessAddress(IPv4Address() as ip, port):
            e.encode_list_len(3)
            e.encode_word8(1)
            e.encode_integer(port)
            _encode_ints(e, _from_ipv4(ip))
        case LedgerRelayAccessAddress(IPv6Address() as ip, port):
            e.encode_list_len(3)
            e.encode_word8(2)
            e.encode_integer(port)
            _encode_ints(e, _from_ipv6(ip))
        case LedgerRelayAccessSRVDomain(domain):
            e.encode_list_len(2)
            e.encode_word8(3)
            e.encode_bytes(domain)
        case _:
            raise TypeError(f"not a LedgerRelayAccessPoint: {r!r}")


def _decode_port(d: Decoder) -> int:
    """``decodePort = fromIntegral @Int <$> fromCBOR`` (R:295): a cborg ``Int``, modulo 2^16."""
    return d.decode_int() % _PORT_MOD


def decode_ledger_relay_access_point(d: Decoder) -> LedgerRelayAccessPoint:
    """``fromCBOR`` (R:269-295).

    ``decodeListLen``, ``decodeWord8``, then the length check ``listLen == 3
    || (listLen == 2 && constructorTag == 3)``, failing with Haskell's text
    (its missing space included). The tag's case does not look at the
    length again: a length-3 tag 3 reads only the domain, and the third
    element is left to the next decoder, as cborg's definite lists are not
    counted.
    """
    list_len = d.decode_list_len()
    tag = d.decode_word8()
    if not (list_len == 3 or (list_len == 2 and tag == 3)):
        d.fail(
            f"Unrecognized LedgerRelayAccessPoint list length {list_len}for constructor tag {tag}"
        )
    match tag:
        case 0:
            port = _decode_port(d)
            return LedgerRelayAccessDomain(d.decode_bytes(), port)
        case 1:
            port = _decode_port(d)
            return LedgerRelayAccessAddress(IPv4Address(_to_ip(d, _decode_ints(d), 4, 8)), port)
        case 2:
            port = _decode_port(d)
            return LedgerRelayAccessAddress(IPv6Address(_to_ip(d, _decode_ints(d), 8, 16)), port)
        case 3:
            return LedgerRelayAccessSRVDomain(d.decode_bytes())
    d.fail(f"Unrecognized LedgerRelayAccessPoint tag: {tag}")
