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

A vendor bump that starts reading an unread file, or changes a helper, fails
here until the tables in ``golden.py`` are updated.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from golden_support import MANIFEST, REPO

from vibe.tools.conformance.golden import (
    BYRON_DECODE_ONLY,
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
    assert set(DECODE_GAPS) == set(_DECODE_COMPARES)
    assert set(DECODE_GAPS) | {"ledger/pparams-json"} == set(DECODE_ONLY_KINDS)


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
    assert {**DECODE_GAPS, "ledger/translations": gaps["ledger/translations"]} == dict(gaps)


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
