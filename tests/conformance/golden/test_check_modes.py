"""The check mode of each extra-root golden, re-derived from the Haskell sources (m7.0.4b).

:func:`vibe.tools.conformance.golden.check_mode` decides per file whether
vibe must round-trip it, only decode it, or has nothing to check because no
Haskell test reads it (``UNREAD``). Those tables are hand-written, so these
tests settle them from the vendored Haskell test sources at the 11.2.4 pins:

* Byron (``eras/byron/{ledger/impl,crypto}/testlib``): every golden path
  literal and the helper whose definition it sits in. ``goldenTestCBOR`` /
  ``goldenTestCBORExplicit`` / ``filledInGoldenTestCBOR`` round-trip a hex dump
  (cardano-ledger-binary ``Vintage/Helpers/GoldenRoundTrip.hs:111-155``);
  ``deprecatedGoldenDecode`` (:177-182) and the ``*JSONDec`` helpers only
  decode. A file no source names is unread.
* cardano-base ``cardano-binary/test/golden``: no source in cardano-base
  names the files.
* Alonzo test suite (``Alonzo/Golden.hs``), cardano-ledger-api
  (``Api/State/QuerySpec.hs``) and the Shelley genesis
  (``Shelley/Serialisation/Golden/Genesis.hs``): each file is read, by the
  helper its kind's check mode stands for.
* m7.0.4's ``ledger/`` root (``eras/<era>/impl/golden``): each file is read by
  its era's test suite, except the Dijkstra ``translations.cbor`` (unread);
  the read translation goldens recompute a TxInfo (``CHECK_GAPS``).
* Every round-trip case: the helper that reads its file, and whether that
  helper also compares the decoded value with the Haskell example
  (``cborGoldenSpec``, ``cborAnnGoldenSpec``, ``aesonGoldenSpec``, the Byron
  ``goldenTestCBOR``) or bytes only (the consensus ``goldenTestCBOR``,
  ``itGoldenToJSON``, ``goldenJsonPParamsUpdateSpec``): the affected cases
  are exactly the ones ``check_gap`` sends to ``ROUND_TRIP_VALUE_GAP``.

A vendor bump that starts reading an unread file, or changes a helper, fails
here until the tables in ``golden.py`` are updated.
"""

from __future__ import annotations

import functools
import os
import re
from pathlib import Path

import pytest
from golden_support import MANIFEST, REPO

from vibe.tools.conformance.golden import (
    BYRON_DECODE_ONLY,
    DECODE_COMPARED,
    DECODE_GAPS,
    DECODE_ONLY_KINDS,
    UNREAD,
    check_mode,
    describe,
    hexdump_bytes,
)

pytestmark = pytest.mark.golden

LEDGER = REPO / "vendor/cardano-ledger"
BASE = REPO / "vendor/cardano-base"

_ROUND_TRIP = {"goldenTestCBOR", "goldenTestCBORExplicit", "filledInGoldenTestCBOR"}
_DECODE = {"deprecatedGoldenDecode", "goldenTestJSONDec", "goldenTestCanonicalJSONDec"}
_HELPER_RE = re.compile(
    r"\b(" + "|".join(sorted(_ROUND_TRIP | _DECODE, key=len, reverse=True)) + r")\b"
)


def _require(path: Path) -> Path:
    if not path.exists():
        msg = f"{path.relative_to(REPO)} missing: git submodule update --init"
        if os.environ.get("CI"):
            pytest.fail(msg)
        pytest.skip(msg)
    return path


def _byron_helpers(package: Path) -> dict[str, set[str]]:
    """Golden path literal -> helpers of the definitions that name it."""
    found: dict[str, set[str]] = {}
    for hs in sorted(_require(package / "testlib").rglob("*.hs")):
        text = hs.read_text()
        for m in re.finditer(r'"(golden/[^"]+)"', text):
            definition = text[text.rfind("\n\n", 0, m.start()) : m.start()]
            helpers = _HELPER_RE.findall(definition)
            assert helpers, f"{hs}: no golden helper reads {m[1]}"
            found.setdefault(m[1], set()).add(helpers[-1])
    return found


@pytest.mark.parametrize(
    ("prefix", "package"),
    [("byron-ledger", "eras/byron/ledger/impl"), ("byron-crypto", "eras/byron/crypto")],
)
def test_byron_check_modes_match_the_haskell_helpers(prefix: str, package: str) -> None:
    helpers = _byron_helpers(LEDGER / package)
    cases = [c for c in MANIFEST if c.startswith(f"{prefix}/")]
    assert cases
    for cid in cases:
        used = helpers.get("golden/" + cid.split("/", 1)[1], set())
        if not used:
            assert cid in UNREAD, f"{cid}: no Haskell test reads it, so it must be UNREAD"
            continue
        assert cid not in UNREAD, f"{cid} is read by {sorted(used)}"
        want = "decode" if used <= _DECODE else "round-trip"
        assert used <= _DECODE or used <= _ROUND_TRIP, (cid, used)
        assert check_mode(cid) == want, (cid, sorted(used))
        assert (cid in BYRON_DECODE_ONLY) == (
            want == "decode" and describe(cid).version != "json"
        ), cid


def test_cardano_binary_goldens_are_unread() -> None:
    cases = [c for c in MANIFEST if c.startswith("cardano-binary/")]
    assert len(cases) == 5
    sources = "\n".join(
        p.read_text(errors="replace") for p in sorted(_require(BASE).rglob("*.hs"))
    )
    for cid in cases:
        name = cid.rsplit("/", 1)[1]
        assert name not in sources, f"{name} is read by a cardano-base source"
        assert check_mode(cid) == "unread"


def test_every_unread_case_is_in_the_manifest() -> None:
    assert set(UNREAD) <= set(MANIFEST)
    assert BYRON_DECODE_ONLY <= set(MANIFEST)


def test_alonzo_test_suite_helpers() -> None:
    text = _require(
        LEDGER / "eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs"
    ).read_text()
    helper = {
        "block.cbor": ("cborAnnGoldenSpec", "round-trip"),
        "ValidityInterval.json": ("aesonGoldenSpec", "round-trip"),
        "IsValid.json": ("aesonGoldenSpec", "round-trip"),
        "FailureDescription.json": ("itGoldenToJSON", "round-trip"),
        "TagMismatchDescription.json": ("itGoldenToJSON", "round-trip"),
        "mainnet-alonzo-genesis.json": ("eitherDecodeFileStrict", "decode"),
        "hex-block-node-issue-4228.cbor": ("decodeFullAnnotator", "decode"),
    }
    cases = [c for c in MANIFEST if c.startswith("alonzo-suite/")]
    assert sorted(c.rsplit("/", 1)[1] for c in cases) == sorted(helper)
    for cid in cases:
        name = cid.rsplit("/", 1)[1]
        fn, mode = helper[name]
        at = text.index(f'"golden/{name}"')
        start = text.rfind("\n\n", 0, at)
        end = text.find("\n\n", at)
        assert fn in text[start:end], (name, fn)
        assert check_mode(cid) == mode, cid


def test_ledger_api_query_goldens_are_read() -> None:
    text = _require(
        LEDGER / "libs/cardano-ledger-api/test/Test/Cardano/Ledger/Api/State/QuerySpec.hs"
    ).read_text()
    # eraLedgerStateQueryGoldenSpec: cborGoldenSpec + itGoldenToJSON per query (:95-101).
    assert re.search(r"cborGoldenSpec getDataFileName \(goldenFilePath @era \"cbor\"", text)
    assert re.search(r"itGoldenToJSON getDataFileName \(goldenFilePath @era \"json\"", text)
    cases = [c for c in MANIFEST if c.startswith("ledger-api/")]
    assert len(cases) == 96
    for cid in cases:
        info = describe(cid)
        assert f'"{info.label}"' in text, cid
        assert check_mode(cid) == "round-trip", cid


def test_shelley_genesis_golden_is_decoded() -> None:
    text = _require(
        LEDGER
        / "eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/Serialisation/Golden/Genesis.hs"
    ).read_text()
    assert 'goldenTestJSON example =<< getDataFileName "test/Golden/ShelleyGenesis"' in text
    assert check_mode("shelley-suite/ShelleyGenesis") == "decode"


# Decode-only kinds: where the Haskell test reads the file and what it compares
# the decoded value with (Elder's decision of 2026-12-23: each one that compares
# more than vibe's decode is a gap in docs/specs/gap-analysis.md).
_DECODE_COMPARES = {
    "byron-ledger/json-genesis": (
        "eras/byron/ledger/impl/testlib/Test/Cardano/Chain/Genesis/Json.hs",
        "goldenTestCanonicalJSONDec\n    exampleGenesisData0",
    ),
    "byron-crypto/json": (
        "eras/byron/crypto/testlib/Test/Cardano/Crypto/Json.hs",
        "goldenTestJSONDec\n    exampleProtocolMagic4",
    ),
    "alonzo-suite/genesis-json": (
        "eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs",
        "deserialized `shouldBe` Right expectedGenesis",
    ),
    "alonzo-suite/min-fee-block": (
        "eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs",
        "Coin 1006053 `shouldBe` alonzoMinFeeTx pp firstTx",
    ),
    "shelley-suite/genesis-json": (
        "eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/Serialisation/Golden/Genesis.hs",
        "val @?= expected",
    ),
}


def test_every_decode_only_kind_is_a_gap_or_matches_haskell() -> None:
    decode_kinds = {describe(c).kind for c in MANIFEST if check_mode(c) == "decode"}
    byron_cbor = {describe(c).kind for c in BYRON_DECODE_ONLY}
    assert decode_kinds == set(DECODE_ONLY_KINDS) | byron_cbor
    # A gap exactly where the Haskell test compares the decoded value.
    assert set(DECODE_GAPS) | set(DECODE_COMPARED) == set(_DECODE_COMPARES)
    assert not set(DECODE_GAPS) & set(DECODE_COMPARED)
    assert set(DECODE_GAPS) | set(DECODE_COMPARED) | {"ledger/pparams-json"} == set(
        DECODE_ONLY_KINDS
    )


@pytest.mark.parametrize("kind", sorted(_DECODE_COMPARES))
def test_decode_gap_haskell_test_compares_the_value(kind: str) -> None:
    path, comparison = _DECODE_COMPARES[kind]
    assert comparison in _require(LEDGER / path).read_text(), (kind, path)


def test_pparams_json_and_byron_drop_decoders_only_decode() -> None:
    """The decode-only checks that are not gaps: Haskell compares nothing more."""
    core = _require(
        LEDGER / "libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Core/JSON.hs"
    ).read_text()
    assert "eitherDecodeFileStrict @(PParams era) >=> expectRightDeepExpr_" in core
    vintage = _require(
        LEDGER
        / "libs/cardano-ledger-binary/testlib/Test/Cardano/Ledger/Binary/Vintage/Helpers"
        / "GoldenRoundTrip.hs"
    ).read_text()
    body = vintage[vintage.index("deprecatedGoldenDecode lbl decoder path =") :]
    assert "decodeFullDecoder byronProtVer lbl decoder) bs === Just (Right ())" in body[:400]


@pytest.mark.parametrize(
    ("text", "data"),
    [
        ("1903e7\n", bytes.fromhex("1903e7")),
        ("00: 000102030405060708090a0b0c0d0e0f\n10: 10\n", bytes(range(17))),
    ],
)
def test_hexdump_bytes(text: str, data: bytes) -> None:
    assert hexdump_bytes(text) == data


def test_hexdump_rejects_a_wrong_offset() -> None:
    with pytest.raises(ValueError, match="offset"):
        hexdump_bytes("00: 000102030405060708090a0b0c0d0e0f\n11: 10\n")


def test_ledger_era_goldens_are_read() -> None:
    """Every ``eras/<era>/impl/golden`` file is read by its era's test suite, or is UNREAD.

    ``tx.cbor`` is read by ``ledgerEraTestMain`` (``cborAnnGoldenSpec ...
    "golden/tx.cbor"``, cardano-ledger-core ``testlib/Test/Cardano/Ledger/Era.hs``),
    which every era's ``test/Main.hs`` calls; the other files by a path literal in
    the era's own test sources. Dijkstra ships a ``translations.cbor`` that no
    test reads at the pin (only Alonzo, Babbage and Conway have a
    ``GoldenTranslation``).
    """
    era_hs = _require(LEDGER / "libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Era.hs")
    assert '"golden/tx.cbor"' in era_hs.read_text()
    cases = [c for c in MANIFEST if c.startswith("ledger/")]
    assert len(cases) == 22
    for cid in cases:
        era, _impl, _golden, fname = cid.split("/", 1)[1].split("/")
        sources = "\n".join(
            p.read_text() for p in sorted(_require(LEDGER / f"eras/{era}/impl/test").rglob("*.hs"))
        )
        read = (
            "ledgerEraTestMain" in sources
            if fname == "tx.cbor"
            else f'"golden/{fname}"' in sources
        )
        if read:
            assert cid not in UNREAD, f"{cid} is read by the {era} test suite"
        else:
            assert cid in UNREAD, f"{cid}: no {era} test reads it, so it must be UNREAD"
            assert check_mode(cid) == "unread", cid
            assert describe(cid).kind == "ledger/unread", cid


def test_translation_goldens_recompute_the_txinfo() -> None:
    """``GoldenTranslation`` decodes each instance, recomputes its TxInfo and compares.

    vibe's ``round-trip`` check never computes a TxInfo, so the read
    translation goldens check less than Haskell: a gap (``CHECK_GAPS``), like
    the decode-only ones.
    """
    from vibe.tools.conformance import golden

    text = _require(
        LEDGER / "eras/alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/Translation/Golden.hs"
    ).read_text()
    assert "assertEqual errorMessage expected $ toVersionedTxInfo slang actual" in text
    for era in ("Alonzo", "Babbage", "Conway"):
        spec = _require(
            LEDGER / f"eras/{era.lower()}/impl/test/Test/Cardano/Ledger/{era}/GoldenTranslation.hs"
        ).read_text()
        assert f"assertTranslationResultsMatchGolden @{era}Era" in spec, era
        assert check_mode(f"ledger/{era.lower()}/impl/golden/translations.cbor") == "round-trip"
    gaps = golden.CHECK_GAPS
    value_gaps = dict.fromkeys(golden.VALUE_GAP_KINDS, golden.ROUND_TRIP_VALUE_GAP)
    assert {
        **DECODE_GAPS,
        "ledger/translations": gaps["ledger/translations"],
        **value_gaps,
    } == dict(gaps)
    assert not set(golden.VALUE_GAP_KINDS) & ({"ledger/translations"} | set(DECODE_GAPS))


def test_crypto_vectors_and_leios_goldens_are_read() -> None:
    """No unread file hides in the cardano-base vectors or the ledger-binary goldens.

    The VRF vectors are named by ``Test.Crypto.VRF``, the BLS12-381 ones by
    ``Test.Crypto.EllipticCurve``; the ledger-binary ``GoldenSpec`` writes
    ``golden/Leios{Cert,Seat,Committee}PV<v>.cbor`` for v from 12 to
    ``MaxVersion``. Only consensus' own goldens are not re-derived: their file
    names come from the Haskell example values.
    """
    vrf = _require(BASE / "cardano-crypto-praos/testlib/Test/Crypto/VRF.hs").read_text()
    bls = _require(BASE / "cardano-crypto-class/testlib/Test/Crypto/EllipticCurve.hs").read_text()
    for cid in (c for c in MANIFEST if c.startswith(("vrf/", "bls/"))):
        name = cid.split("/", 1)[1]
        text = vrf if cid.startswith("vrf/") else bls
        needle = f'"{name}"' if cid.startswith("vrf/") else f'test_vectors/{name}"'
        assert needle in text, cid
    spec = _require(
        LEDGER / "libs/cardano-ledger-binary/test/Test/Cardano/Ledger/Binary/GoldenSpec.hs"
    ).read_text()
    version = _require(
        LEDGER / "libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Version.hs"
    ).read_text()
    max_version = int(re.search(r"^type MaxVersion = (\d+)$", version, re.M)[1])
    kinds = re.findall(r'"golden/(Leios\w+)PV" <> show', spec)
    assert len(kinds) == 3 and "forM_ [natVersion @12 .. maxBound]" in spec
    expected = {f"ledger-binary/{k}PV{v}.cbor" for k in kinds for v in range(12, max_version + 1)}
    assert {c for c in MANIFEST if c.startswith("ledger-binary/")} == expected


# ---------------------------------------------------------------------------
# The round-trip decoded-value gap (Elder's decision, 2026-12-23)
# ---------------------------------------------------------------------------
#
# vibe's ``round-trip`` check decodes the golden, re-encodes the value and
# compares bytes. Some Haskell helpers also assert that the decoded value
# equals the Haskell example; others compare bytes (or text) only. The tests
# below find, for every round-trip case, the helper that reads its file, and
# from the helper's definition whether it compares the decoded value. That set
# must be exactly the cases ``check_gap`` sends to ``ROUND_TRIP_VALUE_GAP``.

CONSENSUS = REPO / "vendor/ouroboros-consensus"
_CONSENSUS_GOLDEN = (
    CONSENSUS
    / "ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/Serialisation/Golden.hs"
)
_BINARY_TESTLIB = LEDGER / "libs/cardano-ledger-binary/testlib/Test/Cardano/Ledger/Binary"
_LEDGER_GOLDEN = _BINARY_TESTLIB / "Golden.hs"
_ROUND_TRIP_HS = _BINARY_TESTLIB / "RoundTrip.hs"
_VINTAGE = _BINARY_TESTLIB / "Vintage/Helpers/GoldenRoundTrip.hs"
_BASE_ROUND_TRIP = BASE / "cardano-binary/testlib/Test/Cardano/Binary/Helpers/GoldenRoundTrip.hs"
_CORE_TESTLIB = LEDGER / "libs/cardano-ledger-core/testlib/Test/Cardano/Ledger"
_COMMON = _CORE_TESTLIB / "Common.hs"
_CORE_JSON = _CORE_TESTLIB / "Core/JSON.hs"
_MEMPOOL_CBOR = LEDGER / "eras/byron/ledger/impl/testlib/Test/Cardano/Chain/MempoolPayload/CBOR.hs"

_ROUND_TRIP_MODES = ("round-trip", "round-trip+hash")


def _definition(path: Path, name: str) -> str:
    """The top-level definition ``name`` in ``path``: its signature up to the next one."""
    text = _require(path).read_text()
    start = text.index(f"\n{name} ::") + 1
    nxt = re.compile(r"^\w+ ::", re.M).search(text, start + len(name) + 3)
    lines = text[start : nxt.start() if nxt else len(text)].splitlines()
    while lines and (not lines[-1].strip() or lines[-1].startswith("--")):
        lines.pop()  # the next definition's haddock comment
    return "\n".join(lines)


# Helpers that compare the decoded value with the Haskell example: the chain of
# definitions from the helper to the equality, each with the call or assertion
# it must contain.
_VALUE_CHAINS: dict[str, list[tuple[Path, str, str]]] = {
    "cborAnnGoldenSpec": [
        (_LEDGER_GOLDEN, "cborAnnGoldenSpec", "goldenForToCBOR goldenFileName a"),
        (_LEDGER_GOLDEN, "cborAnnGoldenSpec", "roundTripAnnRangeExpectation version version a"),
        (
            _ROUND_TRIP_HS,
            "roundTripAnnRangeExpectation",
            "Right tDecoded -> tDecoded `shouldBe` t",
        ),
    ],
    "cborGoldenSpec": [
        (_LEDGER_GOLDEN, "cborGoldenSpec", "goldenForEncCBOR goldenFileName version a"),
        (_LEDGER_GOLDEN, "cborGoldenSpec", "roundTripCborRangeExpectation version version a"),
        (
            _ROUND_TRIP_HS,
            "roundTripCborRangeExpectation",
            "roundTripRangeExpectation (cborTrip @t)",
        ),
        (_ROUND_TRIP_HS, "roundTripRangeExpectation", "Right tDecoded -> tDecoded `shouldBe` t"),
    ],
    "aesonGoldenSpec": [
        (_COMMON, "aesonGoldenSpec", "goldenForToJSON goldenFileName a"),
        (_COMMON, "aesonGoldenSpec", "roundTripAesonProperty a"),
        (_COMMON, "roundTripAesonProperty", "produced `shouldBeExpr` expected"),
    ],
    **{
        f"{origin}:goldenTestCBOR": [
            (path, "goldenTestCBOR", "goldenTestCBORExplicit"),
            (path, "goldenTestCBORExplicit", "goldenTestExplicit"),
            (path, "goldenTestExplicit", "compareHexDump bs bs'"),
            (path, "goldenTestExplicit", "fmap decode target === Just (Right x)"),
        ]
        for origin, path in (("vintage", _VINTAGE), ("cardano-base", _BASE_ROUND_TRIP))
    },
    # Chain/Block/CBOR.hs:93-99 reads the Byron header through the explicit variant.
    "vintage:goldenTestCBORExplicit": [
        (_VINTAGE, "goldenTestCBORExplicit", "goldenTestExplicit"),
        (_VINTAGE, "goldenTestExplicit", "fmap decode target === Just (Right x)"),
    ],
    # A second read of each mempool payload golden (Chain/MempoolPayload/CBOR.hs:66-84).
    "vintage:filledInGoldenTestCBOR": [
        (_MEMPOOL_CBOR, "filledInGoldenTestCBOR", "goldenTestCBORExplicit"),
        (_VINTAGE, "goldenTestCBORExplicit", "goldenTestExplicit"),
        (_VINTAGE, "goldenTestExplicit", "fmap decode target === Just (Right x)"),
    ],
}

# Helpers that compare bytes (or text) only: the definition, the comparison it
# makes, and what it would need to compare a value (none of which it has).
_BYTES_ONLY: dict[str, tuple[Path, str, str, tuple[str, ...]]] = {
    "consensus:goldenTestCBOR": (
        _CONSENSUS_GOLDEN,
        "goldenTestCBOR",
        "actualValue = CBOR.toStrictByteString (enc example)",
        ("Eq a", "Decoder", "DecCBOR", "FromCBOR"),
    ),
    "itGoldenToJSON": (
        _COMMON,
        "itGoldenToJSON",
        "goldenForToJSON goldenFileName a",
        ("Eq a", "FromJSON", "roundTrip"),
    ),
    "goldenJsonPParamsUpdateSpec": (
        _CORE_JSON,
        "goldenJsonPParamsUpdateSpec",
        "encoded `shouldBe` fileContent",
        ("eitherDecode", "parseJSON", "FromJSON"),
    ),
}

# The translation goldens compare a recomputed TxInfo, not a decoded example:
# their own gap (test_translation_goldens_recompute_the_txinfo).
_TRANSLATION = "assertTranslationResultsMatchGolden"


@pytest.mark.parametrize("helper", sorted(_VALUE_CHAINS))
def test_value_comparing_helpers_assert_the_decoded_value(helper: str) -> None:
    for path, name, needle in _VALUE_CHAINS[helper]:
        assert needle in _definition(path, name), (helper, path.relative_to(REPO), name, needle)


@pytest.mark.parametrize("helper", sorted(_BYTES_ONLY))
def test_bytes_only_helpers_compare_no_value(helper: str) -> None:
    path, name, comparison, absent = _BYTES_ONLY[helper]
    body = _definition(path, name)
    assert comparison in body, (helper, comparison)
    for word in absent:
        assert word not in body, (helper, word)


def test_consensus_golden_tests_use_goldentestcbor() -> None:
    body = _definition(_CONSENSUS_GOLDEN, "goldenTests")
    assert "goldenTestCBOR testName' example enc (goldenFolder </> testName') mCDDL" in body
    for name in ("goldenTest_SerialiseDisk", "goldenTest_SerialiseNodeToNode"):
        assert "goldenTests" in _definition(_CONSENSUS_GOLDEN, name), name
    assert "goldenTests" in _definition(_CONSENSUS_GOLDEN, "goldenTest_SerialiseNodeToClient")


# The Byron golden helpers, by the name the Byron test modules call them.
_BYRON_HELPERS = (
    "goldenTestCBOR",
    "goldenTestCBORExplicit",
    "filledInGoldenTestCBOR",
    "deprecatedGoldenDecode",
)


@functools.cache
def _byron_golden_calls(package: Path) -> dict[str, frozenset[str]]:
    """Golden path literal -> every ``origin:helper`` call that reads it.

    The helper is the head of the top-level binding that holds the literal (as
    in ``goldenFoo = goldenTestCBOR exampleFoo "golden/..."``); the origin is
    the GoldenRoundTrip module (vintage or cardano-base) the module imports.
    """
    found: dict[str, set[str]] = {}
    for hs in sorted(_require(package / "testlib").rglob("*.hs")):
        text = hs.read_text()
        imports = re.findall(
            r"^import Test\.Cardano\.(Ledger\.Binary\.Vintage|Binary)\.Helpers\.GoldenRoundTrip\b",
            text,
            re.M,
        )
        if not imports:
            continue  # the JSON decode tests (Genesis/Json.hs, Crypto/Json.hs)
        assert len(imports) == 1, f"{hs}: {len(imports)} GoldenRoundTrip imports"
        origin = "cardano-base" if imports[0] == "Binary" else "vintage"
        for m in re.finditer(r'"(golden/[^"]+)"', text):
            binding = list(re.finditer(r"^\w[^\n]*$", text[: m.start()], re.M))[-1]
            body = text[binding.start() : m.start()].split("=", 1)[1]
            head = re.match(r"\s*(?:withFrozenCallStack \$\s*)?(\w+)", body)
            assert head and head[1] in _BYRON_HELPERS, (hs.name, m[1], body[:80])
            found.setdefault(m[1], set()).add(f"{origin}:{head[1]}")
    return {path: frozenset(helpers) for path, helpers in found.items()}


def _round_trip_helpers(cid: str) -> frozenset[str]:
    """Every Haskell helper that reads a round-trip case's file, from the vendored sources."""
    prefix, rel = cid.split("/", 1)
    name = rel.rsplit("/", 1)[-1]

    def calls(pattern: str, text: str, flags: int = 0) -> frozenset[str]:
        found = frozenset(re.findall(pattern, text, flags))
        assert found, (cid, pattern)
        return found

    if prefix in ("cardano", "shelley", "byron"):
        return frozenset({"consensus:goldenTestCBOR"})
    if prefix in ("byron-ledger", "byron-crypto"):
        package = "eras/byron/ledger/impl" if prefix == "byron-ledger" else "eras/byron/crypto"
        return _byron_golden_calls(LEDGER / package)["golden/" + rel]
    if prefix == "ledger":
        era = rel.split("/", 1)[0]
        if name == "translations.cbor":
            return frozenset({_TRANSLATION})
        if name == "tx.cbor":
            era_hs = _require(_CORE_TESTLIB / "Era.hs").read_text()
            return calls(r'(\w+)\s+\(mkEraFullPath @era\)\s+"golden/tx\.cbor"', era_hs)
        sources = "\n".join(
            p.read_text() for p in sorted(_require(LEDGER / f"eras/{era}/impl/test").rglob("*.hs"))
        )
        return calls(
            rf'beforeAll \(getDataFileName "golden/{re.escape(name)}"\) \$\s+(\w+)', sources
        )
    if prefix == "ledger-binary":
        spec = _require(
            LEDGER / "libs/cardano-ledger-binary/test/Test/Cardano/Ledger/Binary/GoldenSpec.hs"
        ).read_text()
        kind = describe(cid).kind.split("/", 1)[1]
        return calls(rf'"golden/{kind}PV".*?(\w+) getDataFileName fileName', spec, re.S)
    if prefix == "alonzo-suite":
        text = _require(
            LEDGER / "eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs"
        ).read_text()
        return calls(rf'(\w+)\s+getDataFileName\s+"golden/{re.escape(name)}"', text)
    if prefix == "ledger-api":
        text = _require(
            LEDGER / "libs/cardano-ledger-api/test/Test/Cardano/Ledger/Api/State/QuerySpec.hs"
        ).read_text()
        fmt = rel.split("/")[1]
        return calls(rf'(\w+) getDataFileName \(goldenFilePath @era "{fmt}"', text)
    raise AssertionError(f"{cid}: no Haskell helper known for a round-trip case of {prefix!r}")


def test_round_trip_value_gap_is_rederived_from_the_haskell_helpers() -> None:
    from vibe.tools.conformance import golden

    affected: set[str] = set()
    for cid in MANIFEST:
        if check_mode(cid) not in _ROUND_TRIP_MODES:
            assert golden.check_gap(cid) != golden.ROUND_TRIP_VALUE_GAP, cid
            continue
        helpers = _round_trip_helpers(cid)
        if helpers == {_TRANSLATION}:
            assert golden.check_gap(cid) == golden.CHECK_GAPS["ledger/translations"], cid
            continue
        assert helpers <= set(_VALUE_CHAINS) | set(_BYTES_ONLY), (cid, helpers)
        # A file is affected when any Haskell helper that reads it compares the value.
        if helpers & set(_VALUE_CHAINS):
            affected.add(cid)
        want = golden.ROUND_TRIP_VALUE_GAP if cid in affected else None
        assert golden.check_gap(cid) == want, (cid, helpers)
    kinds = {describe(c).kind for c in affected}
    assert kinds == set(golden.VALUE_GAP_KINDS)
    assert kinds == {k for k, a in golden.CHECK_GAPS.items() if a == golden.ROUND_TRIP_VALUE_GAP}
    assert len(affected) == 138


def test_check_gap_follows_check_gaps() -> None:
    """Every case of a decode-gap or translations kind points at that kind's gap; unread at none."""
    from vibe.tools.conformance import golden

    for cid in MANIFEST:
        kind = describe(cid).kind
        if cid in UNREAD:
            assert golden.check_gap(cid) is None, cid
        elif kind in DECODE_GAPS or kind == "ledger/translations":
            assert golden.check_gap(cid) == golden.CHECK_GAPS[kind], cid


def test_byron_helper_is_read_from_the_call_that_reads_each_file() -> None:
    """Each Byron golden's helper comes from the call that reads it, not from its module.

    The Byron round-trip modules call several helpers: ``goldenTestCBOR``,
    ``goldenTestCBORExplicit`` (``Chain/Block/CBOR.hs:93-99``) and the local
    ``filledInGoldenTestCBOR`` (``Chain/MempoolPayload/CBOR.hs:66-84``, a second
    read of each mempool payload golden). Every one must be a known helper whose
    value check is verified, so a vendor bump that reads a file through another
    helper fails here.
    """
    assert _round_trip_helpers("byron-ledger/cbor/block/Header") == {
        "vintage:goldenTestCBORExplicit"
    }
    assert _round_trip_helpers("byron-ledger/cbor/mempoolpayload/MempoolPayload1") == {
        "vintage:goldenTestCBOR",
        "vintage:filledInGoldenTestCBOR",
    }
    assert _round_trip_helpers("byron-ledger/cbor/common/Lovelace") == {
        "cardano-base:goldenTestCBOR"
    }
    used = {
        h
        for cid in MANIFEST
        if cid.startswith(("byron-ledger/", "byron-crypto/"))
        and check_mode(cid) in _ROUND_TRIP_MODES
        for h in _round_trip_helpers(cid)
    }
    assert used == {
        "vintage:goldenTestCBOR",
        "vintage:goldenTestCBORExplicit",
        "vintage:filledInGoldenTestCBOR",
        "cardano-base:goldenTestCBOR",
    }
    assert used <= set(_VALUE_CHAINS)
