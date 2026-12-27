"""100% accounting of the golden corpus (m7.0.4).

Every golden file under the vendored roots (``vibe.tools.conformance.golden.CORPORA``)
must be in the committed manifest with its current sha256, and every manifest
case must have exactly one test. Each such test passes, is skipped because
no Haskell test reads its file (``UNREAD``, never counted as passing, never
registrable), or is a registered divergence: the registry schema
(:mod:`vibe.tools.conformance.divergences`) already forces a finding and an
``m7.*`` owner branch on each entry, a strict xfail fails CI when it starts
passing, and a registered id that matches no test fails as
``divergence-registry``. So a file is accounted for exactly when it is in the
manifest; this test checks that, and that no golden-test registry entry
points outside the manifest. It prints the per-kind table (``-rP`` or ``-s``).

Beyond the corpus roots (the m7.0.4 audit, EVID-5): every golden-named file
under the Haskell pins (``vendor/pins.toml``) that is not in the manifest has
an ``OUTSIDE_CORPUS`` entry, which says whether another vibe test runs it, it
duplicates a primary pin's file, it is held for an owner, it has no node
counterpart, or it is not golden data, and why.
"""

from __future__ import annotations

import hashlib
import os
import tomllib
from pathlib import Path

import pytest
from golden_support import BLS_CASES, CODEC_CASES, MANIFEST, REPO, VRF_CASES

from vibe.tools.conformance.divergences import load_registry, registry_dir
from vibe.tools.conformance.golden import (
    CORPORA,
    OUTSIDE_CORPUS,
    OUTSIDE_USES,
    PINS,
    account,
    describe,
    kind_table,
    render_kind_table,
    scan,
    test_node_id,
)

pytestmark = pytest.mark.golden


def test_manifest_matches_the_vendored_corpus() -> None:
    """Same files, same bytes: a vendor bump must update the manifest and the registry."""
    if not all((REPO / c.root).is_dir() for c in CORPORA):
        if os.environ.get("CI"):
            pytest.fail("golden corpus submodules not checked out")
        pytest.skip("golden corpus submodules not checked out (git submodule update --init)")
    on_disk = {cid: hashlib.sha256(p.read_bytes()).hexdigest() for cid, p in scan(REPO).items()}
    missing = sorted(set(on_disk) - set(MANIFEST))
    gone = sorted(set(MANIFEST) - set(on_disk))
    changed = sorted(c for c in set(on_disk) & set(MANIFEST) if on_disk[c] != MANIFEST[c])
    assert not (missing or gone or changed), (
        "golden corpus differs from tests/conformance/golden/corpus.sha256 "
        "(python -m vibe.tools.conformance.golden --write, then register the new cases): "
        f"new {missing}, removed {gone}, changed {changed}"
    )


def test_every_case_has_exactly_one_test() -> None:
    tests = [*CODEC_CASES, *VRF_CASES, *BLS_CASES]
    assert sorted(tests) == sorted(MANIFEST)
    nodes = {test_node_id(c) for c in tests}
    assert len(nodes) == len(MANIFEST)


def test_registry_covers_only_manifest_cases_and_print_table(
    pytestconfig: pytest.Config,
) -> None:
    path, _ = registry_dir(pytestconfig)
    rows, stray, unread = kind_table(MANIFEST, load_registry(path))
    print("\n" + render_kind_table(rows, markdown=False))
    assert not stray, f"golden registry entries for no manifest case: {stray}"
    assert not unread, f"golden registry entries for unread (skipped) cases: {unread}"
    assert sum(r.files for r in rows) == len(MANIFEST)
    # Every kind classifies, and every divergent kind names at least one finding.
    for r in rows:
        assert r.passing + r.skipped + r.divergent == r.files, r.kind
        assert not r.divergent or r.findings, r.kind
    assert {describe(c).kind for c in MANIFEST} == {r.kind for r in rows}


def _require_pins() -> None:
    pins = tomllib.loads((REPO / PINS).read_text())["pin"]
    dirs = [REPO / p["path"] for p in pins]
    if not all(d.is_dir() and any(d.iterdir()) for d in dirs):
        if os.environ.get("CI"):
            pytest.fail("Haskell pins not checked out")
        pytest.skip("Haskell pins not checked out (git submodule update --init)")


def test_every_vendored_golden_outside_the_corpus_is_accounted_for() -> None:
    """No golden-named file under the Haskell pins is silently left out (EVID-5)."""
    _require_pins()
    outside, missing = account(REPO)
    assert not missing, (
        "golden-named vendored files neither in the corpus nor in OUTSIDE_CORPUS "
        f"(vibe.tools.conformance.golden): add a corpus root or an entry: {missing[:20]}"
    )
    used = {e.pattern for e in outside.values()}
    assert not [e.pattern for e in OUTSIDE_CORPUS if e.pattern not in used], "stale entries"
    for e in OUTSIDE_CORPUS:
        assert e.use in OUTSIDE_USES and e.owner and e.reason, e
        assert bool(e.by) == (e.use in ("run", "duplicate")), e
    for path, e in outside.items():
        if e.use == "duplicate":
            primary = REPO / (e.by + path[len(e.pattern.removesuffix("/*")) :])
            assert primary.is_file() and primary.read_bytes() == (REPO / path).read_bytes(), (
                f"{path} differs from {primary.relative_to(REPO)}: the secondary pin's "
                "golden is no longer the primary's; give it its own corpus root"
            )
        elif e.use == "run":
            assert Path(path).name in (REPO / e.by).read_text(), f"{e.by} does not read {path}"
