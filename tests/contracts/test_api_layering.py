"""Contract-module layering guard (M7 rework plan §2.1, §2.2).

Contract modules mirror Haskell's ``*.API`` modules: they hold the
``typing.Protocol`` classes, the real frozen value types and the function
stubs that other systems code against. To keep them importable by everyone
without cycles, **a contract module imports only the standard library and
other contract modules**. Implementation modules may import contracts, never
the reverse.

A module becomes a contract when its owner's contract PR creates it with a
module-level marker naming the Haskell module it mirrors::

    __haskell_api__ = "Ouroboros.Consensus.Storage.ChainDB.API"

The one exception is the core-types facade ``vibe.cardano.core_types``: it
re-exports types owned by the forks vibe builds on and imports no vibe
module, so contracts may import it (m7.5.2b).

Rules checked here:

* every module carrying ``__haskell_api__`` obeys the import rule, and so does
  every ancestor package ``__init__.py`` (importing a contract runs them);
* every path planned in §2.2 (``CONTRACTS`` below) is either not created yet
  (reported as an xfail naming the owning contract PR) or carries the marker;
* the marker is only used on planned paths (changing the list takes a PR to
  this file, owned by the conformance harness session);
* a planned contract *package* must not be shadowed by, or shadow, a
  same-named module (``network/blockfetch.py`` vs ``network/blockfetch/``),
  and a planned contract *module* must not be shadowed by a same-named package.

``from P import N`` is judged by what ``N`` is: if ``P.N`` is a module, it must
itself be a contract (whether written absolutely or relatively); otherwise
``N`` is a symbol and ``P`` must be a contract.

Only imports executed at import time are checked: module level, class
bodies and ``if TYPE_CHECKING:`` blocks. An import inside a function body
runs only when the function is called and creates no import cycle, so a
filled-in stub may import its implementation lazily.
"""

from __future__ import annotations

import ast
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC_ROOTS = {
    "vibe.cardano": ROOT / "packages/vibe-cardano/src/vibe/cardano",
    "vibe.core": ROOT / "packages/vibe-core/src/vibe/core",
    "vibe.tools": ROOT / "packages/vibe-tools/src/vibe/tools",
}
MARKER = "__haskell_api__"

#: The core-types facade (m7.5.2b): the one import path for types another
#: toolbox owns (Plutus ``Data`` from the uplc fork, ...). It imports no vibe
#: module (checked below), so contracts may import it without a cycle.
CORE_TYPES = "vibe.cardano.core_types"


@dataclass(frozen=True)
class Planned:
    """A planned contract path (file, or a directory whose ``*.py`` are all contracts)."""

    path: str  # relative to ROOT
    owner: str  # contract PR branch that creates it


VC = "packages/vibe-cardano/src/vibe/cardano"


def _p(owner: str, *paths: str) -> list[Planned]:
    return [Planned(p if p.startswith("packages/") else f"{VC}/{p}", owner) for p in paths]


# Rework plan §2.2, one entry per contract module (directories end in "/").
CONTRACTS: list[Planned] = [
    *_p(
        "m7.1.0-contracts",
        "binary/decoding.py",
        "binary/memo_bytes.py",
        "crypto/dsign.py",
        "crypto/kes.py",
        "crypto/vrf.py",
        "ledger/core/credential.py",
        "ledger/core/address.py",
        "ledger/core/tx_in.py",
        "ledger/core/keys.py",
        "ledger/eras/conway/tx.py",
        "ledger/eras/conway/tx_body.py",
        "ledger/eras/conway/tx_out.py",
        "ledger/eras/conway/tx_cert.py",
        "ledger/eras/conway/tx_wits.py",
        "ledger/eras/conway/governance/procedures.py",
        "protocol/praos/header.py",
        "serialization/ns.py",
        "serialization/cardano_block.py",
        "serialization/gentx.py",
    ),
    # Haskell cardano-ledger-core module layout: Cardano.Ledger.DRep (DRep,
    # DRepState) and Cardano.Ledger.Hashes (SafeHash, hash newtypes). Moved out
    # of conway/tx_cert.py and binary/memo_bytes.py (coordinator ruling).
    *_p("m7.1.0b-drep-hashes", "ledger/core/drep.py", "ledger/core/hashes.py"),
    *_p(
        "m7.2.0-contracts",
        "storage/immutable_db/api.py",
        "storage/volatile_db/api.py",
        "storage/fs/api.py",
        "node/configuration.py",
        "node/topology.py",
        "node/protocol/shelley.py",
    ),
    *_p(
        "m7.3.0a-contracts-praos",
        "consensus/protocol/abstract.py",
        "consensus/protocol/praos.py",
        "consensus/protocol/praos_common.py",
        "consensus/protocol/leader.py",
        "consensus/protocol/hotkey.py",
        "consensus/header_validation.py",
        "consensus/shelley/block.py",
        "consensus/shelley/integrity.py",
        "consensus/forecast.py",
    ),
    *_p("m7.3.0a-real-point", "consensus/block/real_point.py"),
    *_p(
        "m7.3.0b-contracts-hfc",
        "consensus/hardfork/cardano/eras.py",
        "consensus/hardfork/cardano/protocol_params.py",
        "consensus/hardfork/cardano/node.py",
        "consensus/hardfork/history/",
        "consensus/hardfork/combinator/state.py",
        "consensus/hardfork/combinator/ledger.py",
        "consensus/hardfork/combinator/protocol.py",
        "consensus/hardfork/combinator/mempool.py",
        "consensus/ledger/extended.py",
        "consensus/blockchain_time.py",
        "consensus/in_future_check.py",
    ),
    *_p(
        "m7.4.0a-contracts-tx",
        "ledger/core/base_types.py",
        "ledger/core/coin.py",
        "ledger/small_steps.py",
        "ledger/eras/conway/pparams.py",
        "ledger/api/mempool.py",
        "ledger/eras/shelley/api/validation.py",
    ),
    *_p(
        "m7.4.0b-contracts-state",
        "ledger/core/state/",
        "ledger/eras/shelley/ledger_state.py",
        "ledger/eras/conway/governance/state.py",
        "ledger/eras/conway/governance/proposals.py",
        "ledger/eras/conway/governance/enact.py",
        "ledger/eras/shelley/transition.py",
        "ledger/eras/conway/transition.py",
        "ledger/eras/shelley/genesis.py",
        "ledger/eras/conway/genesis.py",
        "ledger/eras/shelley/api/forecast.py",
        "ledger/api/state_query.py",
    ),
    *_p("m7.4.2-conway-pparams", "ledger/core/plutus/ex_units.py"),
    *_p(
        "m7.5.0-contracts-oracle-sidecar",
        "ledger/core/plutus/language.py",
        "ledger/core/plutus/cost_models.py",
        "ledger/core/plutus/evaluate.py",
        "ledger/eras/conway/tx_info.py",
    ),
    *_p(
        "m7.6.1-chaindb-ledgerdb-contracts",
        "storage/chain_db/api.py",
        "storage/ledger_db/api.py",
        "storage/chain_db/follower.py",
        "storage/chain_db/iterator.py",
        "storage/chain_db/chain_diff.py",
    ),
    *_p(
        "m7.7.0-contracts",
        "network/block.py",
        "network/anchored_fragment.py",
        "network/mux/api.py",
        "network/blockfetch/consensus_interface.py",
        "network/txsubmission/mempool.py",
    ),
    *_p(
        "m7.8.0a-contracts-n2c",
        "network/handshake/api.py",
        "network/node_to_client/version.py",
        "consensus/ledger/query.py",
    ),
    *_p(
        "m7.8.0b-contracts-mempool-forge",
        "mempool/api.py",
        "consensus/ledger/supports_mempool.py",
        "forge/api.py",
        "node/kernel_api.py",
        "packages/vibe-core/src/vibe/core/resource_registry.py",
    ),
    *_p("m7.0.2-haskell-oracle-toolbox", "packages/vibe-tools/src/vibe/tools/oracle/types.py"),
]


def _module_name(path: Path) -> str | None:
    for prefix, root in SRC_ROOTS.items():
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        parts = list(rel.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        return ".".join([prefix, *parts])
    return None


def _has_marker(tree: ast.Module) -> bool:
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        if any(isinstance(t, ast.Name) and t.id == MARKER for t in targets):
            return True
    return False


Import = tuple[int, str, str | None]


def _import_time_imports(tree: ast.Module, module: str, is_pkg: bool) -> list[Import]:
    """Imports run at import time (not inside function bodies).

    Each entry is ``(line, base, alias)``: ``import a.b`` gives ``("a.b", None)``,
    ``from P import N`` gives ``(P, N)`` with relative ``P`` made absolute.
    """
    found: list[Import] = []
    package = module if is_pkg else module.rpartition(".")[0]

    def visit(stmts: list[ast.stmt]) -> None:
        for node in stmts:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(node, ast.Import):
                found.extend((node.lineno, a.name, None) for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    parts = package.split(".")
                    parts = parts[: len(parts) - (node.level - 1)]
                    base = ".".join(parts + ([node.module] if node.module else []))
                else:
                    base = node.module or ""
                found.extend((node.lineno, base, a.name) for a in node.names)
            for field in ("body", "orelse", "finalbody", "handlers"):
                child = getattr(node, field, None)
                if isinstance(child, list):
                    visit([c for c in child if isinstance(c, ast.stmt)])
                    for h in child:
                        if isinstance(h, ast.ExceptHandler):
                            visit(h.body)

    visit(tree.body)
    return found


def _is_source_module(name: str) -> bool:
    """True if ``name`` is a module or package in one of our source roots."""
    for prefix, root in SRC_ROOTS.items():
        if name == prefix or name.startswith(prefix + "."):
            rest = name.removeprefix(prefix).lstrip(".")
            p = root.joinpath(*rest.split(".")) if rest else root
            return p.with_suffix(".py").is_file() or (p / "__init__.py").is_file()
    return False


def _planned_files() -> dict[Path, Planned]:
    out: dict[Path, Planned] = {}
    for c in CONTRACTS:
        p = ROOT / c.path
        if c.path.endswith("/"):
            for f in sorted(p.glob("*.py")) if p.is_dir() else []:
                out[f] = c
        else:
            out[p] = c
    return out


def _marked_modules() -> dict[str, Path]:
    out: dict[str, Path] = {}
    for root in SRC_ROOTS.values():
        for f in root.rglob("*.py"):
            if MARKER in f.read_text(errors="replace") and _has_marker(ast.parse(f.read_text())):
                name = _module_name(f)
                assert name is not None
                out[name] = f
    return out


def _allowed(
    base: str, alias: str | None, contracts: set[str], is_module=_is_source_module
) -> bool:
    top = base.split(".")[0]
    if top in sys.stdlib_module_names or top == "__future__":
        return True
    if base == CORE_TYPES:
        return True
    if alias is not None:
        full = f"{base}.{alias}"
        if full in contracts:
            return True
        if is_module(full):
            return False  # a non-contract submodule, however the import is spelled
    return base in contracts


def _ancestor_inits(f: Path) -> list[Path]:
    """Package ``__init__.py`` files that run before ``f`` when it is imported."""
    for root in SRC_ROOTS.values():
        if f.is_relative_to(root):
            break
    else:
        return []
    out = []
    d = f.parent.parent if f.name == "__init__.py" else f.parent
    while d.is_relative_to(root):
        if (d / "__init__.py").is_file():
            out.append(d / "__init__.py")
        d = d.parent
    return out


def _violations(f: Path, contracts: set[str]) -> list[str]:
    name = _module_name(f)
    assert name is not None, f"{f} is outside the known source roots"
    tree = ast.parse(f.read_text())
    return [
        f"{f.relative_to(ROOT)} line {ln}: {base}" + (f" import {alias}" if alias else "")
        for ln, base, alias in _import_time_imports(tree, name, f.name == "__init__.py")
        if not _allowed(base, alias, contracts)
    ]


PLANNED = [pytest.param(c, id=c.path.removeprefix(f"{VC}/")) for c in CONTRACTS]


@pytest.mark.parametrize("planned", PLANNED)
def test_planned_contract_is_layered(planned: Planned):
    """Each planned contract, once created, carries the marker and imports only contracts."""
    path = ROOT / planned.path
    files = sorted(path.glob("*.py")) if planned.path.endswith("/") and path.is_dir() else [path]
    existing = [f for f in files if f.is_file()]
    if not existing:
        pytest.xfail(f"not created yet: {planned.owner} creates it")
    unmarked = [f for f in existing if not _has_marker(ast.parse(f.read_text()))]
    if unmarked:
        pytest.xfail(
            f"{', '.join(str(f.relative_to(ROOT)) for f in unmarked)} exists but is not a "
            f"contract yet (no {MARKER}); {planned.owner} turns it into one"
        )
    contracts = set(_marked_modules())
    bad = [v for f in existing for v in _violations(f, contracts)]
    assert not bad, (
        f"contract imports non-contract modules at import time: {bad}. "
        "Contracts may import only the stdlib and other contract modules (plan §2.1)."
    )
    inits = sorted({i for f in existing for i in _ancestor_inits(f)} - set(existing))
    bad = [v for i in inits for v in _violations(i, contracts)]
    assert not bad, (
        f"importing this contract runs package __init__ files that import non-contract "
        f"modules: {bad}. Slim those __init__ files to contract-only re-exports (or none) "
        f"in the contract PR ({planned.owner})."
    )


def test_core_types_facade_imports_no_vibe_module():
    """Contracts may import the core-types facade only because it cannot import them back."""
    f = SRC_ROOTS["vibe.cardano"] / "core_types.py"
    tree = ast.parse(f.read_text())
    bad = [
        f"line {ln}: {base}"
        for ln, base, _ in _import_time_imports(tree, CORE_TYPES, False)
        if base.split(".")[0] == "vibe"
    ]
    assert not bad, f"{CORE_TYPES} must not import vibe modules: {bad}"


def test_marker_only_on_planned_contracts():
    """``__haskell_api__`` outside the §2.2 list needs a PR to this file first."""
    planned = set(_planned_files())
    stray = [str(p.relative_to(ROOT)) for p in _marked_modules().values() if p not in planned]
    assert not stray, f"{MARKER} used on paths not in the §2.2 contract list: {stray}"


def test_contract_packages_do_not_collide_with_modules():
    """A planned ``x/`` package and an existing ``x.py`` module cannot coexist.

    Python imports the package and silently shadows the module, so the contract
    PR that creates ``x/`` must move ``x.py`` into it in the same PR.
    """
    clashes = []
    vc = Path(VC)
    for c in CONTRACTS:
        rel = Path(c.path)
        if c.path.endswith("/"):
            pkgs = [rel, *rel.parents]
        else:
            pkgs = list(rel.parents)
            if (ROOT / rel).is_file() and (ROOT / rel.with_suffix("")).is_dir():
                clashes.append(f"{rel} vs {rel.with_suffix('')}/ ({c.owner})")
        for parent in pkgs:
            if len(parent.parts) <= len(vc.parts):
                break
            module = (ROOT / parent).with_suffix(".py")
            if module.is_file() and (ROOT / parent).is_dir():
                clashes.append(f"{module.relative_to(ROOT)} vs {parent}/ ({c.owner})")
    assert not clashes, f"package/module name clashes: {sorted(set(clashes))}"


def test_import_rule_rejects_implementation_imports():
    """Self-check of the AST walker on a synthetic contract."""
    src = (
        "from __future__ import annotations\n"
        "import typing\n"
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from vibe.cardano.storage.chaindb import ChainDB\n"
        "from vibe.cardano.network.block import Point\n"
        "class X:\n"
        "    import json\n"
        "def f():\n"
        "    from vibe.cardano.node import run  # lazy: allowed\n"
    )
    imports = _import_time_imports(ast.parse(src), "vibe.cardano.storage.chain_db.api", False)
    assert all(base != "vibe.cardano.node" for _, base, _ in imports)
    contracts = {"vibe.cardano.network.block"}
    bad = [
        (b, a) for _, b, a in imports if not _allowed(b, a, contracts, is_module=lambda _: False)
    ]
    assert bad == [("vibe.cardano.storage.chaindb", "ChainDB")]


def test_relative_imports_resolve():
    tree = ast.parse("from . import block\nfrom ..mux import api\nfrom .block import Point\n")
    got = [
        (b, a)
        for _, b, a in _import_time_imports(tree, "vibe.cardano.network.anchored_fragment", False)
    ]
    assert got == [
        ("vibe.cardano.network", "block"),
        ("vibe.cardano.mux", "api"),
        ("vibe.cardano.network.block", "Point"),
    ]


def test_absolute_and_relative_spellings_agree():
    """``from pkg import contract_mod`` is allowed however it is spelled."""
    contracts = {"vibe.cardano.network.block"}
    modules = {"vibe.cardano.network", "vibe.cardano.network.block", "vibe.cardano.network.impl"}
    rel = _import_time_imports(
        ast.parse("from . import block"), "vibe.cardano.network.anchored_fragment", False
    )
    absolute = _import_time_imports(
        ast.parse("from vibe.cardano.network import block"),
        "vibe.cardano.network.anchored_fragment",
        False,
    )
    for _, b, a in rel + absolute:
        assert _allowed(b, a, contracts, is_module=modules.__contains__)


def test_contract_package_cannot_import_its_own_implementation():
    """A marked package ``__init__`` may not pull in an unmarked submodule."""
    contracts = {"vibe.cardano.consensus.hardfork.history"}
    modules = {"vibe.cardano.consensus.hardfork.history.summary_impl"}
    [(_, b, a)] = _import_time_imports(
        ast.parse("from . import summary_impl"), "vibe.cardano.consensus.hardfork.history", True
    )
    assert not _allowed(b, a, contracts, is_module=modules.__contains__)
    [(_, b, a)] = _import_time_imports(
        ast.parse("from .summary_impl import Summary"),
        "vibe.cardano.consensus.hardfork.history",
        True,
    )
    assert not _allowed(b, a, contracts, is_module=modules.__contains__)


def test_ancestor_inits_are_found():
    f = ROOT / VC / "storage/chain_db/api.py"
    names = [str(p.relative_to(ROOT / VC)) for p in _ancestor_inits(f)]
    assert "storage/__init__.py" in names
    assert "__init__.py" in names
