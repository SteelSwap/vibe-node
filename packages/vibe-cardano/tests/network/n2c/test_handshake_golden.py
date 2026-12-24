"""The N2C handshake (V23) against expectations transcribed from the Haskell sources.

Every expected value below comes from a Haskell definition at the 11.2.4
pins, cited at the case (paths under ``vendor/``):

* ``Cardano.Network.NodeToClient.Version`` (ouroboros-network
  ``cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs``):
  the bit-15 version codec (:84-111), ``acceptableVersion`` (:123-132) and the
  version-data codec (:137-156);
* ``Ouroboros.Network.Protocol.Handshake.{Client,Server,Codec}`` (ouroboros-network
  ``ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake/``):
  ``acceptOrRefuse`` (Client.hs:191-222), ``handshakeServerPeer``
  (Server.hs:34-48) and ``codecHandshake`` (Codec.hs:108-288);
* ``supportedNodeToClientVersions`` and the local responder table
  (ouroboros-consensus Cardano/Node.hs:303-349, Consensus/Node.hs:795-802,
  1060-1065, 1188-1199);
* the derived ``Show Term`` of cborg, checked on a Haskell-written trace line
  (``vendor/cardano-node/bench/locli/test/data/logobject-roundtrip-fixture.jsonl:16``)
  and GHC's ``showLitString``/``showSignedInt``/``showFloat`` rules.

Expected bytes are written out by hand from the Haskell encoders (``_cbor``
below is a few-line CBOR writer independent of vibe's); nothing is a round
trip of vibe's own output. The byte-identical comparison with a live 11.2.4
node is ``tests/conformance/test_n2c_handshake_vectors.py``.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.binary.term import Term, TermKind, decode_term
from vibe.cardano.binary.term_show import float_to_digits, show_double, show_float, show_term
from vibe.cardano.network.handshake import api as hs
from vibe.cardano.network.handshake import codec as hc
from vibe.cardano.network.handshake import server as srv
from vibe.cardano.network.node_to_client import version as n2c
from vibe.cardano.network.node_to_client import versions as n2cv

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
V23 = n2c.NodeToClientVersion.NodeToClientV_23
VC = n2c.node_to_client_version_codec
DC = n2c.node_to_client_version_data_codec
MAGIC = 42


# ---------------------------------------------------------------------------
# A minimal, independent CBOR writer for the expectations
# ---------------------------------------------------------------------------


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, fmt in ((24, ">B"), (25, ">H"), (26, ">I"), (27, ">Q")):
        if n < 1 << (8 * struct.calcsize(fmt)):
            return bytes([major << 5 | ai]) + struct.pack(fmt, n)
    raise ValueError(n)


def _uint(n: int) -> bytes:
    return _head(0, n)


def _tstr(s: str) -> bytes:
    b = s.encode()
    return _head(3, len(b)) + b


def _arr(*items: bytes) -> bytes:
    return _head(4, len(items)) + b"".join(items)


V23_WIRE = _uint(23 | 0x8000)  # 19 80 17
F, T = b"\xf4", b"\xf5"


def _vdata(magic: int, query: bool) -> bytes:
    return _arr(_uint(magic), T if query else F)


def _propose(entries: list[tuple[bytes, bytes]]) -> bytes:
    return _arr(_uint(0), _head(5, len(entries)) + b"".join(k + v for k, v in entries))


def _term(data: bytes) -> Term:
    r = CborReader(data)
    t = decode_term(r)
    assert r.at_end()
    return t


def _int(n: int) -> Term:
    return Term(TermKind.INT, n)


def _show_vd(magic: int, query: bool) -> str:
    # deriving Show with record syntax, NetworkMagic via Quiet (Magic.hs:16-18).
    return f"NodeToClientVersionData {{networkMagic = NetworkMagic {magic}, query = {query}}}"


# ---------------------------------------------------------------------------
# Version number codec (Version.hs:84-111)
# ---------------------------------------------------------------------------


def test_version_codec_encodes_bit_15():
    """``NodeToClientV_23 -> enc 23``, ``enc = TInt . (`setBit` 15)`` (Version.hs:87-91)."""
    assert VC.encode_term(V23) == _int(32791)
    assert hc.encode_handshake_message(VC, hs.MsgRefuse(hs.VersionMismatch((V23,), ()))) == _arr(
        _uint(2), _arr(_uint(0), _arr(V23_WIRE))
    )


@pytest.mark.parametrize(
    ("term", "expected"),
    [
        # dec (TInt x) | testBit x 15 = Right (clearBit x 15); 23 -> NodeToClientV_23
        (_int(32791), V23),
        # bit 15 clear: Left (unknownTag x) with the raw x
        (_int(23), ("decode NodeToClientVersion: unknown tag: 23", 23)),
        (_int(0), ("decode NodeToClientVersion: unknown tag: 0", 0)),
        # bit 15 set, another number: unknownTag of the cleared value
        (_int(32790), ("decode NodeToClientVersion: unknown tag: 22", 22)),
        (_int(32768), ("decode NodeToClientVersion: unknown tag: 0", 0)),
        (_int(32792), ("decode NodeToClientVersion: unknown tag: 24", 24)),
        # Int is two's complement: -1 has bit 15 set; clearBit gives -32769
        (_int(-1), ("decode NodeToClientVersion: unknown tag: -32769", -32769)),
        # -32769 has bit 15 clear: unknownTag of the raw value
        (_int(-32769), ("decode NodeToClientVersion: unknown tag: -32769", -32769)),
        # dec _ = Left ("decode NodeToClientVersion: unexpected term", Nothing)
        (Term(TermKind.INTEGER, 2**64 - 1), ("decode NodeToClientVersion: unexpected term", None)),
        (Term(TermKind.STRING, "23"), ("decode NodeToClientVersion: unexpected term", None)),
        (Term(TermKind.LIST, ()), ("decode NodeToClientVersion: unexpected term", None)),
    ],
    ids=lambda x: repr(x)[:40],
)
def test_version_codec_decode(term, expected):
    """``decodeTerm`` of ``nodeToClientVersionCodec`` (Version.hs:93-107), every branch."""
    assert VC.decode_term(term) == expected


# ---------------------------------------------------------------------------
# Version data codec (Version.hs:137-156)
# ---------------------------------------------------------------------------


def test_version_data_encode():
    """``TList [TInt magic, TBool query]`` (Version.hs:140-142)."""
    for magic, query in [(42, False), (764824073, True), (0, False), (0xFFFFFFFF, True)]:
        term = DC.encode_data(V23, n2c.NodeToClientVersionData(magic, query))
        msg = hs.MsgAcceptVersion(V23, term)
        assert hc.encode_handshake_message(VC, msg) == _arr(
            _uint(1), V23_WIRE, _vdata(magic, query)
        )


@pytest.mark.parametrize(
    ("cbor", "expected"),
    [
        # decodeTerm (TList [TInt x, TBool query]) with 0 <= x <= 0xffffffff
        (_vdata(2, False), n2c.NodeToClientVersionData(2, False)),
        (_vdata(0xFFFFFFFF, True), n2c.NodeToClientVersionData(0xFFFFFFFF, True)),
        # a non-canonical width is still TInt
        (b"\x82\x1b" + (2).to_bytes(8, "big") + F, n2c.NodeToClientVersionData(2, False)),
        # out of bound: "networkMagic out of bound: " <> show x
        (_vdata(2**32, False), "networkMagic out of bound: 4294967296"),
        (_arr(b"\x20", F), "networkMagic out of bound: -1"),
        # anything else: "unknown encoding: " ++ show t
        (_arr(_uint(42)), "unknown encoding: TList [TInt 42]"),
        (_arr(_uint(42), F, _uint(1)), "unknown encoding: TList [TInt 42,TBool False,TInt 1]"),
        (b"\x9f\x18\x2a\xf4\xff", "unknown encoding: TListI [TInt 42,TBool False]"),
        (_arr(F, _uint(42)), "unknown encoding: TList [TBool False,TInt 42]"),
        (_arr(_uint(42), b"\xf6"), "unknown encoding: TList [TInt 42,TNull]"),
        # beyond Int, cborg holds a TInteger, which the decoder does not match
        (
            _arr(b"\x1b" + b"\xff" * 8, F),
            "unknown encoding: TList [TInteger 18446744073709551615,TBool False]",
        ),
        (_tstr("garbage"), 'unknown encoding: TString "garbage"'),
        (_uint(42), "unknown encoding: TInt 42"),
    ],
    ids=lambda x: x.hex() if isinstance(x, bytes) else None,
)
def test_version_data_decode(cbor, expected):
    """``decodeTerm`` of ``nodeToClientCodecCBORTerm`` (Version.hs:144-152), every branch."""
    assert DC.decode_data(V23, _term(cbor)) == expected


# ---------------------------------------------------------------------------
# acceptableVersion (Version.hs:123-132)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lq", "rq"), [(False, False), (False, True), (True, False), (True, True)]
)
def test_acceptable_version_same_magic(lq, rq):
    """Same magic: ``Accept`` the local magic with ``query local || query remote``."""
    local = n2c.NodeToClientVersionData(MAGIC, lq)
    remote = n2c.NodeToClientVersionData(MAGIC, rq)
    assert local.acceptable_version(remote) == hs.Accept(
        n2c.NodeToClientVersionData(MAGIC, lq or rq)
    )


def test_acceptable_version_magic_mismatch():
    """``Refuse ("version data mismatch: " ++ show local ++ " /= " ++ show remote)``."""
    local = n2c.NodeToClientVersionData(MAGIC, False)
    remote = n2c.NodeToClientVersionData(2, True)
    assert local.acceptable_version(remote) == hs.Refuse(
        "version data mismatch: NodeToClientVersionData {networkMagic = NetworkMagic 42, "
        "query = False} /= NodeToClientVersionData {networkMagic = NetworkMagic 2, query = True}"
    )
    assert remote.acceptable_version(local) == hs.Refuse(
        f"version data mismatch: {_show_vd(2, True)} /= {_show_vd(42, False)}"
    )


# ---------------------------------------------------------------------------
# acceptOrRefuse, encodeVersions, decodeQueryResult (Client.hs:175-222)
# ---------------------------------------------------------------------------


class _IntCodec:
    """A version-data codec over plain ints for the generic branches."""

    def encode_data(self, v, d):
        return _int(d)

    def decode_data(self, v, t):
        return t.value if t.kind is TermKind.INT else f"bad {v}"


def _accept_eq(local, remote):
    return hs.Accept(local) if local == remote else hs.Refuse(f"{local} /= {remote}")


def _table(**kw):
    return hs.Versions({int(k[1:]): hs.Version(lambda d, k=k: (k, d), v) for k, v in kw.items()})


def test_accept_or_refuse_greatest_common_key():
    """``lookupGreatestCommonKey = Map.lookupMax (Map.intersectionWith (,))`` (Client.hs:221-222)."""
    local = _table(v1=1, v2=2, v3=3)
    got = hs.accept_or_refuse(_IntCodec(), _accept_eq, local, {4: _int(3), 3: _int(3), 2: _int(2)})
    assert got == (("v3", 3), 3, 3)


def test_accept_or_refuse_version_mismatch():
    """No common key: ``VersionMismatch (Map.keys local) []`` (Client.hs:204-205)."""
    local = _table(v7=7, v1=1)
    assert hs.accept_or_refuse(_IntCodec(), _accept_eq, local, {2: _int(2)}) == hs.VersionMismatch(
        (1, 7), ()
    )
    assert hs.accept_or_refuse(_IntCodec(), _accept_eq, local, {}) == hs.VersionMismatch(
        (1, 7), ()
    )


def test_accept_or_refuse_decode_error_and_refused():
    """``HandshakeDecodeError vNumber err`` / ``Refused vNumber err`` (Client.hs:208-218)."""
    local = _table(v1=1, v2=2)
    bad = hs.accept_or_refuse(_IntCodec(), _accept_eq, local, {2: Term(TermKind.NULL, None)})
    assert bad == hs.HandshakeDecodeError(2, "bad 2")
    # Only the greatest common version is tried: version 1 would have agreed.
    refused = hs.accept_or_refuse(_IntCodec(), _accept_eq, local, {1: _int(1), 2: _int(9)})
    assert refused == hs.Refused(2, "2 /= 9")


def test_encode_versions_and_decode_query_result():
    """``encodeVersions`` maps every local version; ``decodeQueryResult`` every remote entry."""
    local = _table(v9=9, v3=3)
    encoded = hs.encode_versions(_IntCodec().encode_data, local)
    assert list(encoded.items()) == [(3, _int(3)), (9, _int(9))]
    result = hs.decode_query_result(_IntCodec().decode_data, {5: _int(5), 1: _tstr_term("x")})
    assert result == hs.HandshakeQueryResult({1: "bad 1", 5: 5})


def _tstr_term(s: str) -> Term:
    return Term(TermKind.STRING, s)


# ---------------------------------------------------------------------------
# supportedNodeToClientVersions and the local responder table
# ---------------------------------------------------------------------------


def test_supported_node_to_client_versions():
    """``[(NodeToClientV_23, CardanoNodeToClientVersion19)]`` (Cardano/Node.hs:344-347)."""
    src = (
        ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/"
        "ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs"
    ).read_text()
    rows = src.split("supportedNodeToClientVersions _ =", 1)[1].split("latestReleased", 1)[0]
    import re

    haskell = re.findall(r"\((NodeToClientV_\d+), (CardanoNodeToClientVersion\d+)\)", rows)
    v19 = n2cv.CARDANO_NODE_TO_CLIENT_VERSION_19
    names = {v19: "CardanoNodeToClientVersion19"}
    vibe = [(v.name, names[b]) for v, b in n2cv.supported_node_to_client_versions().items()]
    assert vibe == haskell == [("NodeToClientV_23", "CardanoNodeToClientVersion19")]
    latest = re.search(r"latestReleasedNodeVersion _prx = \(Just \w+, Just (\w+)\)", src)
    assert latest.group(1) == n2cv.LATEST_RELEASED_NODE_TO_CLIENT_VERSION.name
    pattern = src.split("pattern CardanoNodeToClientVersion19 =", 1)[1].split("Nil", 1)[0]
    assert "HardForkSpecificNodeToClientVersion3" in pattern
    assert v19.hfc_version.name == "HardForkSpecificNodeToClientVersion3"
    eras = re.findall(r"EraNodeToClientEnabled (\w+)", pattern)
    assert eras == [e.version.name for e in v19.era_versions]


def test_limit_to_latest_released_version():
    """``Map.takeWhileAntitone (<= latest)`` unless in-development versions are on."""
    table = {V23: "b"}
    assert n2cv.limit_to_latest_released_version(table) == {V23: "b"}
    assert n2cv.limit_to_latest_released_version(table, enable_in_development_versions=True) == {
        V23: "b"
    }


def test_local_responder_versions():
    """``combineVersions [simpleSingletonVersions v (stdVersionDataNTC magic) app ..]``
    with ``query = False`` (Consensus/Node.hs:795-802, 1060-1065).
    """
    versions = n2cv.local_responder_versions(MAGIC, lambda v, b, d: (v, b, d))
    assert list(versions.get_versions) == [V23]
    version = versions.get_versions[V23]
    assert version.version_data == n2c.NodeToClientVersionData(MAGIC, False)
    agreed = n2c.NodeToClientVersionData(MAGIC, True)
    assert version.version_application(agreed) == (
        V23,
        n2cv.CARDANO_NODE_TO_CLIENT_VERSION_19,
        agreed,
    )


# ---------------------------------------------------------------------------
# handshakeServerPeer (Server.hs:34-48)
# ---------------------------------------------------------------------------


def _n2c_versions(magic: int = MAGIC):
    return n2cv.local_responder_versions(magic, lambda v, b, d: "app")


def _peer(remote: dict) -> srv.ServerStep:
    return srv.handshake_server_peer(
        DC,
        lambda local, rem: local.acceptable_version(rem),
        lambda d: d.query_version(),
        _n2c_versions(),
        hs.MsgProposeVersions(remote),
    )


def test_server_peer_accepts():
    """``MsgAcceptVersion vNumber (encodeData vNumber agreedData)`` (Server.hs:42-44)."""
    step = _peer({V23: _term(_vdata(MAGIC, False))})
    assert step.reply == hs.MsgAcceptVersion(V23, DC.encode_data(V23, _vd(MAGIC, False)))
    assert step.result == hs.HandshakeNegotiationResult("app", V23, _vd(MAGIC, False))


def _vd(magic, query):
    return n2c.NodeToClientVersionData(magic, query)


def test_server_peer_query_reply():
    """``query agreedData``: ``MsgQueryReply`` of the *local* table, and the result is
    ``decodeQueryResult`` of the *remote* map (Server.hs:38-40).
    """
    step = _peer({V23: _term(_vdata(MAGIC, True))})
    # The local version data has query = False (stdVersionDataNTC).
    assert step.reply == hs.MsgQueryReply({V23: DC.encode_data(V23, _vd(MAGIC, False))})
    assert step.result == hs.HandshakeQueryResult({V23: _vd(MAGIC, True)})


def test_server_peer_refuses():
    """``MsgRefuse vReason`` and ``HandshakeError vReason`` (Server.hs:46-48)."""
    step = _peer({V23: _term(_vdata(2, False))})
    reason = hs.Refused(
        V23, f"version data mismatch: {_show_vd(42, False)} /= {_show_vd(2, False)}"
    )
    assert step.reply == hs.MsgRefuse(reason)
    assert step.result == hs.HandshakeError(reason)
    step = _peer({})
    assert step.reply == hs.MsgRefuse(hs.VersionMismatch((V23,), ()))


# ---------------------------------------------------------------------------
# codecHandshake: encoder (Codec.hs:119-150, 197-207, 244-261)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("msg", "expected"),
    [
        (
            hs.MsgProposeVersions({V23: _term(_vdata(MAGIC, False))}),
            _propose([(V23_WIRE, _vdata(MAGIC, False))]),
        ),
        (
            hs.MsgReplyVersions({V23: _term(_vdata(MAGIC, True))}),
            _propose([(V23_WIRE, _vdata(MAGIC, True))]),
        ),
        (
            hs.MsgAcceptVersion(V23, _term(_vdata(MAGIC, False))),
            _arr(_uint(1), V23_WIRE, _vdata(MAGIC, False)),
        ),
        (
            hs.MsgQueryReply({V23: _term(_vdata(MAGIC, False))}),
            _arr(_uint(3), b"\xa1" + V23_WIRE + _vdata(MAGIC, False)),
        ),
        (hs.MsgQueryReply({}), _arr(_uint(3), b"\xa0")),
        # VersionMismatch writes the versions and drops the unknown tags
        (
            hs.MsgRefuse(hs.VersionMismatch((V23,), (16, 17))),
            _arr(_uint(2), _arr(_uint(0), _arr(V23_WIRE))),
        ),
        (hs.MsgRefuse(hs.VersionMismatch((), ())), _arr(_uint(2), _arr(_uint(0), _arr()))),
        (
            hs.MsgRefuse(hs.HandshakeDecodeError(V23, "unknown encoding: TList [TInt 42]")),
            _arr(_uint(2), _arr(_uint(1), V23_WIRE, _tstr("unknown encoding: TList [TInt 42]"))),
        ),
        (
            hs.MsgRefuse(hs.Refused(V23, "no")),
            _arr(_uint(2), _arr(_uint(2), V23_WIRE, _tstr("no"))),
        ),
    ],
    ids=lambda x: type(x).__name__ if not isinstance(x, bytes) else None,
)
def test_encode_handshake_message(msg, expected):
    assert hc.encode_handshake_message(VC, msg) == expected


# ---------------------------------------------------------------------------
# codecHandshake: decoder (Codec.hs:152-192, 210-241, 264-288)
# ---------------------------------------------------------------------------


def _decode(state, data):
    msg, consumed = hc.decode_handshake_message(VC, state, data)
    assert consumed == len(data)
    return msg


def _fails(state, data, message):
    with pytest.raises(DecoderErrorDeserialiseFailure) as e:
        hc.decode_handshake_message(VC, state, data)
    assert e.value.message == message


P, C = hs.HandshakeState.StPropose, hs.HandshakeState.StConfirm


def test_decode_propose_drops_undecodable_keys():
    """``decodeVersions``: a key the codec cannot decode is skipped with its value (Codec.hs:232-235)."""
    data = _propose(
        [
            (_uint(16), _vdata(MAGIC, False)),  # bit 15 clear
            (_uint(32790), _vdata(MAGIC, False)),  # V22
            (_tstr("x"), _vdata(MAGIC, False)),  # not a TInt
            (V23_WIRE, _vdata(MAGIC, False)),
            (_uint(32792), _tstr("anything")),  # V24, unknown to 11.2.4
        ]
    )
    assert _decode(P, data) == hs.MsgProposeVersions({V23: _term(_vdata(MAGIC, False))})


def test_decode_propose_keeps_terms_and_any_key_width():
    """Keys are read with ``decodeTerm`` (any width); values stay terms (Codec.hs:230-231)."""
    data = _arr(_uint(0), b"\xa1\x1a\x00\x00\x80\x17" + _tstr("x"))
    assert _decode(P, data) == hs.MsgProposeVersions({V23: Term(TermKind.STRING, "x")})
    # decodeWord takes a non-canonical message tag too.
    assert _decode(P, b"\x82\x18\x00\xa0") == hs.MsgProposeVersions({})


def test_decode_propose_unordered_or_duplicate():
    """``unless (next > prev) $ fail "codecHandshake.Propose: unordered version"`` (Codec.hs:239-240)."""
    dup = _propose([(V23_WIRE, _vdata(1, False)), (V23_WIRE, _vdata(2, False))])
    _fails(P, dup, "codecHandshake.Propose: unordered version")


@pytest.mark.parametrize(
    ("state", "data", "message"),
    [
        # decodeListLen and decodeMapLen are definite only
        (P, b"\x9f\x00\xa0\xff", "expected list len"),
        (P, b"\x82\x00\xbf\xff", "expected map len"),
        (P, b"\x82\x20\xa0", "expected word"),
        # (SingPropose, key, len) other than (0, 2)
        (
            P,
            _arr(_uint(1), V23_WIRE, _vdata(1, False)),
            "codecHandshake (SingPropose) unexpected key (1, 3)",
        ),
        (
            P,
            _arr(_uint(0), b"\xa0", _uint(0)),
            "codecHandshake (SingPropose) unexpected key (0, 3)",
        ),
        (P, _arr(_uint(3), b"\xa0"), "codecHandshake (SingPropose) unexpected key (3, 2)"),
        (C, _arr(_uint(4), b"\xa0"), "codecHandshake (SingConfirm) unexpected key (4, 2)"),
        # MsgAcceptVersion with a version the codec cannot decode
        (
            C,
            _arr(_uint(1), _uint(32790), _vdata(1, False)),
            "codecHandshake.MsgAcceptVersion: not recognized version: "
            '("decode NodeToClientVersion: unknown tag: 22",Just 22)',
        ),
        (
            C,
            _arr(_uint(2), _arr(_uint(1), _uint(23), _tstr("x"))),
            "decode HandshakeDecodeError: unknow version: "
            '("decode NodeToClientVersion: unknown tag: 23",Just 23)',
        ),
        (
            C,
            _arr(_uint(2), _arr(_uint(2), _tstr("v"), _tstr("x"))),
            'decode Refused: unknonwn version: ("decode NodeToClientVersion: unexpected term",Nothing)',
        ),
        (C, _arr(_uint(2), _arr(_uint(3))), "decode RefuseReason: unknown tag 3"),
        (P, b"", "end of input"),
    ],
    ids=lambda x: x.hex() if isinstance(x, bytes) else None,
)
def test_decode_failures(state, data, message):
    _fails(state, data, message)


def test_decode_confirm_messages():
    """The ``SingConfirm`` cases of ``decodeMsg`` (Codec.hs:164-182) and ``decodeRefuseReason``."""
    vd = _vdata(MAGIC, False)
    assert _decode(C, _propose([(V23_WIRE, vd)])) == hs.MsgReplyVersions({V23: _term(vd)})
    assert _decode(C, _arr(_uint(1), V23_WIRE, vd)) == hs.MsgAcceptVersion(V23, _term(vd))
    assert _decode(C, _arr(_uint(3), b"\xa1" + V23_WIRE + vd)) == hs.MsgQueryReply(
        {V23: _term(vd)}
    )
    # VersionMismatch: the decodable versions and the raw tags of the others
    # (partitionEithers, mapMaybe snd errs); a non-TInt has no tag.
    mismatch = _arr(_uint(2), _arr(_uint(0), _arr(V23_WIRE, _uint(23), _tstr("x"), _uint(32790))))
    assert _decode(C, mismatch) == hs.MsgRefuse(hs.VersionMismatch((V23,), (23, 22)))
    # The reason's outer list length is read but not checked.
    loose = _arr(_uint(2), _head(4, 7) + _uint(1) + V23_WIRE + _tstr("e"))
    assert _decode(C, loose) == hs.MsgRefuse(hs.HandshakeDecodeError(V23, "e"))
    refused = _arr(_uint(2), _arr(_uint(2), V23_WIRE, _tstr("no")))
    assert _decode(C, refused) == hs.MsgRefuse(hs.Refused(V23, "no"))


def test_decode_leaves_trailing_bytes():
    """The decoder stops after one message; the driver keeps the rest as trailing input."""
    data = _propose([(V23_WIRE, _vdata(MAGIC, False))])
    msg, consumed = hc.decode_handshake_message(VC, P, data + b"\x00\x01")
    assert consumed == len(data)
    assert isinstance(msg, hs.MsgProposeVersions)


# ---------------------------------------------------------------------------
# The server on bytes: proposals and the replies Haskell's encoders give
# ---------------------------------------------------------------------------

_MISMATCH = _arr(_uint(2), _arr(_uint(0), _arr(V23_WIRE)))


def _decode_error(text: str) -> bytes:
    return _arr(_uint(2), _arr(_uint(1), V23_WIRE, _tstr(text)))


SERVER_CASES = {
    "v23": (
        _propose([(V23_WIRE, _vdata(MAGIC, False))]),
        _arr(_uint(1), V23_WIRE, _vdata(MAGIC, False)),
    ),
    "v16-v20-no-bit": (
        _propose([(_uint(v), _vdata(MAGIC, False)) for v in range(16, 21)]),
        _MISMATCH,
    ),
    "v16-v20-bit": (
        _propose([(_uint(v | 0x8000), _vdata(MAGIC, False)) for v in range(16, 21)]),
        _MISMATCH,
    ),
    "v16-v23-bit": (
        _propose([(_uint(v | 0x8000), _vdata(MAGIC, False)) for v in range(16, 24)]),
        _arr(_uint(1), V23_WIRE, _vdata(MAGIC, False)),
    ),
    "empty": (_propose([]), _MISMATCH),
    "wrong-magic": (
        _propose([(V23_WIRE, _vdata(2, False))]),
        _arr(
            _uint(2),
            _arr(
                _uint(2),
                V23_WIRE,
                _tstr(f"version data mismatch: {_show_vd(42, False)} /= {_show_vd(2, False)}"),
            ),
        ),
    ),
    "query": (
        _propose([(V23_WIRE, _vdata(MAGIC, True))]),
        _arr(_uint(3), b"\xa1" + V23_WIRE + _vdata(MAGIC, False)),
    ),
    "query-wrong-magic": (
        _propose([(V23_WIRE, _vdata(2, True))]),
        _arr(
            _uint(2),
            _arr(
                _uint(2),
                V23_WIRE,
                _tstr(f"version data mismatch: {_show_vd(42, False)} /= {_show_vd(2, True)}"),
            ),
        ),
    ),
    "data-short": (
        _propose([(V23_WIRE, _arr(_uint(MAGIC)))]),
        _decode_error("unknown encoding: TList [TInt 42]"),
    ),
    "data-string": (
        _propose([(V23_WIRE, _tstr("garbage"))]),
        _decode_error('unknown encoding: TString "garbage"'),
    ),
    "data-magic-2^32": (
        _propose([(V23_WIRE, _vdata(2**32, False))]),
        _decode_error("networkMagic out of bound: 4294967296"),
    ),
    "v23-then-v24": (
        _propose([(V23_WIRE, _vdata(MAGIC, False)), (_uint(32792), _tstr("?"))]),
        _arr(_uint(1), V23_WIRE, _vdata(MAGIC, False)),
    ),
    "duplicate-v23": (_propose([(V23_WIRE, _vdata(MAGIC, False))] * 2), None),
    "accept-in-propose": (_arr(_uint(1), V23_WIRE, _vdata(MAGIC, False)), None),
    "indefinite-map": (b"\x82\x00\xbf" + V23_WIRE + _vdata(MAGIC, False) + b"\xff", None),
    "not-cbor": (b"\xff\xff", None),
}


@pytest.mark.parametrize(("data", "reply"), list(SERVER_CASES.values()), ids=list(SERVER_CASES))
def test_run_n2c_handshake_server(data, reply):
    """``runHandshakeServer``'s answer: the reply bytes, or ``None`` (the server writes nothing)."""
    run = srv.run_n2c_handshake_server(data, _n2c_versions())
    assert run.reply == reply, run.outcome
    if reply is None:
        assert isinstance(run.outcome, srv.DecodeFailure)


def test_run_server_size_limit():
    """``byteLimitsHandshake`` (5760, Codec.hs:54-68) with ``runDecoderWithLimit``'s rule
    (Driver/Limits.hs:316-327).
    """
    entries = [(_uint(32792 + i), _tstr("x" * 20)) for i in range(250)]
    big = _propose([(V23_WIRE, _vdata(MAGIC, False)), *entries])
    assert len(big) > hs.MAX_TRANSMISSION_UNIT
    run = srv.run_n2c_handshake_server(big, _n2c_versions())
    assert run.reply is None and run.outcome == srv.ExceededSizeLimit(len(big))
    # Input ending inside the message: more is awaited within the limit...
    assert srv.run_n2c_handshake_server(big[:100], _n2c_versions()).outcome == srv.NeedMoreInput(
        100
    )
    # ...and past the limit the decoder gives up.
    cut = big[: hs.MAX_TRANSMISSION_UNIT + 1]
    assert srv.run_n2c_handshake_server(cut, _n2c_versions()).outcome == srv.ExceededSizeLimit(
        len(cut)
    )
    # A message of exactly the limit is fine.
    # one more entry: a 3-byte key and a text string with a 3-byte head
    fill = hs.MAX_TRANSMISSION_UNIT - len(_propose([(V23_WIRE, _vdata(MAGIC, False))])) - 6
    exact = _propose(
        [(V23_WIRE, _vdata(MAGIC, False)), (_uint(32792), _head(3, fill) + b"y" * fill)]
    )
    assert len(exact) == hs.MAX_TRANSMISSION_UNIT, len(exact)
    assert srv.run_n2c_handshake_server(exact, _n2c_versions()).reply == SERVER_CASES["v23"][1]
    # Trailing input after it is not counted against the limit...
    assert srv.run_n2c_handshake_server(exact + b"\x00", _n2c_versions()).consumed == len(exact)
    # ...and one byte more in the message is over it.
    over = _propose(
        [(V23_WIRE, _vdata(MAGIC, False)), (_uint(32792), _head(3, fill + 1) + b"y" * (fill + 1))]
    )
    assert len(over) == hs.MAX_TRANSMISSION_UNIT + 1
    assert srv.run_n2c_handshake_server(over, _n2c_versions()).outcome == srv.ExceededSizeLimit(
        len(over)
    )


# ---------------------------------------------------------------------------
# Show Term (cborg deriving Show; GHC.Show, GHC.Float)
# ---------------------------------------------------------------------------


def test_show_term_matches_a_haskell_trace():
    """cardano-node's own trace shows ``MsgAcceptVersion NodeToNodeV_16 (TList [..])``:
    the term at precedence 11 (logobject-roundtrip-fixture.jsonl:16).
    """
    line = (
        (ROOT / "vendor/cardano-node/bench/locli/test/data/logobject-roundtrip-fixture.jsonl")
        .read_text()
        .splitlines()[15]
    )
    shown = json.loads(line)["data"]["event"]["msg"]["msg"]
    term = _term(_arr(_uint(42), F, _uint(0), F, F))
    assert shown == f"MsgAcceptVersion NodeToNodeV_16 {show_term(term, 11)}"


@pytest.mark.parametrize(
    ("cbor", "shown"),
    [
        (_uint(0), "TInt 0"),
        (b"\x20", "TInt (-1)"),  # showSignedInt: negative in parens at prec 11
        (b"\x3b" + b"\x7f" + b"\xff" * 7, "TInt (-9223372036854775808)"),
        (b"\x1b" + b"\xff" * 8, "TInteger 18446744073709551615"),
        (b"\x3b" + b"\xff" * 8, "TInteger (-18446744073709551616)"),
        (b"\xc2\x41\x05", "TInteger 5"),
        (b"\x40", 'TBytes ""'),
        # bytes are shown as the String of chars 0..255
        (b"\x44\x00\x7f\x22\x5c", 'TBytes "\\NUL\\DEL\\"\\\\"'),
        (b"\x42\xff\x31", 'TBytes "\\255\\&1"'),  # protectEsc isDigit
        (b"\x42\x0e\x48", 'TBytes "\\SO\\&H"'),  # protectEsc (== 'H')
        (b"\x42\x0e\x49", 'TBytes "\\SOI"'),
        (b"\x47\x07\x08\x09\x0a\x0b\x0c\x0d", 'TBytes "\\a\\b\\t\\n\\v\\f\\r"'),
        (b"\x43\x01\x1b\x1f", 'TBytes "\\SOH\\ESC\\US"'),
        (b"\x5f\x41\x61\x41\x62\xff", 'TBytesI "ab"'),
        (_tstr("it's"), 'TString "it\'s"'),
        (_tstr("é1"), 'TString "\\233\\&1"'),
        (_tstr("€x"), 'TString "\\8364x"'),
        (b"\x7f\x61\x61\xff", 'TStringI "a"'),
        (b"\x80", "TList []"),
        (b"\x9f\xff", "TListI []"),
        (b"\x82\x01\x80", "TList [TInt 1,TList []]"),
        (b"\xa1\x01\x20", "TMap [(TInt 1,TInt (-1))]"),
        (b"\xbf\x01\x02\x03\x04\xff", "TMapI [(TInt 1,TInt 2),(TInt 3,TInt 4)]"),
        (b"\xd8\x18\x41\x01", 'TTagged 24 (TBytes "\\SOH")'),
        (b"\xd9\x01\x02\x80", "TTagged 258 (TList [])"),
        (b"\xc1\x01", "TTagged 1 (TInt 1)"),
        (b"\xf5", "TBool True"),
        (b"\xf6", "TNull"),
        (b"\xf7", "TSimple 23"),
        (b"\xf8\x20", "TSimple 32"),
        (b"\xf9\x3e\x00", "THalf 1.5"),
        (b"\xf9\x80\x00", "THalf (-0.0)"),
        (b"\xf9\x7c\x00", "THalf Infinity"),
        (b"\xf9\xfc\x00", "THalf (-Infinity)"),
        (b"\xf9\x7e\x00", "THalf NaN"),
        (b"\xfa\x3d\xcc\xcc\xcd", "TFloat 0.1"),
        (b"\xfb" + struct.pack(">d", 0.1), "TDouble 0.1"),
        (b"\xfb" + struct.pack(">d", -2.5), "TDouble (-2.5)"),
        (b"\xfb" + struct.pack(">d", 1e7), "TDouble 1.0e7"),
        (b"\xfb" + struct.pack(">d", 1234567.0), "TDouble 1234567.0"),
        (b"\xfb" + struct.pack(">d", 0.01), "TDouble 1.0e-2"),
    ],
    ids=lambda x: x.hex() if isinstance(x, bytes) else None,
)
def test_show_term(cbor, shown):
    """Derived ``Show Term`` at precedence 0 (as ``"unknown encoding: " ++ show t``)."""
    assert show_term(_term(cbor)) == shown


def test_show_term_deep_nesting():
    """The shown term may nest as deep as 5760 bytes allow; showing never recurses."""
    depth = 5000
    term = _term(b"\x81" * depth + b"\x00")
    assert show_term(term) == "TList [" * depth + "TInt 0" + "]" * depth


@pytest.mark.parametrize(
    ("x", "single", "shown"),
    [
        (0.0, False, "0.0"),
        (1.0, False, "1.0"),
        (0.1, False, "0.1"),
        (12345678.0, False, "1.2345678e7"),
        (1e22, False, "1.0e22"),
        # floatToDigits uses exclusive bounds: 1e23 is the midpoint of two
        # doubles, so the shortest digits strictly inside are 16 long.
        (1e23, False, "9.999999999999999e22"),
        (5e-324, False, "5.0e-324"),
        (1.7976931348623157e308, False, "1.7976931348623157e308"),
        (struct.unpack(">f", struct.pack(">f", 0.1))[0], True, "0.1"),
        (struct.unpack(">f", struct.pack(">f", 3.4028234663852886e38))[0], True, "3.4028235e38"),
        (struct.unpack(">f", struct.pack(">f", 1e-45))[0], True, "1.0e-45"),
        (16777216.0, True, "1.6777216e7"),
    ],
)
def test_show_float(x, single, shown):
    """GHC.Float ``showFloat`` (``formatRealFloat FFGeneric Nothing`` of ``floatToDigits``)."""
    assert (show_float(x) if single else show_double(x)) == shown


def test_float_to_digits_zero():
    """``floatToDigits _ 0 = ([0], 0)``."""
    assert float_to_digits(0.0, False) == ([0], 0)


# ---------------------------------------------------------------------------
# The pre-M7 encode_refuse (N2C-M1)
# ---------------------------------------------------------------------------


def test_legacy_encode_refuse_reasons():
    """``encodeRefuseReason`` writes ``[1|2, versionNumber, tstr]`` (Codec.hs:252-261);
    the old encoder raised ``NameError`` on both.
    """
    assert hc.encode_refuse(
        hc.MsgRefuse(hc.RefuseReasonHandshakeDecodeError(14, "bad data"))
    ) == _arr(_uint(2), _arr(_uint(1), _uint(14), _tstr("bad data")))
    assert hc.encode_refuse(hc.MsgRefuse(hc.RefuseReasonRefused(15, "no"))) == _arr(
        _uint(2), _arr(_uint(2), _uint(15), _tstr("no"))
    )
