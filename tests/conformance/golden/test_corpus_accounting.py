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
"""

from __future__ import annotations

import hashlib
import os

import pytest
from golden_support import BLS_CASES, CODEC_CASES, MANIFEST, REPO, VRF_CASES

from vibe.tools.conformance.divergences import load_registry, registry_dir
from vibe.tools.conformance.golden import (
    CORPORA,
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
