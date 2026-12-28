"""Which refs of a vendor repo code ingest indexes: pinned, named or recent tags.

Split out of :mod:`vibe.tools.ingest.code` so these git and ``tomllib``
helpers load without that module's database, embedding and parser imports.
``code`` re-exports them.
"""

from __future__ import annotations

import logging
import subprocess
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path

from vibe.tools.ingest.config import EXCLUDE_PATTERNS, MAX_TAGS_PER_REPO, TAG_PATTERNS

logger = logging.getLogger(__name__)


def _run_git(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
    """Run a git command and return the result."""
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def _repo_key(url: str) -> str:
    """Normalise a git URL so two checkouts of one upstream repo compare equal."""
    return url.strip().removesuffix("/").removesuffix(".git").lower()


def pinned_refs(pins_path: Path, repos: Mapping[str, str]) -> dict[str, list[str]]:
    """Map each indexed repo to the refs ``vendor/pins.toml`` pins for it.

    A pin's ref is its ``tag``, or its ``commit`` when the pin has no tag.
    A pin whose path is not an indexed repo (a second checkout such as
    ``vendor/cardano-ledger-protocol``) is indexed through the indexed repo
    with the same upstream URL. Pins of repos that are not indexed at all
    are skipped. Refs keep the table's order.
    """
    pins = tomllib.loads(pins_path.read_text()).get("pin", [])
    by_path = {rel: name for name, rel in repos.items()}
    by_url = {
        _repo_key(pin["repo"]): by_path[pin["path"]]
        for pin in pins
        if pin.get("path") in by_path and pin.get("repo")
    }

    refs: dict[str, list[str]] = {}
    for pin in pins:
        name = by_path.get(pin.get("path", "")) or by_url.get(_repo_key(pin.get("repo", "")))
        if name is None:
            continue
        ref = pin.get("tag") or pin["commit"]
        if ref not in refs.setdefault(name, []):
            refs[name].append(ref)
    return refs


def _is_commit(repo_path: Path, ref: str) -> bool:
    """Whether ``ref`` (a tag, branch or commit) names a commit in the repo."""
    verify = ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"]
    return _run_git(verify, cwd=repo_path).returncode == 0


def _resolve_refs(repo_path: Path, refs: Iterable[str]) -> list[str]:
    """Check that every ref names a commit in the repo; keep order, drop repeats."""
    wanted = list(dict.fromkeys(refs))
    missing = [ref for ref in wanted if not _is_commit(repo_path, ref)]
    if missing:
        raise RuntimeError(
            f"Refs not found in {repo_path} (fetch them first): {', '.join(missing)}"
        )
    return wanted


def _get_release_tags(
    repo_path: Path, repo_name: str, only: Iterable[str] | None = None
) -> list[str]:
    """List release tags for a repo, filtered and sorted by commit date.

    Tags are filtered by TAG_PATTERNS (include) and EXCLUDE_PATTERNS
    (exclude pre-release/test), then sorted by git commit date (oldest
    first) and capped to MAX_TAGS_PER_REPO most recent.

    With ``only``, exactly those refs (tags or commits) are returned, in the
    given order and without the filters or the cap; a ref the repo does not
    have is an error.
    """
    if only is not None:
        return _resolve_refs(repo_path, only)

    result = _run_git(["tag", "--list"], cwd=repo_path)
    if result.returncode != 0:
        logger.warning("Failed to list tags in %s: %s", repo_path, result.stderr)
        return []

    tags = [t.strip() for t in result.stdout.splitlines() if t.strip()]

    # Include filter
    pattern = TAG_PATTERNS.get(repo_name)
    if pattern is not None:
        tags = [t for t in tags if pattern.search(t)]

    # Exclude pre-release, test, and RC tags
    tags = [t for t in tags if not EXCLUDE_PATTERNS.search(t)]

    # Sort by git commit date (oldest first) instead of string sort
    # This handles repos with inconsistent tag naming (e.g., cardano-ledger)
    date_result = _run_git(
        ["tag", "--list", "--sort=creatordate", "--format=%(refname:short)"],
        cwd=repo_path,
    )
    if date_result.returncode == 0:
        date_ordered = [t.strip() for t in date_result.stdout.splitlines() if t.strip()]
        tag_set = set(tags)
        tags = [t for t in date_ordered if t in tag_set]
    else:
        tags.sort()

    # Cap to most recent N tags per repo
    max_tags = MAX_TAGS_PER_REPO.get(repo_name)
    if max_tags is not None and len(tags) > max_tags:
        logger.info(
            "Capping %s from %d to %d most recent tags",
            repo_name,
            len(tags),
            max_tags,
        )
        tags = tags[-max_tags:]

    return tags
