"""The facade's plutus-ledger-api tables track vibe's vendored Haskell plutus.

The tables vibe imports through :mod:`vibe.cardano.core_types` (which ledger
languages, Plutus Core versions and builtins exist at each protocol version,
``maxBoundsByPV``, the four ``ParamName`` enums, ``CostModelApplyWarn``) are
owned by the uplc fork. The fork's suite checks them against a frozen copy
of the plutus 1.71.0.0 sources in ``vendor/uplc/tests/plutus_sources/1.71.0.0``.
vibe's pytest never runs that suite, so these checks keep a ``vendor/plutus``
bump from leaving the facade stale while CI stays green:

* **drift guard**: every Haskell file of the fork's snapshot is byte-identical
  to the same path under ``vendor/plutus``. When this fails, the plutus pin
  moved: bump the uplc fork's snapshot and tables first (its tests then
  re-check them), then the ``vendor/uplc`` pin.
* **re-parse**: the parts of ``PlutusLedgerApi.Common.{Versions,ProtocolVersions}``
  and ``PlutusLedgerApi.V{1,2,3,4}.ParamName`` that a simple parse can read
  are re-read from ``vendor/plutus`` and compared with the facade. These do
  not need the fork's snapshot, so they keep guarding after ``vendor/uplc``
  goes away (module 5.10), when the drift guard must be replaced.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from vibe.cardano import core_types
from vibe.cardano.core_types import (
    INT_MAX_BOUND,
    KNOWN_PVS,
    PlutusLedgerLanguage,
    ledger_language_introduced_in,
    param_names,
)

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[4]
PLUTUS = ROOT / "vendor/plutus"
SNAPSHOT = ROOT / "vendor/uplc/tests/plutus_sources/1.71.0.0"
PLA = PLUTUS / "plutus-ledger-api/src/PlutusLedgerApi"
VERSIONS_HS = PLA / "Common/Versions.hs"
PROTOCOL_VERSIONS_HS = PLA / "Common/ProtocolVersions.hs"

needs_plutus = pytest.mark.skipif(
    not VERSIONS_HS.exists(), reason="vendor/plutus submodule not checked out"
)


def _snapshot_files() -> list[str]:
    """Repo-relative paths (inside plutus) of the Haskell files the fork froze."""
    return sorted(
        str(f.relative_to(SNAPSHOT))
        for top in ("plutus-core", "plutus-ledger-api")
        for f in (SNAPSHOT / top).rglob("*")
        if f.is_file()
    )


def _snake(camel: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", camel).lower()


def _haskell_pvs() -> dict[str, int]:
    """``fooPV = MajorProtocolVersion N`` (ProtocolVersions.hs), as ``foo_pv -> N``."""
    src = PROTOCOL_VERSIONS_HS.read_text()
    pvs = {
        f"{_snake(name)}_pv": int(n)
        for name, n in re.findall(r"^(\w+)PV = MajorProtocolVersion (\d+)$", src, re.M)
    }
    assert re.search(r"^futurePV = MajorProtocolVersion maxBound$", src, re.M)
    pvs["future_pv"] = INT_MAX_BOUND
    newest = re.search(r"^newestPV = (\w+)PV$", src, re.M).group(1)
    pvs["newest_pv"] = pvs[f"{_snake(newest)}_pv"]
    return pvs


def _haskell_enum(src: str, data: str) -> list[str]:
    """The nullary constructors of ``data <data>`` in declaration order."""
    body = re.search(rf"^data {data}\s*\n(.*?)^\s*deriving", src, re.M | re.S).group(1)
    body = re.sub(r"--[^\n]*", "", body)
    return re.findall(r"[=|]\s*([A-Za-z][\w']*)", body)


# --- drift guard: the fork's snapshot is vendor/plutus -----------------------------


@needs_plutus
def test_uplc_plutus_snapshot_matches_vendored_plutus():
    """Every file the uplc fork's tests read is byte-identical in ``vendor/plutus``."""
    assert SNAPSHOT.is_dir(), (
        "the uplc fork's plutus snapshot is gone; replace this drift guard "
        "(module 5.10 removes vendor/uplc)"
    )
    files = _snapshot_files()
    assert len(files) >= 13, files
    stale = [f for f in files if (SNAPSHOT / f).read_bytes() != (PLUTUS / f).read_bytes()]
    assert not stale, (
        "vendor/plutus moved past the uplc fork's plutus 1.71.0.0 snapshot; update the "
        f"fork's tables and snapshot, then vendor/uplc: {stale}"
    )


# --- re-parse: PlutusLedgerApi.Common ----------------------------------------------


@needs_plutus
def test_named_protocol_versions():
    """``shelleyPV`` .. ``dijkstraPV``, ``newestPV`` and ``futurePV`` (ProtocolVersions.hs:51-125)."""
    pvs = _haskell_pvs()
    assert len(pvs) == 12, pvs
    assert {name: getattr(core_types, name) for name in pvs} == pvs


@needs_plutus
def test_known_pvs():
    """``knownPVs`` lists the named PVs in order (ProtocolVersions.hs:96-108)."""
    src = PROTOCOL_VERSIONS_HS.read_text()
    body = re.search(r"^knownPVs =\s*\n\s*\[(.*?)\]", src, re.M | re.S).group(1)
    pvs = _haskell_pvs()
    assert KNOWN_PVS == tuple(pvs[f"{_snake(n)}_pv"] for n in re.findall(r"(\w+)PV", body))


@needs_plutus
def test_plutus_ledger_language_constructors():
    """``data PlutusLedgerLanguage``: names and ``fromEnum`` order (Versions.hs:93-102)."""
    cons = _haskell_enum(VERSIONS_HS.read_text(), "PlutusLedgerLanguage")
    assert [(m.name, m.value) for m in PlutusLedgerLanguage] == [
        (c, i) for i, c in enumerate(cons)
    ]


@needs_plutus
def test_ledger_language_introduced_in():
    """``ledgerLanguageIntroducedIn`` (Versions.hs:109-114)."""
    src = VERSIONS_HS.read_text()
    body = re.search(r"^ledgerLanguageIntroducedIn = \\case\n(.*?)\n\n", src, re.M | re.S).group(1)
    pvs = _haskell_pvs()
    table = {lang: pvs[f"{_snake(pv)}_pv"] for lang, pv in re.findall(r"(\w+) -> (\w+)PV", body)}
    assert {m.name: ledger_language_introduced_in(m) for m in PlutusLedgerLanguage} == table


# --- re-parse: PlutusLedgerApi.V<n>.ParamName --------------------------------------


@needs_plutus
@pytest.mark.parametrize("lang", list(PlutusLedgerLanguage), ids=lambda m: m.name)
def test_param_names(lang):
    """``showParamName <$> enumerate @V<n>.ParamName``, in order (V<n>/ParamName.hs).

    ``showParamName`` of a nullary constructor lowers its head and turns ``'``
    into ``-`` (``lowerKebab``, Common/ParamName.hs).
    """
    n = lang.value + 1
    cons = _haskell_enum((PLA / f"V{n}/ParamName.hs").read_text(), "ParamName")
    assert param_names(lang) == tuple(c[0].lower() + c[1:].replace("'", "-") for c in cons)
