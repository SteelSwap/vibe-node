"""The N2C contract types match the Haskell 11.2.4 definitions field by field.

Each test reads the vendored Haskell source (``vendor/``, pinned to the
cardano-node 11.2.4 package set) and checks that the contract in

* ``vibe.cardano.network.handshake.api`` (Ouroboros.Network.Protocol.Handshake),
* ``vibe.cardano.network.node_to_client.version`` (Cardano.Network.NodeToClient.Version),
* ``vibe.cardano.consensus.ledger.query`` (Ouroboros.Consensus.Ledger.Query + HFC queries)

has the same constructors, the same arities and the same record fields
(camelCase → snake_case). The N2C version number is also checked against the
handshake CDDL (``versionNumber = 32791``).

Nothing here round-trips vibe's own output: the expected values come only from
the Haskell sources.
"""

from __future__ import annotations

import dataclasses
import re
import typing
from pathlib import Path

import pytest

from vibe.cardano.consensus.ledger import query as q
from vibe.cardano.network.handshake import api as hs
from vibe.cardano.network.node_to_client import version as n2c

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
NET = ROOT / "vendor/ouroboros-network"
ONET = NET / "ouroboros-network"
HANDSHAKE = ONET / "framework/lib/Ouroboros/Network/Protocol/Handshake"
N2C_VERSION = NET / "cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs"
N2C_CDDL = NET / "cardano-diffusion/protocols/cddl/specs/handshake-node-to-client.cddl"
CONS = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus"
)
HFC = CONS / "HardFork/Combinator"


# ---------------------------------------------------------------------------
# A small reader for Haskell data declarations
# ---------------------------------------------------------------------------


def _read(path: Path) -> str:
    assert path.is_file(), (
        f"{path.relative_to(ROOT)} missing: run `git submodule update --init "
        "vendor/ouroboros-network vendor/ouroboros-consensus`"
    )
    return path.read_text()


def _strip_comments(text: str) -> str:
    text = re.sub(r"\{-.*?-\}", "", text, flags=re.S)
    return "\n".join(re.sub(r"--.*$", "", line) for line in text.splitlines())


def _block(path: Path, header: str) -> str:
    """The declaration starting at the line matching ``header``.

    It ends at the next non-blank line indented no deeper than the header.
    """
    lines = _strip_comments(_read(path)).splitlines()
    for i, line in enumerate(lines):
        if re.match(header, line.strip()):
            indent = len(line) - len(line.lstrip())
            body = [line]
            for nxt in lines[i + 1 :]:
                if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                    break
                body.append(nxt)
            return "\n".join(body)
    raise AssertionError(f"{header!r} not found in {path.relative_to(ROOT)}")


def _args(text: str) -> list[str]:
    """Split a constructor's argument types, keeping (...) and [...] whole."""
    return re.findall(r"\([^()]*(?:\([^()]*\)[^()]*)*\)|\[[^\]]*\]|!?[^\s()\[\]]+", text)


def adt(path: Path, header: str) -> dict[str, int]:
    """``data T = A x | B y z`` → ``{"A": 1, "B": 2}``."""
    body = _block(path, header).split("deriving")[0]
    rhs = body.split("=", 1)[1]
    out = {}
    for alt in rhs.split("|"):
        name, *rest = alt.split(None, 1)
        out[name] = len(_args(rest[0])) if rest else 0
    return out


def gadt(path: Path, header: str) -> dict[str, int]:
    """``data T where A :: x -> T; B :: T`` → ``{"A": 1, "B": 0}``."""
    body = _block(path, header).split("where", 1)[1]
    out = {}
    for name, sig in re.findall(r"(\w+)\s*::(.*?)(?=\n\s*\w+\s*::|\Z)", body, flags=re.S):
        sig = sig.split("=>")[-1]
        depth, arrows = 0, 0
        for i, ch in enumerate(sig):
            depth += ch in "([" and 1 or 0
            depth -= ch in ")]" and 1 or 0
            if ch == "-" and sig[i + 1 : i + 2] == ">" and depth == 0:
                arrows += 1
        out[name] = arrows
    return out


def record(path: Path, header: str) -> list[str]:
    """``data T = T { fooBar :: X, baz :: Y }`` → ``["foo_bar", "baz"]``."""
    body = _block(path, header)
    fields = re.findall(r"[{,]\s*(\w+)\s*::", "{" + body.split("{", 1)[1])
    return [_snake(f) for f in fields]


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)([A-Z])", r"_\1", name).lower()


def py_arity(cls: type) -> int:
    return len(dataclasses.fields(cls))


def py_fields(cls: type) -> list[str]:
    return [f.name for f in dataclasses.fields(cls)]


def union_names(alias: typing.TypeAliasType) -> set[str]:
    value = alias.__value__
    return {t.__name__ for t in typing.get_args(value)} or {value.__name__}


# ---------------------------------------------------------------------------
# One test per Haskell API module
# ---------------------------------------------------------------------------


def test_node_to_client_version_matches_haskell():
    """Cardano.Network.NodeToClient.Version (Version.hs:70-156) and the N2C CDDL."""
    src = _read(N2C_VERSION)
    # Constructors: 11.2.4 has only NodeToClientV_23.
    assert {m.name: 0 for m in n2c.NodeToClientVersion} == adt(
        N2C_VERSION, r"data NodeToClientVersion$"
    )
    for m in n2c.NodeToClientVersion:
        assert m.name == f"NodeToClientV_{m.value}"
        assert re.search(rf"{m.name} -> enc {m.value}\b", src), m
    # Bit 15, and the CDDL's versionNumber = 23 | 0x8000.
    bit = int(re.search(r"nodeToClientVersionBit = (\d+)", src).group(1))
    assert bit == n2c.NODE_TO_CLIENT_VERSION_BIT
    cddl = int(re.search(r"^versionNumber = (\d+)", _read(N2C_CDDL), flags=re.M).group(1))
    (only,) = list(n2c.NodeToClientVersion)
    assert only.value | (1 << bit) == cddl
    # Version data record and its Queryable instance (queryVersion = query).
    assert py_fields(n2c.NodeToClientVersionData) == record(
        N2C_VERSION, r"data NodeToClientVersionData = NodeToClientVersionData"
    )
    assert re.search(r"queryVersion = query\b", src)
    vd = n2c.NodeToClientVersionData(network_magic=2, query=True)
    assert vd.query_version() is True
    assert isinstance(vd, hs.Acceptable) and isinstance(vd, hs.Queryable)


def test_handshake_type_matches_haskell():
    """Ouroboros.Network.Protocol.Handshake.Type (Type.hs:43-171)."""
    type_hs = HANDSHAKE / "Type.hs"
    states = gadt(type_hs, r"data Handshake vNumber vParams where")
    assert set(states) == {s.name for s in hs.HandshakeState}
    agency = dict(re.findall(r"type StateAgency (\w+)\s*=\s*(\w+)Agency", _read(type_hs)))
    assert {s.name: s.agency for s in hs.HandshakeState} == {
        k: v.lower() for k, v in agency.items()
    }
    for alias, header in [
        (hs.HandshakeMessage, r"data Message \(Handshake vNumber vParams\) from to where"),
        (hs.RefuseReason, r"data RefuseReason vNumber$"),
        (hs.HandshakeProtocolError, r"data HandshakeProtocolError vNumber$"),
        (hs.HandshakeResult, r"data HandshakeResult r vNumber vData$"),
    ]:
        haskell = gadt(type_hs, header) if header.endswith("where") else adt(type_hs, header)
        python = {name: py_arity(getattr(hs, name)) for name in union_names(alias)}
        assert python == haskell, alias.__name__


def test_handshake_version_api_matches_haskell():
    """Handshake.Version, Handshake.{Acceptable,Queryable}, Ouroboros.Network.Handshake,
    Ouroboros.Network.CodecCBORTerm and the Handshake.Codec limits.
    """
    api = ONET / "api/lib/Ouroboros/Network"
    assert adt(api / "Handshake/Acceptable.hs", r"data Accept versionData$") == {
        "Accept": py_arity(hs.Accept),
        "Refuse": py_arity(hs.Refuse),
    }
    for cls, path, header in [
        (hs.Version, HANDSHAKE / "Version.hs", r"data Version vData r = Version"),
        (hs.Versions, HANDSHAKE / "Version.hs", r"newtype Versions vNum vData r = Versions"),
        (
            hs.HandshakeCallbacks,
            api / "Handshake.hs",
            r"data HandshakeCallbacks vData = HandshakeCallbacks",
        ),
    ]:
        assert py_fields(cls) == record(path, header), cls.__name__

    def methods(proto: type) -> list[str]:
        return [m for m in vars(proto) if not m.startswith("_")]

    codec_hs = api / "CodecCBORTerm.hs"
    assert methods(hs.CodecCBORTerm) == record(
        codec_hs, r"data CodecCBORTerm fail a = CodecCBORTerm"
    )
    pattern = re.search(r"pattern VersionDataCodec \{ (\w+), (\w+) \} =", _read(codec_hs))
    assert methods(hs.VersionDataCodec) == [_snake(f) for f in pattern.groups()]

    codec = _read(HANDSHAKE / "Codec.hs")
    mtu = re.search(r"maxTransmissionUnit = (\d+) \* (\d+)", codec)
    assert int(mtu.group(1)) * int(mtu.group(2)) == hs.MAX_TRANSMISSION_UNIT
    assert re.findall(r"stateToLimit Sing(\w+) = shortWait", codec) == ["Propose", "Confirm"]
    limits = _read(ONET / "api/lib/Ouroboros/Network/Protocol/Limits.hs")
    short_wait = re.search(r"^shortWait = Just (\d+)", limits, flags=re.M)
    assert float(short_wait.group(1)) == hs.SHORT_WAIT_S

    # Every function Handshake.Version exports has a contract counterpart.
    version_hs = _read(HANDSHAKE / "Version.hs")
    exports = version_hs.split("where", 1)[0]
    for fn in re.findall(r"^\s*[(,]\s*([a-z]\w*)\s*$", exports, flags=re.M):
        assert callable(getattr(hs, _snake(fn))), fn
    # updateVersionData maps versionData and keeps versionApplication.
    assert "Map.map (\\v -> v { versionData = fn (versionData v) })" in version_hs
    app = str
    table = hs.update_version_data(lambda d: d + 1, hs.simple_singleton_versions(23, 1, app))
    assert table.get_versions == {23: hs.Version(app, 2)}
    # combineVersions = foldMapVersions id = foldl1 (<>), and an empty fold fails.
    assert "combineVersions = foldMapVersions id" in version_hs
    assert "xs -> foldl1 (<>) (map f xs)" in version_hs
    assert '[] -> error "foldMapVersions: precondition violated"' in version_hs
    with pytest.raises(ValueError, match="precondition violated"):
        hs.combine_versions([])
    # Versions derives Semigroup from Map, whose (<>) is the left-biased union.
    assert re.search(r"newtype Versions[^}]*\}\s*deriving Semigroup", version_hs)
    left = hs.simple_singleton_versions(23, "left", app)
    right = hs.Versions({22: hs.Version(app, "r22"), 23: hs.Version(app, "r23")})
    assert hs.combine_versions([left, right]).get_versions == {
        22: hs.Version(app, "r22"),
        23: hs.Version(app, "left"),
    }


def test_ledger_query_matches_haskell():
    """Ouroboros.Consensus.Ledger.Query (Query.hs:101-247) and Ledger.Query.Version."""
    query_hs = CONS / "Ledger/Query.hs"
    haskell = gadt(query_hs, r"data Query blk result where")
    python = {name: py_arity(getattr(q, name)) for name in union_names(q.Query)}
    assert python == haskell
    assert set(adt(query_hs, r"data QueryFootprint$")) == {f.name for f in q.QueryFootprint}
    version_hs = CONS / "Ledger/Query/Version.hs"
    assert set(adt(version_hs, r"data QueryVersion$")) == {v.name for v in q.QueryVersion}
    mapping = dict(re.findall(r"(NodeToClientV_\d+) -> (QueryVersion\d+)", _read(version_hs)))
    assert {
        v.name: q.node_to_client_version_to_query_version(v).name for v in n2c.NodeToClientVersion
    } == mapping

    # BlockSupportsLedgerQuery: the class methods, in order.
    klass = _block(query_hs, r"class$").split("where", 1)[1]
    methods = [_snake(m) for m in re.findall(r"^\s+(\w+) ::", klass, flags=re.M)]
    assert [m for m in vars(q.BlockSupportsLedgerQuery) if not m.startswith("_")] == methods
    # The exported functions (codecs aside, which are m7.8.6's) exist.
    src = _read(query_hs)
    exports = src.split(") where", 1)[0]
    for fn in re.findall(r"^\s*[(,]\s*([a-z]\w*)\s*$", exports, flags=re.M):
        if fn not in {"queryDecodeNodeToClient", "queryEncodeNodeToClient"}:
            assert callable(getattr(q, _snake(fn))), fn
    # QueryEncoderUnsupportedQuery carries (query, QueryVersion, block version).
    assert adt(query_hs, r"data QueryEncoderException blk$") == {"QueryEncoderUnsupportedQuery": 3}
    # queryName returns each constructor's name.
    names = dict(
        re.findall(r"^\s+(\w+)(?: _)? -> \"(\w+)\"$", _block(query_hs, r"queryName query ="), re.M)
    )
    assert set(names) == union_names(q.Query)
    for name, shown in names.items():
        cls = getattr(q, name)
        value = cls(q.QueryHardFork(q.GetCurrentEra())) if name == "BlockQuery" else cls()
        assert q.query_name(value) == shown


def test_hard_fork_query_matches_haskell():
    """O.C.HardFork.Combinator.Ledger.Query, .Info and .AcrossEras."""
    hfc_query = HFC / "Ledger/Query.hs"
    haskell = gadt(
        hfc_query, r"data instance BlockQuery \(HardForkBlock xs\) footprint result where"
    )
    python = {name: py_arity(getattr(q, name)) for name in union_names(q.HardForkBlockQuery)}
    # QueryIfCurrent's single NS argument (its QZ/QS position plus the era's
    # query) is flattened to (era_index, query).
    assert haskell.pop("QueryIfCurrent") == 1 and python.pop("QueryIfCurrent") == 2
    assert py_fields(q.QueryIfCurrent) == ["era_index", "query"]
    assert gadt(hfc_query, r"data QueryIfCurrent xs footprint result where") == {
        "QZ": 1,
        "QS": 1,
    }
    assert python == haskell
    # QueryAnytime and QueryHardFork are QFNoTables; QueryIfCurrent keeps the
    # footprint of its era query.
    hfc_src = _strip_comments(_read(hfc_query))
    for ctor in ("QueryAnytime", "QueryHardFork"):
        sig = re.search(rf"^\s+{ctor} ::(.*?)\) (\w+) result$", hfc_src, re.S | re.M)
        assert getattr(q, ctor).footprint.name == sig.group(2)
    assert re.search(
        r"QueryIfCurrent ::\s*QueryIfCurrent xs footprint result ->\s*"
        r"BlockQuery \(HardForkBlock xs\) footprint",
        hfc_src,
    )

    class _Era:
        footprint = q.QueryFootprint.QFLookupTables

    current = q.BlockQuery(q.QueryIfCurrent(era_index=6, query=_Era()))
    assert current.footprint is q.QueryFootprint.QFLookupTables
    for alias, header in [
        (q.QueryAnytimeQuery, r"data QueryAnytime result where"),
        (q.QueryHardForkQuery, r"data QueryHardFork xs result where"),
    ]:
        names = union_names(alias)
        assert {n: py_arity(getattr(q, n)) for n in names} == gadt(hfc_query, header), header
    # Era-mismatch records, and mkEraMismatch taking each name from its side.
    assert py_fields(q.EraMismatch) == record(
        HFC / "AcrossEras.hs", r"data EraMismatch = EraMismatch"
    )
    assert py_fields(q.SingleEraInfo) == record(
        HFC / "Info.hs", r"data SingleEraInfo blk = SingleEraInfo"
    )
    across = _strip_comments(_read(HFC / "AcrossEras.hs"))
    assert "ledgerName = singleEraName . getLedgerEraInfo" in across
    assert "otherName = singleEraName" in across
    m = q.MismatchEraInfo(
        other_era_index=1,
        other_era=q.SingleEraInfo("Shelley"),
        ledger_era_index=6,
        ledger_era=q.SingleEraInfo("Conway"),
    )
    assert q.mk_era_mismatch(m) == q.EraMismatch(
        ledger_era_name="Conway", other_era_name="Shelley"
    )
    # A Mismatch always names two different eras.
    with pytest.raises(ValueError):
        q.MismatchEraInfo(1, q.SingleEraInfo("Shelley"), 1, q.SingleEraInfo("Shelley"))
