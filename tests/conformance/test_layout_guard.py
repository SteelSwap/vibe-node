"""The repo-root legacy test directories are frozen (see layout_guard)."""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.tools.conformance import layout_guard
from vibe.tools.conformance.layout_guard import ALLOWLIST_PATH, check, main


def test_repo_layout_matches_allowlist(request: pytest.FixtureRequest) -> None:
    unexpected, _stale = check(request.config.rootpath)
    assert not unexpected, (
        "new files in frozen test locations; put unit/property tests in "
        f"packages/<pkg>/tests/<subsystem>/: {unexpected}"
    )


def _touch(root: Path, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for rel in ("tests/unit/test_a.py", "tests/property/test_b.py", "tests/test_top.py"):
        _touch(tmp_path, rel)
    layout_guard.write_allowlist(tmp_path / ALLOWLIST_PATH, layout_guard.frozen_files(tmp_path))
    return tmp_path


def test_allowed_prefixes_and_caches_ignored(repo: Path) -> None:
    for rel in (
        "tests/conformance/golden/test_x.py",
        "tests/integration/devnet/test_y.py",
        "tests/benchmark/test_z.py",
        "tests/contracts/test_c.py",
        "tests/docs/test_d.py",
        "tests/unit/__pycache__/test_a.cpython-314.pyc",
        "tests/unit/.DS_Store",
    ):
        _touch(repo, rel)
    assert main(["--root", str(repo)]) == 0


@pytest.mark.parametrize(
    "rel",
    [
        "tests/unit/test_new.py",
        "tests/property/test_new.py",
        "tests/test_new.py",
        "tests/sync/test_new.py",
        "tests/perf/bench_new.py",
        "tests/integration/test_new.py",
    ],
)
def test_new_frozen_file_fails(repo: Path, rel: str, capsys) -> None:
    _touch(repo, rel)
    assert main(["--root", str(repo)]) == 1
    assert rel in capsys.readouterr().out


def test_removal_is_fine_and_prune_drops_stale(repo: Path) -> None:
    (repo / "tests/unit/test_a.py").unlink()
    assert check(repo) == ([], ["tests/unit/test_a.py"])
    assert main(["--root", str(repo), "--prune"]) == 0
    assert check(repo) == ([], [])
    assert layout_guard.read_allowlist(repo / ALLOWLIST_PATH) == [
        "tests/property/test_b.py",
        "tests/test_top.py",
    ]
