"""Scripts pinned to an older Python in ruff's table parse with that grammar.

Some files run outside the project's 3.14 environment: inside the devnet and
oracle images, or on a Docker host's own ``python3``. ``pyproject.toml`` lists
them under ``[tool.ruff] per-file-target-version`` so the formatter keeps
syntax that version understands, for example the parentheses PEP 758 (3.14)
lets ``except (A, B):`` drop. A file that slips through, or a new script added
without its pin noticed, fails at run time in the container, before it
records anything; m7.7.3's limits probe did, with ``except Closed, OSError:``.

This test parses every file a pin matches with ``ast``'s ``feature_version``
for that version, so the same mistake fails here instead.
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]


def _pinned() -> list[tuple[str, tuple[int, int]]]:
    ruff = tomllib.loads((_ROOT / "pyproject.toml").read_text())["tool"]["ruff"]
    out: list[tuple[str, tuple[int, int]]] = []
    for pattern, target in ruff.get("per-file-target-version", {}).items():
        version = (int(target[2]), int(target[3:]))  # "py311" -> (3, 11)
        for path in sorted(_ROOT.glob(pattern)):
            if path.suffix == ".py":
                out.append((path.relative_to(_ROOT).as_posix(), version))
    return out


_PINNED = _pinned()


def test_every_pin_matches_a_file() -> None:
    ruff = tomllib.loads((_ROOT / "pyproject.toml").read_text())["tool"]["ruff"]
    for pattern in ruff.get("per-file-target-version", {}):
        assert any(_ROOT.glob(pattern)), (
            f"per-file-target-version entry matches nothing: {pattern}"
        )


@pytest.mark.parametrize(("path", "version"), _PINNED, ids=[p for p, _ in _PINNED])
def test_pinned_script_parses_at_its_target(path: str, version: tuple[int, int]) -> None:
    ast.parse((_ROOT / path).read_text(), filename=path, feature_version=version)
