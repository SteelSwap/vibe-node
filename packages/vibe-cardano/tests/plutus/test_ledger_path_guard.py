"""The node evaluates Plutus only through the ledger path of the uplc fork.

Elder Millenial (2026-12-23): "If something for some reason diverges from
Haskell it could create a chain fork, and we need to be wary of that." The
uplc fork keeps general tooling that is stricter or looser than plutus
1.71.0.0 (the fork's ``docs/divergences.md``; vibe-node
``docs/specs/gaps/plutus.md``, section "M7.5.7"):

* ``uplc.tools.eval`` and ``uplc.machine.Machine.eval`` / ``compile_term``
  reject a free variable anywhere in the term before evaluation, where the
  ledger's ``checkScope`` does not look into ``constr`` fields or ``case``
  branches;
* ``uplc.tools.unflatten`` without a ledger language accepts an
  indefinite-length outer bytestring and ignores remainders (non-strict), or
  rejects the PlutusV1/V2 remainders the ledger allows (strict). It fails on
  free de Bruijn indices at decode time, and it makes none of the
  (language, protocol version) checks of ``deserialiseScript``;
* ``uplc.flat_decoder.decode_program`` alone has no ledger checks, and
  ``uplc.tools.compile`` / ``uplc.optimizer`` rewrite scripts.

Only the ledger path is exact: ``uplc.ledger_api.serialised_script.deserialise_script``
(``deserialiseScript``) and ``uplc.ledger_api.eval.evaluate_script_restricting`` /
``evaluate_script_counting`` (``evaluateScriptRestricting`` / ``Counting``),
which vibe imports through the facade :mod:`vibe.cardano.core_types`
(``tests/contracts/test_core_types_facade.py`` forbids importing
``uplc.ledger_api`` directly). A divergence reachable from a node path is a
defect, not a gap. These tests fail if any module under ``packages/*/src``
reaches the tooling.

The pre-rework bridge ``vibe/cardano/plutus/evaluate.py`` still imports the
tooling. It is dead code on the node path (``test_legacy_bridge_is_not_on_a_node_path``),
and module 5.10 (Plane VNODE-571) deletes it. ``KNOWN`` lists its imports
exactly, so a new use fails, and so does deleting the bridge without
emptying ``KNOWN``. Module 5.10 must keep this guard when it bumps the uplc
pin.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
#: The workspace packages and the root package (``src/vibe_node``, the CLI entry point).
SRC_ROOTS = sorted((ROOT / "packages").glob("*/src")) + [ROOT / "src"]
SKIP_PARTS = {".venv", "vendor", "node_modules", "__pycache__"}

#: Whole modules a node path must not import: general tooling of the uplc fork.
BANNED_MODULES = ("uplc.machine", "uplc.flat_decoder", "uplc.optimizer", "uplc.__main__")

#: Single names a node path must not use (``uplc`` re-exports the tools at package level).
BANNED_NAMES = frozenset(
    {
        "uplc.tools.eval",
        "uplc.tools.unflatten",
        "uplc.tools.compile",
        "uplc.eval",
        "uplc.unflatten",
        "uplc.compile",
        # Re-exported by an allowed module: the check-free flat decoder of uplc.flat_decoder.
        "uplc.ledger_api.serialised_script.decode_program",
    }
)

LEGACY_BRIDGE = "packages/vibe-cardano/src/vibe/cardano/plutus/evaluate.py"
LEGACY_MODULE = "vibe.cardano.plutus.evaluate"

#: Known uses, each (repo-relative path, banned target). Module 5.10 (VNODE-571)
#: deletes the bridge and must empty this set in the same change.
KNOWN: frozenset[tuple[str, str]] = frozenset(
    {
        (LEGACY_BRIDGE, "uplc.machine.ComputationResult"),
        (LEGACY_BRIDGE, "uplc.machine.Machine"),
        (LEGACY_BRIDGE, "uplc.tools.unflatten"),
    }
)


def _banned(target: str) -> bool:
    if target in BANNED_NAMES:
        return True
    return any(target == m or target.startswith(m + ".") for m in BANNED_MODULES)


def _dotted(node: ast.expr) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _uplc(module: str) -> bool:
    return module == "uplc" or module.startswith("uplc.")


def violations(src: str, rel: str = "<src>") -> set[str]:
    """The banned uplc targets ``src`` reaches: imports, attributes, dynamic imports, ``getattr``.

    Aliases are followed file-wide (``import uplc.tools as T; T.eval``,
    ``from uplc import tools; tools.unflatten``, ``import uplc; uplc.eval``,
    ``f = uplc.tools; f.eval``). A star import from any uplc module is itself a
    violation, because it hides which names the file reaches.
    """
    tree = ast.parse(src, filename=rel)
    bound: dict[str, str] = {}
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if _uplc(a.name):
                    if _banned(a.name):
                        found.add(a.name)
                    bound[a.asname or a.name.split(".")[0]] = a.name if a.asname else "uplc"
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            if _uplc(node.module):
                for a in node.names:
                    if a.name == "*":
                        found.add(f"{node.module}.*")
                        continue
                    target = f"{node.module}.{a.name}"
                    if _banned(target):
                        found.add(target)
                    bound[a.asname or a.name] = target
    # Plain re-bindings of a uplc module or name to a local (``f = uplc.tools``).
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            dotted = _dotted(node.value)
            if dotted:
                head, _, rest = dotted.partition(".")
                if head in bound:
                    target = bound[head] + (f".{rest}" if rest else "")
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            bound[t.id] = target
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            dotted = _dotted(node)
            if dotted:
                head, _, rest = dotted.partition(".")
                if head in bound and rest:
                    target = f"{bound[head]}.{rest}"
                    if _banned(target):
                        found.add(target)
        elif isinstance(node, ast.Call):
            func = _dotted(node.func)
            args = node.args
            if (
                func in ("importlib.import_module", "import_module", "__import__")
                and args
                and isinstance(args[0], ast.Constant)
                and isinstance(args[0].value, str)
                and _banned(args[0].value)
            ):
                found.add(args[0].value)
            if (
                func == "getattr"
                and len(args) >= 2
                and isinstance(args[1], ast.Constant)
                and isinstance(args[1].value, str)
            ):
                base = _dotted(args[0])
                if base:
                    head, _, rest = base.partition(".")
                    if head in bound:
                        module = bound[head] + (f".{rest}" if rest else "")
                        if _banned(f"{module}.{args[1].value}"):
                            found.add(f"{module}.{args[1].value}")
    return found


def _src_files() -> list[Path]:
    files = []
    for root in SRC_ROOTS:
        for f in root.rglob("*.py"):
            if SKIP_PARTS.isdisjoint(f.relative_to(ROOT).parts):
                files.append(f)
    return sorted(files)


def _all_violations() -> set[tuple[str, str]]:
    out = set()
    for f in _src_files():
        rel = str(f.relative_to(ROOT))
        for target in violations(f.read_text(), rel):
            out.add((rel, target))
    return out


def test_sources_are_scanned() -> None:
    """The scan is not vacuous: it sees the node package and the legacy bridge."""
    rels = {str(f.relative_to(ROOT)) for f in _src_files()}
    assert "packages/vibe-cardano/src/vibe/cardano/core_types.py" in rels
    assert "src/vibe_node/cli.py" in rels
    assert len(rels) > 100


def test_node_sources_use_only_the_ledger_path() -> None:
    """No module under ``packages/*/src`` reaches uplc's general tooling beyond ``KNOWN``."""
    found = _all_violations()
    new = sorted(found - KNOWN)
    assert not new, (
        "these node sources reach uplc tooling that diverges from Haskell "
        "(use the ledger path through vibe.cardano.core_types instead; see "
        "docs/specs/gaps/plutus.md, M7.5.7):\n" + "\n".join(f"{r}: {t}" for r, t in new)
    )
    stale = sorted(KNOWN - found)
    assert not stale, "KNOWN lists uses that are gone; remove them from KNOWN:\n" + "\n".join(
        f"{r}: {t}" for r, t in stale
    )


def _package_of(f: Path) -> list[str]:
    """The dotted package that contains source file ``f`` (``vibe.cardano.plutus``)."""
    for root in SRC_ROOTS:
        if f.is_relative_to(root):
            parts = list(f.relative_to(root).parts[:-1])
            return parts
    return []


def _absolute(package: list[str], module: str | None, level: int) -> str | None:
    """Resolve a (possibly relative) ``from ... import`` module against ``package``."""
    if not level:
        return module
    if level - 1 > len(package):
        return None
    base = package[: len(package) - (level - 1)]
    return ".".join(base + ([module] if module else []))


def test_legacy_bridge_is_not_on_a_node_path() -> None:
    """The only allowed user of the tooling is imported by no node module."""
    importers = []
    for f in _src_files():
        rel = str(f.relative_to(ROOT))
        if rel == LEGACY_BRIDGE:
            continue
        tree = ast.parse(f.read_text(), filename=rel)
        package = _package_of(f)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                hit = any(a.name == LEGACY_MODULE for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                module = _absolute(package, node.module, node.level)
                hit = module == LEGACY_MODULE or (
                    module == "vibe.cardano.plutus"
                    and any(a.name in ("evaluate", "*") for a in node.names)
                )
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                hit = node.value == LEGACY_MODULE
            else:
                hit = False
            if hit:
                importers.append(f"{rel}:{getattr(node, 'lineno', '?')}")
    assert not importers, importers


# --- the scanner itself ------------------------------------------------------------


@pytest.mark.parametrize(
    "src, target",
    [
        ("from uplc.tools import eval\n", "uplc.tools.eval"),
        ("from uplc.tools import unflatten as u\n", "uplc.tools.unflatten"),
        ("from uplc import unflatten\n", "uplc.unflatten"),
        ("from uplc import eval as e\n", "uplc.eval"),
        ("import uplc.tools as T\nT.unflatten(b)\n", "uplc.tools.unflatten"),
        ("from uplc import tools\ntools.eval(p)\n", "uplc.tools.eval"),
        ("import uplc\nuplc.eval(p)\n", "uplc.eval"),
        ("import uplc.tools\nuplc.tools.compile(p)\n", "uplc.tools.compile"),
        ("from uplc.machine import compile_term\n", "uplc.machine.compile_term"),
        ("from uplc.machine import Machine\n", "uplc.machine.Machine"),
        ("import uplc.machine\n", "uplc.machine"),
        ("from uplc import machine\nmachine.Machine\n", "uplc.machine"),
        ("from uplc.flat_decoder import decode_program\n", "uplc.flat_decoder.decode_program"),
        ("import importlib\nimportlib.import_module('uplc.machine')\n", "uplc.machine"),
        ("import uplc.tools as T\ngetattr(T, 'eval')\n", "uplc.tools.eval"),
        ("import uplc\nf = uplc.tools\nf.unflatten(b)\n", "uplc.tools.unflatten"),
        ("from uplc import tools\nf = tools\nf.eval(p)\n", "uplc.tools.eval"),
        ("from uplc.tools import *\n", "uplc.tools.*"),
        ("from uplc import *\n", "uplc.*"),
        (
            "from uplc.ledger_api.serialised_script import decode_program\n",
            "uplc.ledger_api.serialised_script.decode_program",
        ),
        (
            "from uplc.optimizer.deduplicate import Deduplicate\n",
            "uplc.optimizer.deduplicate.Deduplicate",
        ),
    ],
)
def test_scanner_finds(src: str, target: str) -> None:
    assert target in violations(src)


@pytest.mark.parametrize(
    "src",
    [
        "from vibe.cardano.core_types import PlutusData\n",
        "from uplc.tools import flatten\n",
        "from uplc.ast import Program\n",
        "import uplc.ast\nuplc.ast.Program\n",
        "from uplc.ledger_api.eval import evaluate_script_restricting\n",
        "from uplc.ledger_api.serialised_script import deserialise_script\n",
        "def eval(x):\n    return x\neval(1)\n",
    ],
)
def test_scanner_allows(src: str) -> None:
    assert violations(src) == set()


@pytest.mark.parametrize(
    "package, module, level, expected",
    [
        (["vibe", "cardano", "plutus"], None, 1, "vibe.cardano.plutus"),
        (["vibe", "cardano", "plutus"], "evaluate", 1, LEGACY_MODULE),
        (["vibe", "cardano", "ledger"], "plutus.evaluate", 2, LEGACY_MODULE),
        (["vibe", "cardano"], "x", 0, "x"),
    ],
)
def test_relative_imports_resolve(package, module, level, expected) -> None:
    assert _absolute(package, module, level) == expected
