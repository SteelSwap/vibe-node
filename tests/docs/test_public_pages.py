"""M7.0.0 (VNODE-435) acceptance: the public rework pages and the status tables.

* The two public pages the kickoff added, ``docs/development/haskell-fidelity-review.md``
  and ``docs/development/rework-plan.md``, contain no local absolute paths
  (a home directory, a temp directory, a drive letter, a ``file://`` URL).
  The Genesis mode design page (``docs/development/genesis-mode.md``, M7.3.19)
  is held to the same rule.
* ``mkdocs build`` renders the generated status tables: ``mkdocs.yml`` runs
  the ``m7_status`` hook, ``milestones.md`` carries both markers, and the hook
  turns them into a summary row per system and a row per registry module.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PAGES = [
    "docs/development/haskell-fidelity-review.md",
    "docs/development/rework-plan.md",
    "docs/development/genesis-mode.md",
]

# Written with character classes so this file itself names no such path.
LOCAL_PATH = re.compile(
    r"(?<![\w.])(?:/(?:[U]sers|[h]ome|[p]rivate|[t]mp|[v]ar/folders|[r]oot)/"
    r"|[~]/|[A-Za-z]:\\|[f]ile://)"
)


@pytest.mark.parametrize("page", PAGES)
def test_public_page_has_no_local_paths(page: str) -> None:
    text = (ROOT / page).read_text()
    hits = [
        f"{page}:{n}: {line.strip()}"
        for n, line in enumerate(text.splitlines(), 1)
        if LOCAL_PATH.search(line)
    ]
    assert not hits, f"local absolute paths in a public page: {hits}"


@pytest.mark.parametrize(
    "line",
    [
        "see " + "/" + "Users/someone/x.md",
        "in " + "/" + "home/someone/notes",
        "scratch " + "/" + "private/tmp/x",
        "copy " + "~" + "/Cardano/plan",
        "file" + "://localhost/x",
        "copied from C:" + "\\" + "Users\\someone\\plan.md",
    ],
)
def test_local_path_pattern_catches(line: str) -> None:
    assert LOCAL_PATH.search(line)


@pytest.mark.parametrize("line", ["vendor/cardano-ledger/libs/x.hs", "https://github.com/a/b"])
def test_local_path_pattern_allows_repo_paths(line: str) -> None:
    assert not LOCAL_PATH.search(line)


def _hook():
    path = ROOT / "docs" / "hooks" / "m7_status.py"
    spec = importlib.util.spec_from_file_location("m7_status", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


def test_status_tables_render_in_milestones() -> None:
    hook = _hook()
    mkdocs = (ROOT / "mkdocs.yml").read_text()
    assert "docs/hooks/m7_status.py" in mkdocs.split("hooks:", 1)[1]
    page = (ROOT / "docs" / "development" / "milestones.md").read_text()
    assert hook.SUMMARY_MARKER in page and hook.MODULES_MARKER in page
    report = hook.load()
    out = hook.replace_markers(page, report)
    assert hook.SUMMARY_MARKER not in out and hook.MODULES_MARKER not in out
    for system in report.systems:
        assert re.search(rf"^\|[^|\n]*{re.escape(system)}\b", out, re.M), system
    for module in report.modules:
        assert f"`{module.id}-" in out or f"`{module.id}`" in out, module.id
