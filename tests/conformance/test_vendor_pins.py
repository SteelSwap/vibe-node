"""Vendored Haskell sources match the cardano-node 11.2.4 pin table.

``vendor/pins.toml`` is the machine-readable pin table (rework plan module
m7.0.1). These tests check that:

* every pinned submodule's gitlink (the commit recorded in the index) equals
  the pinned commit, and ``.gitmodules`` points at the pinned repository;
* every submodule in ``.gitmodules`` is either pinned or listed as unpinned
  with a reason, so nothing is vendored silently, and an unpinned entry that
  records a commit (the uplc fork) matches its gitlink and URL;
* the ``version:`` field of each listed ``.cabal`` file, read at the pinned
  commit, equals the version in the 11.2.4 release notes' package table.

The ``.cabal`` check needs the submodules' objects. A missing checkout is an
error, not a skip. Check it out with the URL given on the command line,
``git -c submodule.<path>.url=<url> submodule update --init <path>`` (the
failure message spells it out), so that nothing is written to the
repository's shared git config: in a worktree, a plain ``submodule update
--init`` records the URL there, and a local path recorded there breaks every
other worktree. See packages/vibe-cardano/CONVENTIONS.md for the
shared-object-store setup.
"""

from __future__ import annotations

import configparser
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PINS = tomllib.loads((ROOT / "vendor" / "pins.toml").read_text())


def _git(*args: str, cwd: Path = ROOT) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def _gitmodules() -> dict[str, str]:
    cp = configparser.ConfigParser()
    cp.read_string((ROOT / ".gitmodules").read_text())
    return {cp[s]["path"]: cp[s]["url"] for s in cp.sections()}


def _checkout_command(path: str) -> str:
    """The checkout for a missing submodule, with its URL given per command.

    ``-c submodule.<path>.url`` keeps ``submodule update --init`` from
    writing the URL into the repository's shared git config.
    """
    url = _gitmodules()[path]
    return f"git -c submodule.{path}.url={url} submodule update --init {path}"


def _norm(url: str) -> str:
    return url.removesuffix(".git").rstrip("/")


PIN_IDS = [p["path"] for p in PINS["pin"]]


@pytest.mark.parametrize("pin", PINS["pin"], ids=PIN_IDS)
def test_gitlink_matches_pin(pin: dict):
    out = _git("ls-files", "-s", "--", pin["path"]).split()
    assert out, f"{pin['path']} is not a submodule in the index"
    mode, sha = out[0], out[1]
    assert mode == "160000", f"{pin['path']} is not a gitlink (mode {mode})"
    assert sha == pin["commit"], f"{pin['path']} is at {sha}, pinned {pin['commit']}"


@pytest.mark.parametrize("pin", PINS["pin"], ids=PIN_IDS)
def test_gitmodules_url_matches_pin(pin: dict):
    modules = _gitmodules()
    assert pin["path"] in modules, f"{pin['path']} missing from .gitmodules"
    assert _norm(modules[pin["path"]]) == _norm(pin["repo"])


def test_every_submodule_is_accounted_for():
    pinned = {p["path"] for p in PINS["pin"]}
    unpinned = {u["path"] for u in PINS.get("unpinned", [])}
    assert not pinned & unpinned
    modules = set(_gitmodules())
    assert modules == pinned | unpinned, (
        f"not in pins.toml: {sorted(modules - pinned - unpinned)}; "
        f"in pins.toml but not .gitmodules: {sorted((pinned | unpinned) - modules)}"
    )
    for u in PINS.get("unpinned", []):
        assert u.get("reason"), f"{u['path']}: unpinned submodules need a reason"


UNPINNED_WITH_COMMIT = [u for u in PINS.get("unpinned", []) if "commit" in u]


@pytest.mark.parametrize(
    "entry", UNPINNED_WITH_COMMIT, ids=[u["path"] for u in UNPINNED_WITH_COMMIT]
)
def test_unpinned_commit_matches_gitlink(entry: dict):
    """A non-Haskell submodule that records its commit (the uplc fork) matches its gitlink."""
    out = _git("ls-files", "-s", "--", entry["path"]).split()
    assert out, f"{entry['path']} is not a submodule in the index"
    assert out[0] == "160000", f"{entry['path']} is not a gitlink (mode {out[0]})"
    assert out[1] == entry["commit"], f"{entry['path']} is at {out[1]}, recorded {entry['commit']}"
    assert "repo" in entry, f"{entry['path']}: an unpinned entry with a commit needs its repo"
    assert _norm(_gitmodules()[entry["path"]]) == _norm(entry["repo"])


CABAL_CASES = [
    pytest.param(pin, cabal, version, id=f"{pin['path']}:{cabal}")
    for pin in PINS["pin"]
    for cabal, version in pin.get("packages", {}).items()
]


@pytest.mark.parametrize(("pin", "cabal", "version"), CABAL_CASES)
def test_cabal_version_at_pinned_commit(pin: dict, cabal: str, version: str):
    sub = ROOT / pin["path"]
    if not (sub / ".git").exists():
        pytest.fail(
            f"{pin['path']} is not checked out (missing oracle data is an error); run "
            f"`{_checkout_command(pin['path'])}`"
        )
    text = _git("show", f"{pin['commit']}:{cabal}", cwd=sub)
    m = re.search(r"^version:\s*(\S+)", text, re.M)
    assert m, f"{cabal} has no version field"
    assert m.group(1) == version, f"{cabal} at {pin['commit'][:12]} is {m.group(1)}"
