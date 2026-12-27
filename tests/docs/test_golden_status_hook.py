"""Tests for the golden-corpus status docs hook (docs/hooks/golden_status.py, m7.0.4)."""

from __future__ import annotations

import importlib.util
import re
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


def _expected(root: Path, keep=lambda cid: True) -> tuple[int, int, int, int]:
    """Files, pass, skipped, divergent, counted straight from the manifest and the registry.

    Independent of ``kind_table``: a case is skipped when unread, divergent
    when its test id is registered, and passing otherwise.
    """
    from vibe.tools.conformance.divergences import DEFAULT_REGISTRY, load_registry
    from vibe.tools.conformance.golden import UNREAD, load_manifest, test_node_id

    registry = load_registry(root / DEFAULT_REGISTRY)
    cases = [c for c in load_manifest(root) if keep(c)]
    skipped = sum(c in UNREAD for c in cases)
    divergent = sum(c not in UNREAD and test_node_id(c) in registry for c in cases)
    return len(cases), len(cases) - skipped - divergent, skipped, divergent


def test_renders_every_manifest_case(tmp_path: Path) -> None:
    root = _repo_copy(tmp_path)
    table = hook.render(root)
    files, passing, skipped, divergent = _expected(root)
    total = table.splitlines()[-1]
    # Elder's decision (2026-12-23): unread goldens are skipped, not passing.
    assert total == (
        f"| **Total** | **{files}** | | **{passing}** | **{skipped}** | **{divergent}** | | |"
    ), total
    assert files and skipped and files == passing + skipped + divergent
    for row in table.splitlines()[2:-1]:
        cells = [c.strip() for c in row.split("|")[1:-1]]
        n, p, s, d = (int(cells[i]) for i in (1, 3, 4, 5))
        assert n == p + s + d, row
    assert "| `cardano/disk/HeaderHash` | 8 | round-trip (7)<br>round-trip+hash (1) |" in table
    assert "| `cardano-binary/unread` | 5 | unread | 0 | 5 | 0 |" in table
    assert "| Pass | Skipped | Divergent |" in table.splitlines()[0]


def test_totals_match_the_manifest_and_registry(tmp_path: Path) -> None:
    from vibe.tools.conformance.golden import ROUND_TRIP_VALUE_GAP, check_gap

    root = _repo_copy(tmp_path)
    for scope, keep in (
        ("all", lambda cid: True),
        ("value-gap", lambda cid: check_gap(cid) == ROUND_TRIP_VALUE_GAP),
    ):
        files, passing, skipped, divergent = _expected(root, keep)
        assert hook.render_totals(root, scope) == (
            f"{files} files, {passing} pass, {skipped} skipped (unread), {divergent} divergent"
        ), scope
    with pytest.raises(hook.GoldenStatusError, match="scope"):
        hook.render_totals(root, "nope")


def test_totals_follow_a_registry_change(tmp_path: Path) -> None:
    """Deleting one golden entry moves one case from divergent to pass, with no doc edit."""
    root = _repo_copy(tmp_path)
    before = hook.render_totals(root)
    reg = next(
        p
        for p in sorted((root / "tests/conformance/divergences").glob("*.toml"))
        if "test_codec_goldens.py::test_golden[" in p.read_text()
    )
    text = reg.read_text()
    blocks = text.split("[[divergence]]")
    i = next(i for i, b in enumerate(blocks) if "test_codec_goldens.py::test_golden[" in b)
    reg.write_text("[[divergence]]".join(blocks[:i] + blocks[i + 1 :]))
    (f0, p0, s0, d0), (f1, p1, s1, d1) = (
        map(int, re.findall(r"\d+", t)) for t in (before, hook.render_totals(root))
    )
    assert (f1, p1, s1, d1) == (f0, p0 + 1, s0, d0 - 1)


def test_totals_marker_is_substituted_inline(tmp_path: Path) -> None:
    root = _repo_copy(tmp_path)

    class Config:
        config_file_path = str(root / "mkdocs.yml")

    totals = hook.render_totals(root)
    gap = hook.render_totals(root, "value-gap")
    page = (
        f"At the pins: **{hook.TOTALS_MARKER}**.\n"
        f"| cell | {hook.TOTALS_MARKER} |\n"
        "gap: <!-- m7:golden-totals value-gap -->\n"
        f"literal `{hook.TOTALS_MARKER}` stays\n"
        f"```\n{hook.TOTALS_MARKER}\n```\n"
    )
    out = hook.on_page_markdown(page, None, Config(), None).split("\n")
    assert out[0] == f"At the pins: **{totals}**."
    assert out[1] == f"| cell | {totals} |"
    assert out[2] == f"gap: {gap}"
    assert out[3] == f"literal `{hook.TOTALS_MARKER}` stays"
    assert out[5] == hook.TOTALS_MARKER
    with pytest.raises(hook.GoldenStatusError, match="scope"):
        hook.on_page_markdown("<!-- m7:golden-totals nope -->", None, Config(), None)
    # A misspelt or unterminated marker would render as an invisible HTML comment.
    for bad in (
        "<!-- m7:golden-totals Value-Gap -->",
        "<!-- m7:golden-totalsx -->",
        "totals: <!-- m7:golden-totals",
    ):
        with pytest.raises(hook.GoldenStatusError):
            hook.on_page_markdown(bad, None, Config(), None)


def test_substitutes_only_the_marker_line(tmp_path: Path) -> None:
    root = _repo_copy(tmp_path)

    class Config:
        config_file_path = str(root / "mkdocs.yml")

    page = f"# T\n\n{hook.MARKER}\n\nafter\n"
    out = hook.on_page_markdown(page, None, Config(), None)
    assert hook.MARKER not in out and out.endswith("\n\nafter\n") and "| **Total** |" in out
    assert hook.on_page_markdown("no marker", None, Config(), None) == "no marker"


def test_outside_marker_renders_every_outside_entry(tmp_path: Path) -> None:
    """The outside-corpus table comes from ``OUTSIDE_CORPUS`` alone, one row an entry."""
    from vibe.tools.conformance.golden import OUTSIDE_CORPUS

    root = _repo_copy(tmp_path)

    class Config:
        config_file_path = str(root / "mkdocs.yml")

    out = hook.on_page_markdown(f"x\n{hook.OUTSIDE_MARKER}\ny\n", None, Config(), None)
    rows = [line for line in out.split("\n") if line.startswith("| `")]
    assert hook.OUTSIDE_MARKER not in out and out.startswith("x\n") and out.endswith("\ny\n")
    assert [r.split("`")[1] for r in rows] == [e.pattern for e in OUTSIDE_CORPUS]
    assert all(f"| {e.use} | {e.owner} |" in r for r, e in zip(rows, OUTSIDE_CORPUS, strict=True))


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


def test_status_summary_keeps_no_golden_counts() -> None:
    """docs/status/m7.0.4.toml (the m7_status row) points at the Test Matrix, no numbers."""
    import tomllib

    summary = tomllib.loads((ROOT / "docs/status/m7.0.4.toml").read_text())["summary"]
    assert "Test Matrix" in summary
    assert not re.search(r"\b\d+ (vendored|pass|skipped|divergent)\b", summary), summary


def test_decode_gaps_are_recorded_and_linked() -> None:
    """Each decode-only golden that checks less than Haskell is a linked gap entry.

    Elder's decision of 2026-12-23: recorded in gap-analysis.md, linked from the
    corpus docs (test-matrix.md).
    """
    from markdown.extensions.toc import slugify

    from vibe.tools.conformance import golden

    gaps = (ROOT / "docs/specs/gap-analysis.md").read_text()
    anchors = {slugify(m[1], "-") for m in re.finditer(r"^### (.+)$", gaps, re.M)}
    matrix = (ROOT / "docs/development/test-matrix.md").read_text()
    # CHECK_GAPS: the decode-only gaps plus the round-tripped translations (m7.0.4b review).
    for kind, anchor in golden.CHECK_GAPS.items():
        assert anchor in anchors, (kind, anchor)
        assert f"../specs/gap-analysis.md#{anchor}" in matrix, kind


# Pages that state golden totals, and where: each must use the generated marker.
TOTALS_PAGES = {
    "docs/development/test-matrix.md": hook.TOTALS_MARKER,
    "docs/reference/testing.md": hook.TOTALS_MARKER,
    "docs/specs/gap-analysis.md": "<!-- m7:golden-totals value-gap -->",
}
_HAND_KEPT = re.compile(
    r"\b\d+ files, \d+ pass\b|\b\d+ pass, \d+ skipped\b|\b\d+ skipped \(unread\)"
    r"|\b\d+ divergent\b|\bthe \d+ unread files\b|\b\d+ at the 11\.\d+\.\d+ pins\b"
)


def test_docs_keep_no_golden_counts_by_hand() -> None:
    """Golden totals come from the marker, never from hand-kept numbers (they collided in PRs)."""
    for rel, marker in TOTALS_PAGES.items():
        text = (ROOT / rel).read_text()
        assert marker in text, rel
        assert not _HAND_KEPT.search(text), (rel, _HAND_KEPT.search(text))


def test_docs_render_the_generated_totals(tmp_path: Path) -> None:
    """Rendered through the hook, each page states the totals the registry gives today."""
    root = _repo_copy(tmp_path)

    class Config:
        config_file_path = str(root / "mkdocs.yml")

    for rel in TOTALS_PAGES:
        out = hook.on_page_markdown((ROOT / rel).read_text(), None, Config(), None)
        assert "<!-- m7:golden-totals" not in out.replace(f"`{hook.TOTALS_MARKER}`", ""), rel
    matrix = hook.on_page_markdown(
        (ROOT / "docs/development/test-matrix.md").read_text(), None, Config(), None
    )
    assert f"**{hook.render_totals(root)}**" in matrix
