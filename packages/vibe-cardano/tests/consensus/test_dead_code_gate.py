"""M7.3.1 and M7.3.14c gate: the dead consensus duplicates they deleted stay deleted.

M7.3.1 (VNODE-532, PR #162, closes CDB-19 and CPH-21) deleted:

* ``consensus/praos.py``: a second ``PraosState`` with ``apply_header``,
  ``leader_check`` and ``ActiveSlotCoeff``;
* ``consensus/chain_selection.py``: a chain order of its own (Haskell has one,
  ``comparePraos`` in ``Ouroboros.Consensus.Protocol.Praos.Common``);
* the invented, slot-keyed header checkpoints (``validate_checkpoint``,
  ``Checkpoints``, ``HeaderValidationFailure.CHECKPOINT_MISMATCH``). Haskell's
  ``validateIfCheckpoint`` (``HeaderValidation.hs:431-441``) is keyed by block
  number and read from the config; m7.3.8a ports it as part of
  ``validate_envelope``;
* the re-exports of ``consensus/__init__.py``.

The card's acceptance gate was ``grep -rn "consensus.praos\\b\\|chain_selection\\|
validate_checkpoint\\|apply_header" packages tests infra`` returning nothing.
That literal grep cannot stay empty: ``chain_selection`` is also the name of
the real ports of ``ChainSel.chainSelection`` and ``initialChainSelection``
(``storage/chain_db/chain_sel.py``), and ``consensus.praos`` with an
unescaped dot matches the ``consensus/praos-header-replay`` vector paths. This
test is the narrowed gate: it checks the deleted modules and names, not names
that merely contain them.

M7.3.14c (VNODE-523) deleted ``consensus/praos_state.py``, the legacy nonce
state. The M7.6.9d ChainDB cutover removed its cache file and its node readers,
and M7.3.14b deleted its last reader, the Mithril nonce bootstrap in
``sync/mithril.py``. The node's nonces are now the ``PraosState`` of
``Ouroboros.Consensus.Protocol.Praos`` (``consensus/protocol/praos.py``),
held as the ``headerStateChainDep`` of the LedgerDB's ``ExtLedgerState``
(``HeaderValidation.hs:185-187``) and decoded from the snapshot's
``HeaderState`` at boot. This gate keeps that module deleted too, and allows
one ``PraosState`` definition, the port.
"""

from __future__ import annotations

import ast
import functools
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
VC = ROOT / "packages/vibe-cardano/src/vibe/cardano"
CONSENSUS = VC / "consensus"
SCANNED = ("packages", "tests", "infra")
SKIP_PARTS = {".venv", "node_modules", "__pycache__", "dist-newstyle", ".git"}

#: The deleted modules, as import paths. Each is matched whole, so
#: ``consensus.protocol.praos`` is not a hit for ``consensus.praos``.
DELETED_MODULES = (
    "vibe.cardano.consensus.praos",
    "vibe.cardano.consensus.chain_selection",
    "vibe.cardano.consensus.praos_state",
)

#: Names that only the deleted code defined. Matched as whole words in every
#: text file under ``SCANNED``.
DELETED_NAMES = ("apply_header", "validate_checkpoint", "CHECKPOINT_MISMATCH", "leader_check")

#: The one ``PraosState`` class allowed (see the module docstring).
PRAOS_STATE_HOMES = {
    "packages/vibe-cardano/src/vibe/cardano/consensus/protocol/praos.py",
}

THIS_FILE = Path(__file__).resolve()


def _files(suffixes: tuple[str, ...]) -> list[Path]:
    out = []
    for top in SCANNED:
        for p in (ROOT / top).rglob("*"):
            if p.suffix not in suffixes or not p.is_file() or p.resolve() == THIS_FILE:
                continue
            if SKIP_PARTS.intersection(p.relative_to(ROOT).parts):
                continue
            out.append(p)
    return sorted(out)


@functools.cache
def _py_facts() -> tuple[tuple[Path, tuple[tuple[int, str], ...], frozenset[str]], ...]:
    """Per Python file: the modules it imports and the classes it defines.

    These are the only facts the tests read from a parse. Each tree is
    reduced to them and dropped at once, so one AST is alive at a time.
    Keeping every tree of the repo cached held about 0.7 GB per worker.
    """
    facts = []
    for p in _files((".py",)):
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"), str(p))
        except SyntaxError, UnicodeDecodeError:  # not Python we import
            continue
        classes = frozenset(n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef))
        facts.append((p, tuple(_imported_modules(p, tree)), classes))
        del tree
    return tuple(facts)


@pytest.fixture(autouse=True, scope="module")
def _drop_py_facts() -> Iterator[None]:
    yield
    _py_facts.cache_clear()


def _module_name(path: Path) -> str | None:
    """The dotted name of a file under the vibe-cardano ``src`` tree, or None."""
    try:
        rel = path.relative_to(VC.parent.parent)
    except ValueError:
        return None
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imported_modules(path: Path, tree: ast.Module) -> list[tuple[int, str]]:
    """Every module an import statement names, ``from P import N`` as ``P.N`` too."""
    here = _module_name(path)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                if here is None:
                    continue
                pkg = here.split(".")
                if not path.name == "__init__.py":
                    pkg = pkg[:-1]
                pkg = pkg[: len(pkg) - (node.level - 1)]
                base = ".".join([*pkg, base] if base else pkg)
            found.append((node.lineno, base))
            found += [(node.lineno, f"{base}.{a.name}") for a in node.names]
        elif (
            isinstance(node, ast.Call)
            and getattr(node.func, "attr", getattr(node.func, "id", None))
            in ("import_module", "__import__")
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            found.append((node.lineno, node.args[0].value))
    return found


def test_the_deleted_module_files_are_gone() -> None:
    for name in ("praos", "chain_selection", "praos_state"):
        assert not (CONSENSUS / f"{name}.py").exists(), f"consensus/{name}.py is back"
        assert not (CONSENSUS / name).exists(), f"consensus/{name}/ is back"


def test_nothing_imports_a_deleted_module() -> None:
    hits = [
        f"{p.relative_to(ROOT)}:{line}: {mod}"
        for p, imports, _ in _py_facts()
        for line, mod in imports
        if any(mod == d or mod.startswith(d + ".") for d in DELETED_MODULES)
    ]
    assert not hits, "imports of deleted consensus modules:\n" + "\n".join(hits)


def test_no_text_file_names_a_deleted_module_path() -> None:
    # Strings and docs too: monkeypatch targets, importlib names, mkdocstrings.
    pattern = re.compile(r"vibe\.cardano\.consensus\.(praos|chain_selection|praos_state)(?![\w-])")
    hits = [
        f"{p.relative_to(ROOT)}:{n}"
        for p in _files((".py", ".md", ".toml", ".sh", ".yml", ".yaml", ".json", ".txt"))
        for n, text in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
        if pattern.search(text)
    ]
    assert not hits, "deleted consensus module paths named:\n" + "\n".join(hits)


def test_no_file_uses_a_name_only_the_deleted_code_had() -> None:
    pattern = re.compile(r"\b(" + "|".join(DELETED_NAMES) + r")\b")
    hits = [
        f"{p.relative_to(ROOT)}:{n}: {m.group(1)}"
        for p in _files((".py", ".md", ".toml", ".sh", ".hs", ".yml", ".yaml"))
        for n, text in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
        if (m := pattern.search(text))
    ]
    assert not hits, "names of the deleted consensus code:\n" + "\n".join(hits)


def _bound_names(tree: ast.Module) -> set[str]:
    """Every name a module binds: defs, classes, plain, annotated and ``type``
    assignments, and import aliases (``from typing import Dict as Checkpoints``).
    """
    names: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            names.add(n.name)
        elif isinstance(n, ast.Assign):
            names |= {t.id for t in n.targets if isinstance(t, ast.Name)}
        elif isinstance(n, ast.AnnAssign | ast.AugAssign) and isinstance(n.target, ast.Name):
            names.add(n.target.id)
        elif isinstance(n, ast.TypeAlias) and isinstance(n.name, ast.Name):
            names.add(n.name.id)
        elif isinstance(n, ast.Import | ast.ImportFrom):
            names |= {(a.asname or a.name).split(".")[0] for a in n.names}
    return names


def test_header_validation_has_no_invented_checkpoints() -> None:
    tree = ast.parse((CONSENSUS / "header_validation.py").read_text(encoding="utf-8"))
    invented = {"Checkpoints", "validate_checkpoint", "CHECKPOINT_MISMATCH"}
    assert not invented & _bound_names(tree)


def test_no_second_praos_state() -> None:
    homes = {
        str(p.relative_to(ROOT))
        for p, _, classes in _py_facts()
        if p.is_relative_to(ROOT / "packages") and "tests" not in p.relative_to(ROOT).parts
        if "PraosState" in classes
    }
    assert homes <= PRAOS_STATE_HOMES, (
        f"PraosState defined outside its home: {homes - PRAOS_STATE_HOMES}"
    )


def test_consensus_init_re_exports_nothing() -> None:
    # The card cuts ``consensus/__init__.py`` to a docstring. Anything else (an
    # import, ``__all__``, a lazy ``__getattr__`` hub) could re-export.
    tree = ast.parse((CONSENSUS / "__init__.py").read_text(encoding="utf-8"))
    extra = [
        f"line {node.lineno}: {type(node).__name__}"
        for i, node in enumerate(tree.body)
        if not (
            i == 0
            and isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        )
    ]
    assert not extra, "consensus/__init__.py is more than its docstring:\n" + "\n".join(extra)
