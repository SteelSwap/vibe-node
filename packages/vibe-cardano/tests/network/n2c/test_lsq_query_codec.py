"""LocalStateQuery ``Query`` codecs against the Haskell node (m7.8.6a).

Three layers, each checked against Haskell-produced bytes or against
expectations transcribed from the vendored Haskell sources (11.2.4 pins,
ouroboros-consensus 88ae3dbc):

* the top-level ``Query`` (``queryEncodeNodeToClient`` /
  ``queryDecodeNodeToClient``, Ledger/Query.hs:408-499) and the version
  checks (``queryIsSupportedOnVersion``, Query.hs:316-351);
* the hard-fork ``BlockQuery`` (``SerialiseNodeToClient (HardForkBlock xs)
  (SomeBlockQuery ...)``, HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:394-488;
  ``Serialise (Some QueryAnytime)``, HardFork/Combinator/Ledger/Query.hs:557-569;
  ``Serialise (EraIndex xs)``, HardFork/Combinator/Abstract/SingleEraBlock.hs:177-183);
* the Shelley ``BlockQuery`` (``encodeShelleyQuery``/``decodeShelleyQuery``,
  ouroboros-consensus-cardano Shelley/Ledger/Query.hs:721-889).

Positive evidence is the vendored ``Query_*`` goldens, written by
``goldenTest_SerialiseNodeToClient`` (Test/Util/Serialisation/Golden.hs:384,
``testQuery "Query" exampleQuery``): each file is ``encodeNodeToClient`` of a
``SomeBlockQuery`` at ``CardanoNodeToClientVersion19`` (or
``ShelleyNodeToClientVersion15``), i.e. the block query *without* the
top-level ``[0, ...]`` wrapper. The values each file must decode to come from
the example tables (Shelley/Examples.hs:125-136, Cardano/Examples.hs:417-421,
456-475). The negative cases are the exact ``fail`` texts and the branch
order of the Haskell decoders; the per-constructor tags, lengths, footprints
and Conway gating are read from the vendored Haskell source itself.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
)
from vibe.cardano.consensus.byron.network_protocol_version import ByronNodeToClientVersion
from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
)
from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
    supported_node_to_client_versions,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_node_to_client as hfc
from vibe.cardano.consensus.hardfork.combinator.network_version import (
    EraNodeToClientDisabled,
    EraNodeToClientEnabled,
    HardForkNodeToClientDisabled,
    HardForkNodeToClientEnabled,
    HardForkSpecificNodeToClientVersion,
)
from vibe.cardano.consensus.ledger import query as q
from vibe.cardano.consensus.shelley import query as sq
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.network.node_to_client.version import NodeToClientVersion

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
CONSENSUS = ROOT / "vendor/ouroboros-consensus"
GOLDEN = CONSENSUS / "ouroboros-consensus-cardano/golden"
CARDANO_N2C = GOLDEN / "cardano/QueryVersion3/CardanoNodeToClientVersion19"
SHELLEY_N2C = GOLDEN / "shelley/QueryVersion3/ShelleyNodeToClientVersion15"
SHELLEY_QUERY_HS = (
    CONSENSUS
    / "ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs"
)

V19 = CARDANO_NODE_TO_CLIENT_VERSION_19
V15 = ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15
QV3 = q.QueryVersion.QueryVersion3

SHELLEY_ERAS = [
    CardanoEra.SHELLEY,
    CardanoEra.ALLEGRA,
    CardanoEra.MARY,
    CardanoEra.ALONZO,
    CardanoEra.BABBAGE,
    CardanoEra.CONWAY,
]

# Shelley/Examples.hs:125-136, minus GetNonMyopicMemberRewards (its Credential
# argument is part b, M7.1.4).
SHELLEY_EXAMPLES: dict[str, sq.ShelleyBlockQuery] = {
    "GetLedgerTip": sq.GetLedgerTip(),
    "GetEpochNo": sq.GetEpochNo(),
    "GetCurrentPParams": sq.GetCurrentPParams(),
    "GetGenesisConfig": sq.GetGenesisConfig(),
    "GetBigLedgerPeerSnapshot": sq.GetLedgerPeerSnapshot(sq.LedgerPeersKind.BigLedgerPeers),
    "GetAllLedgerPeerSnapshot": sq.GetLedgerPeerSnapshot(sq.LedgerPeersKind.AllLedgerPeers),
    "GetStakeDistribution2": sq.GetStakeDistribution2(),
    "GetMaxMajorProtocolVersion": sq.GetMaxMajorProtocolVersion(),
}


def _golden(path: Path) -> bytes:
    if not path.is_file():
        pytest.skip(f"{path.relative_to(ROOT)} missing: git submodule update --init vendor/...")
    return path.read_bytes()


def _decode_hfc(data: bytes, version: object = V19) -> q.HardForkBlockQuery:
    return decode_full(
        0, "SomeBlockQuery", lambda d: hfc.decode_hard_fork_block_query(d, version), data
    )


def _decode_shelley(data: bytes, era: CardanoEra) -> sq.ShelleyBlockQuery:
    return decode_full(0, "SomeBlockQuery", lambda d: sq.decode_shelley_query(d, era), data)


def _decode_query(data: bytes, version: object = V19) -> q.Query:
    return decode_full(0, "Query", lambda d: q.query_decode_node_to_client(d, QV3, version), data)


def _fail_message(excinfo: pytest.ExceptionInfo[BaseException]) -> str:
    err = excinfo.value
    assert isinstance(err, DecoderErrorDeserialiseFailure), err
    return err.message


# ---------------------------------------------------------------------------
# Goldens: decode to the Haskell example value, re-encode byte-identically
# ---------------------------------------------------------------------------

CARDANO_CASES = [
    (f"Query_{era.name.title()}_{label}", era, value)
    for era in SHELLEY_ERAS
    for label, value in SHELLEY_EXAMPLES.items()
]


@pytest.mark.parametrize(
    ("name", "era", "value"), CARDANO_CASES, ids=[c[0] for c in CARDANO_CASES]
)
def test_cardano_query_goldens(name: str, era: CardanoEra, value: sq.ShelleyBlockQuery) -> None:
    """``QueryIfCurrent`` of each Shelley-era example (Cardano/Examples.hs:102, combineEras)."""
    data = _golden(CARDANO_N2C / name)
    decoded = _decode_hfc(data)
    assert decoded == q.QueryIfCurrent(era_index=int(era), query=value)
    assert hfc.encode_hard_fork_block_query(decoded, V19) == data


MULTI_ERA = {
    # Cardano/Examples.hs:417-421, 462-475.
    "Query_AnytimeByron": q.QueryAnytime(query=q.GetEraStart(), era_index=0),
    "Query_AnytimeShelley": q.QueryAnytime(query=q.GetEraStart(), era_index=1),
    "Query_HardFork": q.QueryHardFork(query=q.GetInterpreter()),
}


@pytest.mark.parametrize("name", sorted(MULTI_ERA))
def test_cardano_multi_era_query_goldens(name: str) -> None:
    data = _golden(CARDANO_N2C / name)
    decoded = _decode_hfc(data)
    assert decoded == MULTI_ERA[name]
    assert hfc.encode_hard_fork_block_query(decoded, V19) == data


@pytest.mark.parametrize("label", sorted(SHELLEY_EXAMPLES))
def test_shelley_block_query_goldens(label: str) -> None:
    """The ``ShelleyBlock (TPraos c) ShelleyEra`` goldens: no hard-fork envelope."""
    data = _golden(SHELLEY_N2C / f"Query_{label}")
    decoded = _decode_shelley(data, CardanoEra.SHELLEY)
    assert decoded == SHELLEY_EXAMPLES[label]
    assert sq.encode_shelley_query_node_to_client(decoded, V15) == data


def test_dijkstra_query_stops_with_unsupported_era() -> None:
    """Haskell decodes era 7 at V19 (Cardano/Node.hs:303-316); vibe stops (upgrade track)."""
    data = _golden(CARDANO_N2C / "Query_Dijkstra_GetLedgerTip")
    with pytest.raises(UnsupportedEra):
        _decode_hfc(data)


def test_byron_query_is_deferred() -> None:
    """``decodeByronQuery`` (Byron/Ledger/Ledger.hs:560-565) is DEFER-LOW (m7.4.27)."""
    data = _golden(CARDANO_N2C / "Query_Byron")
    with pytest.raises(ByronBlockNotSupported):
        _decode_hfc(data)


# ---------------------------------------------------------------------------
# Shelley BlockQuery table, read from the vendored Haskell source
# ---------------------------------------------------------------------------


def _shelley_src() -> str:
    if not SHELLEY_QUERY_HS.is_file():
        pytest.skip("vendor/ouroboros-consensus missing")
    return SHELLEY_QUERY_HS.read_text()


def _encode_table() -> dict[str, tuple[int, int]]:
    """``encodeShelleyQuery``: constructor -> (list length, tag) (Query.hs:725-808)."""
    src = _shelley_src()
    body = src.split("encodeShelleyQuery query = case query of", 1)[1].split(
        "decodeShelleyQuery ::"
    )[0]
    table = {}
    for ctor, length, tag in re.findall(
        r"^  (\w+)[^\n]*->\s*CBOR\.encodeListLen (\d+)\s*<> CBOR\.encodeWord8 (\d+)",
        body,
        re.M,
    ):
        table[ctor] = (int(length), int(tag))
    return table


def _decode_cases() -> dict[tuple[int, int], str]:
    """``decodeShelleyQuery``: each ``(len, tag)`` case and its right-hand side (Query.hs:838-889)."""
    src = _shelley_src()
    body = src.split("  case (len, tag) of", 1)[1].split("encodeShelleyResult ::")[0]
    cases = {}
    for length, tag, rhs in re.findall(r"^    \((\d+), (\d+)\) ->(.*)$", body, re.M):
        cases[(int(length), int(tag))] = rhs.strip()
    return cases


def _footprints() -> dict[str, str]:
    """Each ``BlockQuery (ShelleyBlock proto era)`` constructor's footprint (Query.hs:123-330).

    The footprint is the index after the last ``BlockQuery (ShelleyBlock proto
    era)`` of the signature (``fp`` for ``GetCBOR``, which keeps its argument's).
    """
    src = _shelley_src()
    gadt = src.split("data instance BlockQuery (ShelleyBlock proto era) fp result where", 1)[1]
    gadt = gadt.split("\n\n", 1)[0]
    gadt = "\n".join(line for line in gadt.splitlines() if not line.lstrip().startswith("--"))
    out = {}
    for m in re.finditer(r"^  (\w+) ::\n?(.*?)(?=^  \w+ ::|\Z)", gadt, re.M | re.S):
        fps = re.findall(r"BlockQuery\s*\(ShelleyBlock proto era\)\s*(\w+)", m[2])
        out[m[1]] = fps[-1]
    return out


def _tag_bytes(tag: int) -> bytes:
    """``encodeWord8 tag``: one byte below 24, else ``0x18 tag``."""
    return bytes([tag]) if tag < 24 else bytes([0x18, tag])


IMPLEMENTED = {
    cls.__name__: cls
    for cls in (
        sq.GetLedgerTip,
        sq.GetEpochNo,
        sq.GetCurrentPParams,
        sq.GetUTxOWhole,
        sq.DebugEpochState,
        sq.GetGenesisConfig,
        sq.DebugNewEpochState,
        sq.DebugChainDepState,
        sq.GetRewardProvenance,
        sq.GetStakePools,
        sq.GetRewardInfoPools,
        sq.GetConstitution,
        sq.GetGovState,
        sq.GetAccountState,
        sq.GetRatifyState,
        sq.GetFuturePParams,
        sq.GetStakeDistribution2,
        sq.GetMaxMajorProtocolVersion,
    )
}
"""The argument-free constructors of part a (tags 0, 1, 3, 7, 8, 11-14, 16, 18, 23, 24, 29, 32, 33, 37, 38)."""


def test_argument_free_constructors_encode_as_haskell() -> None:
    table = _encode_table()
    assert len(table) == 37  # tags 0-39 minus the unused 4, 5 and 21
    for name, cls in IMPLEMENTED.items():
        length, tag = table[name]
        assert length == 1, name
        assert sq.encode_shelley_query_node_to_client(cls(), V15) == b"\x81" + _tag_bytes(tag), (
            name
        )
    # The argument-free tags of the Haskell table are exactly the implemented set.
    assert {n for n, (length, _) in table.items() if length == 1} == set(IMPLEMENTED)
    # GetCBOR and GetLedgerPeerSnapshot: [2, 9, inner] and [2, 34, kind].
    assert table["GetCBOR"] == (2, 9) and table["GetLedgerPeerSnapshot"] == (2, 34)
    inner = sq.GetCBOR(sq.GetCBOR(sq.GetUTxOWhole()))
    assert sq.encode_shelley_query_node_to_client(inner, V15) == bytes.fromhex("820982098107")
    for kind, tag in (
        (sq.LedgerPeersKind.AllLedgerPeers, 0),
        (sq.LedgerPeersKind.BigLedgerPeers, 1),
    ):
        got = sq.encode_shelley_query_node_to_client(sq.GetLedgerPeerSnapshot(kind), V15)
        assert got == bytes([0x82, 0x18, 34, tag])


def test_footprints_match_haskell() -> None:
    fps = _footprints()
    for name, cls in IMPLEMENTED.items():
        assert cls.footprint.name == fps[name], name
    assert fps["GetCBOR"] == "fp" and fps["GetLedgerPeerSnapshot"] == "QFNoTables"
    assert (
        sq.GetLedgerPeerSnapshot(sq.LedgerPeersKind.AllLedgerPeers).footprint
        is q.QueryFootprint.QFNoTables
    )
    # GetCBOR keeps its inner query's footprint (Query.hs:162-164).
    assert sq.GetCBOR(sq.GetUTxOWhole()).footprint is q.QueryFootprint.QFTraverseTables
    assert sq.GetCBOR(sq.GetEpochNo()).footprint is q.QueryFootprint.QFNoTables
    assert (
        q.BlockQuery(q.QueryIfCurrent(6, sq.GetUTxOWhole())).footprint
        is q.QueryFootprint.QFTraverseTables
    )


def _requires_conway_gov(rhs: str) -> bool:
    return rhs.startswith("requireCG")


@pytest.mark.parametrize("era", SHELLEY_ERAS, ids=[e.name for e in SHELLEY_ERAS])
def test_every_decode_case_takes_the_haskell_branch(era: CardanoEra) -> None:
    """Every ``(len, tag)`` of ``decodeShelleyQuery``, in every Shelley-based era.

    ``requireCG`` (Query.hs:830-836) fails before the argument is read in the
    eras without ``ConwayEraGov`` (Shelley..Babbage), with the exact text.
    The argument-free cases decode to their constructor; the cases with a
    ledger-typed argument are part b (M7.1.4/M7.1.9) and raise
    ``NotImplementedError`` once past the gate.
    """
    table = _encode_table()
    by_tag = {tag: name for name, (_, tag) in table.items()}
    cases = _decode_cases()
    assert len(cases) == 38  # the 37 constructors plus the (1, 34) failure
    for (length, tag), rhs in cases.items():
        data = bytes([0x80 + length]) + _tag_bytes(tag)
        if tag == 9 or (tag == 34 and length == 2):
            continue  # GetCBOR and the peer kind are checked below
        if tag == 34 and length == 1:
            with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
                _decode_shelley(data, era)
            assert _fail_message(ei) == (
                "decodeShelleyQuery: GetLedgerPeerSnapshot takes a peer kind: send [34, 0] "
                "for all peers or [34, 1] for big peers, (len, tag) = (1, 34)"
            )
            continue
        if _requires_conway_gov(rhs) and era < CardanoEra.CONWAY:
            with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
                _decode_shelley(data + b"\x00" * (length - 1), era)
            assert _fail_message(ei) == (
                "decodeShelleyQuery: that query is not supported before Conway, "
                f"(len, tag) = ({length}, {tag})"
            ), (length, tag)
            continue
        name = by_tag[tag]
        if length == 1:
            assert _decode_shelley(data, era) == IMPLEMENTED[name](), name
        else:
            with pytest.raises(NotImplementedError, match="m7.8.6b"):
                _decode_shelley(data + b"\x00" * (length - 1), era)


@pytest.mark.parametrize("era", [CardanoEra.SHELLEY, CardanoEra.CONWAY], ids=["Shelley", "Conway"])
def test_invalid_length_and_tag(era: CardanoEra) -> None:
    """``_ -> failmsg "invalid"`` (Query.hs:889): unused tags and wrong lengths."""
    cases = set(_decode_cases())
    probes = [(1, t) for t in (2, 4, 5, 6, 21, 39, 40, 255)] + [
        (2, 0),
        (0, 1),
        (2, 3),
        (3, 2),
        (2, 4),
        (2, 21),
        (3, 27),
        (5, 27),
        (2, 37),
        (2, 40),
    ]
    for length, tag in probes:
        assert (length, tag) not in cases
        data = bytes([0x80 + length]) + _tag_bytes(tag) + b"\x00" * max(length - 1, 0)
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_shelley(data, era)
        assert _fail_message(ei) == f"decodeShelleyQuery: invalid (len, tag) = ({length}, {tag})"


def test_peer_kind_and_get_cbor() -> None:
    """``(2, 34)`` reads a ``Word8`` peer kind 0/1 (Query.hs:878-883); ``(2, 9)`` recurses (Query.hs:846)."""
    for era in SHELLEY_ERAS:
        assert _decode_shelley(bytes.fromhex("82182200"), era) == sq.GetLedgerPeerSnapshot(
            sq.LedgerPeersKind.AllLedgerPeers
        )
        assert _decode_shelley(bytes.fromhex("82182201"), era) == sq.GetLedgerPeerSnapshot(
            sq.LedgerPeersKind.BigLedgerPeers
        )
        for kind in (2, 255):
            with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
                _decode_shelley(bytes([0x82, 0x18, 34, 0x18, kind]), era)
            assert _fail_message(ei) == (
                f"decodeShelleyQuery: invalid peer kind {kind} (len, tag) = (2, 34)"
            )
        # decodeWord8 rejects 256.
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_shelley(bytes.fromhex("8218221901 00"), era)
        assert _fail_message(ei) == "expected word8"
        assert _decode_shelley(bytes.fromhex("820982098107"), era) == sq.GetCBOR(
            sq.GetCBOR(sq.GetUTxOWhole())
        )
        # The inner query's own failure surfaces unchanged.
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_shelley(bytes.fromhex("82098104"), era)
        assert _fail_message(ei) == "decodeShelleyQuery: invalid (len, tag) = (1, 4)"
    # GetCBOR of a Conway-only query is gated like the query itself.
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_shelley(bytes.fromhex("82098118 20"), CardanoEra.BABBAGE)
    assert _fail_message(ei) == (
        "decodeShelleyQuery: that query is not supported before Conway, (len, tag) = (1, 32)"
    )
    assert _decode_shelley(bytes.fromhex("8209811820"), CardanoEra.CONWAY) == sq.GetCBOR(
        sq.GetRatifyState()
    )


def test_shelley_decoder_token_failures() -> None:
    """``CBOR.decodeListLen`` then ``CBOR.decodeWord8`` (Query.hs:816-817): cborg token errors."""
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_shelley(bytes.fromhex("9f00ff"), CardanoEra.CONWAY)  # indefinite list
    assert _fail_message(ei) == "expected list len"
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_shelley(bytes.fromhex("81190100"), CardanoEra.CONWAY)  # tag 256
    assert _fail_message(ei) == "expected word8"
    # Non-canonical tag encodings are accepted, as cborg's decodeWord8 does.
    assert _decode_shelley(bytes.fromhex("811800"), CardanoEra.CONWAY) == sq.GetLedgerTip()


# ---------------------------------------------------------------------------
# Hard-fork layer
# ---------------------------------------------------------------------------


def test_hard_fork_query_negative_cases() -> None:
    """SerialiseNodeToClient.hs:456-488, Ledger/Query.hs:564-569, SingleEraBlock.hs:179-183."""
    cases = {
        # (size, tag) not in {(2,0), (3,1), (2,2)}: show (size, tag) has no space.
        "8201": "HardForkQuery: invalid size and tag(2,1)",
        "830081": "HardForkQuery: invalid size and tag(3,0)",
        "8103": "HardForkQuery: invalid size and tag(1,3)",
        "8300": "HardForkQuery: invalid size and tag(3,0)",
        "8401": "HardForkQuery: invalid size and tag(4,1)",
        # QueryAnytime: an unknown tag, then an EraIndex beyond the eras.
        "8301810100": "QueryAnytime: invalid tag 1",
        "8301810008": "EraIndex: invalid index 8",
        # QueryHardFork: an unknown tag.
        "82028102": "QueryHardFork: invalid tag 2",
        # NS: index beyond the eras (decodeNS, AcrossEras.hs:140-158).
        "8200820881 00": "decodeNS: invalid index 8",
    }
    for hexs, message in cases.items():
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_hfc(bytes.fromhex(hexs))
        assert _fail_message(ei) == message, hexs
    # enforceSize "QueryAnytime" 1 / "QueryHardFork" 1 / "decodeNS" 2.
    for hexs, label in (
        ("830182000000", "QueryAnytime"),
        ("8202820000", "QueryHardFork"),
        ("8200830100810000", "decodeNS"),
    ):
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_hfc(bytes.fromhex(hexs))
        assert label in _fail_message(ei), hexs
    # Index 7 of an EraIndex is a valid Dijkstra position: QueryAnytime decodes.
    assert _decode_hfc(bytes.fromhex("8301810007")) == q.QueryAnytime(q.GetEraStart(), 7)
    assert _decode_hfc(bytes.fromhex("82028101")) == q.QueryHardFork(q.GetCurrentEra())


def test_hard_fork_disabled_version_branches() -> None:
    """``HardForkNodeToClientDisabled``: only era 0 (SerialiseNodeToClient.hs:423-433, 456-459)."""
    disabled = HardForkNodeToClientDisabled(ByronNodeToClientVersion.ByronNodeToClientVersion1)
    with pytest.raises(hfc.HardForkEncoderQueryHfcDisabled):
        hfc.encode_hard_fork_block_query(q.QueryAnytime(q.GetEraStart(), 0), disabled)
    with pytest.raises(hfc.HardForkEncoderQueryHfcDisabled):
        hfc.encode_hard_fork_block_query(q.QueryHardFork(q.GetInterpreter()), disabled)
    with pytest.raises(hfc.HardForkEncoderFutureEra) as ei:
        hfc.encode_hard_fork_block_query(q.QueryIfCurrent(1, sq.GetEpochNo()), disabled)
    assert ei.value.era_name == "Shelley"
    # Decoding with the HFC disabled is Byron's decoder on the bare bytes.
    with pytest.raises(ByronBlockNotSupported):
        _decode_hfc(bytes.fromhex("00"), disabled)
    # Era 0 with the HFC disabled is Byron's own encoding and version check (DEFER-LOW).
    with pytest.raises(ByronBlockNotSupported):
        hfc.encode_hard_fork_block_query(q.QueryIfCurrent(0, sq.GetEpochNo()), disabled)
    with pytest.raises(ByronBlockNotSupported):
        hfc.block_query_is_supported_on_version(q.QueryIfCurrent(0, sq.GetEpochNo()), disabled)


def test_dijkstra_and_byron_era_queries_stop_on_every_path() -> None:
    """Era 7 (Dijkstra) and era 0 (Byron) stop in the encoder and the version check too."""
    for era_index, error in ((7, UnsupportedEra), (0, ByronBlockNotSupported)):
        query = q.QueryIfCurrent(era_index, sq.GetLedgerTip())
        with pytest.raises(error):
            hfc.encode_hard_fork_block_query(query, V19)
        with pytest.raises(error):
            hfc.block_query_is_supported_on_version(query, V19)
    # QueryAnytime of era 7 carries no Dijkstra data: it encodes as Haskell does.
    assert hfc.encode_hard_fork_block_query(q.QueryAnytime(q.GetEraStart(), 7), V19) == (
        bytes.fromhex("8301810007")
    )


def test_disabled_era_in_an_enabled_version() -> None:
    """``EraNodeToClientDisabled``: encoding throws, decoding fails (SerialiseNodeToClient.hs:254-256, 287-291)."""
    eras = list(V19.era_versions)
    eras[CardanoEra.CONWAY] = EraNodeToClientDisabled()
    version = HardForkNodeToClientEnabled(V19.hfc_version, tuple(eras))
    with pytest.raises(hfc.HardForkEncoderDisabledEra) as ei:
        hfc.encode_hard_fork_block_query(q.QueryIfCurrent(6, sq.GetEpochNo()), version)
    assert ei.value.era_name == "Conway"
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_hfc(bytes.fromhex("820082068101"), version)
    assert (
        _fail_message(ei)
        == 'HardForkEncoderDisabledEra (SingleEraInfo {singleEraName = "Conway"})'
    )
    # The other eras still decode.
    assert _decode_hfc(bytes.fromhex("820082058101"), version) == q.QueryIfCurrent(
        5, sq.GetEpochNo()
    )


# ---------------------------------------------------------------------------
# Top-level Query
# ---------------------------------------------------------------------------


def test_top_level_query_codec() -> None:
    """``queryEncodeNodeToClient``/``queryDecodeNodeToClient`` (Ledger/Query.hs:408-499)."""
    hard_fork = q.BlockQuery(q.QueryHardFork(q.GetInterpreter()))
    cases = [
        (hard_fork, "820082028100"),  # [0, <block query>] around Query_HardFork
        (q.BlockQuery(q.QueryIfCurrent(6, sq.GetEpochNo())), "8200820082068101"),
        (q.GetSystemStart(), "8101"),
        (q.GetChainBlockNo(), "8102"),
        (q.GetChainPoint(), "8103"),
        (q.DebugLedgerConfig(), "8104"),
    ]
    for value, hexs in cases:
        data = bytes.fromhex(hexs)
        assert q.query_encode_node_to_client(value, QV3, V19) == data
        assert _decode_query(data) == value
    for hexs, size_tag in (
        ("8105", "(1,5)"),
        ("8201", "(2,1)"),
        ("8100", "(1,0)"),
        ("820100", "(2,1)"),
    ):
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_query(bytes.fromhex(hexs))
        assert _fail_message(ei) == f"Query: invalid size and tag{size_tag}"
    # The block query's own failure surfaces unchanged.
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_query(bytes.fromhex("82008200820282182202"))
    assert _fail_message(ei) == "decodeShelleyQuery: invalid peer kind 2 (len, tag) = (2, 34)"


def test_query_version_checks() -> None:
    """``queryIsSupportedOnVersion`` and friends (Query.hs:316-351) over the HFC check (Ledger/Query.hs:250-266)."""
    queries = [
        q.BlockQuery(q.QueryIfCurrent(1, sq.GetLedgerTip())),
        q.BlockQuery(q.QueryIfCurrent(6, sq.GetCBOR(sq.GetGovState()))),
        q.BlockQuery(q.QueryAnytime(q.GetEraStart(), 0)),
        q.BlockQuery(q.QueryHardFork(q.GetCurrentEra())),
        q.GetSystemStart(),
        q.GetChainBlockNo(),
        q.GetChainPoint(),
        q.DebugLedgerConfig(),
    ]
    for query in queries:
        assert q.query_is_supported_on_version(query, QV3, V19)
        assert q.query_is_supported_on_node_to_client_version(
            query, NodeToClientVersion.NodeToClientV_23
        )
        assert q.query_supported_versions(query) == [NodeToClientVersion.NodeToClientV_23]
    assert supported_node_to_client_versions() == {NodeToClientVersion.NodeToClientV_23: V19}
    # HFC disabled: QueryAnytime/QueryHardFork and later eras are unsupported.
    disabled = HardForkNodeToClientDisabled(ByronNodeToClientVersion.ByronNodeToClientVersion1)
    for block_query in (
        q.QueryAnytime(q.GetEraStart(), 0),
        q.QueryHardFork(q.GetInterpreter()),
        q.QueryIfCurrent(1, sq.GetEpochNo()),
    ):
        assert not q.query_is_supported_on_version(q.BlockQuery(block_query), QV3, disabled)
        with pytest.raises(q.QueryEncoderUnsupportedQuery):
            q.query_encode_node_to_client(q.BlockQuery(block_query), QV3, disabled)
    # A disabled era makes its QueryIfCurrent unsupported, the others not.
    eras = list(V19.era_versions)
    eras[CardanoEra.MARY] = EraNodeToClientDisabled()
    partial = HardForkNodeToClientEnabled(V19.hfc_version, tuple(eras))
    assert not q.query_is_supported_on_version(
        q.BlockQuery(q.QueryIfCurrent(3, sq.GetEpochNo())), QV3, partial
    )
    assert q.query_is_supported_on_version(
        q.BlockQuery(q.QueryIfCurrent(4, sq.GetEpochNo())), QV3, partial
    )
    assert q.query_is_supported_on_version(
        q.BlockQuery(q.QueryAnytime(q.GetEraStart(), 3)), QV3, partial
    )


def test_cardano_node_to_client_version_19_matches_haskell() -> None:
    """``CardanoNodeToClientVersion19`` (Cardano/Node.hs:303-316): HFC v3, every era enabled."""
    assert (
        V19.hfc_version is HardForkSpecificNodeToClientVersion.HardForkSpecificNodeToClientVersion3
    )
    assert V19.era_versions == (
        EraNodeToClientEnabled(ByronNodeToClientVersion.ByronNodeToClientVersion1),
        *[EraNodeToClientEnabled(V15)] * 7,
    )
    node_hs = (
        CONSENSUS
        / "ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs"
    ).read_text()
    block = node_hs.split("pattern CardanoNodeToClientVersion19 =", 1)[1].split("Nil", 1)[0]
    assert "HardForkSpecificNodeToClientVersion3" in block
    assert re.findall(r"EraNodeToClientEnabled (\w+)", block) == [
        "ByronNodeToClientVersion1",
        *["ShelleyNodeToClientVersion15"] * 7,
    ]
