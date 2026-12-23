"""One owner per type: every shared type reaches vibe through ``vibe.cardano.core_types``.

Elder Millenial's rule (2026-12-22; long-term plan Plane VNODE-599): a type
is never defined in two toolboxes. The facade re-exports the chosen source
of each type vibe shares with a fork it builds on (Plutus ``Data`` and the
plutus-ledger-api tables from uplc, as in Haskell, where ``Data`` lives in
plutus-core). These checks keep it that way:

* the facade's names are exactly the objects of the sources it names, and it
  re-exports nothing it does not import;
* no vibe file imports a facade name from anywhere but the facade, and none
  imports a module the facade owns wholesale (``uplc.data_codec``,
  ``uplc.ledger_api``) — so switching a source means editing only the facade;
* no vibe file defines a class, function or module-level alias with a facade
  name, so the type cannot quietly gain a second owner;
* the ledger's ``Language`` and plutus-ledger-api's ``PlutusLedgerLanguage``
  (two Haskell types) keep the same constructors in the same order, which is
  what lets them convert by ``int``;
* ``Data`` equality and hashing are Haskell's derived instances (iterative
  ``data_eq``/``data_hash``), also when a record holding ``Data`` is compared.

Scanned: every ``*.py`` under ``packages/*/src``, ``packages/*/tests``,
``tests``, ``scripts`` and ``infra``, including imports inside functions.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from dataclasses import dataclass
from pathlib import Path

import pytest

from vibe.cardano import core_types
from vibe.cardano.core_types import (
    PlutusConstr,
    PlutusInteger,
    PlutusLedgerLanguage,
    PlutusList,
    data_eq,
    data_hash,
)
from vibe.cardano.ledger.core.plutus.language import Language

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
FACADE = "vibe.cardano.core_types"
FACADE_FILE = ROOT / "packages/vibe-cardano/src/vibe/cardano/core_types.py"
SCAN_ROOTS = ("packages", "tests", "scripts", "infra")
SKIP_PARTS = {".venv", "vendor", "node_modules", "__pycache__", "site"}

#: Modules the facade owns as a whole: nothing in vibe imports them directly.
OWNED_MODULES = ("uplc.data_codec", "uplc.ledger_api")

#: Known imports of a facade *name* from another package, each with its reason.
#: Keys are (repo-relative path, module, name).
ALLOWED: dict[tuple[str, str, str], str] = {
    (
        "packages/vibe-cardano/src/vibe/cardano/plutus/evaluate.py",
        "pycardano.plutus",
        "PlutusData",
    ): (
        "pycardano's PlutusData is pycardano's user-dataclass base, a different type; "
        "the legacy bridge converts it into the facade type. Module 5.10 "
        "(VNODE-571) deletes the bridge."
    ),
}


def _facade_sources() -> dict[str, str]:
    """``name -> source module`` for every ``from M import N`` in the facade."""
    out: dict[str, str] = {}
    for node in ast.parse(FACADE_FILE.read_text()).body:
        if isinstance(node, ast.ImportFrom) and node.module and node.module != "__future__":
            for a in node.names:
                out[a.asname or a.name] = node.module
    return out


SOURCES = _facade_sources()
NAMES = frozenset(core_types.__all__)


def _vibe_files() -> list[Path]:
    files = []
    for top in SCAN_ROOTS:
        for f in (ROOT / top).rglob("*.py"):
            rel = f.relative_to(ROOT)
            if SKIP_PARTS.isdisjoint(rel.parts) and f != FACADE_FILE:
                files.append(f)
    return sorted(files)


FILES = _vibe_files()


def _rel_src(f: Path) -> tuple[str, str]:
    return str(f.relative_to(ROOT)), f.read_text()


def _module_of(rel: str) -> str:
    """Dotted module of the repo-relative path ``rel``, for relative imports (best effort)."""
    parts = Path(rel).with_suffix("").parts
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    return ".".join(parts)


def _resolve(node: ast.ImportFrom, rel: str) -> str:
    if not node.level:
        return node.module or ""
    pkg = _module_of(rel).split(".")
    if Path(rel).name != "__init__.py":
        pkg = pkg[:-1]
    pkg = pkg[: len(pkg) - (node.level - 1)]
    return ".".join(pkg + ([node.module] if node.module else []))


def _owned(module: str) -> bool:
    return any(module == m or module.startswith(m + ".") for m in OWNED_MODULES)


def _dotted(node: ast.expr) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _import_violations(rel: str, src: str) -> list[str]:
    bad = []
    for node in ast.walk(ast.parse(src, filename=rel)):
        if isinstance(node, ast.ImportFrom):
            module = _resolve(node, rel)
            for a in node.names:
                full = f"{module}.{a.name}"
                if _owned(module) or _owned(full):
                    bad.append(f"{rel}:{node.lineno}: from {module} import {a.name}")
                elif a.name in NAMES and module != FACADE:
                    if (rel, module, a.name) not in ALLOWED:
                        bad.append(f"{rel}:{node.lineno}: {a.name} from {module}")
        elif isinstance(node, ast.Import):
            bad += [f"{rel}:{node.lineno}: import {a.name}" for a in node.names if _owned(a.name)]
        elif isinstance(node, ast.Attribute) and node.attr in NAMES:
            dotted = _dotted(node)
            if dotted and dotted.split(".")[0] == "uplc":
                bad.append(f"{rel}:{node.lineno}: {dotted}")
    return bad


def _definition_violations(rel: str, src: str) -> list[str]:
    tree = ast.parse(src, filename=rel)
    bad = [
        f"{rel}:{n.lineno}: class {n.name}"
        for n in ast.walk(tree)
        if isinstance(n, ast.ClassDef) and n.name in NAMES
    ]
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in NAMES:
            bad.append(f"{rel}:{n.lineno}: def {n.name}")
        if isinstance(n, ast.Assign):
            targets = n.targets
        elif isinstance(n, ast.AnnAssign):
            targets = [n.target]
        elif isinstance(n, ast.TypeAlias):
            targets = [n.name]
        else:
            targets = []
        bad += [
            f"{rel}:{n.lineno}: {t.id} = ..."
            for t in targets
            if isinstance(t, ast.Name) and t.id in NAMES
        ]
    return bad


# --- the facade itself ----------------------------------------------------------------


def test_facade_names_are_the_source_objects():
    """Each re-export is the very object of the source the facade imports it from."""
    assert SOURCES, "the facade imports nothing"
    for name, module in SOURCES.items():
        assert getattr(core_types, name) is getattr(importlib.import_module(module), name), name


def test_facade_exports_what_it_imports():
    """``__all__`` is the imported names plus the facade's own ``DATA_TYPES`` tuple."""
    assert NAMES == set(SOURCES) | {"DATA_TYPES"}
    assert set(core_types.DATA_TYPES) == {
        getattr(core_types, n)
        for n in ("PlutusConstr", "PlutusMap", "PlutusList", "PlutusInteger", "PlutusByteString")
    }


def test_plutus_data_comes_from_plutus_core_port():
    """Plutus ``Data`` lives in plutus-core in Haskell, so its owner is the uplc fork."""
    for name in ("PlutusData", "PlutusConstr", "PlutusMap", "PlutusList", "PlutusInteger"):
        assert SOURCES[name] == "uplc.ast"
    for name in ("data_eq", "data_hash", "encode_data", "decode_data", "memory_usage"):
        assert SOURCES[name] == "uplc.data_codec"


# --- nobody bypasses the facade -------------------------------------------------------


def test_no_vibe_import_bypasses_the_facade():
    bad = [v for f in FILES for v in _import_violations(*_rel_src(f))]
    assert not bad, (
        "import these from vibe.cardano.core_types (one owner per type, VNODE-599): "
        + "; ".join(bad)
    )


def test_no_vibe_definition_shadows_a_facade_name():
    bad = [v for f in FILES for v in _definition_violations(*_rel_src(f))]
    assert not bad, (
        "vibe defines a name the core-types facade already owns; use the facade's: "
        + "; ".join(bad)
    )


def test_allowlist_entries_still_exist():
    """A stale allowlist entry would hide a future bypass, so each must still match."""
    for path, module, name in ALLOWED:
        src = (ROOT / path).read_text()
        assert f"from {module} import {name}" in src, (path, module, name)


def test_the_scanner_sees_a_bypass():
    """Self-check of the scanner on synthetic sources."""
    src = (
        "from uplc.ast import PlutusData, Program\n"
        "from uplc import data_codec\n"
        "import uplc.ledger_api.versions\n"
        "def f():\n"
        "    from uplc.data_codec import encode_data\n"
        "    return uplc.ast.PlutusConstr\n"
        "class PlutusMap: ...\n"
        "PlutusLedgerLanguage = int\n"
    )
    imports = _import_violations("tests/contracts/probe.py", src)
    defs = _definition_violations("tests/contracts/probe.py", src)
    assert len(imports) == 5, imports
    assert len(defs) == 2, defs


# --- two Haskell enums, one ordering --------------------------------------------------


def test_ledger_language_and_plutus_ledger_language_agree():
    """``Cardano.Ledger.Plutus.Language`` and ``PlutusLedgerApi.Common.Versions.PlutusLedgerLanguage``.

    Each is checked against its own Haskell source (``test_contracts.py`` for
    the ledger's, the uplc fork's suite for plutus-ledger-api's); this pins
    that their constructors and ``fromEnum`` values stay identical.
    """
    assert [(m.name, m.value) for m in Language] == [
        (m.name, m.value) for m in PlutusLedgerLanguage
    ]
    assert Language is not PlutusLedgerLanguage


# --- Data equality is Haskell's derived Eq --------------------------------------------


@dataclass(frozen=True, slots=True)
class _Holder:
    datum: object


def test_data_equality_is_data_eq_at_any_depth():
    """Ledger records holding ``Data`` compare with ``data_eq`` and hash with ``data_hash``."""
    depth = 50_000
    a = b = PlutusInteger(0)
    for _ in range(depth):
        a = PlutusList([a])
        b = PlutusList([b])
    assert data_eq(a, b) and _Holder(a) == _Holder(b)
    assert hash(a) == data_hash(a) == data_hash(b)
    assert not data_eq(PlutusConstr(0, [a]), PlutusConstr(1, [a]))
    assert inspect.getsourcefile(type(a)) == inspect.getsourcefile(core_types.PlutusData)
