"""The N2N handshake (V14/V15, V16 decode) against expectations transcribed from Haskell.

Every expected value comes from a Haskell definition at the 11.2.4 pins
(ouroboros-network f4bf3dd0, ouroboros-consensus 88ae3dbc; paths under
``vendor/``), cited at the case:

* ``Cardano.Network.NodeToNode.Version``
  (``ouroboros-network/cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs``,
  "Version.hs"): the version codec (:97-112), ``acceptableVersion`` (:129-148),
  ``queryVersion`` (:150-151), ``isValidNtnVersionDataForVersion`` (:155-157),
  ``getLocalPerasSupport`` (:161-165) and the version-data codec (:170-230);
* Haskell's own properties for that module
  (``cardano-diffusion/api/tests/Test/Cardano/Network/NodeToNode/Version.hs:35-67``),
  ported with Hypothesis;
* ``supportedNodeToNodeVersions``, ``latestReleasedNodeVersion`` and the
  node's table (``ouroboros-consensus-cardano/.../Cardano/Node.hs:322-349``,
  ``ouroboros-consensus-diffusion/.../Consensus/Node.hs:770-795, 1045-1058, 1124-1133, 1189-1199``);
* ``handshakeServerPeer`` (``ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake/Server.hs:34-48``),
  ``handshakeClientPeer`` and ``acceptOrRefuse`` (``.../Handshake/Client.hs:118-222``)
  and ``codecHandshake`` (``.../Handshake/Codec.hs:119-288``).

Expected bytes are written out by hand from the Haskell encoders with
``_cbor`` helpers independent of vibe's encoder; nothing is a round trip of
vibe's own output alone. Haskell-written bytes (``cardano-cli ping``'s
proposal) are checked in ``tests/conformance/test_n2n_ping_vectors.py``.
"""

from __future__ import annotations

import struct

import pytest
from hypothesis import given
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.binary.term import Term, TermKind, decode_term
from vibe.cardano.network.handshake import api as hs
from vibe.cardano.network.handshake import client as cl
from vibe.cardano.network.handshake import codec as hc
from vibe.cardano.network.handshake import server as srv
from vibe.cardano.network.handshake.node_to_node_version import (
    DiffusionMode,
    NodeToNodeVersion,
    NodeToNodeVersionData,
    PeerSharing,
    PerasSupport,
    get_local_peras_support,
    is_valid_ntn_version_data_for_version,
    node_to_node_version_codec,
    node_to_node_version_data_codec,
    peer_sharing_combine,
)
from vibe.cardano.network.handshake.node_to_node_versions import (
    LATEST_RELEASED_NODE_TO_NODE_VERSION,
    SUPPORTED_NODE_TO_NODE_VERSIONS,
    limit_to_latest_released_version,
    node_to_node_versions,
    std_version_data_ntn,
)

pytestmark = pytest.mark.conformance

VC = node_to_node_version_codec
DC = node_to_node_version_data_codec
V14 = NodeToNodeVersion.NodeToNodeV_14
V15 = NodeToNodeVersion.NodeToNodeV_15
V16 = NodeToNodeVersion.NodeToNodeV_16
IO = DiffusionMode.InitiatorOnlyDiffusionMode
IR = DiffusionMode.InitiatorAndResponderDiffusionMode
ON = PeerSharing.ENABLED
OFF = PeerSharing.DISABLED
PS_YES = PerasSupport.PerasSupported
PS_NO = PerasSupport.PerasUnsupported
MAGIC = 2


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


def _nint(n: int) -> bytes:
    return _head(1, -1 - n)


def _tstr(s: str) -> bytes:
    b = s.encode()
    return _head(3, len(b)) + b


def _arr(*items: bytes) -> bytes:
    return _head(4, len(items)) + b"".join(items)


def _map(entries: list[tuple[bytes, bytes]]) -> bytes:
    return _head(5, len(entries)) + b"".join(k + v for k, v in entries)


F, T = b"\xf4", b"\xf5"


def _vd(
    magic: int, initiator_only: bool, ps: int, query: bool, peras: bool | None = None
) -> bytes:
    """``nodeToNodeCodecCBORTerm`` encodeTerm (Version.hs:177-189), by hand."""
    items = [_uint(magic), T if initiator_only else F, _uint(ps), T if query else F]
    if peras is not None:
        items.append(T if peras else F)
    return _arr(*items)


def _term(data: bytes) -> Term:
    r = CborReader(data)
    t = decode_term(r)
    assert r.at_end()
    return t


def _int(n: int) -> Term:
    return Term(TermKind.INT, n)


def _data(magic=MAGIC, mode=IR, ps=ON, query=False, peras=PS_NO) -> NodeToNodeVersionData:
    return NodeToNodeVersionData(magic, mode, ps, query, peras)


def _show(magic: int, mode: str, ps: str, query: bool, peras: str) -> str:
    # deriving Show, record syntax; NetworkMagic via Quiet (Magic.hs:16-18).
    return (
        f"NodeToNodeVersionData {{networkMagic = NetworkMagic {magic}, diffusionMode = {mode}, "
        f"peerSharing = {ps}, query = {query}, perasSupport = {peras}}}"
    )


# ---------------------------------------------------------------------------
# The types (DiffusionMode.hs:24-27, PeerSharing.hs:19-33, PerasSupport.hs:20-30)
# ---------------------------------------------------------------------------


def test_enumerations_follow_haskell_order():
    """Derived ``Ord``: constructor order (Version.hs:85-95; DiffusionMode.hs:24-27; PerasSupport.hs:20-21)."""
    assert [v.name for v in sorted(NodeToNodeVersion)] == [
        "NodeToNodeV_14",
        "NodeToNodeV_15",
        "NodeToNodeV_16",
    ]
    assert min(IO, IR) is IO
    assert min(PS_NO, PS_YES) is PS_NO


@pytest.mark.parametrize(
    ("a", "b", "out"),
    [(OFF, OFF, OFF), (OFF, ON, OFF), (ON, OFF, OFF), (ON, ON, ON)],
)
def test_peer_sharing_semigroup(a, b, out):
    """``instance Semigroup PeerSharing`` (PeerSharing.hs:29-33)."""
    assert peer_sharing_combine(a, b) is out


# ---------------------------------------------------------------------------
# Version number codec (Version.hs:97-112)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("v", "n"), [(V14, 14), (V15, 15), (V16, 16)])
def test_version_codec_encode(v, n):
    """``encodeTerm NodeToNodeV_14 = TInt 14`` ... (Version.hs:100-102)."""
    assert VC.encode_term(v) == _int(n)


@pytest.mark.parametrize(
    ("term", "expected"),
    [
        (_int(14), V14),
        (_int(15), V15),
        (_int(16), V16),
        # decodeTerm (TInt n) = Left ("decode NodeToNodeVersion: unknown tag: " <> show n, Just n)
        (_int(13), ("decode NodeToNodeVersion: unknown tag: 13", 13)),
        (_int(17), ("decode NodeToNodeVersion: unknown tag: 17", 17)),
        (_int(32791), ("decode NodeToNodeVersion: unknown tag: 32791", 32791)),
        (_int(-1), ("decode NodeToNodeVersion: unknown tag: -1", -1)),
        # decodeTerm _ = Left ("decode NodeToNodeVersion: unexpected term", Nothing)
        (Term(TermKind.INTEGER, 2**64), ("decode NodeToNodeVersion: unexpected term", None)),
        (Term(TermKind.STRING, "14"), ("decode NodeToNodeVersion: unexpected term", None)),
        (Term(TermKind.BOOL, True), ("decode NodeToNodeVersion: unexpected term", None)),
    ],
)
def test_version_codec_decode(term, expected):
    """Every branch of ``decodeTerm`` (Version.hs:104-112)."""
    assert VC.decode_term(term) == expected


@given(st.sampled_from(list(NodeToNodeVersion)))
def test_prop_node_to_node_version_codec(version):
    """``prop_nodeToNodeVersionCodec`` (Test/.../NodeToNode/Version.hs:35-42)."""
    assert VC.decode_term(VC.encode_term(version)) == version


# ---------------------------------------------------------------------------
# Version data codec (Version.hs:170-230)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "data", "cbor"),
    [
        # [TInt magic, TBool (InitiatorOnly -> True), TInt (Disabled 0 / Enabled 1), TBool query]
        (V14, _data(), _vd(MAGIC, False, 1, False)),
        (V15, _data(mode=IO, ps=OFF, query=True), _vd(MAGIC, True, 0, True)),
        (V15, _data(magic=0xFFFFFFFF), _vd(0xFFFFFFFF, False, 1, False)),
        # ++ [TBool (perasSupportToBool perasSupport) | version >= NodeToNodeV_16]
        (V16, _data(), _vd(MAGIC, False, 1, False, False)),
        (V16, _data(mode=IO, ps=OFF, query=True, peras=PS_YES), _vd(MAGIC, True, 0, True, True)),
    ],
)
def test_version_data_encode(version, data, cbor):
    """``encodeTerm`` of ``nodeToNodeCodecCBORTerm`` (Version.hs:173-189)."""
    assert DC.encode_data(version, data) == _term(cbor)


@pytest.mark.parametrize("version", [V14, V15])
def test_version_data_encode_rejects_peras_before_v16(version):
    """Invalid data for the version are Haskell's ``error`` (Version.hs:175)."""
    with pytest.raises(ValueError, match="strictly before NodeToNodeV_16"):
        DC.encode_data(version, _data(peras=PS_YES))


_MISMATCH = "unexpected encoding when decoding NodeToNodeVersionData: "


@pytest.mark.parametrize(
    ("version", "cbor", "expected"),
    [
        (V14, _vd(MAGIC, False, 1, False), _data()),
        (V15, _vd(42, True, 0, True), _data(magic=42, mode=IO, ps=OFF, query=True)),
        (V15, _vd(0xFFFFFFFF, False, 0, False), _data(magic=0xFFFFFFFF, ps=OFF)),
        # V16: the fifth field is perasSupportFromBool
        (V16, _vd(MAGIC, False, 1, False, True), _data(peras=PS_YES)),
        (V16, _vd(MAGIC, False, 1, False, False), _data()),
        # decodeNetworkMagic: x >= 0, x <= 0xffffffff, else "networkMagic out of bound: " <> show x
        (V14, _vd(2**32, False, 1, False), "networkMagic out of bound: 4294967296"),
        (V14, _arr(_nint(-1), F, _uint(1), F), "networkMagic out of bound: -1"),
        # decodePeerSharing: 0, 1, else "peerSharing is out of bound: " <> show ps
        (V14, _vd(MAGIC, False, 2, False), "peerSharing is out of bound: 2"),
        (V14, _arr(_uint(MAGIC), F, _nint(-3), F), "peerSharing is out of bound: -3"),
        # magic is checked before peerSharing (Either's applicative, Version.hs:194-199)
        (V14, _vd(2**32, False, 2, False), "networkMagic out of bound: 4294967296"),
        # decodePerasSupportOptional (Version.hs:217-223)
        (
            V14,
            _vd(MAGIC, False, 1, False, True),
            "invalid encoding for perasSupport given the version NodeToNodeV_14: [TBool True]",
        ),
        (
            V15,
            _arr(_uint(MAGIC), F, _uint(1), F, F, _uint(7)),
            "invalid encoding for perasSupport given the version NodeToNodeV_15: "
            "[TBool False,TInt 7]",
        ),
        (
            V16,
            _vd(MAGIC, False, 1, False),
            "invalid encoding for perasSupport given the version NodeToNodeV_16: []",
        ),
        (
            V16,
            _arr(_uint(MAGIC), F, _uint(1), F, _uint(1)),
            "invalid encoding for perasSupport given the version NodeToNodeV_16: [TInt 1]",
        ),
        (
            V16,
            _arr(_uint(MAGIC), F, _uint(1), F, T, T),
            "invalid encoding for perasSupport given the version NodeToNodeV_16: "
            "[TBool True,TBool True]",
        ),
        # other -> "unexpected encoding when decoding NodeToNodeVersionData: " <> show other
        (V14, _arr(_uint(MAGIC), F, _uint(1)), _MISMATCH + "TList [TInt 2,TBool False,TInt 1]"),
        (
            V14,
            _arr(_uint(MAGIC), _uint(0), _uint(1), F),
            _MISMATCH + "TList [TInt 2,TInt 0,TInt 1,TBool False]",
        ),
        (
            V14,
            b"\x9f\x02\xf4\x01\xf4\xff",
            _MISMATCH + "TListI [TInt 2,TBool False,TInt 1,TBool False]",
        ),
        (
            V14,
            _arr(b"\x1b" + b"\xff" * 8, F, _uint(1), F),
            _MISMATCH + "TList [TInteger 18446744073709551615,TBool False,TInt 1,TBool False]",
        ),
        (V14, _tstr("x"), _MISMATCH + 'TString "x"'),
        (V14, _uint(2), _MISMATCH + "TInt 2"),
    ],
)
def test_version_data_decode(version, cbor, expected):
    """Every branch of ``decodeTerm`` (Version.hs:191-227)."""
    assert DC.decode_data(version, _term(cbor)) == expected


_data_st = st.builds(
    NodeToNodeVersionData,
    st.integers(0, 0xFFFFFFFF),
    st.sampled_from(list(DiffusionMode)),
    st.sampled_from(list(PeerSharing)),
    st.booleans(),
    st.sampled_from(list(PerasSupport)),
)


def _fix(version: NodeToNodeVersion, d: NodeToNodeVersionData) -> NodeToNodeVersionData:
    """``fixNtnVersionDataForVersion`` (tests-lib/.../Version/TestUtils.hs:76-83)."""
    if version < V16:
        return NodeToNodeVersionData(d.network_magic, d.diffusion_mode, d.peer_sharing, d.query)
    return d


@given(st.sampled_from(list(NodeToNodeVersion)), _data_st)
def test_prop_node_to_node_codec(version, raw):
    """``prop_nodeToNodeCodec`` (Test/.../NodeToNode/Version.hs:44-51)."""
    data = _fix(version, raw)
    assert DC.decode_data(version, DC.encode_data(version, data)) == data


@given(st.sampled_from([V14, V15]), _data_st)
def test_prop_node_to_node_codec_handle_invalid_data(version, raw):
    """``prop_nodeToNodeCodecHandleInvalidData`` (Test/.../NodeToNode/Version.hs:53-67)."""
    data = NodeToNodeVersionData(
        raw.network_magic, raw.diffusion_mode, raw.peer_sharing, raw.query, PS_YES
    )
    assert not is_valid_ntn_version_data_for_version(version, data)
    with pytest.raises(ValueError):
        DC.encode_data(version, data)


def test_is_valid_and_local_peras_support():
    """``isValidNtnVersionDataForVersion`` (:155-157) and ``getLocalPerasSupport`` (:161-165)."""
    assert is_valid_ntn_version_data_for_version(V16, _data(peras=PS_YES))
    assert is_valid_ntn_version_data_for_version(V14, _data())
    assert not is_valid_ntn_version_data_for_version(V15, _data(peras=PS_YES))
    assert get_local_peras_support(True, V16) is PS_YES
    assert get_local_peras_support(True, V15) is PS_NO
    assert get_local_peras_support(False, V16) is PS_NO


# ---------------------------------------------------------------------------
# Acceptable / Queryable (Version.hs:129-151)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lmode", list(DiffusionMode))
@pytest.mark.parametrize("rmode", list(DiffusionMode))
@pytest.mark.parametrize("lps", list(PeerSharing))
@pytest.mark.parametrize("rps", list(PeerSharing))
@pytest.mark.parametrize(("lq", "rq"), [(False, False), (False, True), (True, False)])
@pytest.mark.parametrize("lperas", list(PerasSupport))
def test_acceptable_version_same_magic(lmode, rmode, lps, rps, lq, rq, lperas):
    """Same magic: ``Accept`` with min modes, ``<>`` sharing, ``||`` query, min Peras (:134-144)."""
    local = _data(magic=7, mode=lmode, ps=lps, query=lq, peras=lperas)
    remote = _data(magic=7, mode=rmode, ps=rps, query=rq, peras=PS_YES)
    got = local.acceptable_version(remote)
    assert got == hs.Accept(
        NodeToNodeVersionData(
            network_magic=7,
            diffusion_mode=IO if IO in (lmode, rmode) else IR,
            peer_sharing=ON if lps is ON and rps is ON else OFF,
            query=lq or rq,
            peras_support=lperas,
        )
    )
    # The class comment: both sides must agree, so the result is symmetric.
    assert remote.acceptable_version(local) == got


def test_acceptable_version_magic_mismatch():
    """``Refuse $ "version data mismatch: " ++ show local ++ " /= " ++ show remote`` (:145-148)."""
    local = _data()
    remote = _data(magic=764824073, mode=IO, ps=OFF, query=True, peras=PS_YES)
    assert local.acceptable_version(remote) == hs.Refuse(
        "version data mismatch: "
        + _show(
            2,
            "InitiatorAndResponderDiffusionMode",
            "PeerSharingEnabled",
            False,
            "PerasUnsupported",
        )
        + " /= "
        + _show(
            764824073, "InitiatorOnlyDiffusionMode", "PeerSharingDisabled", True, "PerasSupported"
        )
    )


def test_query_version():
    """``queryVersion = query`` (:150-151)."""
    assert _data(query=True).query_version() is True
    assert _data().query_version() is False


# ---------------------------------------------------------------------------
# The node's table (Cardano/Node.hs:322-349, Consensus/Node.hs:770-795, 1045-1058, 1124-1133, 1189-1199)
# ---------------------------------------------------------------------------


def test_supported_versions_and_latest_released():
    """``supportedNodeToNodeVersions`` lists 14, 15 and 16; the latest released is 15."""
    assert SUPPORTED_NODE_TO_NODE_VERSIONS == (V14, V15, V16)
    assert LATEST_RELEASED_NODE_TO_NODE_VERSION is V15
    assert limit_to_latest_released_version(SUPPORTED_NODE_TO_NODE_VERSIONS) == (V14, V15)
    assert limit_to_latest_released_version(
        SUPPORTED_NODE_TO_NODE_VERSIONS, enable_in_development_versions=True
    ) == (V14, V15, V16)


def test_std_version_data_ntn():
    """``stdVersionDataNTN``: ``query = False`` (Consensus/Node.hs:1045-1058)."""
    assert std_version_data_ntn(MAGIC, IO, OFF, PS_NO) == _data(mode=IO, ps=OFF)


def test_node_to_node_versions_table():
    """The table: V14 and V15 with the node's data; V16 and Peras only when enabled."""
    t = node_to_node_versions(MAGIC, lambda v, d: (v, d))
    assert sorted(t.get_versions) == [V14, V15]
    for v, version in t.get_versions.items():
        assert version.version_data == _data()
        assert version.version_application(_data(ps=OFF)) == (v, _data(ps=OFF))
    t16 = node_to_node_versions(
        MAGIC, lambda v, d: v, peras_flag=True, enable_in_development_versions=True
    )
    assert sorted(t16.get_versions) == [V14, V15, V16]
    assert t16.get_versions[V15].version_data.peras_support is PS_NO
    assert t16.get_versions[V16].version_data.peras_support is PS_YES
    t_off = node_to_node_versions(MAGIC, lambda v, d: v, peer_sharing=OFF, diffusion_mode=IO)
    assert t_off.get_versions[V15].version_data == _data(mode=IO, ps=OFF)


# ---------------------------------------------------------------------------
# The server (Server.hs:34-48) through codecHandshake (Codec.hs:119-288)
# ---------------------------------------------------------------------------

#: The node's table at MAGIC, peer sharing on: what the node encodes.
LOCAL = node_to_node_versions(MAGIC, lambda v, d: d)
LOCAL_TABLE = _map(
    [(_uint(14), _vd(MAGIC, False, 1, False)), (_uint(15), _vd(MAGIC, False, 1, False))]
)


def _propose(entries: list[tuple[bytes, bytes]]) -> bytes:
    return _arr(_uint(0), _map(entries))


def _ping_proposal(magic: int, query: bool) -> bytes:
    """``cardano-cli ping``'s table (cardano-diffusion/ping/Cardano/Network/Ping.hs:1240-1257).

    ``foldMapVersions`` over ``[minBound .. maxBound]`` with InitiatorOnly,
    PeerSharingDisabled, ``query`` in query mode and ``PerasSupported`` from V16.
    """
    return _propose(
        [
            (_uint(14), _vd(magic, True, 0, query)),
            (_uint(15), _vd(magic, True, 0, query)),
            (_uint(16), _vd(magic, True, 0, query, True)),
        ]
    )


def _refused(version: int, text: str) -> bytes:
    return _arr(_uint(2), _arr(_uint(2), _uint(version), _tstr(text)))


@pytest.mark.parametrize(
    ("label", "proposal", "reply"),
    [
        # Agreed data ask for a query: MsgQueryReply with the local table (Server.hs:36-38).
        ("ping-query", _ping_proposal(MAGIC, True), _arr(_uint(3), LOCAL_TABLE)),
        # The greatest common version is 15: MsgAcceptVersion 15 (encodeData 15 agreed):
        # min mode -> InitiatorOnly, Enabled <> Disabled -> Disabled (Server.hs:40-42).
        (
            "ping",
            _ping_proposal(MAGIC, False),
            _arr(_uint(1), _uint(15), _vd(MAGIC, True, 0, False)),
        ),
        (
            "v14-only",
            _propose([(_uint(14), _vd(MAGIC, False, 1, False))]),
            _arr(_uint(1), _uint(14), _vd(MAGIC, False, 1, False)),
        ),
        # Magic mismatch at the greatest common version: Refused 15 (show local /= show remote).
        (
            "wrong-magic",
            _ping_proposal(999, True),
            _refused(
                15,
                "version data mismatch: "
                + _show(
                    2,
                    "InitiatorAndResponderDiffusionMode",
                    "PeerSharingEnabled",
                    False,
                    "PerasUnsupported",
                )
                + " /= "
                + _show(
                    999,
                    "InitiatorOnlyDiffusionMode",
                    "PeerSharingDisabled",
                    True,
                    "PerasUnsupported",
                ),
            ),
        ),
        # No common version: VersionMismatch (Map.keys local) [] (Client.hs:204-205).
        (
            "v16-only",
            _propose([(_uint(16), _vd(MAGIC, True, 0, False, True))]),
            _arr(_uint(2), _arr(_uint(0), _arr(_uint(14), _uint(15)))),
        ),
        ("empty", _propose([]), _arr(_uint(2), _arr(_uint(0), _arr(_uint(14), _uint(15))))),
        # Unknown keys are dropped (decodeVersions, Codec.hs:210-241): 13 and 32791 go.
        (
            "unknown-keys",
            _propose(
                [
                    (_uint(13), _uint(0)),
                    (_uint(15), _vd(MAGIC, False, 1, False)),
                    (_uint(32791), F),
                ]
            ),
            _arr(_uint(1), _uint(15), _vd(MAGIC, False, 1, False)),
        ),
        # The remote's V15 entry does not decode: HandshakeDecodeError 15 err.
        (
            "v15-v16-data",
            _propose([(_uint(15), _vd(MAGIC, False, 1, False, True))]),
            _arr(
                _uint(2),
                _arr(
                    _uint(1),
                    _uint(15),
                    _tstr(
                        "invalid encoding for perasSupport given the version NodeToNodeV_15: "
                        "[TBool True]"
                    ),
                ),
            ),
        ),
        (
            "peer-sharing-3",
            _propose([(_uint(14), _vd(MAGIC, False, 3, False))]),
            _arr(_uint(2), _arr(_uint(1), _uint(14), _tstr("peerSharing is out of bound: 3"))),
        ),
    ],
)
def test_run_n2n_handshake_server(label, proposal, reply):
    """The server's reply bytes for a proposal (Server.hs:34-48, Codec.hs:119-150)."""
    run = srv.run_n2n_handshake_server(proposal, LOCAL)
    assert run.reply == reply, label


def test_server_query_result_decodes_every_remote_entry():
    """``decodeQueryResult decodeData vMap`` of the *remote* table (Server.hs:37-38)."""
    run = srv.run_n2n_handshake_server(_ping_proposal(MAGIC, True), LOCAL)
    assert run.outcome == hs.HandshakeQueryResult(
        {
            V14: _data(mode=IO, ps=OFF, query=True),
            V15: _data(mode=IO, ps=OFF, query=True),
            V16: _data(mode=IO, ps=OFF, query=True, peras=PS_YES),
        }
    )


def test_server_negotiation_result():
    run = srv.run_n2n_handshake_server(_ping_proposal(MAGIC, False), LOCAL)
    assert run.outcome == hs.HandshakeNegotiationResult(
        _data(mode=IO, ps=OFF), V15, _data(mode=IO, ps=OFF)
    )


@pytest.mark.parametrize(
    ("data", "message"),
    [
        # duplicate version: codecHandshake.Propose: unordered version (Codec.hs:226-232)
        (
            _propose([(_uint(14), _vd(MAGIC, False, 1, False))] * 2),
            "codecHandshake.Propose: unordered version",
        ),
        (_arr(_uint(3), LOCAL_TABLE), "codecHandshake (SingPropose) unexpected key (3, 2)"),
    ],
)
def test_server_decoder_failures_write_nothing(data, message):
    run = srv.run_n2n_handshake_server(data, LOCAL)
    assert run.reply is None
    assert isinstance(run.outcome, srv.DecodeFailure)
    assert message in run.outcome.message


# ---------------------------------------------------------------------------
# The client (Client.hs:118-172)
# ---------------------------------------------------------------------------


def test_client_proposal_bytes():
    """``MsgProposeVersions (encodeVersions encodeData versions)`` (Client.hs:118-120)."""
    msg = cl.handshake_client_proposal(DC, LOCAL)
    assert hc.encode_handshake_message(VC, msg) == _arr(_uint(0), LOCAL_TABLE)


def _reply(data: bytes) -> hs.HandshakeMessage:
    msg, consumed = hc.decode_handshake_message(VC, hs.HandshakeState.StConfirm, data)
    assert consumed == len(data)
    return msg


def _client(data: bytes):
    return cl.handshake_client_peer(
        DC, lambda local, remote: local.acceptable_version(remote), LOCAL, _reply(data)
    )


def test_client_accept_agrees_again():
    """``acceptVersion vData vData'`` on the server's data (Client.hs:161-167)."""
    got = _client(_arr(_uint(1), _uint(15), _vd(MAGIC, True, 0, False)))
    assert got == hs.HandshakeNegotiationResult(
        _data(mode=IO, ps=OFF), V15, _data(mode=IO, ps=OFF)
    )


def test_client_accept_unknown_version():
    """A version the client did not propose: ``NotRecognisedVersion`` (Client.hs:152-155)."""
    assert _client(_arr(_uint(1), _uint(16), _vd(MAGIC, False, 1, False, False))) == (
        hs.NotRecognisedVersion(V16)
    )


def test_client_accept_undecodable_data():
    """``HandshakeError (HandshakeDecodeError vNumber err)`` (Client.hs:158-161)."""
    assert _client(_arr(_uint(1), _uint(14), _uint(0))) == hs.HandshakeError(
        hs.HandshakeDecodeError(V14, _MISMATCH + "TInt 0")
    )


def test_client_accept_wrong_magic():
    """``InvalidServerSelection vNumber err`` (Client.hs:168-172)."""
    got = _client(_arr(_uint(1), _uint(15), _vd(5, False, 1, False)))
    assert got == hs.InvalidServerSelection(
        V15,
        "version data mismatch: "
        + _show(
            2,
            "InitiatorAndResponderDiffusionMode",
            "PeerSharingEnabled",
            False,
            "PerasUnsupported",
        )
        + " /= "
        + _show(
            5,
            "InitiatorAndResponderDiffusionMode",
            "PeerSharingEnabled",
            False,
            "PerasUnsupported",
        ),
    )


def test_client_refuse():
    """``MsgRefuse vReason``: ``HandshakeError vReason`` (Client.hs:139-143)."""
    got = _client(_arr(_uint(2), _arr(_uint(0), _arr(_uint(13), _uint(14)))))
    # decodeRefuseReason keeps the unknown tag 13 (Codec.hs:271-277).
    assert got == hs.HandshakeError(hs.VersionMismatch((V14,), (13,)))


def test_client_query_reply():
    """``MsgQueryReply vMap``: ``decodeQueryResult`` (Client.hs:133-137)."""
    got = _client(
        _arr(_uint(3), _map([(_uint(14), _uint(1)), (_uint(16), _vd(9, True, 0, True, True))]))
    )
    assert got == hs.HandshakeQueryResult(
        {
            V14: _MISMATCH + "TInt 1",
            V16: _data(magic=9, mode=IO, ps=OFF, query=True, peras=PS_YES),
        }
    )


def test_client_simultaneous_open():
    """``MsgReplyVersions vMap``: ``acceptOrRefuse`` (Client.hs:122-131)."""
    got = _client(_propose([(_uint(15), _vd(MAGIC, False, 1, False))]))
    assert got == hs.HandshakeNegotiationResult(_data(), V15, _data())
    got = _client(_propose([(_uint(15), _vd(7, False, 1, False))]))
    assert isinstance(got, hs.HandshakeError) and isinstance(got.reason, hs.Refused)


def test_client_codec_rejects_unknown_accept_number():
    """``codecHandshake.MsgAcceptVersion: not recognized version`` (Codec.hs:171-177)."""
    with pytest.raises(DecoderErrorDeserialiseFailure, match="not recognized version"):
        hc.decode_handshake_message(
            VC, hs.HandshakeState.StConfirm, _arr(_uint(1), _uint(13), _vd(MAGIC, False, 1, False))
        )
