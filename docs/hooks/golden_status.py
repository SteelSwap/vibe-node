"""Golden corpus status table (m7.0.4), generated at docs build time.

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

It replaces the ``<!-- m7:golden-status -->`` marker line with the per-kind
table. A registry entry for a golden test that is not in the manifest, or
for an unread (skipped) case, fails the build.
``python docs/hooks/golden_status.py --check`` runs the same
validation without building the site.
"""

from __future__ import annotations

import sys
from pathlib import Path

from vibe.tools.conformance.divergences import DEFAULT_REGISTRY, load_registry
from vibe.tools.conformance.golden import kind_table, load_manifest, render_kind_table

MARKER = "<!-- m7:golden-status -->"
ROOT = Path(__file__).resolve().parents[2]


class GoldenStatusError(ValueError):
    """The manifest and the registry disagree."""


def render(root: Path = ROOT) -> str:
    """The per-kind markdown table; raises :class:`GoldenStatusError` on stray entries."""
    rows, stray, unread = kind_table(load_manifest(root), load_registry(root / DEFAULT_REGISTRY))
    if stray:
        raise GoldenStatusError(f"golden registry entries for no manifest case: {stray}")
    if unread:
        raise GoldenStatusError(
            f"golden registry entries for unread cases (they are skipped, never passing "
            f"or divergent; delete the entries): {unread}"
        )
    return render_kind_table(rows)


def on_page_markdown(markdown: str, page, config, files, **kwargs) -> str:
    """Substitute the marker line on any page that contains it."""
    if MARKER not in markdown:
        return markdown
    table = render(Path(config.config_file_path).parent)
    return "\n".join(table if line.strip() == MARKER else line for line in markdown.split("\n"))


if __name__ == "__main__":
    if sys.argv[1:] != ["--check"]:
        raise SystemExit("usage: python docs/hooks/golden_status.py --check")
    try:
        rows = render()
    except (GoldenStatusError, ValueError) as exc:
        raise SystemExit(f"golden status: {exc}") from exc
    print(f"golden status OK ({rows.count(chr(10)) - 1} kinds)")
