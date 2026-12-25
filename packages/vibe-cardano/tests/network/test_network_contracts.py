"""The m7.7.0 network contracts against the Haskell 11.2.4 sources they copy.

Each check reads the vendored Haskell module (``vendor/ouroboros-network`` at
the ``ouroboros-network-2.1.1.0`` pin, ``vendor/pins.toml``) and compares it
with the Python contract field by field, constructor by constructor and
export by export:

* every record field of ``BlockFetchConsensusInterface``, ``ChainComparison``,
  ``WithFingerprint``, ``MempoolSnapshot``, ``TxSubmissionMempoolReader``,
  ``TxSubmissionMempoolWriter``, ``MiniProtocolLimits``, ``MiniProtocolInfo``,
  ``ProtocolSizeLimits``, ``ProtocolTimeLimits``, ``ProtocolTimeLimitsWithRnd``
  and ``HeaderFields`` has a Python member of the same (snake_case) name, in
  the same order;
* every constructor of the sum types has its Python counterpart;
* every export of ``Ouroboros.Network.Block``,
  ``Ouroboros.Network.AnchoredFragment``,
  ``Ouroboros.Network.BlockFetch.ConsensusInterface`` and
  ``Ouroboros.Network.TxSubmission.Mempool.Reader`` is either present or
  excluded here with a reason, so a Haskell bump that adds one fails this test;
* the limit constants, the ``MaxSlotNo`` ordering and ``mapMempoolSnapshot``
  equal Haskell's.

A missing ``vendor/ouroboros-network`` checkout is an error, not a skip
(``git submodule update --init vendor/ouroboros-network``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
from pathlib import Path

import pytest

from vibe.cardano.network import anchored_fragment as af
from vibe.cardano.network import block
from vibe.cardano.network.blockfetch import consensus_interface as ci
from vibe.cardano.network.mux import api as mux
from vibe.cardano.network.txsubmission import mempool

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
ONET = ROOT / "vendor/ouroboros-network"
API = ONET / "ouroboros-network/api/lib/Ouroboros/Network"
BLOCK_HS = API / "Block.hs"
POINT_HS = API / "Point.hs"
AF_HS = API / "AnchoredFragment.hs"
CI_HS = API / "BlockFetch/ConsensusInterface.hs"
LIMITS_HS = API / "Protocol/Limits.hs"
READER_HS = ONET / "ouroboros-network/lib/Ouroboros/Network/TxSubmission/Mempool/Reader.hs"
WRITER_HS = ONET / "ouroboros-network/lib/Ouroboros/Network/TxSubmission/Inbound/V2/Types.hs"
MUX_TYPES_HS = ONET / "network-mux/src/Network/Mux/Types.hs"


# ---------------------------------------------------------------------------
# A small reader for Haskell declarations
# ---------------------------------------------------------------------------


def _source(path: Path) -> str:
    """The module text without comments (``--`` to end of line, ``{- -}`` blocks)."""
    text = path.read_text()
    text = re.sub(r"\{-.*?-\}", "", text, flags=re.S)
    return re.sub(r"--.*", "", text)


def _decl(src: str, keyword: str, name: str) -> str:
    """The text of ``<keyword> <name> ...`` up to the next top-level line."""
    m = re.search(rf"^{keyword} {re.escape(name)}\b.*?(?=^\S)", src + "\nEOF", flags=re.S | re.M)
    assert m, f"{keyword} {name} not found"
    return m.group(0)


def _record_fields(path: Path, name: str, keyword: str = "data") -> list[str]:
    """Field names of the record ``name``, in declaration order."""
    body = _decl(_source(path), keyword, name)
    inner = body[body.index("{") + 1 : body.rindex("}")]
    return [m.group(1) for m in re.finditer(r"(?:^|,)\s*(\w+)\s*::", inner, flags=re.M)]


def _constructors(path: Path, name: str) -> list[str]:
    """Constructor names of ``data name``, plain or GADT syntax."""
    body = _decl(_source(path), "data", name)
    if re.match(rf"data {name}\b[^=\n]*\bwhere\s*$", body.split("\n")[0]):
        return re.findall(r"^\s+(\w+)\s*::", body, flags=re.M)
    rest = body.partition("=")[2].split("deriving")[0]
    return [alt.split()[0] for alt in rest.split("|") if alt.strip()]


def _exports(path: Path) -> set[str]:
    """Names in the module's export list, including ``T (A, B)`` constructors.

    ``(..)`` and the ``pattern`` keyword are dropped; operators lose their parens.
    """
    src = _source(path)
    header = src[src.index("module ") : src.index(") where")]
    header = header[header.index("(") + 1 :]
    names: set[str] = set()
    depth, token = 0, ""
    for ch in header + ",":
        if ch == "(":
            depth += 1
            if depth == 1:
                names.add(token.replace("pattern", "").strip())
                token = ""
                continue
        elif ch == ")":
            depth -= 1
            if depth == 0:
                names.add(token.strip("() \n"))
                token = ""
                continue
        if ch == "," and depth <= 1:
            names.add(token.replace("pattern", "").strip("() \n"))
            token = ""
        else:
            token += ch
    return {n for n in names if n and n != ".."}


def _snake(name: str) -> str:
    """``headerForgeUTCTime`` -> ``header_forge_utc_time``."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


def _protocol_members(cls: type) -> list[str]:
    """Methods and properties a Protocol class declares, in definition order."""
    return [
        k
        for k, v in vars(cls).items()
        if not k.startswith("_") and (callable(v) or isinstance(v, property))
    ]


# ---------------------------------------------------------------------------
# Records: one Python member per Haskell field, same order
# ---------------------------------------------------------------------------

RECORDS = [
    pytest.param(CI_HS, "BlockFetchConsensusInterface", ci.BlockFetchConsensusInterface, ""),
    pytest.param(CI_HS, "ChainComparison", ci.ChainComparison, ""),
    pytest.param(CI_HS, "WithFingerprint", ci.WithFingerprint, ""),
    pytest.param(READER_HS, "MempoolSnapshot", mempool.MempoolSnapshot, ""),
    pytest.param(READER_HS, "TxSubmissionMempoolReader", mempool.TxSubmissionMempoolReader, ""),
    pytest.param(WRITER_HS, "TxSubmissionMempoolWriter", mempool.TxSubmissionMempoolWriter, ""),
    pytest.param(MUX_TYPES_HS, "MiniProtocolInfo", mux.MiniProtocolInfo, ""),
    pytest.param(LIMITS_HS, "ProtocolSizeLimits", mux.ProtocolSizeLimits, ""),
    pytest.param(BLOCK_HS, "HeaderFields", block.HeaderFields, "headerField"),
    pytest.param(POINT_HS, "Block", block.Point, "blockPoint"),
]


@pytest.mark.parametrize(("hs", "name", "py", "prefix"), RECORDS)
def test_record_fields_match_haskell(hs: Path, name: str, py: type, prefix: str):
    haskell = [_snake(f.removeprefix(prefix)) for f in _record_fields(hs, name)]
    if dataclasses.is_dataclass(py):
        python = [f.name for f in dataclasses.fields(py)]
    else:
        python = _protocol_members(py)
    assert python == haskell


@pytest.mark.parametrize(
    ("hs", "name", "py"),
    [
        (MUX_TYPES_HS, "MiniProtocolLimits", mux.MiniProtocolLimits),
        (LIMITS_HS, "ProtocolTimeLimits", mux.ProtocolTimeLimits),
        (LIMITS_HS, "ProtocolTimeLimitsWithRnd", mux.ProtocolTimeLimitsWithRnd),
    ],
)
def test_newtype_record_fields_match_haskell(hs: Path, name: str, py: type):
    haskell = [_snake(f) for f in _record_fields(hs, name, keyword="newtype")]
    python = (
        [f.name for f in dataclasses.fields(py)]
        if dataclasses.is_dataclass(py)
        else _protocol_members(py)
    )
    assert python == haskell


# ---------------------------------------------------------------------------
# Sum types: every Haskell constructor has a Python counterpart
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hs", "name", "py"),
    [
        (CI_HS, "PraosFetchMode", {m.name for m in ci.PraosFetchMode}),
        (MUX_TYPES_HS, "StartOnDemandOrEagerly", {m.name for m in mux.StartOnDemandOrEagerly}),
        (MUX_TYPES_HS, "MiniProtocolDirection", {m.name for m in mux.MiniProtocolDirection}),
        (MUX_TYPES_HS, "MiniProtocolDir", {m.name for m in mux.MiniProtocolDir}),
        (MUX_TYPES_HS, "Mode", {m.name for m in mux.Mode}),
        (LIMITS_HS, "ProtocolLimitFailure", {"ExceededSizeLimit", "ExceededTimeLimit"}),
        (CI_HS, "FetchMode", {"GenesisFetchMode", "PraosFetchMode"}),
        (CI_HS, "ChainSelStarvation", {"ChainSelStarvationOngoing", "ChainSelStarvationEndedAt"}),
        (BLOCK_HS, "ChainHash", {"GenesisHash", "BlockHash"}),
        (BLOCK_HS, "ChainUpdate", {"AddBlock", "RollBack"}),
        (AF_HS, "Anchor", {"AnchorGenesis", "Anchor"}),
    ],
)
def test_constructors_match_haskell(hs: Path, name: str, py: set[str]):
    assert set(_constructors(hs, name)) == py


def test_python_constructor_names_exist():
    """The constructor sets above name real Python classes or enum members."""
    for module, names in [
        (mux, ["ExceededSizeLimit", "ExceededTimeLimit"]),
        (ci, ["GenesisFetchMode", "PraosFetchMode", "ChainSelStarvationOngoing"]),
        (ci, ["ChainSelStarvationEndedAt"]),
        (block, ["GenesisHash", "BlockHash", "AddBlock", "RollBack"]),
        (af, ["AnchorGenesis", "Anchor"]),
    ]:
        for n in names:
            assert isinstance(getattr(module, n), type), f"{module.__name__}.{n}"


def test_tip_and_max_slot_no_constructors():
    """``TipGenesis | Tip`` and ``NoMaxSlotNo | MaxSlotNo`` map to sentinels plus a class."""
    assert set(_constructors(BLOCK_HS, "Tip")) == {"TipGenesis", "Tip"}
    assert block.TIP_GENESIS == block.Tip(point=block.ORIGIN, block_number=0)
    assert set(_constructors(BLOCK_HS, "MaxSlotNo")) == {"NoMaxSlotNo", "MaxSlotNo"}
    assert block.NO_MAX_SLOT_NO == block.MaxSlotNo(slot=None)


def test_tip_genesis_block_number_is_encode_tip_default():
    """``encodeTip`` writes ``fromWithOrigin (BlockNo 0)``: TIP_GENESIS carries 0."""
    src = _source(BLOCK_HS)
    encode_tip = src[src.index("encodeTip ::") : src.index("decodeTip ::")]
    assert "fromWithOrigin (BlockNo 0)" in encode_tip
    assert block.TIP_GENESIS.block_number == 0
    assert block.get_tip_block_no(block.TIP_GENESIS) is block.ORIGIN


# ---------------------------------------------------------------------------
# Exports: every Haskell export is present or excluded with a reason
# ---------------------------------------------------------------------------

BLOCK_EXPORTS = {
    "SlotNo": "SlotNo",
    "BlockNo": "BlockNo",
    "HeaderHash": "HeaderHash",
    "HeaderFields": "HeaderFields",
    "HasHeader": "HasHeader",
    "blockNo": "block_no",
    "blockSlot": "block_slot",
    "blockHash": "block_hash",
    "ChainHash": "ChainHash",
    "Point": "PointOrOrigin",
    "pointSlot": "point_slot",
    "pointHash": "point_hash",
    "blockPoint": "block_point",
    "GenesisPoint": "GENESIS_POINT",
    "BlockPoint": "Point",
    "genesisPoint": "GENESIS_POINT",
    "Tip": "Tip",
    "getTipPoint": "get_tip_point",
    "getTipBlockNo": "get_tip_block_no",
    "getTipSlotNo": "get_tip_slot_no",
    "tipFromHeader": "tip_from_header",
    "encodeTip": "encode_tip",
    "decodeTip": "decode_tip",
    "ChainUpdate": "ChainUpdate",
    "MaxSlotNo": "MaxSlotNo",
    "maxSlotNoFromMaybe": "max_slot_no_from_maybe",
    "maxSlotNoToMaybe": "max_slot_no_to_maybe",
    "maxSlotNoFromWithOrigin": "max_slot_no_from_with_origin",
    "encodePoint": "encode_point",
    "encodeChainHash": "encode_chain_hash",
    "decodePoint": "decode_point",
    "decodeChainHash": "decode_chain_hash",
}

BLOCK_EXCLUDED = {
    # Type-level coercions between block types sharing a HeaderHash: identity in Python.
    "castHeaderFields": "type coercion",
    "castHash": "type coercion",
    "castPoint": "type coercion",
    "castTip": "type coercion",
    # Pattern-synonym field selectors of BlockPoint: Point.slot / Point.hash.
    "atSlot": "Point.slot",
    "withHash": "Point.hash",
    # Constraint classes with no runtime content.
    "StandardHash": "constraint synonym",
    "HasFullHeader": "used in tests and assertions only (Block.hs:152-157)",
    # CBOR-in-CBOR: the serialization session's NS envelope (plan §2.2, S1 serialization/ns.py).
    "Serialised": "CBOR-in-CBOR, serialization/ns.py",
    "wrapCBORinCBOR": "CBOR-in-CBOR, serialization/ns.py",
    "unwrapCBORinCBOR": "CBOR-in-CBOR, serialization/ns.py",
    "mkSerialised": "CBOR-in-CBOR, serialization/ns.py",
    "fromSerialised": "CBOR-in-CBOR, serialization/ns.py",
}

AF_EXPORTS = {
    "AnchoredFragment": "AnchoredFragment",
    "Empty": "AnchoredFragment.empty",
    "anchor": "AnchoredFragment.anchor",
    "anchorPoint": "AnchoredFragment.anchor_point",
    "anchorBlockNo": "AnchoredFragment.anchor_block_no",
    "Anchor": "AnchorOrGenesis",
    "anchorFromBlock": "anchor_from_block",
    "anchorFromPoint": "anchor_from_point",
    "anchorToPoint": "anchor_to_point",
    "anchorToSlotNo": "anchor_to_slot_no",
    "anchorToBlockNo": "anchor_to_block_no",
    "anchorToHash": "anchor_to_hash",
    "anchorIsGenesis": "anchor_is_genesis",
    "anchorToHeaderFields": "anchor_to_header_fields",
    "anchorToTip": "anchor_to_tip",
    "headPoint": "AnchoredFragment.head_point",
    "headAnchor": "AnchoredFragment.head_anchor",
    "headSlot": "AnchoredFragment.head_slot",
    "headHash": "AnchoredFragment.head_hash",
    "headBlockNo": "AnchoredFragment.head_block_no",
    "head": "AnchoredFragment.head",
    "last": "AnchoredFragment.last",
    "lastPoint": "AnchoredFragment.last_point",
    "lastSlot": "AnchoredFragment.last_slot",
    "toNewestFirst": "AnchoredFragment.to_newest_first",
    "toOldestFirst": "AnchoredFragment.to_oldest_first",
    "fromNewestFirst": "AnchoredFragment.from_newest_first",
    "fromOldestFirst": "AnchoredFragment.from_oldest_first",
    "splitAt": "AnchoredFragment.split_at",
    "dropNewest": "AnchoredFragment.drop_newest",
    "takeOldest": "AnchoredFragment.take_oldest",
    "dropWhileNewest": "AnchoredFragment.drop_while_newest",
    "takeWhileOldest": "AnchoredFragment.take_while_oldest",
    "length": "AnchoredFragment.length",
    "null": "AnchoredFragment.null",
    "addBlock": "AnchoredFragment.add_block",
    "rollback": "AnchoredFragment.rollback",
    "applyChainUpdate": "AnchoredFragment.apply_chain_update",
    "applyChainUpdates": "AnchoredFragment.apply_chain_updates",
    "pointOnFragment": "AnchoredFragment.point_on_fragment",
    "withinFragmentBounds": "AnchoredFragment.within_fragment_bounds",
    "findFirstPoint": "AnchoredFragment.find_first_point",
    "successorBlock": "AnchoredFragment.successor_block",
    "selectPoints": "AnchoredFragment.select_points",
    "isPrefixOf": "AnchoredFragment.is_prefix_of",
    "splitAfterPoint": "AnchoredFragment.split_after_point",
    "splitAtSlot": "AnchoredFragment.split_at_slot",
    "splitBeforePoint": "AnchoredFragment.split_before_point",
    "sliceRange": "AnchoredFragment.slice_range",
    "join": "AnchoredFragment.join",
    "intersect": "AnchoredFragment.intersect",
    "intersectionPoint": "AnchoredFragment.intersection_point",
    "mapAnchoredFragment": "AnchoredFragment.map_anchored_fragment",
    "anchorNewest": "AnchoredFragment.anchor_newest",
    "filter": "AnchoredFragment.filter",
    "filterWithStop": "AnchoredFragment.filter_with_stop",
}

AF_EXCLUDED = {
    "AnchoredSeq": "the generic sequence; only its AnchoredFragment instance is ported",
    ":>": "pattern; AnchoredFragment.add_block / head",
    ":<": "pattern; AnchoredFragment.last / split_at",
    "castAnchor": "type coercion",
    "valid": "HasFullHeader: tests and assertions only",
    "validExtension": "HasFullHeader: tests and assertions only",
    "HasHeader": "re-export of vibe.cardano.network.block",
    "Point": "re-export of vibe.cardano.network.block",
    "castPoint": "re-export of vibe.cardano.network.block",
    "blockPoint": "re-export of vibe.cardano.network.block",
    "ChainUpdate": "re-export of vibe.cardano.network.block",
    "prettyPrint": "debug printing",
    "pointOnFragmentSpec": "reference implementation for Haskell's own tests",
    "selectPointsSpec": "reference implementation for Haskell's own tests",
    "filterWithStopSpec": "reference implementation for Haskell's own tests",
}


CI_EXPORTS = {
    "PraosFetchMode": "PraosFetchMode",
    "FetchMode": "FetchMode",
    "BlockFetchConsensusInterface": "BlockFetchConsensusInterface",
    "ChainSelStarvation": "ChainSelStarvation",
    "ChainComparison": "ChainComparison",
    "WithFingerprint": "WithFingerprint",
    "Fingerprint": "Fingerprint",
    "initialWithFingerprint": "initial_with_fingerprint",
}

READER_EXPORTS = {
    "TxSubmissionMempoolReader": "TxSubmissionMempoolReader",
    "MempoolSnapshot": "MempoolSnapshot",
    "mapMempoolSnapshot": "map_mempool_snapshot",
    "mapTxSubmissionMempoolReader": "map_tx_submission_mempool_reader",
}


def _resolve(module: object, dotted: str) -> object:
    obj = module
    for part in dotted.split("."):
        obj = getattr(obj, part)
    return obj


@pytest.mark.parametrize(
    ("hs", "module", "exports", "excluded"),
    [
        pytest.param(BLOCK_HS, block, BLOCK_EXPORTS, BLOCK_EXCLUDED, id="Block"),
        pytest.param(AF_HS, af, AF_EXPORTS, AF_EXCLUDED, id="AnchoredFragment"),
        pytest.param(CI_HS, ci, CI_EXPORTS, {}, id="ConsensusInterface"),
        pytest.param(READER_HS, mempool, READER_EXPORTS, {}, id="Mempool.Reader"),
    ],
)
def test_every_haskell_export_is_ported_or_excluded(hs, module, exports, excluded):
    haskell = _exports(hs)
    assert not set(exports) & set(excluded)
    assert haskell == set(exports) | set(excluded), (
        f"unmapped Haskell exports: {sorted(haskell - set(exports) - set(excluded))}; "
        f"stale entries: {sorted((set(exports) | set(excluded)) - haskell)}"
    )
    missing = []
    for py in exports.values():
        try:
            _resolve(module, py)
        except AttributeError:
            missing.append(py)
    assert not missing


# ---------------------------------------------------------------------------
# Values and ordering
# ---------------------------------------------------------------------------


def test_limit_constants_match_haskell():
    src = _source(LIMITS_HS)

    def value(name: str) -> str:
        m = re.search(rf"^{name}\s*=\s*(.+)$", src, flags=re.M)
        assert m, name
        return m.group(1).strip()

    assert int(value("largeByteLimit")) == mux.LARGE_BYTE_LIMIT
    assert int(value("smallByteLimit"), 16) == mux.SMALL_BYTE_LIMIT
    assert value("shortWait") == f"Just {mux.SHORT_WAIT:g}"
    assert value("longWait") == f"Just {mux.LONG_WAIT:g}"
    assert value("waitForever") == "Nothing" and mux.WAIT_FOREVER is None


def test_max_slot_no_ordering_matches_haskell_instance():
    """Evaluate each equation of ``instance Ord MaxSlotNo`` (Block.hs:356-360)."""
    src = _source(BLOCK_HS)
    inst = src[src.index("instance Ord MaxSlotNo") :].split("\n\n")[0]
    eqs = re.findall(r"compare (\(.*?\)|\w+)\s+(\(.*?\)|\w+)\s*=\s*(\w+.*)", inst)
    assert len(eqs) == 4
    samples = {"NoMaxSlotNo": [block.NO_MAX_SLOT_NO]}
    pairs = [(block.MaxSlotNo(1), block.MaxSlotNo(2)), (block.MaxSlotNo(5), block.MaxSlotNo(5))]
    sign = {"LT": -1, "EQ": 0, "GT": 1}
    for lhs, rhs, result in eqs:
        if "s1" in lhs:  # compare (MaxSlotNo s1) (MaxSlotNo s2) = compare s1 s2
            for a, b in pairs:
                expected = (a.slot > b.slot) - (a.slot < b.slot)
                assert ((a > b) - (a < b)) == expected
            continue
        a = samples.get(lhs, [block.MaxSlotNo(7)])[0]
        b = samples.get(rhs, [block.MaxSlotNo(7)])[0]
        assert ((a > b) - (a < b)) == sign[result.strip()], (lhs, rhs, result)


def test_point_ordering_is_derived_from_with_origin_and_block():
    """``Ord (Point b)`` is newtype-derived from ``WithOrigin (Block slot hash)``.

    Derived ``Ord`` puts ``Origin`` before ``At _`` and compares ``Block`` by
    its fields in order (checked by ``test_record_fields_match_haskell``).
    """
    src = _source(BLOCK_HS)
    assert re.search(r"deriving newtype instance StandardHash block => Ord\s+\(Point block\)", src)
    assert "Ord" in _decl(_source(POINT_HS), "data", "Block")
    a, b = block.Point(1, b"\xff"), block.Point(2, b"\x00")
    assert block.ORIGIN < a < b
    assert block.Point(1, b"\x00") < block.Point(1, b"\x01")
    assert sorted([b, block.ORIGIN, a]) == [block.ORIGIN, a, b]


def test_chain_hash_ordering_is_derived():
    """``deriving ... Ord (ChainHash block)``: ``GenesisHash`` first (Block.hs:185-189)."""
    assert re.search(
        r"deriving instance StandardHash block => Ord\s+\(ChainHash block\)", _source(BLOCK_HS)
    )
    assert block.GENESIS_HASH < block.BlockHash(b"\x00") < block.BlockHash(b"\x01")


def test_map_mempool_snapshot_replaces_only_lookup_tx():
    """``mapMempoolSnapshot`` overrides ``mempoolLookupTx`` alone (Reader.hs:60-67)."""
    src = _source(READER_HS)
    body = src[src.index("mapMempoolSnapshot f snap") :]
    overridden = re.findall(r"^\s*(\w+)\s*=", body[body.index("{") + 1 : body.index("}")], re.M)
    assert overridden == ["mempoolLookupTx"]

    class Snap:
        def mempool_tx_ids_after(self, idx: int) -> list[tuple[str, int, int]]:
            return [("t1", 1, 10)] if idx < 1 else []

        def mempool_lookup_tx(self, idx: int) -> bytes | None:
            return b"tx1" if idx == 1 else None

        def mempool_has_tx(self, tx_id: str) -> bool:
            return tx_id == "t1"

    class Reader:
        mempool_zero_idx = 0

        async def mempool_get_snapshot(self) -> Snap:
            return Snap()

    rdr = mempool.map_tx_submission_mempool_reader(len, Reader())
    assert rdr.mempool_zero_idx == 0
    snap = asyncio.run(rdr.mempool_get_snapshot())
    assert snap.mempool_tx_ids_after(0) == [("t1", 1, 10)]
    assert snap.mempool_lookup_tx(1) == 3 and snap.mempool_lookup_tx(2) is None
    assert snap.mempool_has_tx("t1") and not snap.mempool_has_tx("t2")


def test_point_and_tip_are_defined_once():
    """``chainsync`` re-exports the contract's types; it has no copies (plan §2.3 row 6)."""
    from vibe.cardano.network import chainsync

    for name in ("Point", "Tip", "Origin", "ORIGIN"):
        assert getattr(chainsync, name) is getattr(block, name)
