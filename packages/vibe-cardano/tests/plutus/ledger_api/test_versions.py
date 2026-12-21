"""plutus-ledger-api ``Common.Versions``/``ProtocolVersions`` (m7.5.3) against Haskell.

Two kinds of evidence:

* **golden**: every table is re-read from the vendored plutus 1.71.0.0 sources
  (``vendor/plutus``, pinned to the cardano-node 11.2.4 package set) and
  compared with ours, so a vendor bump that changes a batch, a protocol
  version or an availability row fails CI.
* **unit**: the assertions of plutus-ledger-api's own test suite
  (``vendor/plutus/plutus-ledger-api/test/Spec/Versions.hs``) ported verbatim
  at the level of the availability tables. The parts of that suite that need
  the flat decoder and ``deserialiseScript``/``mkTermToEvaluate`` (``case`` and
  ``constr`` under Plutus Core 1.0.0, the trailing-bytes ``RemainderError``
  checks) are ported by module 5.7.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.plutus.ledger_api import protocol_versions as pvs
from vibe.cardano.plutus.ledger_api import versions as v
from vibe.cardano.plutus.ledger_api.protocol_versions import (
    allegra_pv,
    alonzo_pv,
    chang_pv,
    dijkstra_pv,
    mary_pv,
    newest_pv,
    plomin_pv,
    shelley_pv,
    valentine_pv,
    van_rossem_pv,
    vasil_pv,
)
from vibe.cardano.plutus.ledger_api.versions import (
    BATCH1,
    BATCH2,
    BATCH3,
    BATCH4A,
    BATCH4B,
    BATCH5,
    BATCH6,
    BATCH7,
    PLC_VERSION_100,
    PLC_VERSION_110,
    PLC_VERSION_120,
    builtins_available_in,
    ledger_language_introduced_in,
    ledger_languages_available_in,
    max_bounds_by_pv,
    plc_versions_available_in,
)

ROOT = Path(__file__).resolve().parents[5]
PLUTUS = ROOT / "vendor/plutus"
PLA = PLUTUS / "plutus-ledger-api/src/PlutusLedgerApi/Common"
VERSIONS_HS = PLA / "Versions.hs"
PROTOCOL_VERSIONS_HS = PLA / "ProtocolVersions.hs"
BUILTINS_HS = PLUTUS / "plutus-core/plutus-core/src/PlutusCore/Default/Builtins.hs"
PLC_VERSION_HS = PLUTUS / "plutus-core/plutus-core/src/PlutusCore/Version.hs"

needs_vendor = pytest.mark.skipif(
    not VERSIONS_HS.exists(), reason="vendor/plutus submodule not checked out"
)

pytestmark = pytest.mark.unit

V1, V2, V3, V4 = Language.PlutusV1, Language.PlutusV2, Language.PlutusV3, Language.PlutusV4

# ``allPVs = [shelleyPV .. newestPV]`` (Spec/Versions.hs:41-42).
ALL_PVS = list(range(shelley_pv, newest_pv + 1))

_BATCHES = {
    "batch1": BATCH1,
    "batch2": BATCH2,
    "batch3": BATCH3,
    "batch4a": BATCH4A,
    "batch4b": BATCH4B,
    "batch4": BATCH4A + BATCH4B,
    "batch5": BATCH5,
    "batch6": BATCH6,
    "batch7": BATCH7,
}


def _strip_comments(src: str) -> str:
    src = re.sub(r"\{-.*?-\}", "", src, flags=re.S)
    return re.sub(r"--[^\n]*", "", src)


def _versions_src() -> str:
    return _strip_comments(VERSIONS_HS.read_text())


def _haskell_pvs() -> dict[str, int]:
    """``fooPV = MajorProtocolVersion n`` bindings from ProtocolVersions.hs."""
    src = _strip_comments(PROTOCOL_VERSIONS_HS.read_text())
    out = {k: int(n) for k, n in re.findall(r"^(\w+PV) = MajorProtocolVersion (\d+)", src, re.M)}
    if re.search(r"^futurePV = MajorProtocolVersion maxBound", src, re.M):
        out["futurePV"] = pvs.INT_MAX_BOUND
    return out


def _binding_body(src: str, name: str) -> str:
    """The text of a top-level binding ``name = ...`` up to the next top-level line."""
    m = re.search(rf"^{name} *=(.*?)(?=^\S)", src + "\nEND", re.M | re.S)
    assert m, f"{name} not found"
    return m.group(1)


def _haskell_batch(src: str, name: str) -> list[str]:
    body = _binding_body(src, name)
    if "++" in body:
        return [f for part in re.findall(r"batch\w+", body) for f in _haskell_batch(src, part)]
    return re.findall(r"[A-Z]\w*", body)


def _haskell_rows(src: str, fun: str) -> dict[str, list[tuple[str, str]]]:
    """``fun = \\case { PlutusVn -> Map.fromList [(pv, set), ...] }`` as text rows."""
    body = _binding_body(src, fun)
    blocks = re.split(r"(PlutusV\d) ->", body)[1:]
    rows: dict[str, list[tuple[str, str]]] = {}
    for lang, block in zip(blocks[::2], blocks[1::2], strict=True):
        rows[lang] = re.findall(
            r"\(\s*(\w+PV)\s*,\s*Set\.fromList\s*(.*?)\)\s*(?=[,\]])", block, re.S
        )
    return rows


# --- golden: the tables equal the vendored Haskell --------------------------------


@pytest.mark.golden
@needs_vendor
def test_protocol_version_names_match_haskell():
    hs = _haskell_pvs()
    ours = {
        "shelleyPV": pvs.shelley_pv,
        "allegraPV": pvs.allegra_pv,
        "maryPV": pvs.mary_pv,
        "alonzoPV": pvs.alonzo_pv,
        "vasilPV": pvs.vasil_pv,
        "valentinePV": pvs.valentine_pv,
        "changPV": pvs.chang_pv,
        "plominPV": pvs.plomin_pv,
        "vanRossemPV": pvs.van_rossem_pv,
        "dijkstraPV": pvs.dijkstra_pv,
        "futurePV": pvs.future_pv,
    }
    assert hs == ours
    src = _strip_comments(PROTOCOL_VERSIONS_HS.read_text())
    known = re.findall(r"\w+PV", _binding_body(src, "knownPVs"))
    assert tuple(hs[k] for k in known) == pvs.KNOWN_PVS
    assert re.search(r"^newestPV = (\w+)", src, re.M).group(1) == "dijkstraPV"
    assert pvs.newest_pv == hs["dijkstraPV"]


@pytest.mark.golden
@needs_vendor
def test_ledger_language_enum_matches_haskell():
    """``PlutusLedgerLanguage`` and the ledger's ``Language`` share constructors and order."""
    src = _versions_src()
    body = re.search(r"^data PlutusLedgerLanguage(.*?)deriving", src, re.M | re.S).group(1)
    assert re.findall(r"PlutusV\d", body) == [lang.name for lang in Language]
    assert v.PlutusLedgerLanguage is Language
    introduced = dict(
        re.findall(r"(PlutusV\d) -> (\w+PV)", _binding_body(src, "ledgerLanguageIntroducedIn"))
    )
    hs_pvs = _haskell_pvs()
    assert {lang.name: ledger_language_introduced_in(lang) for lang in Language} == {
        k: hs_pvs[p] for k, p in introduced.items()
    }


@pytest.mark.golden
@needs_vendor
def test_builtin_batches_match_haskell():
    src = _versions_src()
    for name, ours in _BATCHES.items():
        assert _haskell_batch(src, name) == list(ours), name


@pytest.mark.golden
@needs_vendor
def test_batches_partition_default_fun():
    """Every ``DefaultFun`` constructor is in exactly one batch (Builtins.hs ``data DefaultFun``)."""
    src = _strip_comments(BUILTINS_HS.read_text())
    body = re.search(r"^data DefaultFun\s*=(.*?)deriving", src, re.M | re.S).group(1)
    default_fun = re.findall(r"[A-Z]\w*", body)
    batches = BATCH1 + BATCH2 + BATCH3 + BATCH4A + BATCH4B + BATCH5 + BATCH6 + BATCH7
    assert len(batches) == len(set(batches))
    assert sorted(batches) == sorted(default_fun)


@pytest.mark.golden
@needs_vendor
def test_builtins_introduced_in_matches_haskell():
    src = _versions_src()
    hs_pvs = _haskell_pvs()
    rows = _haskell_rows(src, "builtinsIntroducedIn")
    assert set(rows) == {lang.name for lang in Language}
    for lang in Language:
        expected = {
            hs_pvs[pv]: frozenset(
                f for b in re.findall(r"batch\w+", expr) for f in _haskell_batch(src, b)
            )
            for pv, expr in rows[lang.name]
        }
        assert dict(v.builtins_introduced_in(lang)) == expected, lang.name


@pytest.mark.golden
@needs_vendor
def test_plc_versions_introduced_in_matches_haskell():
    src = _versions_src()
    hs_pvs = _haskell_pvs()
    plc = {
        name: (int(a), int(b), int(c))
        for name, a, b, c in re.findall(
            r"^(plcVersion\d+) = Version (\d+) (\d+) (\d+)", PLC_VERSION_HS.read_text(), re.M
        )
    }
    assert {k: plc[k] for k in ("plcVersion100", "plcVersion110", "plcVersion120")} == {
        "plcVersion100": PLC_VERSION_100,
        "plcVersion110": PLC_VERSION_110,
        "plcVersion120": PLC_VERSION_120,
    }
    rows = _haskell_rows(src, "plcVersionsIntroducedIn")
    assert set(rows) == {lang.name for lang in Language}
    for lang in Language:
        expected = {
            hs_pvs[pv]: frozenset(plc[x] for x in re.findall(r"plcVersion\d+", expr))
            for pv, expr in rows[lang.name]
        }
        assert dict(v.plc_versions_introduced_in(lang)) == expected, lang.name


@pytest.mark.golden
@needs_vendor
def test_max_bounds_by_pv_matches_haskell():
    body = _binding_body(_versions_src(), "maxBoundsByPV pv")
    m = re.search(
        r"if pv >= (\w+PV)\s+then MaxBounds \{mbHeader = (\d+), mbConstr = (\d+)\}\s+"
        r"else MaxBounds \{mbHeader = maxBound, mbConstr = maxBound\}",
        body,
    )
    assert m, "maxBoundsByPV changed shape"
    threshold = _haskell_pvs()[m.group(1)]
    assert max_bounds_by_pv(threshold) == v.MaxBounds(int(m.group(2)), int(m.group(3)))
    assert max_bounds_by_pv(threshold + 1) == v.MaxBounds(int(m.group(2)), int(m.group(3)))
    assert max_bounds_by_pv(threshold - 1) == v.MaxBounds(pvs.INT_MAX_BOUND, pvs.INT_MAX_BOUND)


# --- unit: Spec/Versions.hs, ported ----------------------------------------------


def test_max_bounds_by_pv_values():
    """``maxBoundsByPV``: header 32 / constr 1024 from van Rossem (PV 11), unbounded before."""
    assert max_bounds_by_pv(van_rossem_pv) == v.MaxBounds(header=32, constr=1024)
    assert max_bounds_by_pv(dijkstra_pv) == v.MaxBounds(header=32, constr=1024)
    assert max_bounds_by_pv(plomin_pv) == v.MaxBounds(2**63 - 1, 2**63 - 1)


@pytest.mark.property
@pytest.mark.parametrize(
    ("ll", "expected_pv"),
    [(V1, alonzo_pv), (V2, vasil_pv), (V3, chang_pv), (V4, dijkstra_pv)],
)
@given(gen_pv=st.integers(min_value=-(2**63), max_value=2**63 - 1))
def test_ledger_language_not_before_but_after(ll, expected_pv, gen_pv):
    """``testLedgerLanguages`` / ``prop_notBeforeButAfter`` (Spec/Versions.hs:104-131).

    At the table level: ``ll`` is available at ``gen_pv`` exactly when
    ``gen_pv >= expected_pv`` (``deserialiseScript`` raises
    ``LedgerLanguageNotAvailableError`` otherwise; that call is 5.7's).
    """
    assert (ll in ledger_languages_available_in(gen_pv)) == (gen_pv >= expected_pv)


@pytest.mark.property
@given(
    pv_a=st.integers(min_value=-(2**63), max_value=2**63 - 1),
    pv_b=st.integers(min_value=-(2**63), max_value=2**63 - 1),
)
def test_protocol_versions_add_but_never_remove_ledger_languages(pv_a, pv_b):
    """``protocol-versions can add but not remove ledger languages`` (Spec/Versions.hs:113-114)."""
    if pv_a < pv_b:
        assert ledger_languages_available_in(pv_a) <= ledger_languages_available_in(pv_b)


def _plc_ok(plcv, ll, pv) -> bool:
    """``mkTestTerm`` succeeds: the language exists at ``pv`` and allows ``plcv`` there."""
    return ll in ledger_languages_available_in(pv) and plcv in plc_versions_available_in(ll, pv)


@pytest.mark.parametrize(
    ("plcv", "ll", "first_good"),
    [
        # "v1.0.0 availability" (Spec/Versions.hs:153-159)
        (PLC_VERSION_100, V1, alonzo_pv),
        (PLC_VERSION_100, V2, vasil_pv),
        (PLC_VERSION_100, V3, chang_pv),
        (PLC_VERSION_100, V4, dijkstra_pv),
        # "v1.1.0 availability" (:160-166)
        (PLC_VERSION_110, V1, van_rossem_pv),
        (PLC_VERSION_110, V2, van_rossem_pv),
        (PLC_VERSION_110, V3, chang_pv),
        (PLC_VERSION_110, V4, dijkstra_pv),
        # "v1.2.0 availability" (:167-173)
        (PLC_VERSION_120, V1, dijkstra_pv),
        (PLC_VERSION_120, V2, dijkstra_pv),
        (PLC_VERSION_120, V3, dijkstra_pv),
        (PLC_VERSION_120, V4, dijkstra_pv),
    ],
)
def test_plutus_core_language_versions(plcv, ll, first_good):
    """``testLanguageVersions`` / ``testOkFrom`` (Spec/Versions.hs:135-173), over ``allPVs``."""
    for pv in ALL_PVS:
        assert _plc_ok(plcv, ll, pv) == (pv >= first_good), (plcv, ll.name, pv)


_B1, _B2, _B3, _B4A, _B4B, _B5, _B6, _B7 = (
    set(BATCH1),
    set(BATCH2),
    set(BATCH3),
    set(BATCH4A),
    set(BATCH4B),
    set(BATCH5),
    set(BATCH6),
    set(BATCH7),
)
_ALL = _B1 | _B2 | _B3 | _B4A | _B4B | _B5 | _B6 | _B7
_ALL_BUT_7 = _ALL - _B7

# ``testPermittedBuiltins`` (Spec/Versions.hs:255-329): (LL, PV) -> expected good builtins.
PERMITTED_BUILTINS = {
    V1: {
        shelley_pv: set(),
        allegra_pv: set(),
        mary_pv: set(),
        alonzo_pv: _B1,
        vasil_pv: _B1,
        valentine_pv: _B1,
        chang_pv: _B1,
        plomin_pv: _B1,
        van_rossem_pv: _ALL_BUT_7,
        dijkstra_pv: _ALL_BUT_7,
    },
    V2: {
        shelley_pv: set(),
        allegra_pv: set(),
        mary_pv: set(),
        alonzo_pv: set(),
        vasil_pv: _B1 | _B2,
        valentine_pv: _B1 | _B2 | _B3,
        chang_pv: _B1 | _B2 | _B3,
        plomin_pv: _B1 | _B2 | _B3 | _B4B,
        van_rossem_pv: _ALL_BUT_7,
        dijkstra_pv: _ALL_BUT_7,
    },
    V3: {
        shelley_pv: set(),
        allegra_pv: set(),
        mary_pv: set(),
        alonzo_pv: set(),
        vasil_pv: set(),
        valentine_pv: set(),
        chang_pv: _B1 | _B2 | _B3 | _B4A | _B4B,
        plomin_pv: _B1 | _B2 | _B3 | _B4A | _B4B | _B5,
        van_rossem_pv: _ALL_BUT_7,
        dijkstra_pv: _ALL_BUT_7,
    },
    V4: {
        shelley_pv: set(),
        allegra_pv: set(),
        mary_pv: set(),
        alonzo_pv: set(),
        vasil_pv: set(),
        valentine_pv: set(),
        chang_pv: set(),
        plomin_pv: set(),
        van_rossem_pv: set(),
        dijkstra_pv: _ALL_BUT_7,
    },
}


@pytest.mark.parametrize(
    ("ll", "pv"), [(ll, pv) for ll, rows in PERMITTED_BUILTINS.items() for pv in rows]
)
def test_permitted_builtins(ll, pv):
    """``testPermittedBuiltins``: exactly the expected builtins pass ``checkBuiltin``.

    Haskell deserialises a one-builtin script per builtin and expects the
    good ones to decode and every other one (``allBuiltins \\\\ expectedGood``)
    to fail. A script decodes only if its ledger language exists at ``pv`` and
    its builtin is in ``builtinsAvailableIn ll pv``; the decoder half is 5.7's.
    """
    expected_good = PERMITTED_BUILTINS[ll][pv]
    allowed = builtins_available_in(ll, pv) if ll in ledger_languages_available_in(pv) else set()
    assert {f for f in _ALL if f in allowed} == expected_good
    assert {f for f in _ALL if f not in allowed} == _ALL - expected_good


# ``builtinsIntroducedIn_old`` (Spec/Versions.hs:345-463), transplanted verbatim.
_BUILTINS_INTRODUCED_IN_OLD = {
    (V1, alonzo_pv): {
        "AddInteger",
        "SubtractInteger",
        "MultiplyInteger",
        "DivideInteger",
        "QuotientInteger",
        "RemainderInteger",
        "ModInteger",
        "EqualsInteger",
        "LessThanInteger",
        "LessThanEqualsInteger",
        "AppendByteString",
        "ConsByteString",
        "SliceByteString",
        "LengthOfByteString",
        "IndexByteString",
        "EqualsByteString",
        "LessThanByteString",
        "LessThanEqualsByteString",
        "Sha2_256",
        "Sha3_256",
        "Blake2b_256",
        "VerifyEd25519Signature",
        "AppendString",
        "EqualsString",
        "EncodeUtf8",
        "DecodeUtf8",
        "IfThenElse",
        "ChooseUnit",
        "Trace",
        "FstPair",
        "SndPair",
        "ChooseList",
        "MkCons",
        "HeadList",
        "TailList",
        "NullList",
        "ChooseData",
        "ConstrData",
        "MapData",
        "ListData",
        "IData",
        "BData",
        "UnConstrData",
        "UnMapData",
        "UnListData",
        "UnIData",
        "UnBData",
        "EqualsData",
        "MkPairData",
        "MkNilData",
        "MkNilPairData",
    },
    (V2, vasil_pv): {"SerialiseData"},
    (V2, valentine_pv): {"VerifyEcdsaSecp256k1Signature", "VerifySchnorrSecp256k1Signature"},
    (V2, plomin_pv): {"IntegerToByteString", "ByteStringToInteger"},
    (V3, chang_pv): {
        "Bls12_381_G1_add",
        "Bls12_381_G1_neg",
        "Bls12_381_G1_scalarMul",
        "Bls12_381_G1_equal",
        "Bls12_381_G1_hashToGroup",
        "Bls12_381_G1_compress",
        "Bls12_381_G1_uncompress",
        "Bls12_381_G2_add",
        "Bls12_381_G2_neg",
        "Bls12_381_G2_scalarMul",
        "Bls12_381_G2_equal",
        "Bls12_381_G2_hashToGroup",
        "Bls12_381_G2_compress",
        "Bls12_381_G2_uncompress",
        "Bls12_381_millerLoop",
        "Bls12_381_mulMlResult",
        "Bls12_381_finalVerify",
        "Keccak_256",
        "Blake2b_224",
        "IntegerToByteString",
        "ByteStringToInteger",
    },
    (V3, plomin_pv): {
        "AndByteString",
        "OrByteString",
        "XorByteString",
        "ComplementByteString",
        "ReadBit",
        "WriteBits",
        "ReplicateByte",
        "ShiftByteString",
        "RotateByteString",
        "CountSetBits",
        "FindFirstSetBit",
        "Ripemd_160",
    },
}


def _builtins_available_in_old(this_ll, this_pv) -> set[str]:
    out: set[str] = set()
    for (ll, pv), funs in _BUILTINS_INTRODUCED_IN_OLD.items():
        if ll <= this_ll and pv <= this_pv:
            out |= funs
    return out


def test_builtin_availability_compatibility():
    """``Old and new versions of builtinsAvailableIn are compatible`` (Spec/Versions.hs:342-486)."""
    for pv in range(shelley_pv, plomin_pv + 1):
        for ll in ledger_languages_available_in(pv):
            assert builtins_available_in(ll, pv) == _builtins_available_in_old(ll, pv), (ll, pv)
