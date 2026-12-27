"""Contract citation audit (rework plan Conventions, S0b ruling 2026-12-26).

"When a contract module is verified": every module, function and line range
its docstrings cite exists at the 11.2.4 pins and names that symbol. The
audit is :mod:`vibe.tools.conformance.citations`; this file

* runs it over every contract module whose status file says ``verified``
  (a module flips to ``verified`` only when this passes for it), and, for a
  module whose card makes it an acceptance item, checks that each public
  class and function cites a line range (Conventions: "Every symbol's
  docstring cites its Haskell module, function and line range at the 11.2.4
  pins");
* checks the audit itself against synthetic docstrings that cite the real
  vendored files: right citations pass, and each kind of wrong one fails.

A contract module's files are its paths in the layering test's plan list
(``tests/contracts/test_api_layering.py``, ``CONTRACTS``). To audit any module
by hand::

    python -m vibe.tools.conformance.citations -v <its files>
"""

from __future__ import annotations

import ast
import importlib.util
import sys
import tomllib
from pathlib import Path

import pytest

from vibe.tools.conformance.citations import VendorIndex, audit_files

ROOT = Path(__file__).resolve().parents[2]
STATUS = ROOT / "docs" / "status"


def _layering():
    spec = importlib.util.spec_from_file_location(
        "_contract_layering", Path(__file__).with_name("test_api_layering.py")
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


def contract_files() -> dict[str, list[Path]]:
    """Plan module id (``m7.4.0a``) -> its existing contract files."""
    out: dict[str, list[Path]] = {}
    for planned in _layering().CONTRACTS:
        module = planned.owner.split("-", 1)[0]
        path = ROOT / planned.path
        files = sorted(path.glob("*.py")) if planned.path.endswith("/") else [path]
        out.setdefault(module, []).extend(f for f in files if f.is_file())
    return out


def _state(module: str) -> str | None:
    path = STATUS / f"{module}.toml"
    return tomllib.loads(path.read_text()).get("state") if path.is_file() else None


FILES = contract_files()
VERIFIED = sorted(m for m in FILES if _state(m) == "verified" and FILES[m])

#: Modules whose card makes per-symbol citations an acceptance item: M7.4.0b
#: (VNODE-481, "Every symbol's docstring cites its Haskell module, function and
#: 11.2.4 line range"). For the others the audit checks the citations they make.
EVERY_SYMBOL_CITED = {"m7.4.0b"}

#: Public symbols with no Haskell function to cite, and why.
NO_HASKELL_SYMBOL: dict[str, str] = dict.fromkeys(
    (
        "ledger/core/state/state_map.py:StateMap",
        "ledger/core/state/state_map.py:InMemoryStateMap",
        "ledger/core/state/state_map.py:as_state_map",
        "ledger/core/state/state_map.py:StateSet",
        "ledger/core/state/state_map.py:set_with_delta",
    ),
    "the Python storage interface under Haskell's Data.Map.Strict / Data.Set "
    "(containers, not vendored); the module docstring cites each ledger field it stores",
)
VC = ROOT / "packages/vibe-cardano/src/vibe/cardano"


@pytest.fixture(scope="module")
def index() -> VendorIndex:
    return VendorIndex(ROOT)


def uncited_symbols(path: Path, index: VendorIndex) -> list[str]:
    """Public top-level classes and functions whose docstring cites no line range."""
    audit = audit_files([path], index)
    tree = ast.parse(path.read_text())
    out = []
    for node in tree.body:
        if not isinstance(node, (ast.ClassDef, ast.FunctionDef)) or node.name.startswith("_"):
            continue
        doc = node.body[0] if node.body else None
        if not (isinstance(doc, ast.Expr) and isinstance(doc.value, ast.Constant)):
            out.append(node.name)
            continue
        lo, hi = doc.value.lineno, doc.value.end_lineno or doc.value.lineno
        if not any(
            lo <= c.line <= hi and c.kind == "file" and ":" in c.text and (c.ok or c.unvendored)
            for c in audit.citations
        ):
            out.append(node.name)
    return out


@pytest.mark.parametrize("module", VERIFIED or [None], ids=VERIFIED or ["none-verified"])
def test_verified_contract_citations_resolve(module: str | None, index: VendorIndex) -> None:
    if module is None:
        pytest.skip("no contract module is verified yet")
    audit = audit_files(FILES[module], index)
    assert audit.checked, f"{module}: no citations found"
    bad = [c.render(ROOT) for c in audit.failures]
    assert not bad, f"{module}: {len(bad)} citations do not resolve at the pins:\n" + "\n".join(
        bad
    )
    if module not in EVERY_SYMBOL_CITED:
        return
    missing = [
        key
        for f in FILES[module]
        for s in uncited_symbols(f, index)
        if (key := f"{f.relative_to(VC) if f.is_relative_to(VC) else f}:{s}")
        not in NO_HASKELL_SYMBOL
    ]
    assert not missing, f"{module}: public symbols that cite no Haskell line range: {missing}"


def test_contract_modules_found() -> None:
    for module in ("m7.1.0", "m7.2.0", "m7.3.0a", "m7.3.0b", "m7.4.0a", "m7.4.0b"):
        assert FILES.get(module), module
    for module in ("m7.7.0", "m7.8.0a", "m7.8.0b"):
        assert FILES.get(module), module


# --- the audit on synthetic docstrings ---------------------------------------------

COIN = "vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Coin.hs"


def _audit(tmp_path: Path, index: VendorIndex, body: str):
    f = tmp_path / "contract.py"
    f.write_text(body)
    return audit_files([f], index)


def _module(doc: str, *defs: str) -> str:
    return f'"""{doc}"""\n\n__haskell_api__ = "Cardano.Ledger.Coin"\n\n' + "\n\n".join(defs) + "\n"


def test_right_citations_pass(tmp_path: Path, index: VendorIndex) -> None:
    src = _module(
        f"Haskell: ``Cardano.Ledger.Coin`` ({COIN}, ``Coin.hs`` below).",
        'class Coin:\n    """``newtype Coin = Coin {unCoin :: Integer}`` (Coin.hs:93-112)."""',
        'def integer_to_word64(c):\n    """``integerToWord64`` (Coin.hs:176-182)."""',
        'def un_coin(c):\n    """Haskell: ``Cardano.Ledger.Coin.unCoin``."""',
        'def absent():\n    """There is no ``Cardano.Ledger.Api.Mempool`` module at the pin."""',
        'def eras():\n    """Each ``Cardano.Ledger.<Era>.Era``, ``Cardano.Ledger.{Shelley,Conway}``."""',
    )
    audit = _audit(tmp_path, index, src)
    assert not audit.failures, [c.render(tmp_path) for c in audit.failures]
    kinds = sorted({c.kind for c in audit.checked})
    assert kinds == ["absent", "file", "function", "module"]


@pytest.mark.parametrize(
    ("doc", "problem"),
    [
        ("``integerToWord64`` (Coin.hs:1-5).", "name none of integerToWord64"),
        ("``Coin`` (Coin.hs:9000-9001).", "outside"),
        ("``Coin`` (Coin.hs:20-10).", "outside"),
        ("``Coin`` (NoSuchFile.hs:1-2).", "no file"),
        ("Haskell: ``Cardano.Ledger.NoSuchModule``.", "no such module"),
        ("Haskell: ``Cardano.Ledger.Coin.noSuchFunction``.", "noSuchFunction not found"),
        ("There is no ``Cardano.Ledger.Coin`` module.", "said to be absent"),
        ("``P`` = " + COIN + ". ``integerToWord64`` (P:1-5).", "name none of"),
    ],
)
def test_wrong_citations_fail(tmp_path: Path, index: VendorIndex, doc: str, problem: str) -> None:
    src = _module(f"Haskell: ``Cardano.Ledger.Coin`` ({COIN}).", f'def f():\n    """{doc}"""')
    audit = _audit(tmp_path, index, src)
    assert any(problem in (c.problem or "") for c in audit.failures), [
        c.render(tmp_path) for c in audit.citations
    ]


def test_unvendored_sources_are_not_failures(tmp_path: Path, index: VendorIndex) -> None:
    """fs-api is not vendored: its citations cannot be checked, and say so."""
    src = (
        '"""Haskell: ``System.FS.API`` (fs-api, ``API.hs`` below)."""\n\n'
        '__haskell_api__ = "System.FS.API"\n\n'
        'def h_close():\n    """``hClose`` (API.hs:79)."""\n'
    )
    audit = _audit(tmp_path, index, src)
    assert not audit.failures
    assert {c.text for c in audit.unvendored} == {"System.FS.API", "API.hs", "API.hs:79"}


def test_uncited_symbols_are_listed(tmp_path: Path, index: VendorIndex) -> None:
    src = _module(
        f"Haskell: ``Cardano.Ledger.Coin`` ({COIN}).",
        'class Coin:\n    """``Coin`` (Coin.hs:93-112)."""',
        'def uncited():\n    """No citation here."""',
        "def _private():\n    pass",
    )
    f = tmp_path / "contract.py"
    f.write_text(src)
    assert uncited_symbols(f, index) == ["uncited"]
