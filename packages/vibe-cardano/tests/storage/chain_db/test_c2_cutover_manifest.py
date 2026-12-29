"""C2 cutover manifest, legacy-growth guard and the C2 entry gates (m7.6.9a).

The ChainDB cutover (plan module m7.6.9, VNODE-566) replaces the node's boot
path with Haskell's ``Node.runWith`` -> ``openChainDB`` -> ``ChainDB.openDB``
-> ``openDBInternal`` (``Ouroboros/Consensus/Node.hs:467-540, 850-883`` and
``Ouroboros/Consensus/Storage/ChainDB/Impl.hs:125-381`` at ouroboros-consensus
``88ae3dbc``) and deletes the pre-port storage stack. Until the cutover lands,
``c2_cutover_manifest.toml`` next to this file freezes every use of that stack
in product code, so the set can only shrink:

* the **growth guard** (``test_no_new_*``) fails when a product file under
  ``packages/{vibe-cardano,vibe-core,vibe-tools}/src`` or ``infra/`` imports a
  legacy module, uses a legacy attribute or names a legacy on-disk file and
  that use is not in the manifest. A use that has disappeared is only a
  warning (``test_manifest_is_current``);
* the six **C2 entry gates** (``test_gate_*``) each assert one structural
  fact of the Haskell node that is false on main today. They are
  ``xfail(strict=True)``: a gate that starts passing early is an XPASS and
  fails CI, so the manifest and the gates stay honest. The cutover PR deletes
  the markers, the manifest and the growth guard.

The scanner walks every AST node, not only module level, because the legacy
boot imports lazily inside functions. It resolves relative imports, judges
``from P import N`` as ``P.N`` when that is a module, counts a string
constant equal to a legacy module or attribute name as a use (the
``importlib.import_module`` and ``getattr`` routes), and counts any
non-docstring string constant containing a legacy file name. A use inside
another legacy module is not counted: the whole set is deleted together.

This is a floor, not proof: dynamically built names escape it, and short
generic attribute names (``ledger_db``, ``immutable_db``) are deliberately not
tracked. The cutover's behavioural tests (the 0.11 block differential, the
storage-model traces through ``open_db``, the power-loss runs) remain the
acceptance.
"""

from __future__ import annotations

import ast
import tomllib
import warnings
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[5]
MANIFEST_PATH = Path(__file__).with_name("c2_cutover_manifest.toml")
REGISTRY_PATH = ROOT / "docs/status/registry.toml"
PACKAGES = ("vibe-cardano", "vibe-core", "vibe-tools")
SKIP_DIRS = frozenset({"vendor", ".venv", "node_modules", "tests", "__pycache__"})
KINDS = {"module": "module", "attribute": "attribute", "file_name": "file_name"}
THIS_MODULE = "m7.6.9"
#: The cutover's own card ID besides its registry findings (milestones.md).
EXTRA_FINDINGS = frozenset({"VNODE-710"})


@dataclass(frozen=True, order=True)
class Use:
    """One use of a legacy name: ``user`` is a dotted module or an infra path."""

    user: str
    kind: str  # "module" | "attribute" | "file_name"
    value: str


@dataclass(frozen=True)
class Legacy:
    """The legacy names the scanner looks for."""

    modules: frozenset[str]
    attributes: frozenset[str]
    file_names: frozenset[str]


def load_manifest(path: Path = MANIFEST_PATH) -> dict:
    with path.open("rb") as fh:
        return tomllib.load(fh)


MANIFEST = load_manifest()
LEGACY = Legacy(
    modules=frozenset(e["name"] for e in MANIFEST.get("module", [])),
    attributes=frozenset(e["name"] for e in MANIFEST.get("attribute", [])),
    file_names=frozenset(e["name"] for e in MANIFEST.get("file_name", [])),
)


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Source:
    user: str  # dotted module name, or repo-relative path for infra files
    path: Path
    package: str | None  # the package relative imports resolve against; None for infra


def iter_sources(root: Path) -> Iterator[Source]:
    """Every product ``*.py``: the three packages' ``src`` trees and ``infra/``."""
    for pkg in PACKAGES:
        src = root / "packages" / pkg / "src"
        if not src.is_dir():
            continue
        for path in sorted(src.rglob("*.py")):
            rel = path.relative_to(src)
            if SKIP_DIRS.intersection(rel.parts[:-1]):
                continue
            parts = list(rel.with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
                package = ".".join(parts)
            else:
                package = ".".join(parts[:-1])
            yield Source(".".join(parts), path, package)
    infra = root / "infra"
    if infra.is_dir():
        for path in sorted(infra.rglob("*.py")):
            rel = path.relative_to(root)
            if SKIP_DIRS.intersection(rel.parts[:-1]):
                continue
            yield Source(rel.as_posix(), path, None)


def _legacy_module_of(name: str, legacy: Legacy) -> str | None:
    for mod in legacy.modules:
        if name == mod or name.startswith(mod + "."):
            return mod
    return None


def _resolve_from(src: Source, module: str | None, level: int) -> str | None:
    """The absolute module of ``from <level dots><module> import ...``."""
    if level == 0:
        return module
    if src.package is None:
        return None
    parts = src.package.split(".") if src.package else []
    if level - 1 > len(parts):
        return None
    base = parts[: len(parts) - (level - 1)]
    if module:
        base.append(module)
    return ".".join(base)


def _scan_tree(src: Source, tree: ast.AST, legacy: Legacy, index: set[str]) -> Iterator[Use]:
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }

    def module_use(name: str) -> Iterator[Use]:
        mod = _legacy_module_of(name, legacy)
        if mod is not None:
            yield Use(src.user, "module", mod)

    def attr_use(name: str | None) -> Iterator[Use]:
        if name is not None and name in legacy.attributes:
            yield Use(src.user, "attribute", name)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield from module_use(alias.name)
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_from(src, node.module, node.level)
            if base is None:
                continue
            for alias in node.names:
                cand = f"{base}.{alias.name}"
                if alias.name != "*" and (cand in index or cand in legacy.modules):
                    yield from module_use(cand)
                else:
                    yield from module_use(base)
                    yield from attr_use(alias.name)
        elif isinstance(node, ast.Attribute):
            yield from attr_use(node.attr)
        elif isinstance(node, ast.Name):
            yield from attr_use(node.id)
        elif isinstance(node, ast.keyword):
            yield from attr_use(node.arg)
        elif isinstance(node, ast.arg):
            yield from attr_use(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield from attr_use(node.name)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in docstrings:
                continue
            yield from module_use(node.value)
            yield from attr_use(node.value)
            for file_name in legacy.file_names:
                if file_name in node.value:
                    yield Use(src.user, "file_name", file_name)


def scan(root: Path, legacy: Legacy = LEGACY) -> tuple[set[Use], list[str]]:
    """All uses of legacy names in product code under ``root``, and parse errors."""
    sources = list(iter_sources(root))
    index = {s.user for s in sources if s.package is not None}
    uses: set[Use] = set()
    errors: list[str] = []
    for src in sources:
        if src.package is not None and _legacy_module_of(src.user, legacy) is not None:
            continue  # legacy-to-legacy: deleted together
        try:
            tree = ast.parse(src.path.read_text(encoding="utf-8"), filename=str(src.path))
        except SyntaxError as exc:
            errors.append(f"{src.path.relative_to(root)}: {exc}")
            continue
        uses.update(_scan_tree(src, tree, legacy, index))
    return uses, errors


def manifest_uses(manifest: dict = MANIFEST) -> dict[Use, str]:
    """The frozen uses from the manifest, each with the module that switches it."""
    out: dict[Use, str] = {}
    for kind in KINDS:
        for entry in manifest.get(kind, []):
            for user, switched_by in entry.get("users", {}).items():
                out[Use(user, kind, entry["name"])] = switched_by
    return out


def allowed_uses(manifest: dict = MANIFEST) -> set[Use]:
    """Uses that are not legacy at all (a new module reusing a listed name)."""
    return {Use(a["user"], a["kind"], a["value"]) for a in manifest.get("allow", [])}


def _entry(kind: str, name: str, manifest: dict = MANIFEST) -> dict:
    return next(e for e in manifest.get(kind, []) if e["name"] == name)


_SCAN_CACHE: dict[str, tuple[set[Use], list[str]]] = {}


def repo_scan() -> tuple[set[Use], list[str]]:
    if "repo" not in _SCAN_CACHE:
        _SCAN_CACHE["repo"] = scan(ROOT)
    return _SCAN_CACHE["repo"]


def live_uses() -> set[Use]:
    """The repo's legacy uses that are not allow-listed."""
    return repo_scan()[0] - allowed_uses()


# ---------------------------------------------------------------------------
# Scanner self-tests: each fails on a scanner that checks only module-level
# absolute imports.
# ---------------------------------------------------------------------------

VC = "packages/vibe-cardano/src/vibe/cardano"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _tree(root: Path) -> None:
    for pkg in ("", "/storage", "/node"):
        _write(root, f"{VC}{pkg}/__init__.py", "")
    for name in ("chaindb", "ledger_seq", "chain_follower"):
        _write(root, f"{VC}/storage/{name}.py", "")
    _write(root, f"{VC}/node/ledger_updater.py", "")


def test_scanner_sees_a_function_level_import(tmp_path: Path) -> None:
    _tree(tmp_path)
    _write(
        tmp_path,
        f"{VC}/node/x.py",
        "def f():\n    from vibe.cardano.storage.chaindb import ChainDB\n",
    )
    uses, _ = scan(tmp_path)
    assert Use("vibe.cardano.node.x", "module", "vibe.cardano.storage.chaindb") in uses


def test_scanner_resolves_relative_imports(tmp_path: Path) -> None:
    _tree(tmp_path)
    _write(tmp_path, f"{VC}/node/x.py", "from .ledger_updater import apply_adopted_block\n")
    _write(tmp_path, f"{VC}/node/sub/__init__.py", "from ..ledger_updater import f\n")
    uses, _ = scan(tmp_path)
    assert Use("vibe.cardano.node.x", "module", "vibe.cardano.node.ledger_updater") in uses
    assert Use("vibe.cardano.node.sub", "module", "vibe.cardano.node.ledger_updater") in uses


def test_scanner_sees_from_package_import_module(tmp_path: Path) -> None:
    _tree(tmp_path)
    _write(tmp_path, f"{VC}/node/x.py", "from vibe.cardano.storage import ledger_seq\n")
    _write(tmp_path, f"{VC}/node/y.py", "from vibe.cardano.storage import something_else\n")
    uses, _ = scan(tmp_path)
    assert Use("vibe.cardano.node.x", "module", "vibe.cardano.storage.ledger_seq") in uses
    assert not {u for u in uses if u.user == "vibe.cardano.node.y"}


def test_scanner_sees_import_module_strings(tmp_path: Path) -> None:
    _tree(tmp_path)
    _write(
        tmp_path,
        f"{VC}/node/x.py",
        "import importlib\nm = importlib.import_module('vibe.cardano.storage.chaindb')\n",
    )
    uses, _ = scan(tmp_path)
    assert Use("vibe.cardano.node.x", "module", "vibe.cardano.storage.chaindb") in uses


def test_scanner_sees_attribute_and_file_name_uses(tmp_path: Path) -> None:
    _tree(tmp_path)
    _write(
        tmp_path,
        f"{VC}/node/x.py",
        "def f(obj, db):\n"
        '    """Docstrings naming praos_state.cache.json are prose, not uses."""\n'
        "    a = obj.praos_nonce_tvar\n"
        "    b = obj.ledger_db\n"
        "    return db / 'praos_state.cache.json'\n",
    )
    _write(tmp_path, "infra/tool/diag.py", "P = 'state/praos_state.cache.json'\n")
    uses, _ = scan(tmp_path)
    mine = {u for u in uses if u.user == "vibe.cardano.node.x"}
    assert mine == {
        Use("vibe.cardano.node.x", "attribute", "praos_nonce_tvar"),
        Use("vibe.cardano.node.x", "file_name", "praos_state.cache.json"),
    }
    assert Use("infra/tool/diag.py", "file_name", "praos_state.cache.json") in uses


def test_scanner_ignores_legacy_to_legacy_uses(tmp_path: Path) -> None:
    _tree(tmp_path)
    _write(
        tmp_path,
        f"{VC}/storage/chain_follower.py",
        "from vibe.cardano.storage.chaindb import ChainDB\nx = ChainDB().praos_nonce_tvar\n",
    )
    uses, _ = scan(tmp_path)
    assert not {u for u in uses if u.user == "vibe.cardano.storage.chain_follower"}


def test_scanner_reports_a_file_that_does_not_parse(tmp_path: Path) -> None:
    _tree(tmp_path)
    _write(tmp_path, f"{VC}/node/broken.py", "def f(:\n")
    _, errors = scan(tmp_path)
    assert len(errors) == 1 and "node/broken.py" in errors[0]


# ---------------------------------------------------------------------------
# Manifest and growth guard (deleted by the cutover PR together with the manifest)
# ---------------------------------------------------------------------------


def test_every_product_file_parses() -> None:
    _, errors = repo_scan()
    assert not errors, "product files the scanner cannot parse:\n" + "\n".join(errors)


def _new_uses(kind: str, uses: set[Use] | None = None) -> list[Use]:
    frozen = set(manifest_uses())
    pool = live_uses() if uses is None else uses - allowed_uses()
    return sorted(u for u in pool if u.kind == kind and u not in frozen)


def _guard_message(new: list[Use]) -> str:
    lines = [
        "New use of the pre-port storage stack that the ChainDB cutover (m7.6.9) deletes.",
        "Code against vibe.cardano.storage.chain_db.api or vibe.cardano.storage.ledger_db.api",
        "instead, or freeze the use in packages/vibe-cardano/tests/storage/chain_db/"
        "c2_cutover_manifest.toml with the module that switches it:",
    ]
    for use in new:
        entry = _entry(use.kind, use.value)
        lines.append(f"  {use.user}: {use.kind} {use.value!r} (Haskell: {entry['haskell']})")
        lines.append(f'    under [[{use.kind}]] name = "{use.value}", [{use.kind}.users] add:')
        lines.append(f'    "{use.user}" = "<module id that switches it>"')
    return "\n".join(lines)


def test_guard_flags_a_new_user_and_names_the_manifest_line(tmp_path: Path) -> None:
    """A use outside the manifest is reported with its Haskell replacement and the TOML line."""
    _tree(tmp_path)
    _write(tmp_path, f"{VC}/node/new_consumer.py", "def f(db):\n    return db.praos_nonce_tvar\n")
    uses, _ = scan(tmp_path)
    new = _new_uses("attribute", uses)
    assert new == [Use("vibe.cardano.node.new_consumer", "attribute", "praos_nonce_tvar")]
    message = _guard_message(new)
    assert "headerStateChainDep" in message
    assert '"vibe.cardano.node.new_consumer" = "<module id that switches it>"' in message
    # A use the manifest already freezes is not new.
    frozen = Use("vibe.cardano.node.kernel", "attribute", "_cred_stakes")
    assert _new_uses("attribute", {frozen}) == []


def test_no_new_user_of_a_legacy_module() -> None:
    new = _new_uses("module")
    assert not new, _guard_message(new)


def test_no_new_user_of_a_legacy_attribute() -> None:
    new = _new_uses("attribute")
    assert not new, _guard_message(new)


def test_no_new_reference_to_a_legacy_file_name() -> None:
    new = _new_uses("file_name")
    assert not new, _guard_message(new)


def _defined_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _module_path(dotted: str) -> Path | None:
    rel = Path(*dotted.split("."))
    for pkg in PACKAGES:
        src = ROOT / "packages" / pkg / "src"
        for cand in (src / rel.with_suffix(".py"), src / rel / "__init__.py"):
            if cand.is_file():
                return cand
    return None


def test_manifest_is_current() -> None:
    """Entries the scan no longer finds are warnings: removing a use must not break CI."""
    found = repo_scan()[0]
    for use in sorted(set(manifest_uses()) - found):
        warnings.warn(
            f"c2_cutover_manifest.toml: {use} is gone; drop it from the manifest", stacklevel=1
        )
    for name in sorted(LEGACY.modules):
        if _module_path(name) is None:
            warnings.warn(f"c2_cutover_manifest.toml: legacy module {name} is gone", stacklevel=1)
    for sym in MANIFEST.get("symbol", []):
        path = _module_path(sym["module"])
        defined = _defined_names(path) if path is not None else set()
        for name in sym["names"]:
            if name not in defined:
                warnings.warn(
                    f"c2_cutover_manifest.toml: {sym['module']}.{name} is gone", stacklevel=1
                )


def _registry() -> dict[str, list[str]]:
    with REGISTRY_PATH.open("rb") as fh:
        reg = tomllib.load(fh)
    return {m["id"]: list(m.get("findings", [])) for m in reg["module"]}


def test_manifest_shape() -> None:
    registry = _registry()
    allowed_findings = set(registry[THIS_MODULE]) | EXTRA_FINDINGS
    problems: list[str] = []
    for kind in KINDS:
        names = [e["name"] for e in MANIFEST.get(kind, [])]
        if len(names) != len(set(names)):
            problems.append(f"[[{kind}]]: duplicate names")
        for entry in MANIFEST.get(kind, []):
            where = f"[[{kind}]] {entry.get('name')!r}"
            for field in ("haskell", "replacement"):
                if not str(entry.get(field, "")).strip():
                    problems.append(f"{where}: no {field}")
            for finding in entry.get("findings", []):
                if finding not in allowed_findings:
                    problems.append(f"{where}: finding {finding} is not one of m7.6.9's")
            for user, switched_by in entry.get("users", {}).items():
                if switched_by not in registry:
                    problems.append(f"{where}: {user} is switched by unknown module {switched_by}")
    for sym in MANIFEST.get("symbol", []):
        if not sym.get("haskell") or not sym.get("names"):
            problems.append(f"[[symbol]] {sym.get('module')}: needs haskell and names")
    for allow in MANIFEST.get("allow", []):
        if allow.get("kind") not in KINDS or not allow.get("reason"):
            problems.append(f"[[allow]] {allow}: needs a known kind and a reason")
    assert not problems, "\n".join(problems)


# ---------------------------------------------------------------------------
# The C2 entry gates. The cutover PR deletes the xfail markers.
# ---------------------------------------------------------------------------


def _remaining(
    *,
    modules: set[str] = frozenset(),
    attributes: set[str] = frozenset(),
    file_names: set[str] = frozenset(),
) -> list[str]:
    """Live uses and still-present legacy module files for one gate."""
    out = [
        f"{u.user}: {u.kind} {u.value}"
        for u in sorted(live_uses())
        if (u.kind == "module" and u.value in modules)
        or (u.kind == "attribute" and u.value in attributes)
        or (u.kind == "file_name" and u.value in file_names)
    ]
    out += [f"{m} still exists" for m in sorted(modules) if _module_path(m) is not None]
    return out


@pytest.mark.xfail(
    strict=True, reason="m7.6.9 cutover (C2): CDB-03, RUN-2, EPOCH-08, EPOCH-09, LIVE-2"
)
def test_gate_one_ledger_state() -> None:
    """One ``ExtLedgerState`` LedgerSeq is the node's only ledger state.

    Haskell keeps one sequence of ``ExtLedgerState`` (``LedgerDB/V2/LedgerSeq.hs:161-186``),
    each a ``LedgerState`` plus a ``HeaderState`` plus a ``PerasState``
    (``Ledger/Extended.hs:120-125``), read by every consumer through
    ``ChainDB.getCurrentLedger`` (``ChainDB/API.hs:248``). The legacy node keeps three
    states updated in arrival order: the Arrow ``storage.ledger`` UTxO, the legacy
    ``storage.ledger_seq``, and the ``node.ledger_updater`` stake and kernel globals.
    """
    remaining = _remaining(
        modules={
            "vibe.cardano.storage.ledger",
            "vibe.cardano.storage.ledger_seq",
            "vibe.cardano.node.ledger_updater",
            "vibe.cardano.sync.replay",
        },
        attributes={"apply_adopted_block", "_cred_stakes", "replay_cred_stakes"},
    )
    assert not remaining, "\n".join(remaining)


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="m7.6.9 cutover (C2): RUN-M1, VNODE-710"
)
def test_gate_no_nonce_cache() -> None:
    """The nonces come only from the LedgerDB's ``ExtLedgerState`` (the VNODE-710 C2 gate).

    ``ChainDepState`` is ``headerStateChainDep`` of the ``HeaderState`` inside each
    ``ExtLedgerState`` (``HeaderValidation.hs:185-187``) and is written to disk only inside
    the ledger snapshot, by ``encodeExtLedgerState`` (``Ledger/Extended.hs:411-433``) ->
    ``encodeHeaderState`` (``HeaderValidation.hs:728-739``). There is no separate nonce
    file and no nonce TVar beside the ledger state. The legacy ``praos_state.cache.json``
    is renamed into place without an fsync, so a power cut can leave it empty, and header
    validation must not go live while it is the nonce source (milestones.md, VNODE-710).
    """
    remaining = _remaining(
        modules=set(),
        attributes={
            "PERSIST_FILENAME",
            "LEGACY_FILENAME",
            "_ledger_seq",
            "praos_nonce_tvar",
            "praos_state_tvar",
            "init_praos_state",
        },
        file_names={"praos_state.cache.json", "praos_state.json"},
    )
    assert not remaining, "\n".join(remaining)


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="m7.6.9 cutover (C2): LIVE-3, LIVE-4, EPOCH-17, EPOCH-06",
)
def test_gate_snapshots_only_through_ledger_db() -> None:
    """Ledger snapshots exist only as the LedgerDB's ``ledger/<slot>[_suffix]`` directories.

    ``defaultListSnapshots`` sorts by ``Down . dsNumber`` (``LedgerDB/Snapshots.hs:318-323``),
    never by name; ``implTakeSnapshot`` names the snapshot by the state's tip slot
    (``LedgerDB/V2/InMemory.hs:190-227``), never by the wall clock; a restart replays the
    stored blocks from the newest usable snapshot in ``initialize``
    (``LedgerDB/API.hs:532-658``, ``tryNewestFirst`` 586-639), so there is no replay
    checkpoint and no second snapshot format.
    """
    remaining = _remaining(
        modules={"vibe.cardano.sync.replay", "vibe.cardano.storage.ledger"},
        file_names={"ledger-snapshots", ".arrow", "replay.checkpoint.json"},
    )
    assert not remaining, "\n".join(remaining)


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="m7.6.9 cutover (C2): EVID-MISS-1, CDB-03"
)
def test_gate_blocks_only_through_chain_sel() -> None:
    """Every block enters through ``addBlockAsync`` and the ChainSel queue.

    ``addBlockAsync`` (``ChainDB/Impl/ChainSel.hs:292-299``) only enqueues;
    ``addBlockRunner`` (``ChainDB/Impl/Background.hs:670-682``) feeds the queue to
    ``chainSelSync`` (``ChainSel.hs:419-486``), which validates the candidate through the
    LedgerDB before ``switchTo`` (``ChainSel.hs:884-903``) adopts it. There is no inline
    add, no external immutable-tip setter and no separately started ChainSel runner.
    """
    remaining = _remaining(
        modules={"vibe.cardano.storage.chaindb", "vibe.cardano.storage.chain_follower"},
        attributes={
            "add_block_inline",
            "set_immutable_tip",
            "start_chain_sel_runner",
            "stop_chain_sel_runner",
        },
    )
    assert not remaining, "\n".join(remaining)


#: The legacy boot's symbols, gone since M7.6.9d (inlined from the manifest's former
#: ``[[symbol]]`` entries, so the gate keeps them from coming back): run.py's legacy open
#: path, Mithril snapshot choice, nonce cache and snapshot loop (step 1), and the N2C
#: listener's fail-closed LocalStateQuery shim (step 3; Haskell always runs
#: ``aStateQueryServer`` over ``getChainDB``, NodeToClient.hs:467-479, Node.hs:713-717).
BOOT_SYMBOLS: dict[str, tuple[str, ...]] = {
    "vibe.cardano.node.run": (
        "_legacy_open_chain_db_and_ledger",
        "_legacy_async_init",
        "_legacy_replay_cred_stakes",
        "_reconcile_praos_cache",
        "_restore_selected_chain",
        "_snapshot_loop",
        "STALE_PRAOS_CACHE_SUFFIX",
    ),
    "vibe.cardano.node.inbound_server": (
        "_local_state_query_unavailable",
        "LocalStateQueryUnavailable",
    ),
}


def test_gate_boot_through_open_db() -> None:
    """The node opens its ChainDB only through ``open_db``.

    ``Node.runWith`` (``Node.hs:467-540``) calls ``openChainDB`` (``Node.hs:850-883``) ->
    ``ChainDB.openDB`` (``ChainDB/Impl.hs:125-139``) -> ``openDBInternal``
    (``Impl.hs:141-381``), which opens the ImmutableDB, the VolatileDB and the LedgerDB
    (``LedgerDB.openDB`` -> ``initialize``) and runs ``initialChainSelection``. Checked by
    AST, so this test never imports the node. Passing since M7.6.9d step 3.
    """
    remaining: list[str] = []
    symbols = {**BOOT_SYMBOLS}
    for sym in MANIFEST.get("symbol", []):
        symbols[sym["module"]] = (*symbols.get(sym["module"], ()), *sym["names"])
    for module, names in symbols.items():
        path = _module_path(module)
        defined = _defined_names(path) if path is not None else set()
        remaining += [f"{module}.{n} is still defined" for n in names if n in defined]
    impl = _module_path("vibe.cardano.storage.chain_db.impl")
    if impl is None:
        remaining.append("vibe.cardano.storage.chain_db.impl does not exist (6.7b)")
    elif "open_db" not in _defined_names(impl):
        remaining.append("vibe.cardano.storage.chain_db.impl defines no open_db")
    assert not remaining, "\n".join(remaining)


#: The forge loop's leader inputs taken from the legacy copies: the kernel's stake and
#: nonce globals and the ChainDB's Praos-state TVars (read directly or through ``getattr``).
FORGE_LEGACY_LEADER_INPUTS = frozenset(
    {"stake_distribution", "stake_tvar", "epoch_nonce", "praos_nonce_tvar", "praos_state_tvar"}
)
#: The objects that hold them (``node_kernel``, ``self._chain_db`` and so on). A ticked
#: ``ChainDepState`` from the LedgerDB may well have an ``epoch_nonce``; only these holders
#: are legacy.
FORGE_LEGACY_HOLDERS = frozenset({"node_kernel", "chain_db"})
#: Where the forging path lives until m7.8.15 replaces the loop: the node runtime and the
#: forge package, scanned whole so a leader check that moves file is still seen.
FORGE_PATH_PACKAGES = ("vibe.cardano.node", "vibe.cardano.forge")


def _holder(node: ast.expr) -> str | None:
    """``node_kernel`` for ``node_kernel``, ``self.node_kernel`` or ``self._node_kernel``."""
    name = node.id if isinstance(node, ast.Name) else getattr(node, "attr", None)
    if isinstance(name, str) and name.lstrip("_") in FORGE_LEGACY_HOLDERS:
        return name
    return None


def _forge_legacy_reads(path: Path) -> list[str]:
    """Reads of a legacy leader input in ``path``: attributes and ``getattr`` strings."""
    tree = ast.parse(path.read_text(), filename=str(path))
    out = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in FORGE_LEGACY_LEADER_INPUTS
            and _holder(node.value) is not None
        ):
            out.append(f"{path.name}:{node.lineno}: {_holder(node.value)}.{node.attr}")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in FORGE_LEGACY_LEADER_INPUTS
        ):
            out.append(f"{path.name}:{node.lineno}: getattr {node.args[1].value!r}")
    return sorted(out)


def test_forge_scan_sees_attribute_and_getattr_reads(tmp_path: Path) -> None:
    src = tmp_path / "forge_loop.py"
    src.write_text(
        "def f(node_kernel, chain_db, ticked):\n"
        "    a = node_kernel.stake_distribution\n"
        "    b = getattr(chain_db, 'praos_state_tvar', None)\n"
        "    c = self._chain_db.praos_nonce_tvar\n"
        "    return ticked.epoch_nonce, node_kernel.ledger_view, a, b, c\n"
    )
    assert _forge_legacy_reads(src) == [
        "forge_loop.py:2: node_kernel.stake_distribution",
        "forge_loop.py:3: getattr 'praos_state_tvar'",
        "forge_loop.py:4: _chain_db.praos_nonce_tvar",
    ]


def test_gate_forge_leads_from_the_ledger_db() -> None:
    """The forge takes its ledger view and ``ChainDepState`` from the LedgerDB.

    Passes since M7.6.9d step 2 (EPOCH-08, EPOCH-09): the forge loop reads the
    forker's ``ExtLedgerState`` at ``bcPrevPoint`` and the kernel's globals are gone.

    Haskell's ``forge`` reads the ``ExtLedgerState`` at the block's predecessor from a
    LedgerDB forker (``roforkerGetLedgerState``, ``NodeKernel/Forge.hs:96``), forecasts
    the ledger view from it (``getLedgerView`` -> ``ledgerViewForecastAt``,
    ``Forge.hs:100, 335-356``) and ticks its ``headerStateChainDep``
    (``getTickedChainDepState``, ``Forge.hs:102, 368-373``) before ``checkShouldForge``.
    The legacy forge loop reads stake and nonces from the kernel's globals and the
    ChainDB's Praos TVars, which the C2 swap stops updating. If they stay, vibe would
    forge on stale stake and nonces and Haskell would reject the blocks. The kernel and
    forge-loop copies themselves are deleted after C2 (m7.8.18, m7.8.15); this gate only
    requires that no forge verdict reads them. If the cutover instead keeps the copies and
    feeds them from the LedgerDB tip, it replaces this gate with a test of that feed.
    The scan covers the whole node and forge packages, not one file, so a leader check
    that moves before m7.8.15 deletes the loop is still caught.
    """
    remaining: list[str] = []
    for package in FORGE_PATH_PACKAGES:
        init = _module_path(package)
        if init is None:
            remaining.append(f"{package} is not a package any more: update FORGE_PATH_PACKAGES")
            continue
        for path in sorted(init.parent.rglob("*.py")):
            remaining += [f"{path.parent.name}/{r}" for r in _forge_legacy_reads(path)]
    assert not remaining, "\n".join(remaining)
