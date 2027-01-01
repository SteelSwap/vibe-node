"""The conformance CI gate (m7.0.15; EVID-4, EVID-11).

CI is the one ``tests.yml`` job; the gate lives inside it as these tests and the
``vibe.tools.conformance.divergences`` plugin (frozen evidence never skips,
only the registry may expect a failure, ``xfail_strict``). Three checks:

1. **CI runs all the evidence.** The job's pytest command and the pytest
   configuration select every test path; only ``tcp`` and ``tests/benchmark``
   are left out, and neither holds evidence.
2. **Evidence names a pinned Haskell build** (:mod:`vibe.tools.conformance.provenance`).
   Every frozen record names a pinned image, or the release binary's
   ``--version`` at the pinned rev; every frozen file is named by a record
   (m7.0.15b: per file, recorded data outside ``vectors/`` included); every
   README pin is claimed. Data elsewhere in a test tree is not evidence, but
   each file is listed in ``provenance.NOT_EVIDENCE`` with what it is, and no
   entry goes stale (M7.0.15, Elder's decision of 2026-12-28).
3. **The self-referential tests EVID-11 named stay gone** (review §3.14), each
   replaced by a check against Haskell's own output.
4. **Nothing hides frozen data or a test lane** (m7.0.15b): no frozen-evidence
   module skips at collection time, and the ``tcp`` lane script runs every
   ``tcp``-marked test file.
5. **No existence guard on committed evidence** (M7.0.15b, :mod:`vibe.tools.conformance.guards`):
   no test-tree code skips, returns nothing or yields an empty parameter list
   when a committed file under the evidence roots is missing; it reads the file.

Haskell analogue: the Haskell repositories gate a PR on their golden, CDDL
and property suites with known failures as tasty ``expectFailBecause``
(vendor/ouroboros-consensus/.github/workflows/ci.yml runs the test suites;
the goldens sit at the commit that wrote them).
"""

from __future__ import annotations

import ast
import json
import re
import shlex
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from vibe.tools.conformance import guards
from vibe.tools.conformance import provenance as prov

ROOT = Path(__file__).resolve().parents[2]
RECORDS = prov.provenance_records(ROOT)
PINS = prov.pins(ROOT)
GROUPS = prov.coverage_groups(ROOT, RECORDS)
UNCOVERED = set(prov.uncovered(ROOT, RECORDS))
TCP_LANE = ROOT / "infra/devnet/scripts/run_tcp_tests.sh"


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


def test_ci_skips_the_full_run_only_for_docs_only_pull_requests() -> None:
    """The full run is skipped only on the docs scope, which a pull request alone can get.

    A docs-only pull request runs the test files that read the docs instead; every push
    to main still runs the whole suite.
    """
    text = (ROOT / ".github/workflows/tests.yml").read_text()
    lines = text.splitlines()
    full = next(
        i for i, line in enumerate(lines) if line.strip().startswith("run:") and "pytest" in line
    )
    assert lines[full - 1].strip() == "if: steps.scope.outputs.scope != 'docs'"
    scope = text[text.index("- name: Choose the test scope") : text.index("- name: Run tests")]
    assert "scope=all" in scope
    assert scope.count("scope=docs") == 1
    assert scope.index('if [ "$EVENT" = pull_request ]') < scope.index("scope=docs")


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
    assert "sha256:f75505101b61bb5812cc71b2eb3a2e532f8b89841119dee4d2adff782fbc3060" in PINS.images
    assert "sha256:66690566d32fb64989f0a1747fa7db48222e9764daf6ff72b5bab7bd3a3c5496" in PINS.images
    assert re.fullmatch(r"[0-9a-f]{40}", PINS.node_rev)
    assert PINS.node_version == "11.2.4"
    assert len(RECORDS) > 50


def test_every_readme_pin_is_claimed() -> None:
    """A build recipe's image ID is a client's ``PINNED_IMAGES`` entry or a named README pin.

    Without this a pin dropped from ``PINNED_IMAGES`` would still pass while
    its README row stays (m7.0.15b).
    """
    unclaimed = prov.unclaimed_readme_digests(ROOT)
    assert not unclaimed, f"README image IDs nobody pins (drop the row or pin it): {unclaimed}"
    listed = prov.readme_digests(ROOT)
    gone = sorted(d for d in prov.README_PINS if d not in listed)
    assert not gone, f"README_PINS entries no build recipe lists any more: {gone}"


def test_a_dropped_client_pin_is_no_pin(tmp_path: Path) -> None:
    """A README row of an image no client and no README_PINS entry pins gives no pin."""
    digest = "sha256:" + "ab" * 32
    (tmp_path / "infra/x").mkdir(parents=True)
    (tmp_path / "infra/x/README.md").write_text(f"| arm64 | `{digest}` |\n")
    (tmp_path / prov.ORACLE_PACKAGE).mkdir(parents=True)
    (tmp_path / prov.ORACLE_PACKAGE / "client.py").write_text("PINNED_IMAGES = ()\n")
    assert digest not in prov.pinned_image_ids(tmp_path)
    assert prov.unclaimed_readme_digests(tmp_path) == {digest: ("infra/x/README.md:1",)}
    (tmp_path / prov.ORACLE_PACKAGE / "client.py").write_text(
        f"PINNED_IMAGES = (Pin(manifest_digest={digest!r}),)\n"
    )
    prov.pinned_image_ids.cache_clear()
    prov._client_pins.cache_clear()
    assert digest in prov.pinned_image_ids(tmp_path)
    assert prov.unclaimed_readme_digests(tmp_path) == {}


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
    assert prov.check_record(record, PINS)


_REV = "206291115de9cc2c6661827e60748468062f421b"
_LONG = f"cardano-node 11.2.4 - linux-x86_64 - ghc-9.6\ngit rev {_REV}"


@pytest.mark.parametrize(
    ("data", "tied"),
    [
        ({"node_version": _LONG}, True),
        ({"node_version": _LONG + "\n"}, True),
        ({"meta": {"cardano_node": f"11.2.4 (git rev {_REV})"}}, True),
        ({"cardano_node_version": _LONG}, True),
        # the rev only in a note, a command or a differently-named field: a substring is no tie
        ({"note": f"re-run with git rev {_REV}"}, False),
        ({"tool": f"cardano-cli 11.7.0.0 (cardano-node 11.2.4, git rev {_REV})"}, False),
        ({"vibe_node_version": _LONG}, False),
        # not exactly the pinned rev and version
        ({"node_version": _LONG + "00"}, False),
        ({"node_version": _LONG.replace(_REV, _REV[:-1] + "0")}, False),
        ({"node_version": _LONG.replace("11.2.4", "11.2.3")}, False),
        ({"node_version": f"x {_LONG}"}, False),
        ({"node_version": "cardano-node 11.2.4 - linux-x86_64 - ghc-9.6"}, False),
        # one bad version field spoils the record
        ({"node_version": _LONG, "cardano_node": "10.1.4 (git rev " + "0" * 40 + ")"}, False),
    ],
)
def test_the_version_tie_is_exact(data: dict[str, object], tied: bool) -> None:
    """The ``--version`` tie is a whole version field, not a ``git rev`` substring (m7.0.15b)."""
    pinned = replace(PINS, node_rev=_REV, node_version="11.2.4")
    assert (prov.check_record(prov.Record("x.meta.json", data), pinned) == []) is tied


def test_a_vibe_source_record_is_checked_blob_by_blob() -> None:
    """The devnet lock's recorded scripts are vibe-node's own files, tied by git blob ID."""
    path = "tests/conformance/devnet_lock/recorded/meta.json"
    record = RECORDS[path]
    assert record.data["producer"] == "vibe-node"
    assert prov.check_record(record, PINS, ROOT) == []
    assert prov.check_record(record, PINS) != []  # needs the repository
    blobs = dict(record.data["git_blobs"])  # type: ignore[call-overload]
    blobs["devnet-run.m7.0.6"] = "0" * 40
    tampered = prov.Record(path, {**record.data, "git_blobs": blobs})
    assert any("not the recorded blob" in p for p in prov.check_record(tampered, PINS, ROOT))
    no_commit = prov.Record(path, {**record.data, "commit": "7ed5554b"})
    assert any("40-hex commit" in p for p in prov.check_record(no_commit, PINS, ROOT))
    # The blobs are the files' own hashes, so the record's path must be listed too.
    elsewhere = prov.Record("tests/conformance/vectors/x/meta.json", dict(record.data))
    assert any("VIBE_SOURCE_RECORDS" in p for p in prov.check_record(elsewhere, PINS, ROOT))
    assert set(prov.VIBE_SOURCE_RECORDS) == {
        p for p, r in RECORDS.items() if r.data.get("producer") == "vibe-node"
    }


def test_transcribed_versions_quote_the_recorded_files() -> None:
    """A record that copies a version out of the data must copy it exactly."""
    toolbox = ROOT / "tests/conformance/toolbox/recorded"
    meta = json.loads((toolbox / "meta.json").read_text())
    assert meta["node_version"] + "\n" == (toolbox / "cardano-node--version.txt").read_text()
    cli = ROOT / "packages/vibe-cardano/tests/crypto/fixtures/cardano-cli"
    verdicts = json.loads((cli / "opcert-indefinite-bytes.verdicts.json").read_text())
    side = json.loads((cli / "opcert-indefinite-bytes.verdicts.meta.json").read_text())
    version, rev = re.fullmatch(r"(\S+) \(git rev (\S+)\)", side["cardano_node"]).groups()  # type: ignore[union-attr]
    assert side["tool"] == verdicts["tool"]
    assert f"cardano-node {version}, git rev {rev}" in verdicts["tool"]


def test_input_exemptions_and_recorded_roots_match_files() -> None:
    """Every ``INPUTS`` prefix and every ``RECORDED_ROOTS`` prefix still names files."""
    files = prov.tracked_files(ROOT)
    for prefix in (*prov.INPUTS, *prov.RECORDED_ROOTS):
        assert any(f.startswith(prefix) for f in files), prefix


def test_recorded_data_outside_vectors_is_evidence() -> None:
    """The recordings m7.0.15b brought under the gate are evidence, READMEs are not."""
    evidence = set(prov.evidence_files(ROOT))
    for f in (
        "tests/conformance/tipmon/recorded/transcripts/haskell-node-1.jsonl",
        "tests/conformance/memsampler/recorded/haskell-node-1.resources.log",
        "tests/conformance/toolbox/recorded/cardano-node--version.txt",
        "tests/conformance/devnet_lock/recorded/host-run.m7.0.6.sh",
        "tests/conformance/fixtures/ledger-oracle-plutus/answers.jsonl",
        "tests/conformance/consensus/fixtures/gen-header/generate.json",
        "packages/vibe-cardano/tests/fixtures/praos/preview/praos_state_89735034.cbor",
        "packages/vibe-cardano/tests/crypto/fixtures/cardano-cli/throwaway.opcert",
    ):
        assert f in evidence, f
    assert "packages/vibe-cardano/tests/fixtures/praos/preview/README.md" not in evidence


def test_data_outside_the_evidence_roots_is_listed() -> None:
    """No data lands in a test tree outside the roots silently (M7.0.15, Elder 2026-12-28)."""
    unlisted = prov.unlisted_data(ROOT)
    assert not unlisted, (
        f"data files in a test tree outside the evidence roots: {unlisted}. Either put each "
        "under an evidence root (a vectors/ or recorded/ directory of tests/conformance/, an "
        "*.oracle.* name, or a provenance.RECORDED_ROOTS prefix) with a provenance record "
        "naming it, or list it (or its directory, ending in /) in provenance.NOT_EVIDENCE "
        "with what it is and what reads it"
    )


def test_every_not_evidence_entry_names_data() -> None:
    """Every ``NOT_EVIDENCE`` entry still names a data file outside the roots, with a reason."""
    stale = prov.stale_not_evidence(ROOT)
    assert not stale, f"NOT_EVIDENCE entries that name no data file outside the roots: {stale}"
    assert all(reason.strip() for reason in prov.NOT_EVIDENCE.values())


def _data_repo(tmp_path: Path) -> Path:
    """A repository with evidence, an input, listed and unlisted data, code and docs."""
    import subprocess

    root = tmp_path / "repo"
    for rel in (
        "tests/conformance/vectors/x/meta.json",  # evidence
        "tests/conformance/vectors/node/configs/preprod/config.json",  # an INPUTS prefix
        "tests/conformance/golden/x.oracle.jsonl",  # evidence
        "packages/p/tests/fixtures/listed/a.cbor",  # listed by prefix
        "packages/p/tests/fixtures/one.json",  # listed by path
        "tests/stray.bin",  # unlisted
        "packages/p/tests/fixtures/00000.chunk",  # unlisted, no data suffix to match on
        "packages/p/src/p/table.json",  # not a test tree
        "tests/README.md",
        "tests/integration/.gitkeep",
        "tests/test_x.py",
        "tests/capture.sh",
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("{}\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    return root


def test_unlisted_and_stale_entries_are_reported(tmp_path: Path) -> None:
    """The mutant: unlisted data is reported, listed data is not, a stale entry is reported."""
    root = _data_repo(tmp_path)
    listed = {
        "packages/p/tests/fixtures/listed/": "a prefix that names a file",
        "packages/p/tests/fixtures/one.json": "a path that names a file",
        "tests/stray": "an exact path names only itself, not tests/stray.bin",
        "tests/gone.json": "names no file",
        "tests/conformance/vectors/x/": "under an evidence root: listing it changes nothing",
    }
    assert prov.unlisted_data(root, listed) == [
        "packages/p/tests/fixtures/00000.chunk",
        "tests/stray.bin",
    ]
    assert prov.stale_not_evidence(root, listed) == [
        "tests/stray",
        "tests/gone.json",
        "tests/conformance/vectors/x/",
    ]
    listed["tests/stray.bin"] = "now listed"
    listed["packages/p/tests/fixtures/00000.chunk"] = "now listed"
    assert prov.unlisted_data(root, listed) == []
    # A listing never takes a file out of the evidence.
    assert set(prov.evidence_files(root)) == {
        "tests/conformance/vectors/x/meta.json",
        "tests/conformance/golden/x.oracle.jsonl",
    }


def test_a_record_covers_only_the_files_it_names() -> None:
    """A meta beside a file no longer covers it unless it names it (m7.0.15b).

    ``coders.oracle.meta.json`` sits beside ``primitive_decoders.oracle.jsonl``
    but records another table's run; ``leader.oracle.meta.json`` names both of
    its tables.
    """
    golden = "packages/vibe-cardano/tests/binary/golden/"
    assert golden + "primitive_decoders.oracle.jsonl" in UNCOVERED
    assert golden + "coders.oracle.jsonl" not in UNCOVERED
    leader = "packages/vibe-cardano/tests/consensus/protocol/golden/"
    assert leader + "check_is_leader.oracle.jsonl" not in UNCOVERED
    record = prov.Record("a/b/meta.json", {"covers": ["x.cbor", "sub/y.cbor", "../z", "/abs"]})
    assert prov.named_files(record) >= {"a/b/x.cbor", "a/b/sub/y.cbor"}
    assert not prov.named_files(record) & {"a/z", "/abs", "a/b/../z"}


@pytest.mark.parametrize("path", sorted(RECORDS))
def test_record_is_tied_to_a_pinned_haskell_build(path: str) -> None:
    problems = prov.check_record(RECORDS[path], PINS, ROOT)
    assert not problems, f"{path}: " + "; ".join(problems)


@pytest.mark.parametrize("group", sorted(GROUPS))
def test_evidence_has_a_provenance_record(group: str) -> None:
    """Every file is named by a record (``prov.coverage_groups`` gives the groups)."""
    missing = sorted(f for f in GROUPS[group] if f in UNCOVERED)
    assert not missing, f"frozen evidence no provenance record names: {missing}"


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
        # (SnapShots.hs:647-667, Stake.hs:157-160 sumAllActiveStake). The legacy ring
        # (consensus/snap.py) and test_snap_rotation.py, whose total_stake assertions
        # were the last hits, were deleted by M7.4.26 (ledger-legacy-removal).
        deleted=(
            "packages/vibe-cardano/tests/consensus/test_consensus_parity.py",
            "packages/vibe-cardano/tests/consensus/test_snap_rotation.py",
            "packages/vibe-cardano/src/vibe/cardano/consensus/snap.py",
        ),
        pattern=r"take_mark_snapshot\([^)]*\)\.total_stake",
        scope="tests",
        replacement=("tests/conformance/test_epoch_boundary_matches_haskell.py",),
    ),
    Retired(
        part="chain-order",
        # 20f9a80's chain_selection.py and its tests (deleted by M7.3.1), and the
        # chaindb.py:744-760 inline "lower VRF wins" (comparePraos with the
        # unrestricted flavor always, Praos/Common.hs:125-165); ChainDB asked the
        # SelectView bridge from M7.3.5, and M7.6.9d deleted the legacy ChainDB and
        # the bridge: the node's ChainSel orders chains by the hard fork chain order
        # (consensus/hardfork/cardano/chain_sel.py).
        deleted=(
            "packages/vibe-cardano/src/vibe/cardano/consensus/chain_selection.py",
            "packages/vibe-cardano/tests/consensus/test_chain_selection.py",
            "packages/vibe-cardano/src/vibe/cardano/storage/chaindb.py",
            "packages/vibe-cardano/src/vibe/cardano/consensus/shelley/select_view_bridge.py",
        ),
        pattern=r"vrf\w*\s*[<>]=?\s*[\w.]*vrf",
        scope="packages/vibe-cardano/src/vibe/cardano/consensus/hardfork/cardano/chain_sel.py",
        replacement=(
            "tests/conformance/consensus/test_chain_order_vectors.py",
            "tests/conformance/consensus/test_hfc_chain_order_vectors.py",
            "packages/vibe-cardano/tests/storage/chain_db/test_chain_sel_cardano.py",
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


# --- 4. nothing hides frozen data or a test lane (m7.0.15b) ----------------------------


def _test_modules() -> list[Path]:
    trees = [ROOT / "tests", *sorted(ROOT.glob("packages/*/tests"))]
    return [p for tree in trees for p in sorted(tree.rglob("test_*.py"))]


def _module_level_skips(path: Path) -> list[int]:
    """Lines of module-level ``pytest.skip(..., allow_module_level=True)``/``importorskip``."""
    tree = ast.parse(path.read_text())
    lines = []
    for node in tree.body:
        for sub in ast.walk(node):
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                break
            if not (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)):
                continue
            if sub.func.attr == "importorskip" or (
                sub.func.attr == "skip"
                and any(k.arg == "allow_module_level" for k in sub.keywords)
            ):
                lines.append(sub.lineno)
    return lines


def test_no_frozen_evidence_module_skips_at_collection() -> None:
    """A ``golden``/``conformance`` module never skips at import (the plugin fails it at
    runtime too); its committed data is read directly, so a deletion fails.
    """
    from vibe.tools.conformance.divergences import FROZEN_MARKERS, LIVE_MARKERS, module_markers

    offenders = []
    for path in _test_modules():
        text = path.read_text()
        if "allow_module_level" not in text and "importorskip" not in text:
            continue
        marks = module_markers(path)
        if FROZEN_MARKERS & marks and not LIVE_MARKERS & marks:
            offenders += [f"{path.relative_to(ROOT)}:{n}" for n in _module_level_skips(path)]
    assert not offenders, f"frozen-evidence modules that skip at collection: {offenders}"


def _tcp_marked_files() -> set[str]:
    out = set()
    for path in _test_modules():
        text = path.read_text()
        if "tcp" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if (
                isinstance(node, ast.Attribute)
                and node.attr == "tcp"
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "mark"
            ):
                out.add(str(path.relative_to(ROOT)))
    return out


def test_the_tcp_lane_runs_every_tcp_test() -> None:
    """``addopts`` deselects ``tcp`` everywhere else, so the lane must list every such file."""
    text = TCP_LANE.read_text()
    listed = set(re.findall(r"^\s+(\S+/test_\w+\.py)\s*\\?$", text, re.M))
    assert _tcp_marked_files() == listed
    assert "-m tcp" in text
    assert "--require-oracles" not in text  # tcp tests are not oracle tests


# --- 5. no existence guard on committed evidence (M7.0.15b) ----------------------------

GUARD_EXCEPTIONS: dict[str, str] = {}
"""Guards on committed evidence the gate accepts, as ``file::guarded expression``, with why.

Empty: every guard the check found was replaced by a direct read. A new entry is a
reviewed change here, as a README-only pin is."""

UNPLACED: dict[str, str] = {
    "packages/vibe-cardano/tests/network/test_n2n_cutover_manifest.py::path": (
        "a source or infra file the cutover manifest scans for a deleted name: a binary or "
        "unreadable file cannot hold the name, so it is skipped; not evidence"
    ),
    "packages/vibe-cardano/tests/node/test_two_node_loopback.py::self.log_path": (
        "a test node's own log in the test's temporary directory: before the node writes its "
        "first line the file does not exist, which reads as an empty log"
    ),
    "packages/vibe-cardano/tests/storage/immutable_db/capture_byron_node_integrity.py::d": (
        "a capture script's scratch copy of a Byron database: it hashes the immutable/ and "
        "volatile/ files cardano-node left behind (an absent directory means the node removed "
        "it); not committed evidence, and the frozen answers it writes are read directly"
    ),
    "tests/benchmark/test_bench_sqlite_utxo_backend.py::d / f'{FILE_NAME}-wal'": (
        "the SQLite WAL file of a benchmark's temporary database"
    ),
    "tests/benchmark/test_bench_state_store.py::path": (
        "a /proc file of the benchmark process (Linux only)"
    ),
    "tests/conformance/cddl/cddl_helpers.py::directory": (
        "a vendored CDDL directory (vendor/ submodules; out of scope)"
    ),
    "tests/conformance/differential/block/test_preview_replay.py::db / 'immutable'": (
        "the preview ChainDB outside the repository (an environment variable; oracle-marked)"
    ),
    "tests/conformance/golden/golden_support.py::path": (
        "a vendored golden file (vendor/ submodules; fails in CI, skips locally without them)"
    ),
    "tests/conformance/golden/test_corpus_accounting.py::REPO / c.root": (
        "the vendored golden corpora's roots (vendor/ submodules; fails in CI)"
    ),
    "tests/conformance/golden/test_corpus_accounting.py::d": (
        "the pinned Haskell checkouts (vendor/ submodules; fails in CI)"
    ),
    "tests/conformance/test_evidence_gate.py::ROOT / s": (
        "the package test directories pyproject's testpaths must name (not evidence)"
    ),
    "tests/conformance/test_evidence_gate.py::ROOT / p": (
        "EVID-11's deleted tests and their replacements, asserted absent and present"
    ),
    "tests/contracts/test_api_layering.py::p": "a planned contract module under packages/*/src",
    "tests/contracts/test_api_layering.py::f": "a planned contract module under packages/*/src",
    "tests/contracts/test_api_layering.py::path": "a planned contract module under packages/*/src",
    "tests/contracts/test_contract_citations.py::f": (
        "a planned contract module under packages/*/src"
    ),
    "packages/vibe-cardano/tests/consensus/test_dead_code_gate.py::p": (
        "a source file of the scanned package trees (a listing's type filter)"
    ),
    "packages/vibe-cardano/tests/ledger/test_state_contract_layout.py::path": (
        "a vendored cardano-ledger source file (vendor/ submodules; out of scope)"
    ),
    "packages/vibe-cardano/tests/storage/chain_db/test_c2_cutover_manifest.py::src": (
        "a package's src tree"
    ),
    "tests/conformance/devnet_lock/harness.py::p": (
        "the stub docker's state files in the harness's temporary directory"
    ),
    "tests/conformance/test_min_fee_matches_haskell.py::snap_a / 'tables'": (
        "a preview LedgerDB snapshot outside the repository (an environment variable)"
    ),
    "tests/integration/devnet/conftest.py::d": "a devnet run's dump directory (live devnet)",
    "tests/integration/devnet/conftest.py::dump": "a devnet run's dump directory (live devnet)",
    "tests/integration/devnet/conftest.py::env / 'configuration.yaml'": (
        "a devnet run's environment volume (live devnet)"
    ),
    "tests/integration/devnet/conftest.py::root": "a devnet run's dump directory (live devnet)",
    "tests/integration/devnet/test_power_loss.py::config": (
        "the power-loss lane's devnet configuration (live devnet)"
    ),
    "packages/vibe-cardano/tests/consensus/test_cardano_era_index.py::path": (
        "vendored ouroboros-consensus goldens (vendor/ submodules; out of scope)"
    ),
    "packages/vibe-cardano/tests/ledger/eras/conway/test_tx_out.py::f": (
        "a type filter over a listing of the vendored ouroboros-consensus goldens"
    ),
    "packages/vibe-cardano/tests/ledger/test_state_store_maintenance.py::p": (
        "a StateStore file in a temporary directory"
    ),
    "packages/vibe-cardano/tests/node/test_run_shell.py::p": (
        "the run-shell stub's output files in a temporary directory"
    ),
    "packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py::_file(c, '.flat')": (
        "the vendored Plutus conformance corpus (vendor/ submodules; out of scope)"
    ),
    "packages/vibe-cardano/tests/plutus/test_oracle_sidecar.py::case / f'{case.name}.{fmt}'": (
        "the vendored Plutus conformance corpus (vendor/ submodules; out of scope)"
    ),
}
"""Guards whose path the fold cannot place (a parameter passed from another module,
an attribute of an object, a function's result), or can place only as "something
under" a directory that holds evidence (the repository root, a test tree), each with
what it tests (:func:`guards.unplaced`). A guard the fold cannot place is listed here
or the gate fails: nothing is out of scope silently."""


def _guard_lines(found: list[guards.Guard]) -> list[str]:
    return [f"{g.file}:{g.line} ({g.kind}) {g.target}" for g in found]


def test_no_existence_guard_on_committed_evidence() -> None:
    """Committed evidence is read directly: no skip, no empty parameter list, no
    ``continue`` or empty ``return`` when it is missing (M7.0.15b).

    The sanctioned forms: a direct read (a missing file fails), ``require_frozen``
    or the ``pending_evidence`` marker for evidence not committed yet (both fail
    once it is), or a :data:`GUARD_EXCEPTIONS` entry with its reason.
    """
    every = list(guards.evidence_guards(ROOT))
    found = [g for g in every if g.key not in GUARD_EXCEPTIONS]
    assert not found, "existence guards on committed evidence: " + "; ".join(_guard_lines(found))
    stale = set(GUARD_EXCEPTIONS) - {g.key for g in every}
    assert not stale, f"GUARD_EXCEPTIONS entries that match no guard any more: {sorted(stale)}"


def test_every_guard_is_placed_or_listed() -> None:
    """A guard whose path the fold cannot place is in :data:`UNPLACED`, with its reason."""
    unplaced = {
        g.key: g
        for path in guards.test_files(ROOT)
        for g in guards.find_guards(ROOT, path)
        if guards.unplaced(ROOT, g)
    }
    new = [g for k, g in unplaced.items() if k not in UNPLACED]
    assert not new, (
        "existence guards the check cannot place (list each in UNPLACED with what it tests, or read the file): "
        + "; ".join(_guard_lines(new))
    )
    stale = sorted(set(UNPLACED) - set(unplaced))
    assert not stale, f"UNPLACED entries that match no unplaced guard any more: {stale}"


_MUTANT_HEAD = """\
import json
import os
from pathlib import Path

import pytest

from helper import VECTORS as HV

HERE = Path(__file__).resolve().parent
VECTORS = HERE / "vectors" / "x"
PENDING = HERE / "vectors" / "x" / "not-frozen.json"
VENDOR = HERE.parents[1] / "vendor" / "golden.cbor"
"""

#: Each guard form of the M7.0.15b audit, on committed evidence: the check must find it.
GUARDED = {
    "if-skip": """
def test_a():
    if not (VECTORS / "meta.json").exists():
        pytest.skip("not recorded")
""",
    "empty-else": """
META = json.loads((VECTORS / "meta.json").read_text()) if (VECTORS / "meta.json").exists() else {}
""",
    "empty-param-list": """
@pytest.mark.parametrize("p", sorted(VECTORS.glob("*.json")) if VECTORS.is_dir() else [])
def test_b(p):
    pass
""",
    "skipif": """
@pytest.mark.skipif(not VECTORS.is_dir(), reason="vectors not recorded")
def test_c():
    pass
""",
    "helper-parameter": """
def _load(name):
    path = VECTORS / f"{name}.json"
    if not path.is_file():
        pytest.skip(f"{name} not recorded")
    return path.read_bytes()

def test_d():
    _load("meta")
""",
    "flag-variable": """
_CAPTURED = (VECTORS / "meta.json").is_file()

def test_e():
    if not _CAPTURED:
        pytest.skip("not captured")
""",
    "return-empty": """
def _rows():
    if not (VECTORS / "meta.json").exists():
        return []
    return [1]
""",
    "loop-continue": """
def test_f():
    for name in ("meta.json", "other.json"):
        if not (VECTORS / name).exists():
            continue
""",
    "assert-if-present": """
def test_g():
    if (VECTORS / "meta.json").exists():
        assert json.loads((VECTORS / "meta.json").read_text())
""",
    "imported-constant": """
def test_h():
    if not HV.exists():
        pytest.skip("absent")
""",
    "os-path": """
def test_i():
    if not os.path.exists(str(VECTORS / "meta.json")):
        pytest.skip("absent")
""",
    "oracle-file": """
GOLDEN = HERE / "golden" / "x.oracle.jsonl"
ROWS = GOLDEN.read_text().splitlines() if GOLDEN.exists() else []
""",
    "if-else-statement": """
if (VECTORS / "meta.json").exists():
    META = json.loads((VECTORS / "meta.json").read_text())
else:
    META = {}
""",
    "predicate-function": """
def _captured():
    return (VECTORS / "meta.json").is_file()

def test_m():
    if not _captured():
        pytest.skip("not captured")
""",
    "imported-flag": """
from helper import CAPTURED

def test_n():
    if not CAPTURED:
        pytest.skip("not captured")
""",
    "imported-predicate": """
import helper

def test_o():
    if not helper.captured():
        pytest.skip("not captured")
""",
    "except-missing": """
def test_p():
    try:
        meta = (VECTORS / "meta.json").read_text()
    except FileNotFoundError:
        pytest.skip("not recorded")
""",
    "walrus": """
def test_q():
    if not (p := VECTORS / "meta.json").exists():
        pytest.skip("absent")
""",
    "text-path": """
def test_r():
    if not os.path.isfile("tests/conformance/vectors/x/meta.json"):
        pytest.skip("absent")
""",
}

#: Forms the check must leave alone: a direct read, evidence not committed yet,
#: a vendored file, a temporary file, and a type filter of a listing.
UNGUARDED = {
    "direct-read": """
META = json.loads((VECTORS / "meta.json").read_text())
""",
    "pending-evidence": """
def test_j():
    if not PENDING.exists():
        pytest.skip("not frozen yet")
""",
    "vendored": """
def test_k():
    if not VENDOR.is_file():
        pytest.skip("submodule not checked out")
""",
    "tmp-path": """
def test_l(tmp_path):
    out = tmp_path / "x"
    if not out.exists():
        pytest.skip("nothing written")
""",
    "listing-filter": """
FILES = [p for p in VECTORS.iterdir() if p.is_file()]
""",
}


def _mutant_repo(tmp_path: Path, body: str) -> Path:
    """A repository with committed evidence and one test module holding ``body``."""
    import subprocess

    root = tmp_path / "repo"
    tests = root / "tests" / "conformance"
    (tests / "vectors" / "x").mkdir(parents=True)
    (tests / "golden").mkdir()
    (tests / "vectors" / "x" / "meta.json").write_text("{}")
    (tests / "golden" / "x.oracle.jsonl").write_text("{}\n")
    (tests / "helper.py").write_text(
        "from pathlib import Path\n"
        "VECTORS = Path(__file__).parent / 'vectors' / 'x' / 'meta.json'\n"
        "CAPTURED = VECTORS.is_file()\n"
        "def captured():\n    return VECTORS.is_file()\n"
    )
    (tests / "test_mutant.py").write_text(_MUTANT_HEAD + body)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    return root


@pytest.mark.parametrize("form", sorted(GUARDED))
def test_a_guard_on_committed_evidence_is_caught(form: str, tmp_path: Path) -> None:
    """The mutant: a synthetic test module guarding committed evidence fails the check."""
    root = _mutant_repo(tmp_path, GUARDED[form])
    found = list(guards.evidence_guards(root))
    assert found, f"{form}: the guard was not caught"
    assert {g.file for g in found} == {"tests/conformance/test_mutant.py"}


#: A guard the fold can place only as "something under" a directory holding evidence:
#: :func:`guards.unplaced` must report it, so the gate makes UNPLACED list it.
UNPLACEABLE = """
def _name():
    return "vectors/x/" + "meta.json"

def test_s():
    if not (HERE / _name()).exists():
        pytest.skip("absent")
"""


def test_a_guard_above_evidence_is_unplaced(tmp_path: Path) -> None:
    root = _mutant_repo(tmp_path, UNPLACEABLE)
    found = guards.find_guards(root, root / "tests" / "conformance" / "test_mutant.py")
    assert [g.target for g in found if guards.unplaced(root, g)] == ["HERE / _name()"]


@pytest.mark.parametrize("form", sorted(UNGUARDED))
def test_a_direct_read_or_an_out_of_scope_guard_passes(form: str, tmp_path: Path) -> None:
    root = _mutant_repo(tmp_path, UNGUARDED[form])
    assert list(guards.evidence_guards(root)) == []
