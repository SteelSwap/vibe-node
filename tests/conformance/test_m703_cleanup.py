"""M7.0.3 (VNODE-442) acceptance: the test-layout cleanup stays done.

The card deletes eight paths that tested nothing against Haskell and drops
the ``fixture_only`` and ``container_only`` markers. ``pytest --collect-only``
must show nothing under the deleted paths, so they must not come back; and a
dropped marker must be neither registered nor used (pytest only warns on an
unregistered marker).

The registry half of the card (a deliberately missing oracle fails under
``--require-oracles``, a registered passing test is a strict XPASS failure,
reasons carry the finding ID and owner branch) is
``test_divergence_registry.py``.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

DELETED = [
    "packages/vibe-cardano/tests/node/test_power_loss.py",
    "tests/unit/test_crash_recovery.py",
    "tests/property/test_golden_vectors.py",
    "tests/diagnostics",
    "tests/conformance/test_nespd_matches_haskell.py",
    "tests/integration/test_replay_full_db.py",
    "docs/reference/test-inventory.md",
    "docs/reference/test-parity-matrix.md",
]
DROPPED_MARKERS = ["fixture_only", "container_only"]
TEST_ROOTS = [
    "tests",
    "packages/vibe-cardano/tests",
    "packages/vibe-tools/tests",
    "packages/vibe-core/tests",
]


@pytest.mark.parametrize("path", DELETED)
def test_deleted_path_stays_deleted(path: str) -> None:
    assert not (ROOT / path).exists(), f"{path} came back (M7.0.3 deleted it)"


def test_deleted_pages_not_in_nav() -> None:
    mkdocs = (ROOT / "mkdocs.yml").read_text()
    for path in DELETED:
        if path.startswith("docs/"):
            assert path.removeprefix("docs/") not in mkdocs, path


def test_dropped_markers_not_registered() -> None:
    ini = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]
    names = {m.split(":", 1)[0].strip() for m in ini["markers"]}
    assert not names & set(DROPPED_MARKERS)


def test_dropped_markers_not_used() -> None:
    use = re.compile(r"\bmark\.(?:" + "|".join(DROPPED_MARKERS) + r")\b")
    hits = [
        f"{p.relative_to(ROOT)}:{n}"
        for root in TEST_ROOTS
        for p in sorted((ROOT / root).rglob("*.py"))
        for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1)
        if use.search(line)
    ]
    assert not hits
