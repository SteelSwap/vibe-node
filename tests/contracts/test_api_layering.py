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

Rules checked here:

* every module carrying ``__haskell_api__`` obeys the import rule;
* every path planned in §2.2 (``CONTRACTS`` below) is either not created yet
  (reported as an xfail naming the owning contract PR) or carries the marker;
* the marker is only used on planned paths (changing the list takes a PR to
  this file, owned by the conformance harness session);
* a planned contract *package* must not be shadowed by, or shadow, a
  same-named module (``network/blockfetch.py`` vs ``network/blockfetch/``).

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
    *_p(
        "m7.5.0-contracts-oracle-sidecar",
        "plutus/core/data.py",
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


def _import_time_imports(tree: ast.Module, module: str, is_pkg: bool) -> list[tuple[int, str]]:
    """Absolute names imported at import time (not inside function bodies)."""
    found: list[tuple[int, str]] = []
    package = module if is_pkg else module.rpartition(".")[0]

    def visit(stmts: list[ast.stmt]) -> None:
        for node in stmts:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(node, ast.Import):
                found.extend((node.lineno, a.name) for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = package.split(".")
                    base = base[: len(base) - (node.level - 1)]
                    name = ".".join(base + ([node.module] if node.module else []))
                else:
                    name = node.module or ""
                if node.level and not node.module:
                    found.extend((node.lineno, f"{name}.{a.name}") for a in node.names)
                else:
                    found.append((node.lineno, name))
            for field in ("body", "orelse", "finalbody", "handlers"):
                child = getattr(node, field, None)
                if isinstance(child, list):
                    visit([c for c in child if isinstance(c, ast.stmt)])
                    for h in child:
                        if isinstance(h, ast.ExceptHandler):
                            visit(h.body)

    visit(tree.body)
    return found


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


def _allowed(name: str, contracts: set[str]) -> bool:
    top = name.split(".")[0]
    if top in sys.stdlib_module_names or top == "__future__":
        return True
    # "from vibe.x.y import Name" may name a contract module or a symbol in one
    return name in contracts or name.rpartition(".")[0] in contracts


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
    for f in existing:
        name = _module_name(f)
        assert name is not None, f"{f} is outside the known source roots"
        tree = ast.parse(f.read_text())
        bad = [
            f"line {ln}: {imp}"
            for ln, imp in _import_time_imports(tree, name, f.name == "__init__.py")
            if not _allowed(imp, contracts)
        ]
        assert not bad, (
            f"contract {name} imports non-contract modules at import time: {bad}. "
            "Contracts may import only the stdlib and other contract modules (plan §2.1)."
        )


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
    for c in CONTRACTS:
        rel = Path(c.path)
        for parent in [rel.parent, *rel.parent.parents]:
            if parent == Path(VC) or len(parent.parts) <= len(Path(VC).parts):
                break
            pkg_dir = ROOT / parent
            module = pkg_dir.with_suffix(".py")
            if module.is_file() and pkg_dir.is_dir():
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
    tree = ast.parse(src)
    imports = _import_time_imports(tree, "vibe.cardano.storage.chain_db.api", False)
    names = [n for _, n in imports]
    assert "vibe.cardano.node" not in names
    contracts = {"vibe.cardano.network.block"}
    bad = [n for n in names if not _allowed(n, contracts)]
    assert bad == ["vibe.cardano.storage.chaindb"]


def test_relative_imports_resolve():
    tree = ast.parse("from . import block\nfrom ..mux import api\nfrom .block import Point\n")
    names = [
        n for _, n in _import_time_imports(tree, "vibe.cardano.network.anchored_fragment", False)
    ]
    assert names == [
        "vibe.cardano.network.block",
        "vibe.cardano.mux",
        "vibe.cardano.network.block",
    ]
