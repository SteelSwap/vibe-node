"""LocalStateQuery ``Query`` codecs against the Haskell node (m7.8.6a, m7.8.6b, m7.8.6c).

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
  ouroboros-consensus-cardano Shelley/Ledger/Query.hs:721-889), including the
  ledger-typed arguments of part b (m7.8.6b): the ``fromCBOR`` sets, maybes and
  ``Either`` of cardano-binary and the ``LC.fromEraCBOR @era`` sets of
  cardano-ledger-binary; and the governance-typed arguments of part c
  (m7.8.6c): ``DRep``, ``GovActionId`` and ``MemberStatus`` sets and the
  governance-role credential sets.

Positive evidence is the vendored ``Query_*`` goldens, written by
``goldenTest_SerialiseNodeToClient`` (Test/Util/Serialisation/Golden.hs:384,
``testQuery "Query" exampleQuery``): each file is ``encodeNodeToClient`` of a
``SomeBlockQuery`` at ``CardanoNodeToClientVersion19`` (or
``ShelleyNodeToClientVersion15``), i.e. the block query *without* the
top-level ``[0, ...]`` wrapper. The values each file must decode to come from
the example tables (Shelley/Examples.hs:125-136, Cardano/Examples.hs:417-421,
456-475). The negative cases are the exact ``fail`` texts and the branch
order of the Haskell decoders; the per-constructor tags, lengths, footprints
and Conway gating are read from the vendored Haskell source itself. The
argument vectors without a golden are written from the Haskell instances
cited on each case (cardano-base c42ce806 ``cardano-binary``,
cardano-ledger 8af7a3a9 ``cardano-ledger-binary``).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import (
    DecoderErrorCanonicityViolation,
    DecoderErrorDeserialiseFailure,
    DecoderErrorUnknownTag,
    fixed_size_failure,
)
from vibe.cardano.binary.encoder import Encoder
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
from vibe.cardano.core_types import Credential, KeyHash, ScriptHash, TxId, TxIn
from vibe.cardano.ledger.api.state_query import MemberStatus
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import (
    credential_hash,
    is_key_hash_obj,
    key_hash_obj,
    script_hash_obj,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import GovActionId
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)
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


def _mk_dummy_hash28(n: int) -> bytes:
    """``mkDummyHash @ADDRHASH n``: Blake2b-224 of ``encCBOR n`` at ``shelleyProtVer``.

    vendor/cardano-ledger/libs/cardano-ledger-binary/testlib/Test/Cardano/Ledger/Binary/Random.hs:49-50;
    ``mkKeyHash``/``mkScriptHash`` wrap it (Shelley/Examples.hs:570-574).
    """
    e = Encoder(2)
    e.encode_int(n)
    return hashlib.blake2b(e.result(), digest_size=28).digest()


H1 = _mk_dummy_hash28(1)
H2 = _mk_dummy_hash28(2)
H3 = _mk_dummy_hash28(3)

# ``leRewardsCredentials`` (cardano-ledger Shelley/Examples.hs:189-194, the same
# set in Alonzo/Examples.hs:144-149), the argument of every era's example.
REWARDS_CREDENTIALS = frozenset({Coin(100), script_hash_obj(H1), key_hash_obj(H2)})

# Shelley/Examples.hs:125-136.
SHELLEY_EXAMPLES: dict[str, sq.ShelleyBlockQuery] = {
    "GetLedgerTip": sq.GetLedgerTip(),
    "GetEpochNo": sq.GetEpochNo(),
    "GetNonMyopicMemberRewards": sq.GetNonMyopicMemberRewards(REWARDS_CREDENTIALS),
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
    assert sq.encode_shelley_query_node_to_client(decoded, V15, era=CardanoEra.SHELLEY) == data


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

ARGUMENT_CLASSES = {
    cls.__name__: cls
    for cls in (
        sq.GetNonMyopicMemberRewards,
        sq.GetUTxOByAddress,
        sq.GetFilteredDelegationsAndRewardAccounts,
        sq.GetUTxOByTxIn,
        sq.GetStakePoolParams,
        sq.GetPoolState,
        sq.GetStakeSnapshots,
        sq.GetStakeDelegDeposits,
        sq.GetFilteredVoteDelegatees,
        sq.GetSPOStakeDistr,
        sq.QueryStakePoolDefaultVote,
        sq.GetPoolDistr2,
    )
}
"""The constructors with an M7.1.4-typed argument (part b: tags 2, 6, 10, 15, 17, 19, 20, 22, 28, 30, 35, 36)."""

GOV_ARGUMENT_CLASSES = {
    cls.__name__: cls
    for cls in (
        sq.GetDRepState,
        sq.GetDRepStakeDistr,
        sq.GetCommitteeMembersState,
        sq.GetProposals,
        sq.GetDRepDelegations,
    )
}
"""The constructors with a governance-typed argument (part c: tags 25, 26, 27, 31, 39)."""

ARGUMENT_CLASSES |= GOV_ARGUMENT_CLASSES


def test_argument_free_constructors_encode_as_haskell() -> None:
    table = _encode_table()
    assert len(table) == 37  # tags 0-39 minus the unused 4, 5 and 21
    for name, cls in IMPLEMENTED.items():
        length, tag = table[name]
        assert length == 1, name
        assert sq.encode_shelley_query_node_to_client(
            cls(), V15, era=CardanoEra.SHELLEY
        ) == b"\x81" + _tag_bytes(tag), name
    # The argument-free tags of the Haskell table are exactly the implemented set.
    assert {n for n, (length, _) in table.items() if length == 1} == set(IMPLEMENTED)
    # GetCBOR and GetLedgerPeerSnapshot: [2, 9, inner] and [2, 34, kind].
    assert table["GetCBOR"] == (2, 9) and table["GetLedgerPeerSnapshot"] == (2, 34)
    inner = sq.GetCBOR(sq.GetCBOR(sq.GetUTxOWhole()))
    assert sq.encode_shelley_query_node_to_client(
        inner, V15, era=CardanoEra.SHELLEY
    ) == bytes.fromhex("820982098107")
    for kind, tag in (
        (sq.LedgerPeersKind.AllLedgerPeers, 0),
        (sq.LedgerPeersKind.BigLedgerPeers, 1),
    ):
        got = sq.encode_shelley_query_node_to_client(
            sq.GetLedgerPeerSnapshot(kind), V15, era=CardanoEra.SHELLEY
        )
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
    The argument-free cases decode to their constructor. The part-b cases
    and part-c cases reach their argument decoder past the gate, so a ``0``
    argument fails in that decoder (``decodeTag``/``decodeListLen``/
    ``decodeBytes`` of a ``Word``).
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
            assert name in ARGUMENT_CLASSES, name
            with pytest.raises(DecoderErrorDeserialiseFailure):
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
# Part b (m7.8.6b): the M7.1.4-typed arguments (Query.hs:841-888)
# ---------------------------------------------------------------------------

SET = "d90102"  # cardano-binary setTag 258 (FromCBOR.hs:536-553, ToCBOR.hs:794-808)


def _hash(h: bytes) -> str:
    """``encodeBytes`` of a 28-byte hash (``ToCBOR``/``EncCBOR (Hash h a)``)."""
    return "581c" + h.hex()


def _cred(c: Credential) -> str:
    """``EncCBOR (Credential kr)``: ``[0, keyhash]`` / ``[1, scripthash]`` (Credential.hs:322-325)."""
    if is_key_hash_obj(c):
        return "8200" + _hash(credential_hash(c))
    return "8201" + _hash(credential_hash(c))


SC1 = script_hash_obj(H1)
KC2 = key_hash_obj(H2)
KC3 = key_hash_obj(H3)
# Haskell's derived Ord: every ScriptHashObj first (Credential.hs:98-100), then
# the hash bytes. H2 < H3 < H1 as bytes, so the credential order SC1 < KC2 <
# KC3 is not the byte order of the encodings (8200... sorts before 8201...).
assert H2 < H3 < H1

PRE_CONWAY = [e for e in SHELLEY_ERAS if e < CardanoEra.CONWAY]


def _check(
    era: CardanoEra, hexs: str, value: sq.ShelleyBlockQuery, canonical: str | None = None
) -> None:
    """``hexs`` decodes to ``value`` in ``era``; ``value`` encodes to ``canonical`` (default ``hexs``)."""
    data = bytes.fromhex(hexs.replace(" ", ""))
    assert _decode_shelley(data, era) == value, (era.name, hexs)
    want = bytes.fromhex((canonical if canonical is not None else hexs).replace(" ", ""))
    assert sq.encode_shelley_query_node_to_client(value, V15, era=era) == want, (era.name, hexs)


def test_non_myopic_member_rewards_value_and_order() -> None:
    """``FromCBOR``/``ToCBOR`` of ``Set (Either Coin Credential)`` (cardano-binary FromCBOR.hs:418-429, 551-578).

    The set is tag 258 and a definite array in strictly ascending ``Ord``:
    every ``Left`` before every ``Right``, coins by amount, credentials by
    their derived ``Ord``. ``Left`` is ``[0, coin]`` with ``Coin``'s
    ``fromCBOR = decodeWord64`` (Coin.hs:108-109); ``Right`` is ``[1, cred]``
    with ``fromCBOR = toPlainDecoder Nothing shelleyProtVer decCBOR``
    (Credential.hs:349-351).
    """
    golden = "8202 " + SET + "83 8200 1864 8201" + _cred(SC1) + "8201" + _cred(KC2)
    for era in SHELLEY_ERAS:
        _check(era, golden, sq.GetNonMyopicMemberRewards(REWARDS_CREDENTIALS))
        _check(era, "8202 " + SET + "80", sq.GetNonMyopicMemberRewards(frozenset()))
        _check(
            era,
            "8202 " + SET + "82 8200 05 8200 1864",
            sq.GetNonMyopicMemberRewards(frozenset({Coin(5), Coin(100)})),
        )
    # The order is checked on decoding: Right before Left, a larger coin first,
    # a KeyHashObj before a ScriptHashObj (byte order) and duplicates all fail.
    for body in (
        "82 8201" + _cred(KC2) + "8200 1864",
        "82 8200 1864 8200 05",
        "82 8201" + _cred(KC2) + "8201" + _cred(SC1),
        "82 8200 05 8200 05",
    ):
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_shelley(
                bytes.fromhex(("8202" + SET + body).replace(" ", "")), CardanoEra.CONWAY
            )
        assert isinstance(ei.value.__cause__, DecoderErrorCanonicityViolation), body
        assert _fail_message(ei) == "Canonicity violation while decoding Set", body


#: ``Buildable`` of ``DecoderErrorCanonicityViolation "Set"`` (cardano-binary FromCBOR.hs:133-134).
_SET_ORDER = "Canonicity violation while decoding Set"


def test_from_cbor_set_rejections() -> None:
    """cardano-binary ``decodeSetSkel`` (FromCBOR.hs:551-578): tag 258 required, definite, ascending."""
    cases = {
        # No tag: decodeTag of an array fails (cborg).
        "8211 81" + _hash(H1): (None, "expected tag"),
        # Another tag: DecoderErrorUnknownTag "Set" 259.
        "8211 d90103 81" + _hash(H1): (
            DecoderErrorUnknownTag,
            "Found unknown tag 259 while decoding Set",
        ),
        # An indefinite array: cborg's decodeListLen accepts only a definite one.
        "8211 " + SET + "9f" + _hash(H1) + "ff": (None, "expected list len"),
        # Not strictly ascending (H1 > H2), and a duplicate: CanonicityViolation "Set".
        "8211 " + SET + "82" + _hash(H1) + _hash(H2): (
            DecoderErrorCanonicityViolation,
            _SET_ORDER,
        ),
        "8211 " + SET + "82" + _hash(H1) + _hash(H1): (
            DecoderErrorCanonicityViolation,
            _SET_ORDER,
        ),
        # A 27-byte key hash: packByteString (PackedBytes/Internal.hs:391-405).
        "8211 " + SET + "81 581b" + H1[:27].hex(): (None, fixed_size_failure(28, 27)),
    }
    for hexs, (cause, message) in cases.items():
        for era in (CardanoEra.SHELLEY, CardanoEra.CONWAY):
            with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
                _decode_shelley(bytes.fromhex(hexs.replace(" ", "")), era)
            assert _fail_message(ei) == message, hexs
            if cause is not None:
                assert isinstance(ei.value.__cause__, cause), hexs


def test_pool_id_set_arguments() -> None:
    """``(2, 17)`` ``Set (KeyHash StakePool)`` and ``(2, 19)``/``(2, 20)``/``(2, 36)`` ``Maybe`` of it, all ``fromCBOR``.

    Query.hs:856, 858, 859, 886; ``ToCBOR (Maybe a) = encodeMaybe``: ``[]`` or
    ``[x]`` (ToCBOR.hs:700-701, 734-737); ``decodeMaybe`` (FromCBOR.hs:438-453).
    """
    pools = frozenset({H1, H2, H3})
    ascending = SET + "83" + _hash(H2) + _hash(H3) + _hash(H1)
    for era in SHELLEY_ERAS:
        _check(era, "8211 " + ascending, sq.GetStakePoolParams(pools))
        _check(era, "8211 " + SET + "80", sq.GetStakePoolParams(frozenset()))
        for prefix, cls in (
            ("8213", sq.GetPoolState),
            ("8214", sq.GetStakeSnapshots),
            ("821824", sq.GetPoolDistr2),
        ):
            _check(era, prefix + "80", cls(None))
            _check(era, prefix + "81" + ascending, cls(pools))
            _check(era, prefix + "81" + SET + "80", cls(frozenset()))
            # decodeMaybe: a list of any other length is DecoderErrorUnknownTag "Maybe" n.
            with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
                _decode_shelley(bytes.fromhex(prefix + "82" + SET + "80" + SET + "80"), era)
            assert isinstance(ei.value.__cause__, DecoderErrorUnknownTag)
            assert _fail_message(ei) == "Found unknown tag 2 while decoding Maybe"
            # D.decodeListLen: definite only.
            with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
                _decode_shelley(bytes.fromhex(prefix + "9fff"), era)
            assert _fail_message(ei) == "expected list len"
    # More than 23 pools: cardano-binary's set is always a definite array
    # (encodeContainerSkel encodeListLen, ToCBOR.hs:779-792).
    many = frozenset(_mk_dummy_hash28(i) for i in range(30))
    body = "".join(_hash(h) for h in sorted(many))
    _check(CardanoEra.CONWAY, "8211 " + SET + "981e" + body, sq.GetStakePoolParams(many))


def test_stake_deleg_deposits_from_cbor_credentials() -> None:
    """``(2, 22)`` ``Set (Credential Staking)`` through ``fromCBOR`` (Query.hs:860), every era."""
    value = sq.GetStakeDelegDeposits(frozenset({SC1, KC2, KC3}))
    hexs = "8216 " + SET + "83" + _cred(SC1) + _cred(KC2) + _cred(KC3)
    for era in SHELLEY_ERAS:
        _check(era, hexs, value)
    # KC2 before SC1 is the byte order of the encodings, not Haskell's Ord.
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode_shelley(
            bytes.fromhex("8216" + SET + "82" + _cred(KC2) + _cred(SC1)), CardanoEra.CONWAY
        )
    # Credential: tag 2 is not a constructor; [0, h, x] is the wrong arity.
    for bad in ("8202" + _hash(H1), "8300" + _hash(H1) + "00"):
        with pytest.raises(DecoderErrorDeserialiseFailure):
            _decode_shelley(bytes.fromhex("8216" + SET + "81" + bad), CardanoEra.CONWAY)


def test_either_rejections() -> None:
    """``FromCBOR (Either a b)``: ``decodeListLenOf 2``, ``decodeWord`` 0/1 (FromCBOR.hs:418-429)."""
    cases = {
        "81 8202 00": "Found unknown tag 2 while decoding Either",  # DecoderErrorUnknownTag "Either" 2
        "81 830000 00": "expected list of length 2",  # decodeListLenOf 2
        "81 8200 20": None,  # Coin: decodeWord64 of -1
        "81 8200 c249010000000000000000": None,  # Coin: 2^64 is no Word64
    }
    for body, message in cases.items():
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_shelley(bytes.fromhex(("8202" + SET + body).replace(" ", "")), CardanoEra.MARY)
        if message is not None:
            assert _fail_message(ei) == message, body


def test_filtered_delegations_use_the_era_set_rules() -> None:
    """``(2, 10)`` ``LC.fromEraCBOR @era`` / ``LC.toEraCBOR @era`` (Query.hs:847, 742-743).

    At ``eraProtVerLow`` (Shelley 2 .. Babbage 7) ``decodeSet`` is
    ``Set.fromList <$> decodeCollection``: no tag 258, definite or indefinite,
    any order, duplicates collapse; from 9 (Conway) the tag is allowed,
    duplicates fail (Decoder.hs:942-965, 1057-1077). ``encodeSet`` writes the
    tag from 9 and an indefinite array past 23 elements (Encoder.hs:479-491).
    """
    value = sq.GetFilteredDelegationsAndRewardAccounts(frozenset({SC1, KC2, KC3}))
    elems = _cred(SC1) + _cred(KC2) + _cred(KC3)
    for era in PRE_CONWAY:
        _check(era, "820a 83" + elems, value)
        _check(
            era, "820a 9f" + _cred(KC3) + _cred(SC1) + _cred(KC2) + "ff", value, "820a 83" + elems
        )
        _check(
            era,
            "820a 82" + _cred(KC2) + _cred(KC2),
            sq.GetFilteredDelegationsAndRewardAccounts(frozenset({KC2})),
            "820a 81" + _cred(KC2),
        )
        with pytest.raises(DecoderErrorDeserialiseFailure):
            _decode_shelley(bytes.fromhex("820a" + SET + "83" + elems), era)
    conway = CardanoEra.CONWAY
    _check(conway, "820a " + SET + "83" + elems, value)
    _check(conway, "820a 83" + elems, value, "820a " + SET + "83" + elems)
    _check(
        conway,
        "820a " + SET + "9f" + _cred(KC2) + _cred(SC1) + _cred(KC3) + "ff",
        value,
        "820a " + SET + "83" + elems,
    )
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_shelley(bytes.fromhex("820a" + SET + "82" + _cred(KC2) + _cred(KC2)), conway)
    assert _fail_message(ei) == (
        "Final number of elements: 1 does not match the total count that was decoded: 2"
    )
    # Past 23 elements the era encoding is indefinite (variableListLenEncoding).
    many = [key_hash_obj(_mk_dummy_hash28(i)) for i in range(24)]
    body = "".join(_cred(c) for c in sorted(many, key=credential_hash))
    big = sq.GetFilteredDelegationsAndRewardAccounts(frozenset(many))
    _check(conway, "820a " + SET + "9f" + body + "ff", big)
    _check(CardanoEra.ALONZO, "820a 9f" + body + "ff", big)


def test_conway_only_arguments() -> None:
    """``(2, 28)``, ``(2, 30)``, ``(2, 35)``: ``requireCG`` then ``LC.fromEraCBOR @era`` (Query.hs:868-869, 871, 884)."""
    conway = CardanoEra.CONWAY
    cases = [
        (
            "82181c " + SET + "82" + _cred(SC1) + _cred(KC2),
            sq.GetFilteredVoteDelegatees(frozenset({SC1, KC2})),
            (2, 28),
        ),
        (
            "82181e " + SET + "82" + _hash(H2) + _hash(H1),
            sq.GetSPOStakeDistr(frozenset({H1, H2})),
            (2, 30),
        ),
        ("821823" + _hash(H1), sq.QueryStakePoolDefaultVote(H1), (2, 35)),
    ]
    for hexs, value, (length, tag) in cases:
        _check(conway, hexs, value)
        # The gate fails before a well-formed argument is read.
        for era in PRE_CONWAY:
            with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
                _decode_shelley(bytes.fromhex(hexs.replace(" ", "")), era)
            assert _fail_message(ei) == (
                "decodeShelleyQuery: that query is not supported before Conway, "
                f"(len, tag) = ({length}, {tag})"
            )
    # decCBOR (KeyHash r): exactly 28 bytes (DecCBOR.hs:555-561).
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode_shelley(bytes.fromhex("821823581d" + (H1 + b"\x00").hex()), conway)
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_shelley(bytes.fromhex("82181e" + SET + "82" + _hash(H1) + _hash(H1)), conway)
    assert _fail_message(ei).startswith("Final number of elements: 1")


def test_get_cbor_wraps_an_argument_query() -> None:
    """``GetCBOR`` of a query with an argument (Query.hs:846, 738-739)."""
    inner = sq.GetStakePoolParams(frozenset({H1}))
    _check(CardanoEra.SHELLEY, "8209 8211 " + SET + "81" + _hash(H1), sq.GetCBOR(inner))
    assert inner.footprint is q.QueryFootprint.QFNoTables


def test_utxo_by_tx_in_encodes_with_the_era_set_rules() -> None:
    """``(2, 15)`` ``LC.toEraCBOR @era txins``; ``EncCBOR TxIn = [txid, ix]`` (Query.hs:752-753; TxIn.hs:124-128)."""
    t = bytes(range(32))
    value = sq.GetUTxOByTxIn(frozenset({TxIn(TxId(t), 1), TxIn(TxId(t), 0)}))
    elems = "825820" + t.hex() + "00" + "825820" + t.hex() + "01"
    assert sq.encode_shelley_query_node_to_client(
        value, V15, era=CardanoEra.BABBAGE
    ) == bytes.fromhex("820f82" + elems)
    assert sq.encode_shelley_query_node_to_client(
        value, V15, era=CardanoEra.CONWAY
    ) == bytes.fromhex("820f" + SET + "82" + elems)
    assert value.footprint is q.QueryFootprint.QFLookupTables


def test_utxo_by_tx_in_decodes() -> None:
    """``(2, 15)`` ``LC.fromEraCBOR @era`` of ``Set TxIn`` (Query.hs:852); ``DecCBOR TxIn`` is m7.1.4's (TxIn.hs:130-136)."""
    t = bytes(range(32))
    value = sq.GetUTxOByTxIn(frozenset({TxIn(TxId(t), 0)}))
    _check(CardanoEra.CONWAY, "820f " + SET + "81 825820" + t.hex() + "00", value)
    _check(CardanoEra.SHELLEY, "820f 81 825820" + t.hex() + "00", value)


def test_utxo_by_address() -> None:
    """``(2, 6)`` ``LC.fromEraCBOR @era`` of ``Set Addr`` (Query.hs:843, 734-735).

    ``EncCBOR Addr`` is the bytes of ``putAddr`` (Address.hs:375-381); an
    enterprise key address on the testnet is header ``0x60`` and the payment
    key hash (Address.hs:278-304). The address codecs are m7.1.4's.
    """
    from vibe.cardano.ledger.core.address import ShelleyAddr
    from vibe.cardano.ledger.core.credential import StakeRefNull

    addr = ShelleyAddr(0, key_hash_obj(H1), StakeRefNull())
    value = sq.GetUTxOByAddress(frozenset({addr}))
    _check(CardanoEra.CONWAY, "8206 " + SET + "81 581d60" + H1.hex(), value)
    assert value.footprint is q.QueryFootprint.QFTraverseTables


def test_argument_constructors_match_haskell() -> None:
    """Tags, lengths and footprints of the part-b and part-c constructors (Query.hs:123-330, 725-808).

    ``GetCommitteeMembersState`` is the one ``encodeListLen 4`` (Query.hs:774-779);
    every other argument constructor is ``encodeListLen 2``. Every constructor is
    ``const True`` in ``blockQueryIsSupportedOnVersion`` (Query.hs:476-513).
    """
    table = _encode_table()
    fps = _footprints()
    for name, cls in ARGUMENT_CLASSES.items():
        assert table[name][0] == (4 if name == "GetCommitteeMembersState" else 2), name
        assert cls.footprint.name == fps[name], name
    assert {n for n, (length, _) in table.items() if length > 1} == set(ARGUMENT_CLASSES) | {
        "GetCBOR",
        "GetLedgerPeerSnapshot",
    }
    probes = {
        "GetNonMyopicMemberRewards": sq.GetNonMyopicMemberRewards(frozenset()),
        "GetFilteredDelegationsAndRewardAccounts": sq.GetFilteredDelegationsAndRewardAccounts(
            frozenset()
        ),
        "GetUTxOByTxIn": sq.GetUTxOByTxIn(frozenset()),
        "GetStakePoolParams": sq.GetStakePoolParams(frozenset()),
        "GetPoolState": sq.GetPoolState(None),
        "GetStakeSnapshots": sq.GetStakeSnapshots(None),
        "GetStakeDelegDeposits": sq.GetStakeDelegDeposits(frozenset()),
        "GetFilteredVoteDelegatees": sq.GetFilteredVoteDelegatees(frozenset()),
        "GetSPOStakeDistr": sq.GetSPOStakeDistr(frozenset()),
        "QueryStakePoolDefaultVote": sq.QueryStakePoolDefaultVote(H1),
        "GetPoolDistr2": sq.GetPoolDistr2(None),
        "GetDRepState": sq.GetDRepState(frozenset()),
        "GetDRepStakeDistr": sq.GetDRepStakeDistr(frozenset()),
        "GetCommitteeMembersState": sq.GetCommitteeMembersState(
            frozenset(), frozenset(), frozenset()
        ),
        "GetProposals": sq.GetProposals(frozenset()),
        "GetDRepDelegations": sq.GetDRepDelegations(frozenset()),
    }
    assert set(probes) == set(ARGUMENT_CLASSES) - {"GetUTxOByAddress"}
    for name, value in probes.items():
        length, tag = table[name]
        got = sq.encode_shelley_query_node_to_client(value, V15, era=CardanoEra.CONWAY)
        assert got[:1] == bytes([0x80 + length]), name
        assert got[1 : 1 + len(_tag_bytes(tag))] == _tag_bytes(tag), name
        assert sq.block_query_is_supported_on_version(value, V15)
        assert sq.block_query_is_supported_on_version(sq.GetCBOR(value), V15)


# ---------------------------------------------------------------------------
# Part c (m7.8.6c): the governance-typed arguments (Query.hs:861-872, 888)
# ---------------------------------------------------------------------------

DK2 = DRepKeyHash(KeyHash(H2))
DS1 = DRepScriptHash(ScriptHash(H1))
ABSTAIN = DRepAlwaysAbstain()
NO_CONFIDENCE = DRepAlwaysNoConfidence()
ALL_DREPS = frozenset({DK2, DS1, ABSTAIN, NO_CONFIDENCE})


def _drep(x: object) -> str:
    """``EncCBOR DRep``: ``Sum`` tags 0-3, ``[0, kh]`` / ``[1, sh]`` / ``[2]`` / ``[3]`` (DRep.hs:74-88)."""
    if isinstance(x, DRepKeyHash):
        return "8200" + _hash(x.key_hash)
    if isinstance(x, DRepScriptHash):
        return "8201" + _hash(x.script_hash)
    return "8102" if isinstance(x, DRepAlwaysAbstain) else "8103"


# The derived ``Ord DRep`` is the constructor order, then the hash (DRep.hs:67-72):
# DRepKeyHash < DRepScriptHash < DRepAlwaysAbstain < DRepAlwaysNoConfidence.
DREPS_ASCENDING = _drep(DK2) + _drep(DS1) + _drep(ABSTAIN) + _drep(NO_CONFIDENCE)
DREPS_DESCENDING = _drep(NO_CONFIDENCE) + _drep(ABSTAIN) + _drep(DS1) + _drep(DK2)

T0 = bytes(32)
T1 = bytes(range(32))
GA_T0_5 = GovActionId(TxId(T0), 5)
GA_T1_0 = GovActionId(TxId(T1), 0)
GA_T1_1 = GovActionId(TxId(T1), 1)


def _gaid(g: GovActionId) -> str:
    """``EncCBOR GovActionId``: ``Rec`` of ``[txid, ix]``, the index a ``Word16`` (Procedures.hs:189-194)."""
    return "825820" + bytes(g.tx_id).hex() + _uint(g.gov_action_ix)


def _uint(n: int) -> str:
    """The shortest CBOR unsigned integer (cborg ``encodeWord*``)."""
    e = Encoder(9)
    e.encode_word(n)
    return e.result().hex()


def _bytes(hexs: str) -> bytes:
    return bytes.fromhex(hexs.replace(" ", ""))


def test_drep_state_reads_the_credentials_with_from_cbor() -> None:
    """``(2, 25)``: ``requireCG $ GetDRepState <$> fromCBOR`` (Query.hs:861; encoder Query.hs:770-771).

    The argument is a ``Set (Credential DRepRole)`` through cardano-binary's
    ``FromCBOR (Set a) = decodeSetSkel`` (cardano-binary FromCBOR.hs:546-578): tag
    258 required, a definite array, strictly ascending in the derived ``Ord
    Credential`` (every ``ScriptHashObj`` first, Credential.hs:98-100), each
    credential ``toPlainDecoder Nothing shelleyProtVer decCBOR`` (Credential.hs:349-351).
    The empty set means every DRep (Query.hs:235-238).
    """
    conway = CardanoEra.CONWAY
    _check(
        conway,
        "821819 " + SET + "82" + _cred(SC1) + _cred(KC2),
        sq.GetDRepState(frozenset({SC1, KC2})),
    )
    _check(conway, "821819 " + SET + "80", sq.GetDRepState(frozenset()))
    cases = {
        # No tag 258: decodeSetTag (cborg decodeTag of an array).
        "821819 82" + _cred(SC1) + _cred(KC2): (None, "expected tag"),
        # An indefinite array: cborg's decodeListLen is definite only.
        "821819 " + SET + "9f" + _cred(SC1) + _cred(KC2) + "ff": (None, "expected list len"),
        # Descending in Ord Credential (KC2 before SC1), and a duplicate.
        "821819 " + SET + "82" + _cred(KC2) + _cred(SC1): (
            DecoderErrorCanonicityViolation,
            _SET_ORDER,
        ),
        "821819 " + SET + "82" + _cred(KC2) + _cred(KC2): (
            DecoderErrorCanonicityViolation,
            _SET_ORDER,
        ),
        # Credential tag 2 is no constructor; a 27-byte hash is no KeyHash.
        "821819 " + SET + "81 8202" + _hash(H1): (None, None),
        "821819 " + SET + "81 8200 581b" + H1[:27].hex(): (None, None),
    }
    for hexs, (cause, message) in cases.items():
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_shelley(_bytes(hexs), conway)
        if message is not None:
            assert _fail_message(ei) == message, hexs
        if cause is not None:
            assert isinstance(ei.value.__cause__, cause), hexs


@pytest.mark.parametrize(
    ("prefix", "cls"),
    [("82181a", sq.GetDRepStakeDistr), ("821827", sq.GetDRepDelegations)],
    ids=["GetDRepStakeDistr", "GetDRepDelegations"],
)
def test_drep_sets_use_the_conway_set_rules(prefix: str, cls: type) -> None:
    """``(2, 26)``/``(2, 39)``: ``requireCG $ … <$> LC.fromEraCBOR @era`` (Query.hs:862, 888; encoder Query.hs:772-773, 807-808).

    ``fromEraCBOR`` runs ``decCBOR`` at Conway's ``eraProtVerLow`` 9, so the set
    is ``decodeSetEnforceNoDuplicates``: tag 258 optional, definite or
    indefinite, any order, a duplicate failing with the count text
    (cardano-ledger-binary Decoder.hs:942-965, 1057-1077). Each element is
    ``DecCBOR DRep`` below 12: ``Summands "DRep"`` (DRep.hs:90-110), the list
    length checked against the constructor's arity (``decodeRecordSum``,
    Decoder.hs:660-665) and any tag past 3 ``Invalid``. ``LC.toEraCBOR``
    writes ``encodeSet`` at 9: tag 258, ascending, indefinite past 23 elements
    (Encoder.hs:458-467, 479-491).
    """
    conway = CardanoEra.CONWAY
    value = cls(ALL_DREPS)
    canonical = prefix + SET + "84" + DREPS_ASCENDING
    _check(conway, canonical, value)
    _check(conway, prefix + "84" + DREPS_ASCENDING, value, canonical)
    _check(conway, prefix + SET + "84" + DREPS_DESCENDING, value, canonical)
    _check(conway, prefix + SET + "9f" + DREPS_DESCENDING + "ff", value, canonical)
    _check(conway, prefix + "9f ff", cls(frozenset()), prefix + SET + "80")
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_shelley(_bytes(prefix + SET + "82" + _drep(ABSTAIN) + _drep(ABSTAIN)), conway)
    assert _fail_message(ei) == (
        "Final number of elements: 1 does not match the total count that was decoded: 2"
    )
    # A DRepKeyHash and a DRepScriptHash of the same hash are different DReps.
    same = cls(frozenset({DRepKeyHash(KeyHash(H1)), DS1}))
    _check(conway, prefix + SET + "82 8200" + _hash(H1) + _drep(DS1), same)
    # Bad DReps: AlwaysAbstain with a hash (Sum size 2, arity 1), DRepKeyHash
    # without one (size 1, arity 2), tag 4 (Invalid), a 27-byte hash. Only the
    # rejection is asserted: the texts are the leaf codec's.
    for bad in ("8202" + _hash(H1), "8100", "8104", "8200 581b" + H1[:27].hex()):
        with pytest.raises(DecoderErrorDeserialiseFailure):
            _decode_shelley(_bytes(prefix + SET + "81" + bad), conway)
    # Past 23 DReps the era encoding is indefinite (variableListLenEncoding).
    many = [DRepKeyHash(KeyHash(_mk_dummy_hash28(i))) for i in range(24)]
    body = "".join(_drep(x) for x in sorted(many, key=lambda x: x.key_hash))
    _check(conway, prefix + SET + "9f" + body + "ff", cls(frozenset(many)))
    assert value.footprint is q.QueryFootprint.QFNoTables


def test_committee_members_state_reads_two_codecs() -> None:
    """``(4, 27)``: ``fromCBOR`` cold, ``fromCBOR`` hot, ``LC.fromEraCBOR @era`` statuses (Query.hs:863-867).

    The encoder is ``encodeListLen 4 <> encodeWord8 27 <> toCBOR cold <> toCBOR
    hot <> LC.toEraCBOR @era statuses`` (Query.hs:774-779). The two credential
    sets are cardano-binary's ``decodeSetSkel`` (tag required, definite,
    strictly ascending); the statuses are ``decodeSet`` at 9 (tag optional, any
    order, duplicates fail). ``MemberStatus`` is ``encodeEnum``/
    ``decodeEnumBounded`` over ``Active | Expired | Unrecognized``
    (cardano-ledger-api State/Query/Governance.hs:34-48; Decoder.hs:701-708).
    """
    conway = CardanoEra.CONWAY
    statuses = frozenset(MemberStatus)
    value = sq.GetCommitteeMembersState(frozenset({SC1, KC2}), frozenset({KC3}), statuses)
    cold = SET + "82" + _cred(SC1) + _cred(KC2)
    hot = SET + "81" + _cred(KC3)
    canonical = "84181b " + cold + hot + SET + "83 00 01 02"
    _check(conway, canonical, value)
    _check(
        conway,
        "84181b " + SET + "80" + SET + "80" + SET + "80",
        sq.GetCommitteeMembersState(frozenset(), frozenset(), frozenset()),
    )
    # The statuses are the era codec: untagged, descending and indefinite are accepted.
    _check(conway, "84181b " + cold + hot + "83 02 01 00", value, canonical)
    _check(conway, "84181b " + cold + hot + "9f 02 00 01 ff", value, canonical)
    _check(
        conway,
        "84181b " + cold + hot + "81 01",
        sq.GetCommitteeMembersState(
            frozenset({SC1, KC2}), frozenset({KC3}), frozenset({MemberStatus.EXPIRED})
        ),
        "84181b " + cold + hot + SET + "81 01",
    )
    # The credential sets are cardano-binary's: untagged, descending or indefinite fail.
    for hexs, message in (
        ("84181b 82" + _cred(SC1) + _cred(KC2) + hot + SET + "80", "expected tag"),
        ("84181b " + cold + "81" + _cred(KC3) + SET + "80", "expected tag"),
        ("84181b " + cold + SET + "9f" + _cred(KC3) + "ff" + SET + "80", "expected list len"),
        ("84181b " + SET + "82" + _cred(KC2) + _cred(SC1) + hot + SET + "80", _SET_ORDER),
        # cold is read first: its failure wins over a bad status after it.
        ("84181b 81" + _cred(SC1) + hot + SET + "81 03", "expected tag"),
    ):
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_shelley(_bytes(hexs), conway)
        assert _fail_message(ei) == message, hexs
    # decodeEnumBounded: decodeInt, then the range 0..2, else fail with the TypeRep.
    for status, shown in (("03", "3"), ("20", "-1"), ("1a00010000", "65536")):
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_shelley(_bytes("84181b " + cold + hot + SET + "81" + status), conway)
        assert _fail_message(ei) == f"Failed to decode an Enum: {shown} for TypeRep: MemberStatus"
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_shelley(_bytes("84181b " + cold + hot + SET + "82 00 00"), conway)
    assert _fail_message(ei) == (
        "Final number of elements: 1 does not match the total count that was decoded: 2"
    )
    # Only (4, 27) is a case: (1|2|3|5, 27) fail "invalid" before any argument.
    for length in (1, 2, 3, 5):
        data = bytes([0x80 + length, 0x18, 27]) + bytes.fromhex(SET + "80") * (length - 1)
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_shelley(data, conway)
        assert _fail_message(ei) == f"decodeShelleyQuery: invalid (len, tag) = ({length}, 27)"


def test_proposals_read_gov_action_ids_with_the_era_codec() -> None:
    """``(2, 31)``: ``requireCG $ GetProposals <$> LC.fromEraCBOR @era`` (Query.hs:872; encoder Query.hs:786-787).

    ``DecCBOR GovActionId`` below 12 is ``RecD GovActionId <! From <! From``
    (Procedures.hs:181-188): a definite list of exactly 2 (``decodeRecordNamed
    "RecD"``, Coders.hs:482), a ``TxId`` of a 32-byte ``SafeHash`` and a
    ``GovActionIx`` through ``decodeWord16``. The set is ``decodeSet`` at 9 and
    is encoded ascending in the derived ``Ord GovActionId``: the transaction
    id, then the index (Procedures.hs:174-178).
    """
    conway = CardanoEra.CONWAY
    value = sq.GetProposals(frozenset({GA_T0_5, GA_T1_0, GA_T1_1}))
    canonical = "82181f " + SET + "83" + _gaid(GA_T0_5) + _gaid(GA_T1_0) + _gaid(GA_T1_1)
    _check(conway, canonical, value)
    _check(
        conway, "82181f 83" + _gaid(GA_T1_1) + _gaid(GA_T1_0) + _gaid(GA_T0_5), value, canonical
    )
    _check(conway, "82181f " + SET + "80", sq.GetProposals(frozenset()))
    _check(
        conway,
        "82181f " + SET + "81 825820" + T1.hex() + "19ffff",
        sq.GetProposals(frozenset({GovActionId(TxId(T1), 0xFFFF)})),
    )
    for bad in (
        "825820" + T1.hex() + "1a00010000",  # GovActionIx 65536 is no Word16
        "825820" + T1.hex() + "20",  # nor is -1
        "82581f" + T1[:31].hex() + "00",  # a 31-byte TxId
        "835820" + T1.hex() + "0000",  # RecD of 3
        "815820" + T1.hex(),  # RecD of 1
        "9f5820" + T1.hex() + "00ff",  # RecD: indefinite length ("Excess terms in array")
    ):
        with pytest.raises(DecoderErrorDeserialiseFailure):
            _decode_shelley(_bytes("82181f " + SET + "81" + bad), conway)
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_shelley(_bytes("82181f " + SET + "82" + _gaid(GA_T1_0) + _gaid(GA_T1_0)), conway)
    assert _fail_message(ei) == (
        "Final number of elements: 1 does not match the total count that was decoded: 2"
    )


GOV_VECTORS = [
    ("821819 " + SET + "82" + _cred(SC1) + _cred(KC2), (2, 25)),
    ("82181a " + SET + "84" + DREPS_ASCENDING, (2, 26)),
    (
        "84181b " + SET + "81" + _cred(SC1) + SET + "81" + _cred(KC3) + SET + "83 00 01 02",
        (4, 27),
    ),
    ("82181f " + SET + "82" + _gaid(GA_T1_0) + _gaid(GA_T1_1), (2, 31)),
    ("821827 " + SET + "84" + DREPS_ASCENDING, (2, 39)),
]


@pytest.mark.parametrize("era", PRE_CONWAY, ids=[e.name for e in PRE_CONWAY])
def test_governance_queries_are_gated_before_the_argument(era: CardanoEra) -> None:
    """``requireCG`` (Query.hs:830-836) fails each well-formed part-c query before Conway.

    The gate runs before any argument byte is read, so the text names the
    ``(len, tag)`` and not the argument.
    """
    for hexs, (length, tag) in GOV_VECTORS:
        assert (
            _decode_shelley(_bytes(hexs), CardanoEra.CONWAY).footprint
            is q.QueryFootprint.QFNoTables
        )
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_shelley(_bytes(hexs), era)
        assert _fail_message(ei) == (
            "decodeShelleyQuery: that query is not supported before Conway, "
            f"(len, tag) = ({length}, {tag})"
        )


def test_governance_queries_through_the_hard_fork_envelope() -> None:
    """``QueryIfCurrent`` of Conway (era 6) and ``GetCBOR`` around a part-c query.

    ``[0, [era, query]]`` (SerialiseNodeToClient.hs:394-488; the same NS layout
    as the ``Query_Conway_GetEpochNo`` golden, ``820082068101``), and
    ``GetCBOR q`` = ``[9, q]`` (Query.hs:740-741, 846).
    """
    tag25 = "821819 " + SET + "82" + _cred(SC1) + _cred(KC2)
    data = _bytes("8200 8206 " + tag25)
    decoded = _decode_hfc(data)
    assert decoded == q.QueryIfCurrent(6, sq.GetDRepState(frozenset({SC1, KC2})))
    assert hfc.encode_hard_fork_block_query(decoded, V19) == data
    # Babbage (era 5) is gated inside the envelope.
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_hfc(_bytes("8200 8205 " + tag25))
    assert _fail_message(ei) == (
        "decodeShelleyQuery: that query is not supported before Conway, (len, tag) = (2, 25)"
    )
    tag31 = "82181f " + SET + "82" + _gaid(GA_T1_0) + _gaid(GA_T1_1)
    _check(
        CardanoEra.CONWAY,
        "8209 " + tag31,
        sq.GetCBOR(sq.GetProposals(frozenset({GA_T1_0, GA_T1_1}))),
    )
    top = _bytes("8200 8200 8206 8209 " + tag31)
    query = q.BlockQuery(
        q.QueryIfCurrent(6, sq.GetCBOR(sq.GetProposals(frozenset({GA_T1_0, GA_T1_1}))))
    )
    assert _decode_query(top) == query
    assert q.query_encode_node_to_client(query, QV3, V19) == top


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


# ---------------------------------------------------------------------------
# Part c against cardano-cli 11.2.4's bytes (devnet capture, M7.8.17)
# ---------------------------------------------------------------------------

CLI_VECTORS = ROOT / "tests/conformance/vectors/network"
CONWAY_MSG_QUERY = "8203" + "8200" + "8200" + "8206"
"""``MsgQuery [3, query]`` (LocalStateQuery/Codec.hs:75-141) of ``BlockQuery`` ``[0, …]``
(Ledger/Query.hs:408-499) of ``QueryIfCurrent`` ``[0, [6, …]]`` (SerialiseNodeToClient.hs:394-488)."""
GOV_HEADS = ("821819", "82181a", "84181b", "82181f", "821827")


def _sent_payloads(record: object) -> list[str]:
    """The client-sent payloads of one capture row.

    ``n2c_cli.jsonl`` (``infra/ledger-oracle/scripts/n2c_cli_capture.py``) records each
    cardano-cli command as ``{id, argv, connections: [{sdus: [{dir, payload_hex}]}]}``;
    a ``sent_hex`` row is the older one-message form.
    """
    if not isinstance(record, dict):
        return []
    sent = [record["sent_hex"]] if isinstance(record.get("sent_hex"), str) else []
    for conn in record.get("connections") or ():
        for sdu in conn.get("sdus") or ():
            if sdu.get("dir") == "c2s" and isinstance(sdu.get("payload_hex"), str):
                sent.append(sdu["payload_hex"])
    return sent


def _cli_gov_queries() -> list[tuple[str, bytes]]:
    """The Conway governance ``MsgQuery`` messages in the cardano-cli captures, if any."""
    import json

    files = sorted(CLI_VECTORS.glob("n2c_cli*.jsonl")) + sorted(
        CLI_VECTORS.glob("n2c-cli/*.jsonl")
    )
    found = []
    for path in files:
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            for sent in _sent_payloads(record):
                if not sent.startswith(CONWAY_MSG_QUERY):
                    continue
                inner = sent[len(CONWAY_MSG_QUERY) :]
                while inner.startswith("8209"):  # GetCBOR (Query.hs:846)
                    inner = inner[4:]
                if inner.startswith(GOV_HEADS):
                    step = record.get("id", record.get("step", "?"))
                    found.append((f"{path.name}:{step}", bytes.fromhex(sent)))
    return found


def test_cardano_cli_governance_queries_round_trip() -> None:
    """Each governance query cardano-cli 11.2.4 sent decodes in vibe and re-encodes byte for byte.

    The bytes are cardano-cli 11.7.0.0's against a cardano-node 11.2.4 Conway chain,
    frozen by the M7.8.17a capture in ``n2c_cli.jsonl`` (``query-drep-state-all``,
    ``query-drep-stake-distribution-all``, ``query-committee-state``,
    ``query-proposals-all``).
    """
    captured = _cli_gov_queries()
    labels = {label.split(":", 1)[1] for label, _ in captured}
    assert {
        "query-drep-state-all",
        "query-drep-stake-distribution-all",
        "query-committee-state",
        "query-proposals-all",
    } <= labels, labels

    def decode_msg_query(d: object) -> q.Query:
        d.decode_list_len_of(2)  # type: ignore[attr-defined]
        assert d.decode_word() == 3  # type: ignore[attr-defined]
        return q.query_decode_node_to_client(d, QV3, V19)

    for label, data in captured:
        query = decode_full(0, "MsgQuery", decode_msg_query, data)
        block_query = query.query.query  # type: ignore[union-attr]
        while isinstance(block_query, sq.GetCBOR):
            block_query = block_query.query
        assert type(block_query).__name__ in GOV_ARGUMENT_CLASSES, label
        assert b"\x82\x03" + q.query_encode_node_to_client(query, QV3, V19) == data, label
