"""Divergence registry and no-silent-skip policy (pytest plugin).

Haskell analogue: known failures in the Haskell test suites are tagged with
tasty's ``expectFailBecause "reason"`` (``Test.Tasty.ExpectedFailure``), which
fails the suite if the test unexpectedly *passes*. Here a known divergence from
the Haskell node becomes a **strict** xfail carrying the finding ID and the
owning branch, so the PR that fixes it must also delete its registry entry.

Registry
    ``tests/conformance/divergences/<system>.toml``, one file per system so
    concurrent systems never edit the same file::

        [[divergence]]
        test_id = "tests/conformance/golden/test_x.py::test_decode[Block_Conway]"
        finding = "SER-1"
        owner_branch = "m7.1.1-binary-decoder"
        note = "header hash recomputed from re-encoding"

    The directory comes from ``$VIBE_DIVERGENCE_REGISTRY``, else the
    ``divergence_registry`` ini option, else the default above (relative paths
    resolve against the pytest rootdir).

No silent skips
    With ``--require-oracles``, a test marked ``conformance``, ``golden``,
    ``oracle`` or ``devnet`` that is skipped (``pytest.skip``, ``skipif``,
    ``importorskip``, a fixture skip...) is reported as a failure, and so is any
    module skipped at collection time (its markers cannot be known, so it might
    be hiding oracle tests).
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

DEFAULT_REGISTRY = "tests/conformance/divergences"
ENV_VAR = "VIBE_DIVERGENCE_REGISTRY"
INI_NAME = "divergence_registry"
ORACLE_MARKERS = frozenset({"conformance", "golden", "oracle", "devnet"})

_REQUIRED = ("test_id", "finding", "owner_branch", "note")
# Permissive: SER-1, SER-M3, LIVE-4, EVID-11, TXSUB-ACK, N2C-SUBMIT-CODEC, ...
_FINDING_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+$")
_BRANCH_RE = re.compile(r"^m7\.\S+$")
_REGISTRY_KEY = pytest.StashKey[dict[str, "Divergence"]]()


class RegistryError(ValueError):
    """A divergence registry file is malformed or conflicts with another."""


@dataclass(frozen=True, slots=True)
class Divergence:
    """One registered divergence from the Haskell node."""

    system: str
    test_id: str
    finding: str
    owner_branch: str
    note: str

    @property
    def reason(self) -> str:
        """The xfail reason string."""
        return f"{self.finding} → {self.owner_branch}: {self.note}"


def _entries(path: Path) -> Iterator[Divergence]:
    try:
        doc = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as exc:
        raise RegistryError(f"{path.name}: invalid TOML: {exc}") from exc
    if unknown := set(doc) - {"divergence"}:
        raise RegistryError(f"{path.name}: unknown top-level keys {sorted(unknown)}")
    entries = doc.get("divergence", [])
    if not isinstance(entries, list):
        raise RegistryError(f"{path.name}: 'divergence' must be an array of tables")
    for i, entry in enumerate(entries):
        where = f"{path.name}: divergence #{i + 1}"
        if not isinstance(entry, dict):
            raise RegistryError(f"{where}: must be a table")
        if unknown := set(entry) - set(_REQUIRED):
            raise RegistryError(f"{where}: unknown keys {sorted(unknown)}")
        for key in _REQUIRED:
            value = entry.get(key)
            if not isinstance(value, str) or not value.strip():
                raise RegistryError(f"{where}: '{key}' must be a non-empty string")
        if "::" not in entry["test_id"]:
            raise RegistryError(f"{where}: test_id must be a pytest node id (path::name)")
        if not _FINDING_RE.match(entry["finding"]):
            raise RegistryError(f"{where}: bad finding ID {entry['finding']!r}")
        if not _BRANCH_RE.match(entry["owner_branch"]):
            raise RegistryError(f"{where}: owner_branch must start with 'm7.'")
        yield Divergence(path.stem, **{k: entry[k].strip() for k in _REQUIRED})


def load_registry(directory: Path) -> dict[str, Divergence]:
    """Load every ``*.toml`` in ``directory`` into a ``test_id`` index.

    Args:
        directory: Registry directory; a missing directory is an empty registry.

    Returns:
        Mapping of pytest node id to its :class:`Divergence`.

    Raises:
        RegistryError: On a malformed entry or a test_id registered twice.
    """
    registry: dict[str, Divergence] = {}
    if not directory.is_dir():
        return registry
    for path in sorted(directory.glob("*.toml")):
        for div in _entries(path):
            if prev := registry.get(div.test_id):
                raise RegistryError(
                    f"duplicate test_id {div.test_id!r} in {prev.system}.toml and {path.name}"
                )
            registry[div.test_id] = div
    return registry


def registry_dir(config: pytest.Config) -> tuple[Path, bool]:
    """Resolve the registry directory and whether it was set explicitly."""
    configured = os.environ.get(ENV_VAR) or config.getini(INI_NAME)
    path = Path(configured or DEFAULT_REGISTRY)
    if not path.is_absolute():
        path = config.rootpath / path
    return path, bool(configured)


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register ``--require-oracles`` and the ``divergence_registry`` ini option."""
    parser.getgroup("conformance").addoption(
        "--require-oracles",
        action="store_true",
        default=False,
        help="fail (instead of skip) conformance/golden/oracle/devnet tests whose "
        "oracle is missing",
    )
    parser.addini(INI_NAME, f"divergence registry directory (default {DEFAULT_REGISTRY})")


def pytest_configure(config: pytest.Config) -> None:
    """Load and validate the divergence registry once per session."""
    path, explicit = registry_dir(config)
    if explicit and not path.is_dir():
        raise pytest.UsageError(f"divergence registry directory not found: {path}")
    try:
        config.stash[_REGISTRY_KEY] = load_registry(path)
    except RegistryError as exc:
        raise pytest.UsageError(f"divergence registry: {exc}") from exc


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark every registered test as a strict xfail."""
    registry = config.stash.get(_REGISTRY_KEY, {})
    if not registry:
        return
    for item in items:
        if div := registry.get(item.nodeid):
            item.add_marker(pytest.mark.xfail(strict=True, reason=div.reason))


def _skip_reason(longrepr: object) -> str:
    # Skip reports carry (path, lineno, "Skipped: <reason>").
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2])
    return str(longrepr)


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    """Under ``--require-oracles``, turn a skipped oracle test into a failure.

    ``tryfirst`` makes this the outermost wrapper, so it sees the report after
    pytest's skipping plugin has applied ``skipif``/``xfail`` handling.
    """
    outcome = yield
    report = outcome.get_result()
    if (
        report.skipped
        and report.when in ("setup", "call")
        and not hasattr(report, "wasxfail")
        and item.config.getoption("require_oracles")
    ):
        markers = sorted(ORACLE_MARKERS.intersection(m.name for m in item.iter_markers()))
        if markers:
            report.outcome = "failed"
            report.longrepr = (
                f"--require-oracles: {'/'.join(markers)} test was skipped, so its "
                f"oracle is missing ({_skip_reason(report.longrepr)})"
            )


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_make_collect_report(collector: pytest.Collector):
    """Under ``--require-oracles``, a module skipped at collection time fails."""
    outcome = yield
    report = outcome.get_result()
    if report.skipped and collector.config.getoption("require_oracles"):
        report.outcome = "failed"
        report.longrepr = (
            "--require-oracles: module skipped at collection time, so its oracle "
            f"is missing ({_skip_reason(report.longrepr)})"
        )
