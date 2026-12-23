"""MkDocs hook: render the divergence registry into the testing guide.

Replaces the ``<!-- m7:divergence-registry -->`` marker line with a table of
every entry in ``tests/conformance/divergences/*.toml``, except the per-file
golden-corpus entries (``tests/conformance/golden/``), which
``docs/hooks/golden_status.py`` summarises per kind on the test-matrix page.
A malformed registry fails the docs build, the same way it fails pytest.
"""

from __future__ import annotations

from pathlib import Path

from vibe.tools.conformance.divergences import DEFAULT_REGISTRY, load_registry

MARKER = "<!-- m7:divergence-registry -->"
GOLDEN_TESTS = "tests/conformance/golden/"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _raises(d: object) -> str:
    names = ", ".join(f"`{n}`" for n in d.raises)  # type: ignore[attr-defined]
    match = d.match  # type: ignore[attr-defined]
    return names + (f" matching `{_cell(match)}`" if match else "")


def render(registry_dir: Path) -> str:
    """Render the registry as a markdown table (or a placeholder when empty)."""
    entries = sorted(
        (
            d
            for d in load_registry(registry_dir).values()
            if not d.test_id.startswith(GOLDEN_TESTS)
        ),
        key=lambda d: (d.system, d.test_id),
    )
    if not entries:
        return "No registered divergences."
    rows = [
        "| System | Test id | Finding | Owner branch | Raises | Note |",
        "|--------|---------|---------|--------------|--------|------|",
    ]
    rows += [
        f"| {d.system} | `{_cell(d.test_id)}` | {d.finding} | `{d.owner_branch}` | "
        f"{_raises(d)} | {_cell(d.note)} |"
        for d in entries
    ]
    return "\n".join(rows)


def on_page_markdown(markdown: str, page, config, files, **kwargs) -> str:
    """Substitute the marker line on any page that contains it."""
    if MARKER not in markdown:
        return markdown
    table = render(Path(config.config_file_path).parent / DEFAULT_REGISTRY)
    return "\n".join(table if line.strip() == MARKER else line for line in markdown.split("\n"))
