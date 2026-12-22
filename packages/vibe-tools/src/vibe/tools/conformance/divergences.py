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

    A registered ``test_id`` that matches no collected test in a file that was
    collected (renamed or removed test, typo, missing test data) adds a failing
    ``divergence-registry`` item that lists it.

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


class UnknownRegistryIds(pytest.Item):
    """A failing item standing for registered test ids that match no collected test.

    An item rather than a usage error so the message also survives pytest-xdist,
    whose workers collect: every worker adds the same item.
    """

    def __init__(self, *, unknown: list[str], **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.unknown = unknown

    def runtest(self) -> None:
        """Fail, listing the unknown ids."""
        raise RegistryError(
            f"{len(self.unknown)} registered test id(s) match no collected test (renamed "
            "or removed test, typo, or missing test data); delete or fix them:\n  "
            + "\n  ".join(self.unknown)
        )

    def repr_failure(
        self, excinfo: pytest.ExceptionInfo[BaseException], style: object = None
    ) -> str:
        """Show the message alone, without a traceback."""
        return str(excinfo.value)

    def reportinfo(self) -> tuple[Path, None, str]:
        """Locate the failure at the registry."""
        return self.path, None, "divergence registry"


def _narrowed_files(config: pytest.Config) -> set[Path]:
    """Files the command line narrows to particular tests (``path::name`` arguments)."""
    base = config.invocation_params.dir
    return {(base / arg.split("::", 1)[0]).resolve() for arg in config.args if "::" in arg}


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection_modifyitems(
    session: pytest.Session, config: pytest.Config, items: list[pytest.Item]
) -> Iterator[None]:
    """Mark every registered test as a strict xfail; fail on ids that match no test.

    The part before ``yield`` runs before ``-k``/``-m``/``--deselect`` drop items,
    so a registered id missing there was not collected at all: the test was
    renamed or removed, the id has a typo, or the data that parametrizes it is
    missing. That is checked for every file that was collected, unless the
    command line names single tests in it (``path::name``). The failure is added
    after deselection, so it is never filtered out.
    """
    registry = config.stash.get(_REGISTRY_KEY, {})
    unknown: list[str] = []
    if registry:
        collected: set[str] = set()
        files: set[Path] = set()
        for item in items:
            collected.add(item.nodeid)
            files.add(item.path.resolve())
            if div := registry.get(item.nodeid):
                item.add_marker(pytest.mark.xfail(strict=True, reason=div.reason))
        files -= _narrowed_files(config)
        unknown = sorted(
            f"{div.system}.toml: {test_id}"
            for test_id, div in registry.items()
            if test_id not in collected
            and (config.rootpath / test_id.split("::", 1)[0]).resolve() in files
        )
    yield
    if unknown:
        items.append(
            UnknownRegistryIds.from_parent(session, name="divergence-registry", unknown=unknown)
        )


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
