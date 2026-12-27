"""The ``LedgerPeerSnapshot`` and ``LedgerRelayAccessPoint`` CBOR against Haskell (m7.8.13a).

Haskell, ouroboros-network f4bf3dd0, ``P`` =
vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/PeerSelection:

* ``encodeLedgerPeerSnapshot``/``decodeLedgerPeerSnapshot``,
  ``encodeLedgerPeerSnapshotPoint``/``decodeLedgerPeerSnapshotPoint`` and the
  big/all stake pool lists (P/LedgerPeers/Type.hs:252-381);
* ``ToCBOR``/``FromCBOR LedgerRelayAccessPoint`` (P/RelayAccessPoint.hs:245-295);
* the cardano-binary leaves (cardano-base c42ce806,
  vendor/cardano-base/cardano-binary/src/Cardano/Binary/{ToCBOR,FromCBOR}.hs):
  ``[a]`` and ``NonEmpty a`` as an indefinite list (ToCBOR.hs:684-698,
  FromCBOR.hs:204-208, 415-436), ``Rational`` as an untagged ``[n, d]``
  (ToCBOR.hs:499-501, FromCBOR.hs:257-264).

Positive evidence: the three ``GetLedgerPeerSnapshot`` results of
``Test.Consensus.Shelley.Examples`` (ouroboros-consensus 88ae3dbc,
ouroboros-consensus-cardano/src/unstable-shelley-testlib/Test/Consensus/Shelley/Examples.hs:150-185),
rebuilt here, decode from the bare Shelley goldens and re-encode byte for
byte. The negative cases are the decoders' branches and ``fail`` texts.
"""

from __future__ import annotations

from fractions import Fraction
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.decoding import (
    MIN_VERSION,
    DecoderErrorCustom,
    DecoderErrorDeserialiseFailure,
    DecoderErrorEmptyList,
    DecoderErrorLeftover,
    DecoderErrorSizeMismatch,
)
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.shelley.query import LedgerPeersKind
from vibe.cardano.network.block import ORIGIN, Point
from vibe.cardano.network.peer_selection import relay_access_point as rap
from vibe.cardano.network.peer_selection.ledger_peers import type as lpt

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
SHELLEY_N2C = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/shelley"
    / "QueryVersion3/ShelleyNodeToClientVersion15"
)

BIG = LedgerPeersKind.BigLedgerPeers
ALL = LedgerPeersKind.AllLedgerPeers


def _golden(name: str) -> bytes:
    path = SHELLEY_N2C / name
    if not path.is_file():
        pytest.skip(f"{path.relative_to(ROOT)} missing: git submodule update --init vendor/...")
    return path.read_bytes()


def _decode_snapshot(data: bytes, kind: LedgerPeersKind) -> object:
    return decode_full(
        MIN_VERSION, "LedgerPeerSnapshot", lambda d: lpt.decode_ledger_peer_snapshot(d, kind), data
    )


def _encode_snapshot(value: object) -> bytes:
    e = Encoder(MIN_VERSION)
    lpt.encode_ledger_peer_snapshot(e, value)  # type: ignore[arg-type]
    return e.result()


def _decode_relay(data: bytes) -> rap.LedgerRelayAccessPoint:
    return decode_full(
        MIN_VERSION, "LedgerRelayAccessPoint", rap.decode_ledger_relay_access_point, data
    )


def _encode_relay(value: rap.LedgerRelayAccessPoint) -> bytes:
    e = Encoder(MIN_VERSION)
    rap.encode_ledger_relay_access_point(e, value)
    return e.result()


def _fail_message(excinfo: pytest.ExceptionInfo[BaseException]) -> str:
    err = excinfo.value
    assert isinstance(err, DecoderErrorDeserialiseFailure), err
    return err.message


# ---------------------------------------------------------------------------
# The Examples values (Shelley/Examples.hs:150-185)
# ---------------------------------------------------------------------------

# BlockPoint slotNo (RawBlockHash "<BLOCK HASH, padded to 32 bytes>"), slotNo = SlotNo 42
# (Examples.hs:122, 155).
EXAMPLE_POINT = Point(slot=42, hash=b"<BLOCK HASH, padded to 32 bytes>")
# LedgerRelayAccessAddress (IPv4 "1.1.1.1") 1234 :| [] (Examples.hs:161).
EXAMPLE_RELAYS = (rap.LedgerRelayAccessAddress(IPv4Address("1.1.1.1"), 1234),)
NINE_TENTHS = Fraction(9, 10)

BIG_SNAPSHOT = lpt.LedgerBigPeerSnapshotV23(
    EXAMPLE_POINT,
    42,
    ((lpt.AccPoolStake(NINE_TENTHS), (lpt.PoolStake(NINE_TENTHS), EXAMPLE_RELAYS)),),
)
ALL_SNAPSHOT = lpt.LedgerAllPeerSnapshotV23(
    EXAMPLE_POINT, 42, ((lpt.PoolStake(NINE_TENTHS), EXAMPLE_RELAYS),)
)
# LedgerBigPeerSnapshotV23 GenesisPoint (NetworkMagic 42) [] (Examples.hs:180-184).
ORIGIN_SNAPSHOT = lpt.LedgerBigPeerSnapshotV23(ORIGIN, 42, ())


@pytest.mark.parametrize(
    ("label", "kind", "value"),
    [
        ("GetBigLedgerPeerSnapshot", BIG, BIG_SNAPSHOT),
        ("GetAllLedgerPeerSnapshot", ALL, ALL_SNAPSHOT),
        ("GetBigLedgerPeerSnapshotAtOrigin", BIG, ORIGIN_SNAPSHOT),
    ],
)
def test_example_snapshots_match_the_goldens(
    label: str, kind: LedgerPeersKind, value: object
) -> None:
    """Each golden decodes to the rebuilt example and the example encodes to the golden."""
    data = _golden(f"Result_{label}")
    assert _decode_snapshot(data, kind) == value
    assert _encode_snapshot(value) == data


def test_snapshot_wire_shape() -> None:
    """``[2|3, [point, magic, pools]]``; pools and relays indefinite (Type.hs:252-268, 331-381)."""
    # The bare Shelley golden of the Big example, spelled out.
    assert _golden("Result_GetBigLedgerPeerSnapshot").hex() == (
        "8202"  # encodeListLen 2 <> encodeWord8 2 (internal version)
        "83"  # encodeListLen 3
        "830118"
        + "2a"
        + "5820"
        + EXAMPLE_POINT.hash.hex()  # [1, slot, hash]
        + "182a"  # encodeWord32 42
        + "9f"  # encodeListLenIndef
        + "83"
        + "82090a"
        + "82090a"  # [acc 9/10, stake 9/10, ...
        + "9f"
        + "83011904d29f01010101ff"
        + "ff"  # relays :| [] as an indefinite list
        + "ff"  # encodeBreak
    )
    # The All snapshot is internal version 3 with [stake, relays] pairs.
    assert _encode_snapshot(ALL_SNAPSHOT).hex().startswith("8203")


@pytest.mark.parametrize(
    ("data", "kind", "version"),
    [
        # A Big snapshot read as All, and an All one read as Big (Type.hs:271-289).
        ("8202838100182a9fff", ALL, 2),
        ("8203838100182a9fff", BIG, 3),
        ("8204838100182a9fff", BIG, 4),
    ],
)
def test_snapshot_version_must_match_the_kind(
    data: str, kind: LedgerPeersKind, version: int
) -> None:
    """``(SingBigLedgerPeers, 2)`` and ``(SingAllLedgerPeers, 3)`` only; else ``fail`` (Type.hs:289)."""
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_snapshot(bytes.fromhex(data), kind)
    assert (
        _fail_message(ei) == f"LedgerPeers.Type: no decoder could be found for version {version}"
    )


@pytest.mark.parametrize(
    ("point", "message"),
    [
        ("8200" + "05", "LedgerPeers.Type: invalid listLen for Origin tag, expected 1 got 2"),
        ("8201" + "05", "LedgerPeers.Type: invalid listLen for At tag, expected 3 got 2"),
        ("8102", "LedgerPeers.Type: Unrecognized CBOR encoding of Point for LedgerPeerSnapshot"),
        (
            "8302" + "0540",
            "LedgerPeers.Type: Unrecognized CBOR encoding of Point for LedgerPeerSnapshot",
        ),
    ],
)
def test_snapshot_point_failures(point: str, message: str) -> None:
    """``decodeLedgerPeerSnapshotPoint``: a case on ``(tag, listLen)`` (Type.hs:316-328)."""
    data = bytes.fromhex("8202" + "83" + point + "182a9fff")
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_snapshot(data, BIG)
    assert _fail_message(ei) == message


def test_snapshot_point_hash_is_any_length() -> None:
    """``RawBlockHash`` is a ``ShortByteString``: no size check (Type.hs:131-132, 324)."""
    short = lpt.LedgerAllPeerSnapshotV23(Point(slot=7, hash=b"\x01\x02"), 0, ())
    data = _encode_snapshot(short)
    assert data.hex() == "820383" + "8301" + "07" + "420102" + "00" + "9fff"
    assert _decode_snapshot(data, ALL) == short


def test_pools_and_relays_are_indefinite_only() -> None:
    """cardano-binary ``decodeListWith``: ``decodeListLenIndef`` (FromCBOR.hs:204-208)."""
    # The pool list written definite: Type.hs:338/369 decodeListLenIndef refuses it.
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode_snapshot(bytes.fromhex("8202838100182a80"), BIG)
    # A relay list written definite: FromCBOR (NonEmpty a) goes through [a].
    pool = "83" + "82090a" + "82090a" + "81" + "83011904d29f01010101ff"
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode_snapshot(bytes.fromhex("8202838100182a9f" + pool + "ff"), BIG)


def test_empty_relay_list_fails_as_non_empty() -> None:
    """``FromCBOR (NonEmpty a)``: ``DecoderErrorEmptyList "NonEmpty"`` (FromCBOR.hs:431-436)."""
    pool = "82" + "82090a" + "9fff"
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_snapshot(bytes.fromhex("8203838100182a9f" + pool + "ff"), ALL)
    assert isinstance(ei.value.__cause__, DecoderErrorEmptyList)
    assert ei.value.__cause__.label == "NonEmpty"


def test_pool_stake_rational_is_cardano_binary() -> None:
    """``FromCBOR Rational``: ``enforceSize "Rational" 2``, positive denominator (FromCBOR.hs:257-264)."""
    relays = "9f" + "83011904d29f01010101ff" + "ff"
    # A zero or negative denominator: DecoderErrorCustom "Rational" "invalid denominator".
    for stake in ("820100", "820120"):
        data = bytes.fromhex("8203838100182a9f" + "82" + stake + relays + "ff")
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_snapshot(data, ALL)
        assert isinstance(ei.value.__cause__, DecoderErrorCustom)
        assert (ei.value.__cause__.label, ei.value.__cause__.message) == (
            "Rational",
            "invalid denominator",
        )
    # Three elements: DecoderErrorSizeMismatch "Rational" 2 3.
    data = bytes.fromhex("8203838100182a9f" + "82" + "83010203" + relays + "ff")
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_snapshot(data, ALL)
    assert isinstance(ei.value.__cause__, DecoderErrorSizeMismatch)
    # A negative numerator is a Rational, so it decodes (PoolStake is not range-checked).
    pool = "82" + "822002" + "9f" + "83011904d29f01010101ff" + "ff"
    got = _decode_snapshot(bytes.fromhex("8203838100182a9f" + pool + "ff"), ALL)
    assert got.pools[0][0] == lpt.PoolStake(Fraction(-1, 2))  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# LedgerRelayAccessPoint (RelayAccessPoint.hs:245-295)
# ---------------------------------------------------------------------------


def test_relay_encodings() -> None:
    """The four constructors' ``toCBOR`` (RelayAccessPoint.hs:245-269)."""
    assert _encode_relay(rap.LedgerRelayAccessDomain(b"relay.example", 3001)).hex() == (
        "8300190bb94d" + b"relay.example".hex()
    )
    assert _encode_relay(EXAMPLE_RELAYS[0]).hex() == "83011904d29f01010101ff"
    # IPv6: the eight 16-bit groups of iproute's fromIPv6, as Ints.
    v6 = rap.LedgerRelayAccessAddress(IPv6Address("2001:db8::ff00:42:8329"), 0)
    assert _encode_relay(v6).hex() == (
        "830200"
        + "9f"
        + "192001"
        + "190db8"
        + "00"
        + "00"
        + "00"
        + "19ff00"
        + "1842"
        + "198329"
        + "ff"
    )
    assert _encode_relay(rap.LedgerRelayAccessSRVDomain(b"_cardano._tcp.example")).hex() == (
        "8203" + "55" + b"_cardano._tcp.example".hex()
    )
    for value in (
        rap.LedgerRelayAccessDomain(b"relay.example", 3001),
        EXAMPLE_RELAYS[0],
        v6,
        rap.LedgerRelayAccessSRVDomain(b"_cardano._tcp.example"),
    ):
        assert _decode_relay(_encode_relay(value)) == value


def test_relay_list_length_check() -> None:
    """``listLen == 3 || (listLen == 2 && constructorTag == 3)`` (RelayAccessPoint.hs:273-279)."""
    # Length 2 with tag 3: the SRV domain.
    assert _decode_relay(bytes.fromhex("820343616263")) == rap.LedgerRelayAccessSRVDomain(b"abc")
    # Length 2 with any other tag: Haskell's text, missing space included.
    for tag in (0, 1, 2, 4):
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_relay(bytes.fromhex(f"820{tag}00"))
        assert _fail_message(ei) == (
            f"Unrecognized LedgerRelayAccessPoint list length 2for constructor tag {tag}"
        )
    # Length 1 fails the same way, before the tag's case.
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_relay(bytes.fromhex("8103"))
    assert _fail_message(ei) == (
        "Unrecognized LedgerRelayAccessPoint list length 1for constructor tag 3"
    )


def test_relay_length_three_srv_reads_one_field() -> None:
    """Length 3 with tag 3 passes the check and reads only the domain (RelayAccessPoint.hs:290-291).

    cborg does not check a definite list's count, so the third element is
    left for the next decoder; under ``decodeFull`` it is leftover.
    """
    d = VersionedDecoder(bytes.fromhex("8303436162630a"), MIN_VERSION)
    assert rap.decode_ledger_relay_access_point(d) == rap.LedgerRelayAccessSRVDomain(b"abc")
    assert d.decode_word() == 10
    with pytest.raises(DecoderErrorLeftover):
        _decode_relay(bytes.fromhex("8303436162630a"))


def test_relay_unknown_tag() -> None:
    """Tag 4 with length 3: ``"Unrecognized LedgerRelayAccessPoint tag: " <> show t`` (:292)."""
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_relay(bytes.fromhex("8304000000"))
    assert _fail_message(ei) == "Unrecognized LedgerRelayAccessPoint tag: 4"


def test_relay_port_is_from_integral_of_an_int() -> None:
    """``decodePort = fromIntegral @Int <$> fromCBOR``: a ``Word16`` modulo 2^16 (:293-294)."""
    ip = "9f01010101ff"
    assert _decode_relay(bytes.fromhex("8301" + "1a00010001" + ip)).port == 1  # type: ignore[union-attr]
    assert _decode_relay(bytes.fromhex("8301" + "20" + ip)).port == 65535  # type: ignore[union-attr]
    # Past Int's range cborg's decodeInt fails.
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode_relay(bytes.fromhex("8301" + "1b8000000000000000" + ip))


def test_relay_ip_must_be_a_full_address() -> None:
    """``IP.toIPv4``/``toIPv6`` of a wrong-sized list (gap entry: Haskell defers it, vibe fails)."""
    for data in ("8301009f010101ff", "8302009f0102ff", "830100" + "80"):
        with pytest.raises(DecoderErrorDeserialiseFailure):
            _decode_relay(bytes.fromhex(data))
