"""Code ingest can index chosen refs: the vendor/pins.toml pins, or named ones.

``vibe-node ingest code`` used to index only the N most recent tags of each
repo (``MAX_TAGS_PER_REPO``). Re-indexing the knowledge base for the node
target needs exactly the pinned refs, some of which are commits without a
tag (cardano-base, formal-ledger-specs).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from vibe.tools.ingest.code import _get_release_tags, pinned_refs
from vibe.tools.ingest.config import CODE_REPOS

ROOT = Path(__file__).resolve().parents[4]

PINS_TOML = """
[[pin]]
path = "vendor/node"
repo = "https://example.invalid/org/node.git"
tag = "1.2.3"
commit = "1111111111111111111111111111111111111111"

[[pin]]
path = "vendor/ledger"
repo = "https://example.invalid/org/ledger.git"
tag = "ledger-conway-1.0.0"
commit = "2222222222222222222222222222222222222222"

[[pin]]
path = "vendor/ledger-protocol"
repo = "https://example.invalid/org/ledger.git"
tag = "protocol-0.2.0.3"
commit = "3333333333333333333333333333333333333333"

[[pin]]
path = "vendor/base"
repo = "https://example.invalid/org/base.git"
commit = "4444444444444444444444444444444444444444"

[[pin]]
path = "vendor/not-indexed"
repo = "https://example.invalid/org/other.git"
commit = "5555555555555555555555555555555555555555"
"""

REPOS = {"node": "vendor/node", "ledger": "vendor/ledger", "base": "vendor/base"}


def test_pinned_refs_maps_each_pin_to_its_tag_or_commit(tmp_path: Path) -> None:
    pins = tmp_path / "pins.toml"
    pins.write_text(PINS_TOML)

    refs = pinned_refs(pins, REPOS)

    assert refs == {
        "node": ["1.2.3"],
        # A second checkout of the same upstream repo is indexed through the
        # repo that has a CODE_REPOS entry.
        "ledger": ["ledger-conway-1.0.0", "protocol-0.2.0.3"],
        # No tag: the commit is the ref.
        "base": ["4444444444444444444444444444444444444444"],
    }


def test_pinned_refs_covers_every_indexed_repo_in_the_real_pin_table() -> None:
    refs = pinned_refs(ROOT / "vendor" / "pins.toml", CODE_REPOS)

    assert set(refs) == set(CODE_REPOS)
    assert all(refs.values())


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def tagged_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    for name in ("a", "b", "c"):
        (repo / f"{name}.hs").write_text(f"module {name.upper()} where\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", name)
        _git(repo, "tag", f"1.0.{ord(name) - ord('a')}")
    untagged = _git(repo, "rev-parse", "HEAD~1")
    return repo, untagged


def test_explicit_refs_bypass_the_pattern_filter_and_the_cap(
    tagged_repo: tuple[Path, str],
) -> None:
    repo, untagged = tagged_repo

    # "cardano-node" keeps only clean semver tags and caps to the 10 most
    # recent; explicit refs are taken as given, in the given order.
    assert _get_release_tags(repo, "cardano-node", only=["1.0.0", untagged]) == ["1.0.0", untagged]


def test_explicit_refs_are_deduplicated(tagged_repo: tuple[Path, str]) -> None:
    repo, _ = tagged_repo

    assert _get_release_tags(repo, "cardano-node", only=["1.0.2", "1.0.2"]) == ["1.0.2"]


def test_an_unknown_explicit_ref_is_an_error(tagged_repo: tuple[Path, str]) -> None:
    repo, _ = tagged_repo

    with pytest.raises(RuntimeError, match="9.9.9"):
        _get_release_tags(repo, "cardano-node", only=["1.0.0", "9.9.9"])


# --- CLI argument checks (they run before any database or Ollama call) ---


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--repo", "no-such-repo"], "unknown repo"),
        (["--ref", "11.2.4"], "--ref needs --repo"),
        (["--repo", "cardano-node", "--ref", "11.2.4", "--pinned"], "not both"),
    ],
)
def test_ingest_code_rejects_bad_ref_arguments(args: list[str], message: str) -> None:
    from typer.testing import CliRunner

    from vibe_node.cli import app

    result = CliRunner().invoke(
        app, ["ingest", "code", *args], env={"NO_COLOR": "1", "TERM": "dumb"}
    )

    # Rich may still colour and wrap the usage error (CI forces colour), so
    # compare the text without escape codes, box borders or line breaks.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert result.exit_code == 2
    assert message in " ".join(plain.replace("│", " ").split())
