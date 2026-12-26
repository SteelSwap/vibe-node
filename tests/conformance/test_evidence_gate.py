"""The conformance CI gate (m7.0.15; EVID-4, EVID-11).

CI is the one ``tests.yml`` job; the gate lives inside it as these tests and the
``vibe.tools.conformance.divergences`` plugin (frozen evidence never skips,
only the registry may expect a failure, ``xfail_strict``). Three checks:

1. **CI runs all the evidence.** The job's pytest command and the pytest
   configuration select every test path; only ``tcp`` and ``tests/benchmark``
   are left out, and neither holds evidence.
2. **Evidence names a pinned Haskell build** (:mod:`vibe.tools.conformance.provenance`).
   Every frozen record names a pinned image, or the release binary's
   ``--version`` at the pinned rev; every frozen file is covered by a record.
3. **The self-referential tests EVID-11 named stay gone** (review §3.14), each
   replaced by a check against Haskell's own output.

Haskell analogue: the Haskell repositories gate a PR on their golden, CDDL
and property suites with known failures as tasty ``expectFailBecause``
(vendor/ouroboros-consensus/.github/workflows/ci.yml runs the test suites;
the goldens sit at the commit that wrote them).
"""

from __future__ import annotations

import re
import shlex
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import pytest

from vibe.tools.conformance import provenance as prov

ROOT = Path(__file__).resolve().parents[2]
RECORDS = prov.provenance_records(ROOT)
EVIDENCE_DIRS: dict[str, list[str]] = defaultdict(list)
for _f in prov.evidence_files(ROOT):
    EVIDENCE_DIRS[str(PurePosixPath(_f).parent)].append(_f)
UNCOVERED = set(prov.uncovered(ROOT, RECORDS))


# --- 1. CI runs all the evidence -------------------------------------------------------


def _ci_pytest_argv() -> list[str]:
    runs = [
        line.split("run:", 1)[1].strip()
        for line in (ROOT / ".github/workflows/tests.yml").read_text().splitlines()
        if line.strip().startswith("run:") and "pytest" in line
    ]
    assert len(runs) == 1, f"tests.yml must run pytest once, found {runs}"
    argv = shlex.split(runs[0])
    return argv[argv.index("pytest") + 1 :]


def test_ci_pytest_command_selects_everything() -> None:
    """The unit job deselects nothing but ``tests/benchmark`` and keeps the plugin."""
    argv = _ci_pytest_argv()
    banned = ("-m", "-k", "--deselect", "--noconftest", "--runxfail", "-x", "--lf", "--sw")
    for arg in argv:
        assert arg.split("=", 1)[0] not in banned, f"tests.yml narrows the run with {arg!r}"
        if arg.startswith("--ignore"):
            assert arg.split("=", 1)[1].rstrip("/") == "tests/benchmark", arg
    plugins_off = [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "-p"]
    assert all(p.startswith("no:") for p in plugins_off)
    assert not any("divergences" in p or "conformance" in p for p in plugins_off)


def test_pytest_configuration_collects_every_test_tree() -> None:
    """The ``testpaths`` cover ``tests/`` and every package suite; ``addopts`` drops only tcp."""
    ini = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]
    suites = {f"packages/{p.parent.name}/tests" for p in ROOT.glob("packages/*/tests/..")}
    suites = {s for s in suites if (ROOT / s).is_dir()}
    assert {"tests", *suites} <= set(ini["testpaths"])
    addopts = shlex.split(ini["addopts"])
    assert addopts[addopts.index("-m") + 1] == "not tcp"
    assert addopts.count("-m") == 1
    assert not any(a.startswith(("--ignore", "--deselect", "-k")) for a in addopts)
    assert ini["xfail_strict"] is True
    assert '"vibe.tools.conformance.divergences"' in (ROOT / "conftest.py").read_text()


def test_benchmarks_hold_no_evidence() -> None:
    """``tests/benchmark`` is the one ignored tree: no oracle marker may live there."""
    marker = re.compile(r"pytest\.mark\.(golden|conformance|oracle|devnet)\b")
    offenders = [
        str(p.relative_to(ROOT))
        for p in sorted((ROOT / "tests/benchmark").rglob("*.py"))
        if marker.search(p.read_text())
    ]
    assert not offenders


# --- 2. evidence names a pinned Haskell build ------------------------------------------


def test_pins_are_read() -> None:
    """The pin set holds the clients' pins (e.g. the e5 ledger oracle) and the rev is a commit."""
    pins = prov.pinned_image_ids(ROOT)
    assert "sha256:f75505101b61bb5812cc71b2eb3a2e532f8b89841119dee4d2adff782fbc3060" in pins
    assert "sha256:66690566d32fb64989f0a1747fa7db48222e9764daf6ff72b5bab7bd3a3c5496" in pins
    assert re.fullmatch(r"[0-9a-f]{40}", prov.pinned_node_rev(ROOT))
    assert len(RECORDS) > 50


def test_pins_name_only_haskell_builds() -> None:
    """A results README's vibe-node image and the oracle's base image are not pins.

    ``infra/devnet/results/m7.0.14/README.md`` records the chaos run's
    ``vibe-devnet-chaos-vibe:local`` image; ``infra/haskell-oracle/README.md``
    records the ``debian:trixie-slim`` base. A record naming either must not
    pass as tied to a pinned Haskell build.
    """
    pins = prov.pinned_image_ids(ROOT)
    vibe_chaos = "sha256:af3d98c377082b3410f4e91eecf7422bb7479ffc16cb940030e2aecd7bc16606"
    debian_base = "sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979"
    assert vibe_chaos in (ROOT / "infra/devnet/results/m7.0.14/README.md").read_text()
    assert debian_base in (ROOT / "infra/haskell-oracle/README.md").read_text()
    assert vibe_chaos not in pins
    assert debian_base not in pins
    record = prov.Record("x.meta.json", {"image_id": vibe_chaos})
    assert prov.check_record(record, pins, prov.pinned_node_rev(ROOT))


def test_input_exemptions_match_files() -> None:
    """Every :data:`~vibe.tools.conformance.provenance.INPUTS` prefix still names files."""
    files = prov.tracked_files(ROOT)
    for prefix in prov.INPUTS:
        assert any(f.startswith(prefix) for f in files), prefix


@pytest.mark.parametrize("path", sorted(RECORDS))
def test_record_is_tied_to_a_pinned_haskell_build(path: str) -> None:
    problems = prov.check_record(
        RECORDS[path], prov.pinned_image_ids(ROOT), prov.pinned_node_rev(ROOT)
    )
    assert not problems, f"{path}: " + "; ".join(problems)


@pytest.mark.parametrize("directory", sorted(EVIDENCE_DIRS))
def test_evidence_has_a_provenance_record(directory: str) -> None:
    missing = sorted(f for f in EVIDENCE_DIRS[directory] if f in UNCOVERED)
    assert not missing, f"frozen evidence with no provenance record: {missing}"


# --- 3. EVID-11: the self-referential tests stay gone ----------------------------------


@dataclass(frozen=True)
class Retired:
    """A test (or inlined check) that encoded non-Haskell behaviour, and what replaced it.

    ``replacement`` lists the checks against Haskell (goldens, oracle vectors,
    the vendor pins) that took its place; they must exist.
    """

    part: str
    deleted: tuple[str, ...]
    pattern: str
    scope: str
    replacement: tuple[str, ...]


RETIRED = (
    Retired(
        part="stake-total",
        # 20f9a80's packages/vibe-cardano/tests/consensus/test_consensus_parity.py:101-200;
        # the live sigma reads calculatePoolDistr over the active stake since M7.3.11b
        # (SnapShots.hs:647-667, Stake.hs:157-160 sumAllActiveStake).
        deleted=("packages/vibe-cardano/tests/consensus/test_consensus_parity.py",),
        pattern=r"take_mark_snapshot\([^)]*\)\.total_stake",
        scope="tests",
        replacement=(
            "tests/conformance/test_epoch_boundary_matches_haskell.py",
            "packages/vibe-cardano/tests/consensus/test_snap_rotation.py",
        ),
    ),
    Retired(
        part="chain-order",
        # 20f9a80's chain_selection.py and its tests (deleted by M7.3.1), and the
        # chaindb.py:744-760 inline "lower VRF wins" (comparePraos with the
        # unrestricted flavor always, Praos/Common.hs:125-165); ChainDB asks the
        # SelectView bridge since M7.3.5.
        deleted=(
            "packages/vibe-cardano/src/vibe/cardano/consensus/chain_selection.py",
            "packages/vibe-cardano/tests/consensus/test_chain_selection.py",
        ),
        pattern=r"vrf\w*\s*[<>]=?\s*[\w.]*vrf",
        scope="packages/vibe-cardano/src/vibe/cardano/storage/chaindb.py",
        replacement=(
            "tests/conformance/consensus/test_chain_order_vectors.py",
            "packages/vibe-cardano/tests/consensus/test_select_view_bridge.py",
        ),
    ),
    Retired(
        part="n2c-v16-v19",
        # 20f9a80's test_n2c_version.py:44-77 pinned NodeToClientV_16..19; 11.2.4
        # speaks V16..V23 (NodeToClient/Version.hs:70-100). Deleted by M7.8.0a.
        deleted=("packages/vibe-cardano/tests/network/test_n2c_version.py",),
        pattern=r"\bN2C_V1[6-9]\b",
        scope="tests",
        replacement=("tests/conformance/test_n2c_handshake_vectors.py",),
    ),
    Retired(
        part="devnet-image-10",
        # 20f9a80's tests/integration/test_devnet.py:100-101 asserted a 10.x node
        # image. Deleted by M7.0.6; the pins are checked against the gitlinks.
        deleted=("tests/integration/test_devnet.py",),
        pattern=r"""["']10\.["']\s+in\s+\w*image""",
        scope="tests",
        replacement=("tests/conformance/test_vendor_pins.py",),
    ),
)


def _scope_files(scope: str) -> list[Path]:
    if scope != "tests":
        return [ROOT / scope]
    trees = [ROOT / "tests", *sorted(ROOT.glob("packages/*/tests"))]
    return [p for tree in trees for p in sorted(tree.rglob("*.py")) if p != Path(__file__)]


@pytest.mark.parametrize("item", RETIRED, ids=lambda r: r.part)
def test_retired_self_referential_test_stays_deleted(item: Retired) -> None:
    back = [p for p in item.deleted if (ROOT / p).exists()]
    assert not back, f"EVID-11 {item.part}: deleted for encoding non-Haskell behaviour: {back}"
    gone = [p for p in item.replacement if not (ROOT / p).is_file()]
    assert not gone, f"EVID-11 {item.part}: the check against Haskell that replaced it: {gone}"


@pytest.mark.parametrize("item", RETIRED, ids=lambda r: r.part)
def test_retired_assertion_is_gone(item: Retired) -> None:
    pattern = re.compile(item.pattern)
    hits = [
        f"{p.relative_to(ROOT)}:{n}"
        for p in _scope_files(item.scope)
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if pattern.search(line)
    ]
    assert not hits, f"EVID-11 {item.part}: the non-Haskell check is back: {hits}"
