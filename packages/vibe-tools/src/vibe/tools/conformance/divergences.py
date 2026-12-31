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
        raises = ["NotImplementedError"]
        note = "header hash recomputed from re-encoding"

    ``raises`` (required, m7.0.4b) names the exception(s) the test fails with
    today, from the closed vocabulary :data:`RAISES`. The plugin passes them
    as pytest's ``xfail(raises=...)``, so any *other* failure (a real byte
    mismatch once a stub is gone, a crash in a different place) is a plain
    FAILED, not an XFAIL. ``match`` (optional) is a regex the exception's
    message must contain (``pytest.RaisesExc(match=)``); it is required with
    ``Failed`` (``pytest.fail``), which on its own says nothing about why.

    ``owner_branch`` is the ``m7.*`` branch that fixes it, or one of the
    explicit non-branch owners in :data:`OTHER_OWNERS` (the 11.3 watch list).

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

Frozen evidence never skips (m7.0.15)
    In every run, CI's included, a test marked ``golden`` or ``conformance``
    and neither ``oracle`` nor ``devnet`` that is skipped is reported as a
    failure. Such a test reads Haskell output frozen in the repository (a
    vendored golden, a frozen oracle vector), so it can always run; a skip
    would turn missing evidence into a green CI. A check that needs a live
    oracle (an image, a sidecar, a devnet, a database outside the repository)
    carries the ``oracle`` or ``devnet`` marker; that skip is allowed, and
    ``--require-oracles`` fails it where the oracle should exist.

    The one other allowed skip is evidence not frozen yet:
    :func:`require_frozen` (``require_frozen(path, reason)``) or the
    ``pending_evidence(path, reason)`` marker. Both skip only while ``path``
    does not exist; once it is committed both fail the test (m7.0.15b), so
    the call or the mark is replaced by a direct read in the freezing PR and
    a later deletion fails instead of skipping again. ``--require-oracles``
    fails these skips too. An oracle-marked test that also carries ``tcp`` is
    a collection failure: ``addopts`` deselects ``tcp``, so CI would never
    run it.

    A module skipped at collection time (``pytest.skip(...,
    allow_module_level=True)``, a module-level ``importorskip``) has no items,
    so the rules above cannot see it. Its markers are read from the source
    instead (the module-level ``pytestmark``): a module marked ``golden`` or
    ``conformance`` and neither ``oracle`` nor ``devnet`` that skips at
    collection fails in every run (m7.0.15b), like its tests would.

Only the registry may expect a failure (m7.0.15)
    A test with an oracle marker that reports XFAIL (an inline
    ``pytest.mark.xfail`` or ``pytest.xfail()``) without a registry entry is
    reported as a failure: a known disagreement with the Haskell node needs a
    finding ID and an owner, and it is listed on the docs page. Together with
    ``xfail_strict = true`` (``pyproject.toml``) every disagreement CI tolerates
    is a registered strict xfail.

Nothing to compare (m7.0.4b)
    ``@pytest.mark.no_haskell_check(reason="...")`` marks a test that has no
    Haskell check to port, such as a vendored golden file no Haskell test
    reads. The plugin skips it with ``"no Haskell check: <reason>"``: it is
    neither a pass nor an xfail, and ``--require-oracles`` keeps it skipped
    (the oracle is not missing; there is nothing to ask it). The reason is
    required, and a registry entry for such a test fails the run, so an entry
    cannot count it as a divergence (nor, once deleted, as a pass).
"""

from __future__ import annotations

import ast
import importlib
import os
import re
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import NoReturn

import pytest

DEFAULT_REGISTRY = "tests/conformance/divergences"
ENV_VAR = "VIBE_DIVERGENCE_REGISTRY"
INI_NAME = "divergence_registry"
ORACLE_MARKERS = frozenset({"conformance", "golden", "oracle", "devnet"})
FROZEN_MARKERS = frozenset({"conformance", "golden"})
"""Evidence frozen in the repository: never skipped (m7.0.15)."""
LIVE_MARKERS = frozenset({"oracle", "devnet"})
"""Checks that need a live oracle: may skip where it is absent (m7.0.15)."""
NO_CHECK_MARKER = "no_haskell_check"
"""Marks a test with no Haskell check to port; skipped with its reason (m7.0.4b)."""
PENDING_MARKER = "pending_evidence"
"""Marks a test whose frozen evidence is not committed yet; skipped until it is (m7.0.15)."""

_REQUIRED = ("test_id", "finding", "owner_branch", "note")
_OPTIONAL = ("match",)
# Permissive: SER-1, SER-M3, LIVE-4, EVID-11, TXSUB-ACK, N2C-SUBMIT-CODEC, ...
_FINDING_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+$")
_BRANCH_RE = re.compile(r"^m7\.\S+$")

OTHER_OWNERS = frozenset({"upgrade-track (VNODE-598)"})
"""Owners that are not an ``m7.*`` branch, accepted by name only.

``upgrade-track (VNODE-598)`` is the cardano-node 11.3 watch list: kinds the
11.2.4 target does not use (Dijkstra/PV12, Leios, the draft-13 batch VRF),
which move when an 11.3.x becomes the stable release."""

RAISES: Mapping[str, str] = {
    "NotImplementedError": "builtins.NotImplementedError",
    "ModuleNotFoundError": "builtins.ModuleNotFoundError",
    "MissingCodecError": "vibe.tools.conformance.golden.MissingCodecError",
    "AssertionError": "builtins.AssertionError",
    "GoldenCheckError": "vibe.tools.conformance.golden.GoldenCheckError",
    "CodecError": "vibe.core.protocols.codec.CodecError",
    "NameError": "builtins.NameError",
    "UnsupportedEra": "vibe.cardano.consensus.hardfork.cardano.eras.UnsupportedEra",
    "MempoolFailClosedNoReply": "vibe.cardano.mempool.node_ledger.MempoolFailClosedNoReply",
    "Failed": "_pytest.outcomes.Failed",
}
"""The closed vocabulary of ``raises`` names and the classes they stand for.

* ``NotImplementedError``: a contract stub (its message names the module that
  implements it) or a test-side ``MissingEncoder``.
* ``ModuleNotFoundError``: the implementation module does not exist yet.
* ``MissingCodecError``: no golden ``CodecAdapter`` is registered for the kind.
* ``AssertionError``: a comparison of vibe against Haskell's bytes or an
  oracle failed (``GoldenCheckError`` is the golden harness's subclass).
* ``CodecError``: a vibe protocol codec rejected Haskell's bytes.
* ``NameError``: a bug in vibe code, named by the entry's note.
* ``UnsupportedEra``: a strict codec met the Dijkstra era (index 7), which the
  11.2.4 repair target stops on (upgrade track).
* ``MempoolFailClosedNoReply``: the node's LocalTxSubmission run ended with no
  reply because the mempool refused the tx without a verdict (an unported rule,
  or a tip in an era vibe cannot tick).
* ``Failed``: ``pytest.fail``; needs ``match``.

Broad classes (``Exception``, ``ValueError``, ``KeyError``...) are left out on
purpose: an entry must say what goes wrong, and a new name is a reviewed
change to this table."""

_NEEDS_MATCH = frozenset({"Failed"})
_REGISTRY_KEY = pytest.StashKey[dict[str, "Divergence"]]()
_NO_CHECK_ERROR = pytest.StashKey[str]()


class RegistryError(ValueError):
    """A divergence registry file is malformed or conflicts with another."""


class PendingEvidence(pytest.skip.Exception):
    """The skip of a test whose frozen Haskell evidence is not committed yet (m7.0.15)."""


def require_frozen(path: Path, reason: str) -> NoReturn:
    """Skip the test as pending evidence while ``path`` does not exist; fail once it does.

    The only skip a ``golden``/``conformance`` test may take for its own data.
    Once the file is committed the call is dormant: a later deletion of the
    file would turn it back into a pending skip. So an existing ``path`` fails
    the test (m7.0.15b), as the ``pending_evidence`` marker does: the PR that
    freezes the file replaces the call with a direct read.

    Args:
        path: The frozen evidence file the test reads.
        reason: Why it is not frozen yet, with its card (e.g. ``VNODE-637: ...``).
    """
    if path.exists():
        pytest.fail(
            f"require_frozen: {path.name} is committed, so read it directly and delete the "
            f"call (a later deletion must fail, not skip) ({reason})",
            pytrace=False,
        )
    raise PendingEvidence(f"pending evidence, {path.name} not frozen yet: {reason}")


@dataclass(frozen=True, slots=True)
class Divergence:
    """One registered divergence from the Haskell node."""

    system: str
    test_id: str
    finding: str
    owner_branch: str
    note: str
    raises: tuple[str, ...] = ()
    match: str | None = None

    @property
    def reason(self) -> str:
        """The xfail reason string."""
        expect = " | ".join(self.raises)
        if self.match:
            expect += f" matching {self.match!r}"
        return f"{self.finding} → {self.owner_branch}: {self.note} (raises {expect})"

    def xfail_raises(self) -> object:
        """The ``raises=`` argument of the strict xfail."""
        classes = tuple(_exception_class(name) for name in self.raises)
        if self.match is None:
            return classes
        return pytest.RaisesExc(classes, match=self.match)


@cache
def _exception_class(name: str) -> type[BaseException]:
    module, _, attr = RAISES[name].rpartition(".")
    cls = getattr(importlib.import_module(module), attr)
    if not (isinstance(cls, type) and issubclass(cls, BaseException)):
        raise RegistryError(f"raises name {name!r} does not resolve to an exception class")
    return cls


def _check_raises(where: str, entry: dict[str, object]) -> tuple[tuple[str, ...], str | None]:
    raises = entry.get("raises")
    if (
        not isinstance(raises, list)
        or not raises
        or not all(isinstance(r, str) and r for r in raises)
    ):
        raise RegistryError(
            f"{where}: 'raises' must be a non-empty list of exception names from "
            f"{sorted(RAISES)} (run the test with --runxfail to see what it raises)"
        )
    if unknown := sorted(set(raises) - set(RAISES)):
        raise RegistryError(f"{where}: unknown exception name(s) {unknown}; use {sorted(RAISES)}")
    if len(set(raises)) != len(raises):
        raise RegistryError(f"{where}: an exception name is listed twice in 'raises'")
    match = entry.get("match")
    if match is not None:
        if not isinstance(match, str) or not match.strip():
            raise RegistryError(f"{where}: 'match' must be a non-empty string")
        try:
            re.compile(match)
        except re.error as exc:
            raise RegistryError(f"{where}: 'match' is not a valid regex: {exc}") from exc
    for name in _NEEDS_MATCH.intersection(raises):
        if match is None:
            raise RegistryError(f"{where}: {name!r} needs a 'match' regex for its message")
    return tuple(raises), match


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
        if unknown := set(entry) - {*_REQUIRED, *_OPTIONAL, "raises"}:
            raise RegistryError(f"{where}: unknown keys {sorted(unknown)}")
        for key in _REQUIRED:
            value = entry.get(key)
            if not isinstance(value, str) or not value.strip():
                raise RegistryError(f"{where}: '{key}' must be a non-empty string")
        if "::" not in entry["test_id"]:
            raise RegistryError(f"{where}: test_id must be a pytest node id (path::name)")
        if not _FINDING_RE.match(entry["finding"]):
            raise RegistryError(f"{where}: bad finding ID {entry['finding']!r}")
        owner = entry["owner_branch"]
        if not _BRANCH_RE.match(owner) and owner not in OTHER_OWNERS:
            raise RegistryError(
                f"{where}: owner_branch must start with 'm7.' or be one of {sorted(OTHER_OWNERS)}"
            )
        raises, match = _check_raises(where, entry)
        yield Divergence(
            path.stem, **{k: entry[k].strip() for k in _REQUIRED}, raises=raises, match=match
        )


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
    config.addinivalue_line(
        "markers",
        f"{NO_CHECK_MARKER}(reason): no Haskell check to port (e.g. a golden file no Haskell "
        "test reads); skipped with the reason, never a pass, never registrable",
    )
    config.addinivalue_line(
        "markers",
        f"{PENDING_MARKER}(path, reason): frozen evidence at path (repo-relative) is not "
        "committed yet; skipped while it is missing, a failure once it exists",
    )
    path, explicit = registry_dir(config)
    if explicit and not path.is_dir():
        raise pytest.UsageError(f"divergence registry directory not found: {path}")
    try:
        registry = load_registry(path)
        for name in {n for div in registry.values() for n in div.raises}:
            _exception_class(name)
    except (RegistryError, ImportError, AttributeError) as exc:
        raise pytest.UsageError(f"divergence registry: {exc}") from exc
    config.stash[_REGISTRY_KEY] = registry


class UnknownRegistryIds(pytest.Item):
    """A failing item standing for registered test ids that match no collected test.

    An item rather than a usage error so the message also survives pytest-xdist,
    whose workers collect: every worker adds the same item. ``no_check`` lists
    the registered ids of ``no_haskell_check`` tests (m7.0.4b), also an error.
    """

    def __init__(
        self,
        *,
        unknown: list[str],
        no_check: list[str] | None = None,
        hidden: list[str] | None = None,
        **kwargs: object,
    ) -> None:
        super().__init__(**kwargs)
        self.unknown = unknown
        self.no_check = no_check or []
        self.hidden = hidden or []

    def runtest(self) -> None:
        """Fail, listing the unknown ids and the registered no-check tests."""
        parts = []
        if self.unknown:
            parts.append(
                f"{len(self.unknown)} registered test id(s) match no collected test (renamed "
                "or removed test, typo, or missing test data); delete or fix them:\n  "
                + "\n  ".join(self.unknown)
            )
        if self.no_check:
            parts.append(
                f"{len(self.no_check)} registered test id(s) are {NO_CHECK_MARKER} tests "
                "(nothing to compare: skipped, never a pass or a divergence); delete them:\n  "
                + "\n  ".join(self.no_check)
            )
        if self.hidden:
            parts.append(
                f"{len(self.hidden)} oracle test(s) are marked tcp, which addopts deselects, so "
                "CI never runs them; drop the tcp mark or the oracle marker:\n  "
                + "\n  ".join(self.hidden)
            )
        raise RegistryError("\n".join(parts))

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
    no_check: list[str] = []
    hidden = sorted(
        item.nodeid
        for item in items
        if item.get_closest_marker("tcp") is not None
        and ORACLE_MARKERS.intersection(m.name for m in item.iter_markers())
    )
    for item in items:
        if (mark := item.get_closest_marker(NO_CHECK_MARKER)) is not None:
            reason = mark.kwargs.get("reason", mark.args[0] if mark.args else "")
            if not isinstance(reason, str) or not reason.strip():
                item.stash[_NO_CHECK_ERROR] = (
                    f"{item.nodeid}: {NO_CHECK_MARKER} needs a non-empty reason"
                )
                continue
            if div := registry.get(item.nodeid):
                no_check.append(f"{div.system}.toml: {item.nodeid}")
            item.add_marker(pytest.mark.skip(reason=f"no Haskell check: {reason.strip()}"))
    if registry:
        collected: set[str] = set()
        files: set[Path] = set()
        for item in items:
            collected.add(item.nodeid)
            files.add(item.path.resolve())
            if item.get_closest_marker(NO_CHECK_MARKER) is not None:
                continue
            if div := registry.get(item.nodeid):
                item.add_marker(
                    pytest.mark.xfail(strict=True, reason=div.reason, raises=div.xfail_raises())
                )
        files -= _narrowed_files(config)
        unknown = sorted(
            f"{div.system}.toml: {test_id}"
            for test_id, div in registry.items()
            if test_id not in collected
            and (config.rootpath / test_id.split("::", 1)[0]).resolve() in files
        )
    yield
    if unknown or no_check or hidden:
        items.append(
            UnknownRegistryIds.from_parent(
                session,
                name="divergence-registry",
                unknown=unknown,
                no_check=no_check,
                hidden=hidden,
            )
        )


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Fail a ``no_haskell_check`` test whose marker has no reason; apply ``pending_evidence``."""
    if (msg := item.stash.get(_NO_CHECK_ERROR, None)) is not None:
        pytest.fail(msg, pytrace=False)
    if (mark := item.get_closest_marker(PENDING_MARKER)) is not None:
        path = mark.kwargs.get("path", mark.args[0] if mark.args else None)
        reason = mark.kwargs.get("reason", mark.args[1] if len(mark.args) > 1 else None)
        if not (isinstance(path, str) and path and isinstance(reason, str) and reason.strip()):
            pytest.fail(f"{PENDING_MARKER} needs a path and a reason", pytrace=False)
        if (item.config.rootpath / path).exists():
            pytest.fail(
                f"{PENDING_MARKER}: {path} is committed, so this test must run; delete the mark",
                pytrace=False,
            )
        raise PendingEvidence(f"pending evidence, {Path(path).name} not frozen yet: {reason}")


def _skip_reason(longrepr: object) -> str:
    # Skip reports carry (path, lineno, "Skipped: <reason>").
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2])
    return str(longrepr)


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    """Fail skipped frozen evidence, unregistered xfails and, under
    ``--require-oracles``, skipped oracle tests.

    ``tryfirst`` makes this the outermost wrapper, so it sees the report after
    pytest's skipping plugin has applied ``skipif``/``xfail`` handling.
    """
    outcome = yield
    report = outcome.get_result()
    if report.when not in ("setup", "call"):
        return
    names = {m.name for m in item.iter_markers()}
    if hasattr(report, "wasxfail"):
        _unregistered_xfail(item, report, names)
        return
    if not report.skipped or NO_CHECK_MARKER in names:
        return
    pending = call.excinfo is not None and call.excinfo.errisinstance(PendingEvidence)
    frozen = sorted(FROZEN_MARKERS.intersection(names))
    if frozen and not pending and not LIVE_MARKERS.intersection(names):
        report.outcome = "failed"
        report.longrepr = (
            f"frozen evidence never skips: a {'/'.join(frozen)} test reads Haskell output "
            "frozen in the repository, so it runs everywhere, CI included. Mark a check that "
            "needs a live oracle 'oracle' or 'devnet', skip evidence not frozen yet with "
            "require_frozen or pending_evidence, register a known disagreement "
            f"(docs/reference/testing.md) ({_skip_reason(report.longrepr)})"
        )
    elif item.config.getoption("require_oracles"):
        markers = sorted(ORACLE_MARKERS.intersection(names))
        if markers:
            report.outcome = "failed"
            report.longrepr = (
                f"--require-oracles: {'/'.join(markers)} test was skipped, so its "
                f"oracle is missing ({_skip_reason(report.longrepr)})"
            )


def _unregistered_xfail(item: pytest.Item, report: pytest.TestReport, names: set[str]) -> None:
    """Fail an oracle test that expects a failure without a registry entry (m7.0.15)."""
    if not ORACLE_MARKERS.intersection(names):
        return
    if item.nodeid in item.config.stash.get(_REGISTRY_KEY, {}):
        return
    reason = report.wasxfail
    report.outcome = "failed"
    del report.wasxfail
    report.longrepr = (
        f"unregistered xfail on an oracle test: a known disagreement with the Haskell node "
        f"is an entry in {DEFAULT_REGISTRY}/<system>.toml (finding, owner_branch, raises), "
        f"not an inline xfail ({reason})"
    )


def module_markers(path: Path) -> frozenset[str]:
    """The marker names a test module's module-level ``pytestmark`` names (from its source).

    A module skipped at collection time never yields items, so this is the only
    way to know what it holds. Every ``pytest.mark.<name>`` (called or not)
    inside the ``pytestmark`` assignment's value counts.
    """
    try:
        tree = ast.parse(path.read_text())
    except OSError, SyntaxError, UnicodeDecodeError:
        return frozenset()
    names: set[str] = set()
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else []
        if isinstance(node, ast.AnnAssign):
            targets = [node.target]
        if not any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets):
            continue
        for sub in ast.walk(node.value):  # type: ignore[union-attr]
            if (
                isinstance(sub, ast.Attribute)
                and isinstance(sub.value, ast.Attribute)
                and sub.value.attr == "mark"
            ):
                names.add(sub.attr)
    return frozenset(names)


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_make_collect_report(collector: pytest.Collector):
    """Fail a frozen-evidence module skipped at collection time; under
    ``--require-oracles``, fail any module skipped at collection time.
    """
    outcome = yield
    report = outcome.get_result()
    if not report.skipped:
        return
    marks = module_markers(collector.path) if isinstance(collector, pytest.Module) else frozenset()
    frozen = sorted(FROZEN_MARKERS.intersection(marks))
    if frozen and not LIVE_MARKERS.intersection(marks):
        report.outcome = "failed"
        report.longrepr = (
            f"frozen evidence never skips: a {'/'.join(frozen)} module was skipped at "
            "collection time, so none of its tests ran; read committed data directly, or "
            f"skip one test with require_frozen ({_skip_reason(report.longrepr)})"
        )
    elif collector.config.getoption("require_oracles"):
        report.outcome = "failed"
        report.longrepr = (
            "--require-oracles: module skipped at collection time, so its oracle "
            f"is missing ({_skip_reason(report.longrepr)})"
        )
