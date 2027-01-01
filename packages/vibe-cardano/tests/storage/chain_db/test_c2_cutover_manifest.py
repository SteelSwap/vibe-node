"""The C2 entry gates of the ChainDB cutover (m7.6.9, VNODE-566), and their scanner.

The cutover (M7.6.9d) replaced the node's boot path with Haskell's
``Node.runWith`` -> ``openChainDB`` -> ``ChainDB.openDB`` -> ``openDBInternal``
(``Ouroboros/Consensus/Node.hs:467-540, 850-883`` and
``Ouroboros/Consensus/Storage/ChainDB/Impl.hs:125-381`` at ouroboros-consensus
``88ae3dbc``) and deleted the pre-port storage stack. The six **C2 entry gates**
(``test_gate_*``) each assert one structural fact of the Haskell node; they
were ``xfail(strict=True)`` until the cutover and pass since. The legacy names
they look for are inlined below (:data:`LEGACY`, from the former
``c2_cutover_manifest.toml``, deleted with its growth guard at M7.6.9d), so a
use that comes back fails its gate. Later C2-train cutovers add their legacy
names and a gate the same way: M7.3.17b adds :func:`test_gate_hard_fork_time`,
and M7.8.9 adds ``test_gate_node_mempool_over_the_chain_db`` (the node mempool
reads its ledger from the ChainDB, and the interim mempool ledger's names
joined :data:`LEGACY`).

The scanner walks every AST node, not only module level, because the legacy
boot imported lazily inside functions. It resolves relative imports, judges
``from P import N`` as ``P.N`` when that is a module, counts a string
constant equal to a legacy module or attribute name as a use (the
``importlib.import_module`` and ``getattr`` routes), and counts any
non-docstring string constant containing a legacy file name. A use inside
another legacy module is not counted: the whole set was deleted together.

This is a floor, not proof: dynamically built names escape it, and short
generic attribute names (``ledger_db``, ``immutable_db``) are deliberately not
tracked. The cutover's behavioural tests (the 0.11 block differential, the
storage-model traces through ``open_db``, the power-loss runs) remain the
acceptance.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
PACKAGES = ("vibe-cardano", "vibe-core", "vibe-tools")
SKIP_DIRS = frozenset({"vendor", ".venv", "node_modules", "tests", "__pycache__"})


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


#: The pre-port storage stack's modules, each with its Haskell counterpart (the
#: former manifest's ``haskell`` field, ouroboros-consensus 88ae3dbc, paths under
#: ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``).
LEGACY_MODULES: dict[str, str] = {
    # openDBInternal (Storage/ChainDB/Impl.hs:141-381) and the API.ChainDB record.
    "vibe.cardano.storage.chaindb": "vibe.cardano.storage.chain_db.impl.open_db",
    # Storage/LedgerDB/V2/LedgerSeq.hs:161-186.
    "vibe.cardano.storage.ledger_seq": "vibe.cardano.storage.ledger_db.v2.ledger_seq",
    # Storage/ChainDB/Impl/Follower.hs:92-165.
    "vibe.cardano.storage.chain_follower": "vibe.cardano.storage.chain_db.follower_impl",
    # The LedgerTables of the ExtLedgerState (Storage/LedgerDB/V2/InMemory.hs:75-90).
    "vibe.cardano.storage.ledger": "vibe.cardano.storage.ledger_db.v2",
    # None: ChainSel validates through LedgerDB.validateFork (ChainSel.hs:1305).
    "vibe.cardano.node.ledger_updater": "vibe.cardano.storage.chain_db.chain_sel",
    # Storage/LedgerDB/API.hs:532-678, initialize and replayStartingWith.
    "vibe.cardano.sync.replay": "vibe.cardano.storage.ledger_db.api.initialize",
    # The ChainDB record (Storage/ChainDB/API.hs:179-260).
    "vibe.core.storage.interfaces": "vibe.cardano.storage.chain_db.api",
    # None in the node: the in-memory ChainDB is the storage tests' model.
    "vibe.core.storage.memory": "vibe.cardano.testing.fakes.chain_db.FakeChainDB",
    # The pycardano mempool validator (M7.8.9): applyTx of the HFC LedgerSupportsMempool
    # (HardFork/Combinator/Mempool.hs:120-575) over the ChainDB's ledger.
    "vibe.cardano.mempool.validator": "vibe.cardano.mempool.node_ledger.CardanoMempoolInstances",
    # M7.3.17b: single-era float slot/epoch/wall-clock arithmetic. The node's time is
    # hardForkBlockchainTime over the ledger's Summary (BlockchainTime/WallClock/
    # HardFork.hs:68-151; HardFork/History/Qry.hs:534-660).
    "vibe.cardano.consensus.slot_arithmetic": (
        "vibe.cardano.consensus.blockchain_time.hard_fork_blockchain_time"
    ),
}

#: The node mempool's interim ledger interface and fail-closed instances (m7.8.7c), from
#: the former manifest's m7.8.7e entry, deleted by M7.8.9's cutover with the interim arm
#: of ``open_node_mempool`` (findings MEMP-1, RUN-1, LTX-2). Part of
#: :data:`LEGACY_ATTRIBUTES`, so a use that comes back fails
#: ``test_gate_node_mempool_over_the_chain_db``.
#: ``MempoolFailClosed`` and ``MempoolFailClosedNoReply`` are not here: they are the
#: per-transaction refusal of a tx the ledger cannot judge yet.
M7_8_9_INTERIM_NAMES = frozenset(
    {
        "InterimNodeLedger",
        "NodeMempoolLedgerState",
        "TickedNodeMempoolLedgerState",
        "NodeMempoolConfig",
        "interim_capacity_unit",
        "FailClosedCardanoMempool",
        "FAIL_CLOSED",
    }
)

#: Distinctive attribute names only the pre-port stack used (``ledger_db``,
#: ``immutable_db`` and the like are deliberately not tracked).
LEGACY_ATTRIBUTES = frozenset(
    {
        "_ledger_seq",  # LedgerDB V2 keeps its LedgerSeq private (V2/LedgerSeq.hs:183-185)
        "praos_nonce_tvar",  # headerStateChainDep of getCurrentLedger (API.hs:248)
        "praos_state_tvar",  # the same, per point: getHeaderStateHistory (API.hs:258)
        "fragment_tvar",  # cdbChain (Impl/Types.hs:300), getCurrentChain (API.hs:207)
        "tip_tvar",  # getTipPoint (API.hs:299)
        "add_block_inline",  # none: every block goes through addBlockAsync (ChainSel.hs:292-299)
        "set_immutable_tip",  # none: openDBInternal anchors at the ImmutableDB tip
        "init_praos_state",  # none: the ChainDepState comes from LedgerDB initialize
        "start_chain_sel_runner",  # launchBgTasks forks addBlockRunner (Background.hs:96-143)
        "stop_chain_sel_runner",  # closeDB (Impl.hs:430-437)
        "close_follower",  # followerClose (Impl/Follower.hs:164-165)
        "apply_adopted_block",  # none: validateFork applies a block once (ChainSel.hs:1305)
        "replay_cred_stakes",  # none: LedgerDB initialize replays the stake (API.hs:532-658)
        "_cred_stakes",  # none: the stake is in the ExtLedgerState (Ledger/Extended.hs:120-125)
        "PERSIST_FILENAME",  # none: ChainDepState is only in the snapshot (Extended.hs:411-433)
        "LEGACY_FILENAME",  # none: there is no nonce oracle file
        # M7.3.17b: the legacy clock (run.py's SlotClock over slot_arithmetic's
        # SlotConfig). The node reads knownSlotWatcher btime (API.hs:57-77).
        "SlotClock",
        "SlotConfig",
        "wall_clock_to_slot",  # History.wallclockToSlot (Qry.hs:606-620)
        "slot_to_wall_clock",  # History.slotToWallclock (Qry.hs:622-630)
    }
    | M7_8_9_INTERIM_NAMES
)

#: On-disk file names of the pre-port stack (any non-docstring string constant
#: containing one is a use).
LEGACY_FILE_NAMES = frozenset(
    {
        "praos_state.cache.json",  # ChainDepState lives in the LedgerDB snapshot
        "praos_state.json",  # the retired nonce oracle file
        "replay.checkpoint.json",  # a restart replays from the newest snapshot (tryNewestFirst)
        "ledger-snapshots",  # the LedgerDB lists only ledger/ (Snapshots.hs:318-323)
        ".arrow",  # snapshots are ledger/<slot>[_suffix] directories (V2/InMemory.hs:190-227)
    }
)

LEGACY = Legacy(
    modules=frozenset(LEGACY_MODULES),
    attributes=LEGACY_ATTRIBUTES,
    file_names=LEGACY_FILE_NAMES,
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


_SCAN_CACHE: dict[str, tuple[set[Use], list[str]]] = {}


def repo_scan() -> tuple[set[Use], list[str]]:
    if "repo" not in _SCAN_CACHE:
        _SCAN_CACHE["repo"] = scan(ROOT)
    return _SCAN_CACHE["repo"]


def live_uses() -> set[Use]:
    """The repo's legacy uses."""
    return repo_scan()[0]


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
# The repo scan
# ---------------------------------------------------------------------------


def test_every_product_file_parses() -> None:
    _, errors = repo_scan()
    assert not errors, "product files the scanner cannot parse:\n" + "\n".join(errors)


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


# ---------------------------------------------------------------------------
# The C2 entry gates (xfail until M7.6.9d; passing since the cutover)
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


#: The legacy boot's symbols, gone since M7.6.9d (from the former manifest's
#: ``[[symbol]]`` entries, so the gate keeps them from coming back): run.py's legacy open
#: path, Mithril snapshot choice, nonce cache and snapshot loop (step 1), and the N2C
#: listener's fail-closed LocalStateQuery shim (step 3; Haskell always runs
#: ``aStateQueryServer`` over ``getChainDB``, NodeToClient.hs:467-479, built by
#: ``mkNodeToClientApps``, Node.hs:706-717).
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
    for module, names in BOOT_SYMBOLS.items():
        path = _module_path(module)
        defined = _defined_names(path) if path is not None else set()
        remaining += [f"{module}.{n} is still defined" for n in names if n in defined]
    impl = _module_path("vibe.cardano.storage.chain_db.impl")
    if impl is None:
        remaining.append("vibe.cardano.storage.chain_db.impl does not exist (6.7b)")
    elif "open_db" not in _defined_names(impl):
        remaining.append("vibe.cardano.storage.chain_db.impl defines no open_db")
    assert not remaining, "\n".join(remaining)


def test_scanner_sees_the_legacy_clock(tmp_path: Path) -> None:
    """A returning ``slot_arithmetic`` import or ``SlotClock`` class is a use (M7.3.17b)."""
    _tree(tmp_path)
    _write(tmp_path, f"{VC}/consensus/__init__.py", "")
    _write(
        tmp_path,
        f"{VC}/node/run.py",
        "def f():\n    from vibe.cardano.consensus.slot_arithmetic import wall_clock_to_slot\n"
        "class SlotClock: ...\n",
    )
    uses, errors = scan(tmp_path)
    assert errors == []
    assert {u for u in uses if u.user == "vibe.cardano.node.run"} == {
        Use("vibe.cardano.node.run", "module", "vibe.cardano.consensus.slot_arithmetic"),
        Use("vibe.cardano.node.run", "attribute", "wall_clock_to_slot"),
        Use("vibe.cardano.node.run", "attribute", "SlotClock"),
    }


def test_gate_hard_fork_time() -> None:
    """The node's time is the hard fork ``BlockchainTime``: no single-era clock (M7.3.17b).

    ``runWith`` creates ``btime`` with ``hardForkBlockchainTime`` over
    ``ledgerState <$> ChainDB.getCurrentLedger`` (``Node.hs:547-563``), and the
    forge thread runs on ``knownSlotWatcher btime`` (``NodeKernel.hs:539-564``):
    every slot, epoch and wall-clock conversion goes through the ledger's
    ``Summary`` (``HardFork/History/Qry.hs:534-660``), with ``PastHorizon`` past
    its horizon instead of a guess. The legacy ``slot_arithmetic`` module and the
    node's ``SlotClock`` divided by one era's slot length and epoch length, and
    ``NodeConfig`` carried those two numbers for them.
    """
    remaining = _remaining(
        modules={"vibe.cardano.consensus.slot_arithmetic"},
        attributes={"SlotClock", "SlotConfig", "wall_clock_to_slot", "slot_to_wall_clock"},
    )
    config = _module_path("vibe.cardano.node.config")
    assert config is not None
    for node in ast.walk(ast.parse(config.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ClassDef) and node.name == "NodeConfig":
            fields = {
                stmt.target.id
                for stmt in node.body
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
            }
            remaining += [
                f"NodeConfig.{f} is still a field"
                for f in ("slot_length", "epoch_length")
                if f in fields
            ]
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


# ---------------------------------------------------------------------------
# M7.8.9: the node mempool over the ChainDB
# ---------------------------------------------------------------------------


def _mempool_open_calls(path: Path) -> list[ast.Call]:
    """The ``open_node_mempool(...)`` calls in ``path``."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and (
            (isinstance(n.func, ast.Name) and n.func.id == "open_node_mempool")
            or (isinstance(n.func, ast.Attribute) and n.func.attr == "open_node_mempool")
        )
    ]


def _over_the_chain_db(call: ast.Call) -> bool:
    """The call's ledger (its second argument) is ``chain_db_ledger_interface(...)``."""
    if len(call.args) < 2:
        return False
    led = call.args[1]
    return (
        isinstance(led, ast.Call)
        and isinstance(led.func, ast.Name)
        and led.func.id == "chain_db_ledger_interface"
    )


def test_mempool_scan_sees_a_returning_interim_name(tmp_path: Path) -> None:
    """The gate's scanner self-test: a definition or an import of an interim name is a use."""
    _tree(tmp_path)
    names = Legacy(frozenset(), M7_8_9_INTERIM_NAMES, frozenset())
    _write(tmp_path, f"{VC}/mempool/node_ledger.py", "class CardanoMempoolInstances: ...\n")
    assert scan(tmp_path, names)[0] == set()
    _write(tmp_path, f"{VC}/mempool/node_ledger.py", "class InterimNodeLedger: ...\n")
    _write(
        tmp_path,
        f"{VC}/node/kernel.py",
        "from vibe.cardano.mempool.node_ledger import FAIL_CLOSED\n",
    )
    assert sorted(u.user + ": " + u.value for u in scan(tmp_path, names)[0]) == [
        "vibe.cardano.mempool.node_ledger: InterimNodeLedger",
        "vibe.cardano.node.kernel: FAIL_CLOSED",
    ]


def test_mempool_call_check_sees_the_ledger_argument(tmp_path: Path) -> None:
    """The run.py check accepts only a ``chain_db_ledger_interface(...)`` second argument."""
    src = tmp_path / "run.py"
    src.write_text(
        "def f(reg, chain_db, cfg, pp):\n"
        "    a = open_node_mempool(reg, chain_db_ledger_interface(I, chain_db), cfg)\n"
        "    b = open_node_mempool(reg, pp)\n"
    )
    calls = _mempool_open_calls(src)
    assert [_over_the_chain_db(c) for c in calls] == [True, False]


def test_gate_node_mempool_over_the_chain_db() -> None:
    """The node's mempool reads its ledger from the ChainDB (M7.8.9, MEMP-1, RUN-1, LTX-2).

    Passes since M7.8.9: the node's run opens the mempool with
    ``open_node_mempool(registry, chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES,
    chain_db), <HFC LedgerConfig>, ...)`` and the interim fail-closed ledger is gone.

    Haskell's ``initNodeKernel`` opens the mempool with ``openMempool registry
    (chainDBLedgerInterface chainDB) (configLedger cfg) mempoolCapacityOverride
    mempoolTimeoutConfig (TraceMempool tracer)`` (ouroboros-consensus-diffusion
    ``Ouroboros/Consensus/NodeKernel.hs:499-506``); ``chainDBLedgerInterface`` reads
    ``getCurrentLedger`` and opens a read-only forker at that state's point
    (``Mempool/Impl/Common.hs:248-263``), and the mempool's sync watcher revalidates on
    every tip change (``Mempool/Init.hs:54-82``). The interim ledger stayed at ``Origin``
    and refused every tx, so a Haskell client saw no ``MsgAcceptTx`` and no
    ``MsgRejectTx``. If it came back, vibe would again disagree with Haskell on every
    valid transaction. The scan covers the whole product tree, as the other gates' does.
    """
    remaining = _remaining(
        attributes=set(M7_8_9_INTERIM_NAMES), modules={"vibe.cardano.mempool.validator"}
    )
    run = _module_path("vibe.cardano.node.run")
    assert run is not None
    calls = _mempool_open_calls(run)
    if not calls:
        remaining.append("vibe.cardano.node.run opens no mempool (open_node_mempool)")
    remaining += [
        f"run.py:{c.lineno}: open_node_mempool is not given chain_db_ledger_interface(...)"
        for c in calls
        if not _over_the_chain_db(c)
    ]
    assert not remaining, "\n".join(remaining)
