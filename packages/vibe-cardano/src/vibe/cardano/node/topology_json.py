"""The ``FromJSON`` instances of the topology file, and its ``eitherDecode``.

The decoders :func:`vibe.cardano.node.topology.read_topology_file` runs on
``topology.json``. Haskell keeps them apart from the records too: they are the
orphan instances in ``OrphanInstances.hs`` (ouroboros-network/orphan-instances/
Ouroboros/Network/OrphanInstances.hs) and ``CardanoOrphanInstances.hs``
(cardano-diffusion/orphan-instances/Cardano/Network/OrphanInstances.hs), plus
``FromJSON RelayAccessPoint`` (RelayAccessPoint.hs:66-87) and ``FromJSON
PeerAdvertise`` (PeerAdvertise.hs:17-19). :mod:`vibe.cardano.node.topology` is a
contract module, which imports only contracts at import time, so it imports this
module lazily, when a file is read. The aeson behaviour the decoders rely on is
:mod:`vibe.cardano.ledger.core._aeson`, and ``Read IP`` is
:mod:`vibe.cardano.ledger.core._iproute`.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any, TypeVar

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core._iproute import read_ipv4, read_ipv6
from vibe.cardano.node.configuration import DiffusionMode
from vibe.cardano.node.topology import (
    _HANDLER_JSON,
    IP,
    After,
    Always,
    DontUseBootstrapPeers,
    DontUseLedgerPeers,
    LocalRootPeersGroup,
    LocalRootPeersGroups,
    LocalRoots,
    NetworkTopology,
    PeerAdvertise,
    PeerTrustable,
    Provenance,
    PublicRootPeers,
    RelayAccessAddress,
    RelayAccessDomain,
    RelayAccessPoint,
    RelayAccessSRVDomain,
    RootConfig,
    UseBootstrapPeers,
    UseLedgerPeers,
    show_ip,
)

V = TypeVar("V")

# ---------------------------------------------------------------------------
# The FromJSON instances
# ---------------------------------------------------------------------------

_INT_MIN, _INT_MAX = -(2**63), 2**63 - 1


def _int(v: object) -> int:
    """``FromJSON Int`` (``parseBoundedIntegral "Int"``), as ``HotValency``,
    ``WarmValency`` and a port read it (OrphanInstances.hs:275-285).
    """
    return a.parse_bounded_integral(v, _INT_MIN, _INT_MAX, "Int")


def _with_bool(name: str, v: object) -> bool:
    """``withBool name`` (measured: ``parsing PeerAdvertise failed, expected
    Boolean, but encountered String``).
    """
    if not isinstance(v, bool):
        raise a.JsonParseError(
            f"parsing {name} failed, expected Boolean, but encountered {a._kind(v)}"
        )
    return v


def _bool(v: object) -> bool:
    """``FromJSON Bool`` (aeson ``typeMismatch "Bool"``; measured ``expected Bool,
    but encountered String``).
    """
    if not isinstance(v, bool):
        raise a.JsonParseError(f"expected Bool, but encountered {a._kind(v)}")
    return v


def _text(v: object) -> str:
    """``FromJSON Text`` (``withText "Text"``)."""
    if not isinstance(v, str):
        raise a.JsonParseError(
            f"parsing Text failed, expected String, but encountered {a._kind(v)}"
        )
    return v


def _string(v: object) -> str:
    """``FromJSON String`` (a ``FilePath``; measured ``expected String, but
    encountered Number``).
    """
    if not isinstance(v, str):
        raise a.JsonParseError(f"expected String, but encountered {a._kind(v)}")
    return v


def _list(parse: Callable[[Any], V]) -> Callable[[Any], tuple[V, ...]]:
    """``FromJSON [a]`` (``withArray "[]"``, each element ``<?> Index i``)."""

    def go(v: object) -> tuple[V, ...]:
        arr = a.with_array("[]", v)
        return tuple(a.element(i, x, parse) for i, x in enumerate(arr))

    return go


def _maybe(o: dict[str, Any], key: str, parse: Callable[[Any], V], default: V) -> V:
    """``o .:? key .!= default``: the default when the key is absent or ``null``."""
    r = a.field_maybe(o, key, parse)
    return default if r is None else r


def _peer_advertise(v: object) -> PeerAdvertise:
    """``FromJSON PeerAdvertise`` (PeerAdvertise.hs:17-19): ``withBool``."""
    if _with_bool("PeerAdvertise", v):
        return PeerAdvertise.DO_ADVERTISE_PEER
    return PeerAdvertise.DO_NOT_ADVERTISE_PEER


def _peer_trustable(v: object) -> PeerTrustable:
    """``FromJSON PeerTrustable`` (CardanoOrphanInstances.hs:51-54): ``withBool``."""
    if _with_bool("PeerTrustable", v):
        return PeerTrustable.IS_TRUSTABLE
    return PeerTrustable.IS_NOT_TRUSTABLE


def _diffusion_mode(v: object) -> DiffusionMode:
    """``FromJSON DiffusionMode`` (OrphanInstances.hs:129-134)."""
    if not isinstance(v, str):
        raise a.JsonParseError(
            f"parsing DiffusionMode failed, expected String, but encountered {a._kind(v)}"
        )
    if v == "InitiatorOnly":
        return DiffusionMode.INITIATOR_ONLY_DIFFUSION_MODE
    if v == "InitiatorAndResponder":
        return DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE
    raise a.JsonParseError(
        "Parsing NodeDiffusionMode failed: can be either 'InitiatorOnly' or 'InitiatorAndResponder'"
    )


def _read_ip(address: str) -> IP | None:
    """``readMaybe (BSC.unpack address) :: Maybe IP`` (RelayAccessPoint.hs:82).

    ``BSC.unpack`` turns each UTF-8 byte into one ``Char``, so the text iproute
    reads is the address's bytes as Latin-1 (a trailing U+00A0 is two
    characters, neither of them all of ``isSpace``: measured, the
    ``spaces-and-unicode`` golden). ``Read IP`` tries ``IPv4`` and ``IPv6``; a
    string cannot read as both.
    """
    s = address.encode().decode("latin-1")
    return read_ipv4(s) or read_ipv6(s)


def _fully_qualified(domain: str) -> str:
    """``fullyQualified`` (RelayAccessPoint.hs:85-87): append ``.`` unless it ends in one."""
    return domain if domain.endswith(".") else domain + "."


def _relay_access_point(v: object) -> RelayAccessPoint:
    """``FromJSON RelayAccessPoint`` (RelayAccessPoint.hs:66-87).

    ``address`` is required text. ``port`` is read inside ``parseMaybe``: when it
    is absent, ``null``, not a number or not an ``Int``, the access point is an
    SRV domain, not an error. A port is ``fromIntegral`` to ``PortNumber``
    (``Word16``): it wraps modulo 65536. An address ``readMaybe`` reads as an IP
    must not be ``0.0.0.0`` or ``::`` (``isValidDestinationIPAddr``, :104-106).
    """
    o = a.with_object("RelayAccessPoint", v)
    address = a.field(o, "address", _text)
    try:
        port: int | None = a.field(o, "port", _int)
    except a.JsonParseError:
        port = None
    if port is None:
        return RelayAccessSRVDomain(_fully_qualified(address))
    ip = _read_ip(address)
    if ip is None:
        return RelayAccessDomain(_fully_qualified(address), port % 65536)
    if int(ip) == 0:
        raise a.JsonParseError(f"{show_ip(ip)} is not a valid destination address")
    return RelayAccessAddress(ip, port % 65536)


_ACCESS_POINTS = _list(_relay_access_point)


def _root_config(v: object) -> RootConfig:
    """``FromJSON RootConfig`` (OrphanInstances.hs:117-121); a public root is one
    (``FromJSON PublicRootPeers``, :200-201).
    """
    o = a.with_object("RootConfig", v)
    return RootConfig(
        root_access_points=a.field(o, "accessPoints", _ACCESS_POINTS),
        root_advertise=_maybe(
            o, "advertise", _peer_advertise, PeerAdvertise.DO_NOT_ADVERTISE_PEER
        ),
    )


def _local_root_peers_group(v: object) -> LocalRootPeersGroup:
    """``localRootPeersGroupFromJSON`` (OrphanInstances.hs:143-161) with the Cardano
    ``trustable`` flag (``o .:? "trustable" .!= IsNotTrustable``,
    CardanoOrphanInstances.hs:105), fields read in Haskell's order.

    ``valency`` is tried first and ``hotValency`` second (``<|>``), so a bad or
    missing ``valency`` with no ``hotValency`` reports ``key "hotValency" not
    found``; ``warmValency`` defaults to the hot valency.
    """
    o = a.with_object("LocalRootPeersGroup", v)
    hot = a.alternative(
        lambda: a.field(o, "valency", _int), lambda: a.field(o, "hotValency", _int)
    )
    access_points = a.field(o, "accessPoints", _ACCESS_POINTS)
    advertise = _maybe(o, "advertise", _peer_advertise, PeerAdvertise.DO_NOT_ADVERTISE_PEER)
    behind_firewall = _maybe(o, "behindFirewall", _bool, False)
    warm = _maybe(o, "warmValency", _int, hot)
    mode = _maybe(
        o, "diffusionMode", _diffusion_mode, DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE
    )
    trustable = _maybe(o, "trustable", _peer_trustable, PeerTrustable.IS_NOT_TRUSTABLE)
    return LocalRootPeersGroup(
        local_roots=LocalRoots(
            root_config=RootConfig(access_points, advertise),
            provenance=Provenance.INBOUND if behind_firewall else Provenance.OUTBOUND,
        ),
        hot_valency=hot,
        warm_valency=warm,
        root_diffusion_mode=mode,
        extra_flags=trustable,
    )


def _use_ledger_peers(v: object) -> DontUseLedgerPeers | UseLedgerPeers:
    """``FromJSON UseLedgerPeers`` (OrphanInstances.hs:250-257): a number compared
    with 0; ``GT`` is ``After (SlotNo (floor slot))`` (``SlotNo`` is ``Word64``,
    so the floor wraps modulo 2^64, measured), ``EQ`` is ``Always``, ``LT`` is
    ``DontUseLedgerPeers``.
    """
    if isinstance(v, bool) or not isinstance(v, (int, Decimal)):
        raise a.JsonParseError(
            "Parsing of slot number failed due to type mismatch. Encountered: " + a.show_value(v)
        )
    c, e = a.scientific(v)
    if c < 0:
        return DontUseLedgerPeers()
    if c == 0:
        return UseLedgerPeers(Always())
    modulus = 2**64
    slot = (c * pow(10, e, modulus)) % modulus if e >= 0 else (c // 10**-e) % modulus
    return UseLedgerPeers(After(slot))


def _use_bootstrap_peers(v: object) -> DontUseBootstrapPeers | UseBootstrapPeers:
    """``FromJSON UseBootstrapPeers`` (CardanoOrphanInstances.hs:38-40)."""
    if v is None:
        return DontUseBootstrapPeers()
    return UseBootstrapPeers(_ACCESS_POINTS(v))


def _network_topology(v: object) -> NetworkTopology:
    """``FromJSON (NetworkTopology UseBootstrapPeers PeerTrustable)``
    (CardanoOrphanInstances.hs:103-106 = ``networkTopologyFromJSON``,
    OrphanInstances.hs:206-217).

    ``localRoots`` is taken as a ``Value`` and parsed outside the key
    (``o .: "localRoots" >>= parseLocalRoots``), so its errors carry no
    ``.localRoots`` on the path (measured: ``Error in $[0]: ...``).
    """
    o = a.with_object("NetworkTopology", v)
    local = a.required(o, "localRoots")
    groups = a.with_array("[]", local)
    return NetworkTopology(
        local_root_peers_groups=LocalRootPeersGroups(
            tuple(a.element(i, g, _local_root_peers_group) for i, g in enumerate(groups))
        ),
        public_root_peers=a.field(
            o, "publicRoots", _list(lambda x: PublicRootPeers(_root_config(x)))
        ),
        use_ledger_peers=_maybe(o, "useLedgerAfterSlot", _use_ledger_peers, DontUseLedgerPeers()),
        peer_snapshot_path=a.field_maybe(o, "peerSnapshotFile", _string),
        extra_config=_maybe(o, "bootstrapPeers", _use_bootstrap_peers, DontUseBootstrapPeers()),
    )


def _decode_error(exc: ValueError) -> str:
    """The parse-error text ``eitherDecode`` gives for unparseable JSON.

    Measured and ported: ``Trailing garbage`` (a complete value, then more).
    Other syntax errors keep Python's ``json`` text: aeson's
    ``Unexpected ..., expecting ...`` messages are not ported (gap "Topology
    file: JSON syntax error messages", docs/specs/gaps/networking.md).
    """
    if isinstance(exc, json.JSONDecodeError) and exc.msg == "Extra data":
        return "Trailing garbage"
    return str(exc)


def either_decode(data: bytes) -> NetworkTopology | str:
    """``first handlerJSON (eitherDecode bs)`` (TopologyP2P.hs:59-61)."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        # Measured on a file with an invalid byte inside a string.
        return (
            _HANDLER_JSON
            + "Cannot decode input: Data.Text.Internal.Encoding.decodeUtf8: Invalid UTF-8 stream"
        )
    if not text.strip(" \t\r\n"):
        return _HANDLER_JSON + "Unexpected end-of-input, expecting JSON value"
    try:
        value = a.loads(text)
    except ValueError as exc:  # json.JSONDecodeError, a.JsonParseError (NaN), digit limits
        return _HANDLER_JSON + _decode_error(exc)
    try:
        return _network_topology(value)
    except a.JsonParseError as exc:
        return _HANDLER_JSON + a.format_error(exc)
