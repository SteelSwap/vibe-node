"""Golden corpus status table and totals (m7.0.4), generated at docs build time.

An mkdocs hook (``hooks:`` in ``mkdocs.yml``). It joins two inputs, neither
of which needs the vendor submodules (the docs CI does not check them out):

* ``tests/conformance/golden/corpus.sha256``: the manifest of every vendored
  golden file, checked against the checkout by
  ``tests/conformance/golden/test_corpus_accounting.py``;
* ``tests/conformance/divergences/*.toml``: the divergence registry. A golden
  case is skipped when no Haskell test reads its file (``UNREAD``), divergent
  when its test id is registered, and passing otherwise (the test suite keeps
  that true: an unregistered failure fails CI, a registered pass is a
  strict-xfail XPASS that fails CI).

Three markers:

* ``<!-- m7:golden-status -->`` on a line of its own: replaced by the
  per-kind table.
* ``<!-- m7:golden-outside -->`` on a line of its own: replaced by the table
  of golden-named vendored files outside the corpus (``OUTSIDE_CORPUS``: how
  each group is accounted for, its owner and why).
* ``<!-- m7:golden-totals -->`` anywhere in a line (a sentence, a table
  cell): replaced by the one-line totals, ``N files, P pass, S skipped
  (unread), D divergent``. ``<!-- m7:golden-totals value-gap -->`` gives the
  same totals over the cases of the round-trip decoded-value gap
  (``check_gap`` is ``ROUND_TRIP_VALUE_GAP``). Markers inside fenced code
  blocks and inline code spans are left alone, so pages can document them.

No page keeps a golden count by hand: every PR that adds or removes a golden
divergence edits only the registry, and the pages follow. A registry entry
for a golden test that is not in the manifest, or for an unread (skipped)
case, fails the build, and so does an unknown totals scope or a malformed
(unterminated, misspelt) totals marker.
``python docs/hooks/golden_status.py --check`` runs the same validation
without building the site.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from pathlib import Path

from vibe.tools.conformance.divergences import DEFAULT_REGISTRY, load_registry
from vibe.tools.conformance.golden import (
    ROUND_TRIP_VALUE_GAP,
    KindRow,
    check_gap,
    kind_table,
    load_manifest,
    render_kind_table,
    render_outside_table,
)

MARKER = "<!-- m7:golden-status -->"
OUTSIDE_MARKER = "<!-- m7:golden-outside -->"
TOTALS_MARKER = "<!-- m7:golden-totals -->"
TOTALS_PREFIX = "<!-- m7:golden-totals"
_TOTALS_RE = re.compile(r"<!-- m7:golden-totals\b(?P<scope>[^>]*?)-->")
_CODE_SPAN_RE = re.compile(r"(`+)(?:.+?)\1")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
ROOT = Path(__file__).resolve().parents[2]

SCOPES: dict[str, Callable[[str], bool]] = {
    "all": lambda cid: True,
    "value-gap": lambda cid: check_gap(cid) == ROUND_TRIP_VALUE_GAP,
}
"""Totals scopes: which manifest cases a ``golden-totals`` marker counts."""


class GoldenStatusError(ValueError):
    """The manifest and the registry disagree, or a marker is malformed."""


def _rows(root: Path, scope: str = "all") -> list[KindRow]:
    if scope not in SCOPES:
        raise GoldenStatusError(f"unknown golden-totals scope {scope!r} (known: {sorted(SCOPES)})")
    manifest = load_manifest(root)
    rows, stray, unread = kind_table(manifest, load_registry(root / DEFAULT_REGISTRY))
    if stray:
        raise GoldenStatusError(f"golden registry entries for no manifest case: {stray}")
    if unread:
        raise GoldenStatusError(
            f"golden registry entries for unread cases (they are skipped, never passing "
            f"or divergent; delete the entries): {unread}"
        )
    if scope == "all":
        return rows
    keep = SCOPES[scope]
    return kind_table([c for c in manifest if keep(c)], load_registry(root / DEFAULT_REGISTRY))[0]


def render(root: Path = ROOT) -> str:
    """The per-kind markdown table; raises :class:`GoldenStatusError` on stray entries."""
    return render_kind_table(_rows(root))


def render_totals(root: Path = ROOT, scope: str = "all") -> str:
    """The one-line totals, e.g. ``635 files, 64 pass, 21 skipped (unread), 550 divergent``."""
    rows = _rows(root, scope)
    files = sum(r.files for r in rows)
    passing = sum(r.passing for r in rows)
    skipped = sum(r.skipped for r in rows)
    divergent = sum(r.divergent for r in rows)
    return f"{files} files, {passing} pass, {skipped} skipped (unread), {divergent} divergent"


def _substitute_totals(line: str, root: Path) -> str:
    """Replace every totals marker in ``line`` that is not inside a code span."""
    out, pos = [], 0
    for span in _CODE_SPAN_RE.finditer(line):
        out.append(_sub_plain(line[pos : span.start()], root))
        out.append(span.group(0))
        pos = span.end()
    out.append(_sub_plain(line[pos:], root))
    return "".join(out)


def _sub_plain(text: str, root: Path) -> str:
    out = _TOTALS_RE.sub(lambda m: render_totals(root, m["scope"].strip() or "all"), text)
    if TOTALS_PREFIX in out:
        # An unterminated or misspelt marker would otherwise render as an
        # invisible HTML comment, silently dropping the totals.
        raise GoldenStatusError(f"malformed golden-totals marker in {text.strip()!r}")
    return out


def on_page_markdown(markdown: str, page, config, files, **kwargs) -> str:
    """Substitute the table marker lines and the inline totals markers on any page."""
    if MARKER not in markdown and OUTSIDE_MARKER not in markdown and TOTALS_PREFIX not in markdown:
        return markdown
    root = Path(config.config_file_path).parent
    lines, fenced = markdown.split("\n"), False
    for i, line in enumerate(lines):
        if _FENCE_RE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        if line.strip() == MARKER:
            lines[i] = render(root)
        elif line.strip() == OUTSIDE_MARKER:
            lines[i] = render_outside_table()
        elif TOTALS_PREFIX in line:
            lines[i] = _substitute_totals(line, root)
    return "\n".join(lines)


if __name__ == "__main__":
    if sys.argv[1:] != ["--check"]:
        raise SystemExit("usage: python docs/hooks/golden_status.py --check")
    try:
        rows = render()
        totals = {scope: render_totals(scope=scope) for scope in SCOPES}
    except (GoldenStatusError, ValueError) as exc:
        raise SystemExit(f"golden status: {exc}") from exc
    print(f"golden status OK ({rows.count(chr(10)) - 1} kinds; {totals['all']})")
