"""Tests for the golden-corpus status docs hook (docs/hooks/golden_status.py, m7.0.4)."""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "docs" / "hooks" / "golden_status.py"


def _load_hook():
    spec = importlib.util.spec_from_file_location("golden_status", HOOK)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


hook = _load_hook()


def _repo_copy(tmp_path: Path) -> Path:
    """The manifest and the registry, without vendor/ (as in the docs CI)."""
    for rel in ("tests/conformance/golden/corpus.sha256", "tests/conformance/divergences"):
        src, dst = ROOT / rel, tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if src.is_dir() else shutil.copy)(src, dst)
    return tmp_path


def test_renders_every_manifest_case(tmp_path: Path) -> None:
    table = hook.render(_repo_copy(tmp_path))
    total = table.splitlines()[-1]
    # Elder's decision (2026-12-23): unread goldens are skipped, not passing.
    assert total == "| **Total** | **635** | | **57** | **21** | **557** | | |", total
    assert (
        "`cardano/disk/HeaderHash` | 8 | round-trip (7)<br>round-trip+hash (1) | 7 | 0 | 1 |"
        in table
    )
    assert "`cardano-binary/unread` | 5 | unread | 0 | 5 | 0 |" in table
    assert "| Pass | Skipped | Divergent |" in table.splitlines()[0]


def test_substitutes_only_the_marker_line(tmp_path: Path) -> None:
    root = _repo_copy(tmp_path)

    class Config:
        config_file_path = str(root / "mkdocs.yml")

    page = f"# T\n\n{hook.MARKER}\n\nafter\n"
    out = hook.on_page_markdown(page, None, Config(), None)
    assert hook.MARKER not in out and out.endswith("\n\nafter\n") and "| **Total** |" in out
    assert hook.on_page_markdown("no marker", None, Config(), None) == "no marker"


def test_stray_golden_entry_fails_the_build(tmp_path: Path) -> None:
    root = _repo_copy(tmp_path)
    reg = root / "tests/conformance/divergences/serialization.toml"
    reg.write_text(
        reg.read_text()
        + '\n[[divergence]]\ntest_id = "tests/conformance/golden/test_codec_goldens.py::'
        'test_golden[cardano/disk/Block_Nope]"\nfinding = "EVID-5"\n'
        'owner_branch = "m7.0.4-golden-corpus"\nraises = ["MissingCodecError"]\nnote = "stray"\n'
    )
    with pytest.raises(hook.GoldenStatusError, match="Block_Nope"):
        hook.render(root)


def test_status_summary_quotes_the_table_totals(tmp_path: Path) -> None:
    """docs/status/m7.0.4.toml (the m7_status row) quotes the generated totals."""
    import re
    import tomllib

    total = hook.render(_repo_copy(tmp_path)).splitlines()[-1]
    files, passing, skipped, divergent = map(int, re.findall(r"\*\*(\d+)\*\*", total))
    summary = tomllib.loads((ROOT / "docs/status/m7.0.4.toml").read_text())["summary"]
    for quoted in (
        f"{files} vendored",
        f"{passing} pass",
        f"{skipped} skipped",
        f"{divergent} divergent",
    ):
        assert quoted in summary, (quoted, summary)


def test_decode_gaps_are_recorded_and_linked() -> None:
    """Each decode-only golden that checks less than Haskell is a linked gap entry.

    Elder's decision of 2026-12-23: recorded in gap-analysis.md, linked from the
    corpus docs (test-matrix.md).
    """
    import re

    from markdown.extensions.toc import slugify

    from vibe.tools.conformance import golden

    gaps = (ROOT / "docs/specs/gap-analysis.md").read_text()
    anchors = {slugify(m[1], "-") for m in re.finditer(r"^### (.+)$", gaps, re.M)}
    matrix = (ROOT / "docs/development/test-matrix.md").read_text()
    # CHECK_GAPS: the decode-only gaps plus the round-tripped translations (m7.0.4b review).
    for kind, anchor in golden.CHECK_GAPS.items():
        assert anchor in anchors, (kind, anchor)
        assert f"../specs/gap-analysis.md#{anchor}" in matrix, kind


def test_docs_quote_the_table_totals(tmp_path: Path) -> None:
    """Every page that quotes the golden totals quotes the generated ones (m7.0.4b review)."""
    import re

    total = hook.render(_repo_copy(tmp_path)).splitlines()[-1]
    files, passing, skipped, divergent = map(int, re.findall(r"\*\*(\d+)\*\*", total))
    counts = f"{passing} pass, {skipped} skipped (unread), {divergent} divergent"
    matrix = (ROOT / "docs/development/test-matrix.md").read_text()
    assert f"**{files} files, {counts}**" in matrix
    testing = (ROOT / "docs/reference/testing.md").read_text()
    assert f"{files} at the 11.2.4 pins" in testing
    assert counts in testing
    assert f"The only skips are the {skipped} unread files" in testing
