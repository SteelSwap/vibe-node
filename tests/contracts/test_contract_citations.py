"""Contract citation audit (rework plan Conventions, S0b ruling 2026-12-26).

"When a contract module is verified": every module, function and line range
its docstrings cite exists at the 11.2.4 pins and names that symbol. The
audit is :mod:`vibe.tools.conformance.citations`; since M7.0.0's tightening a
line range passes only when it holds the declaration (signature, equation,
type, class, constructor, field) or instance head of a symbol the text names,
matched as a whole name. This file

* runs it over every contract module whose status file says ``verified``
  (a module flips to ``verified`` only when this passes for it), and, for a
  module whose card makes it an acceptance item, checks that each public
  class and function cites a line range (Conventions: "Every symbol's
  docstring cites its Haskell module, function and line range at the 11.2.4
  pins");
* lets a verified module carry the citations the tightened audit failed when
  it landed, each listed by module with its finding in ``citation_holds.py``;
  a held citation must still fail (fix it, then delete its entry);
* checks the audit itself against synthetic docstrings that cite the real
  vendored files: right citations pass, each kind of wrong one fails, and the
  mutants the name-occurrence audit passed (a range one line off the head, a
  name found only as a substring, an instance head outside the range) fail.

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
from collections.abc import Collection
from pathlib import Path

import pytest

from vibe.tools.conformance.citations import VendorIndex, audit_files, declarations

ROOT = Path(__file__).resolve().parents[2]
STATUS = ROOT / "docs" / "status"


def _sibling(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


def _layering():
    return _sibling("_contract_layering", "test_api_layering.py")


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

#: Modules whose card makes per-symbol citations an acceptance item ("Every
#: symbol's docstring cites its Haskell module, function and 11.2.4 line range"):
#: M7.4.0b (VNODE-481), M7.1.0 (VNODE-458), M7.3.0a (VNODE-525) and M7.3.0b
#: (VNODE-502). For the others the audit checks the citations they make.
EVERY_SYMBOL_CITED = {"m7.4.0b", "m7.1.0", "m7.3.0a", "m7.3.0b"}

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
) | {
    "ledger/core/tx_in.py:tx_in_id_bytes": (
        "a Python accessor (the id's bytes without building a TxId); Haskell reads the field"
    ),
    "serialization/cardano_block.py:register_header_decoder": (
        "the Python registry that installs an era's header decoder; Haskell's per-era "
        "decoders are type-class instances resolved at compile time"
    ),
    "consensus/hardfork/cardano/eras.py:UnsupportedEra": (
        "vibe stops at Dijkstra, which 11.2.4 knows (rework plan §2.4, D1); not a Haskell error"
    ),
    "consensus/hardfork/history/era_params.py:deserialise_or_fail": (
        "codec-serialise's deserialiseOrFail, outside vendor/; its trailing-bytes behaviour "
        "is pinned by the hfc-history exporter's whole_ok verdicts"
    ),
    "consensus/hardfork/combinator/ledger.py:with_era_ledgers": (
        "test-only injection of fake era ledgers (rework plan §2.4); no live path"
    ),
    "consensus/hardfork/combinator/ledger.py:era_ledger": (
        "the per-era ledger lookup that Haskell's type-class instances resolve at compile time"
    ),
    "consensus/hardfork/combinator/mempool.py:with_era_ledger_supports_mempool": (
        "test-only injection of fake era mempool instances; no live path"
    ),
    "consensus/hardfork/combinator/mempool.py:era_ledger_supports_mempool": (
        "the per-era LedgerSupportsMempool lookup that Haskell's instances resolve at compile time"
    ),
}
VC = ROOT / "packages/vibe-cardano/src/vibe/cardano"

#: Held citations: module id -> {"<file>: <citation>": finding} (``citation_holds.py``).
HOLDS: dict[str, dict[str, str]] = _sibling("_citation_holds", "citation_holds.py").HOLDS


def hold_key(c) -> str:
    """``<file under VC, or under ROOT>: <citation as written>``, one line."""
    rel = c.source.relative_to(VC) if c.source.is_relative_to(VC) else c.source.relative_to(ROOT)
    return f"{rel.as_posix()}: {' '.join(c.text.split())}"


@pytest.fixture(scope="module")
def index() -> VendorIndex:
    return VendorIndex(ROOT)


def uncited_symbols(path: Path, index: VendorIndex, held: Collection[str] = ()) -> list[str]:
    """Public top-level classes and functions whose docstring cites no line range.

    A held citation (``citation_holds.py``) still counts as the symbol's citation.
    """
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
            lo <= c.line <= hi
            and c.kind == "file"
            and ":" in c.text
            and (c.ok or c.unvendored or hold_key(c) in held)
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
    held = HOLDS.get(module, {})
    bad = [c.render(ROOT) for c in audit.failures if hold_key(c) not in held]
    assert not bad, f"{module}: {len(bad)} citations do not resolve at the pins:\n" + "\n".join(
        bad
    )
    stale = sorted(set(held) - {hold_key(c) for c in audit.failures})
    assert not stale, f"{module}: held citations that now pass (delete them): {stale}"
    if module not in EVERY_SYMBOL_CITED:
        return
    missing = [
        key
        for f in FILES[module]
        for s in uncited_symbols(f, index, held)
        if (key := f"{f.relative_to(VC) if f.is_relative_to(VC) else f}:{s}")
        not in NO_HASKELL_SYMBOL
    ]
    assert not missing, f"{module}: public symbols that cite no Haskell line range: {missing}"


def test_holds_name_verified_contract_modules() -> None:
    """A hold belongs to a verified contract module; an unverified one just fixes its citations."""
    for module, held in HOLDS.items():
        assert module in VERIFIED, f"{module}: holds are for verified modules only"
        assert held and all(isinstance(v, str) and v for v in held.values()), module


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
        ("``integerToWord64`` (Coin.hs:1-5).", "declare none of integerToWord64"),
        ("``Coin`` (Coin.hs:9000-9001).", "outside"),
        ("``Coin`` (Coin.hs:20-10).", "outside"),
        ("``Coin`` (NoSuchFile.hs:1-2).", "no file"),
        ("Haskell: ``Cardano.Ledger.NoSuchModule``.", "no such module"),
        ("Haskell: ``Cardano.Ledger.Coin.noSuchFunction``.", "noSuchFunction not found"),
        ("There is no ``Cardano.Ledger.Coin`` module.", "said to be absent"),
        ("``P`` = " + COIN + ". ``integerToWord64`` (P:1-5).", "declare none of"),
        # M7.0.0 tightening: each of these passed the name-occurrence audit.
        # A range one line off the head (``newtype DeltaCoin`` is line 115;
        # line 117 only uses the name, in ``via Quiet DeltaCoin``).
        ("``DeltaCoin`` (Coin.hs:116-120).", "declare none of DeltaCoin"),
        # One line past the equation's head: guards and an INLINE pragma.
        ("``integerToWord64`` (Coin.hs:179-183).", "declare none of integerToWord64"),
        # A name found only as a substring (of ``rationalToCoinViaFloor``).
        ("``rationalToCoin`` (Coin.hs:141-142).", "declare none of rationalToCoin"),
        # An instance head outside the range: line 112 is the method ``decCBOR``,
        # ``instance DecCBOR Coin`` is line 111.
        ("``instance DecCBOR Coin`` (Coin.hs:112-113).", "declare none of DecCBOR"),
        # Every range of a list must hold a head: 119 derives ``ToJSON``, 140 does not.
        ("``ToJSON`` (Coin.hs:100, 140).", "lines 140 of"),
        # A function citation needs a declaration, not an occurrence: Coin.hs
        # only uses ``coerce`` (imported from base's Data.Coerce).
        ("Haskell: ``Cardano.Ledger.Coin.coerce``.", "coerce not found"),
        # M7.0.0 review: the sentence names ``addDeltaCoin`` (declared at 124),
        # and the range holds only ``DeltaCoin``'s head, a name from another
        # sentence of the docstring: the cited definition is not in the range.
        (
            "Uses ``DeltaCoin``. Then ``addDeltaCoin`` adds (Coin.hs:115).",
            "lines 115 of",
        ),
        # The same after a file name written as code: the previous citation
        # ended inside the span ``Coin.hs``, which once hid the sentence break.
        (
            f"See {COIN}, ``Coin.hs`` below. ``DeltaCoin`` is a type. "
            "Then ``addDeltaCoin`` adds (Coin.hs:115).",
            "lines 115 of",
        ),
    ],
)
def test_wrong_citations_fail(tmp_path: Path, index: VendorIndex, doc: str, problem: str) -> None:
    src = _module(f"Haskell: ``Cardano.Ledger.Coin`` ({COIN}).", f'def f():\n    """{doc}"""')
    audit = _audit(tmp_path, index, src)
    assert any(problem in (c.problem or "") for c in audit.failures), [
        c.render(tmp_path) for c in audit.citations
    ]


BASE_TYPES = "vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs"


@pytest.mark.parametrize(
    "doc",
    [
        # The instance head and its method.
        "``instance DecCBOR Coin`` (Coin.hs:111-113).",
        # A class in a ``deriving newtype`` clause is the derived instance's head.
        "``EncCBOR``, newtype-derived (Coin.hs:106).",
        # A record field and a constructor of a newtype.
        "``unCoin`` (Coin.hs:93).",
        "``CompactCoin`` (Coin.hs:148).",
        # An equation head with the guards on the following lines.
        "``integerToWord64`` (Coin.hs:178-182).",
        # Each range of a list holds a derived ``ToJSON``.
        "``ToJSON`` (Coin.hs:100, 119, 150, 222).",
        # An operator's signature; ``(⭒)`` names it.
        f"``P`` = {BASE_TYPES}. ``(⭒)`` (P:607-614).",
        # The module header declares the module.
        "``Cardano.Ledger.Coin`` (Coin.hs:17-20).",
        # The sentence names only things Coin.hs does not declare (``fromInteger``
        # is base's), so a name from elsewhere in the docstring may hold the range.
        "``Coin`` wraps an Integer. Built by ``fromInteger`` (Coin.hs:93).",
    ],
)
def test_declaration_heads_pass(tmp_path: Path, index: VendorIndex, doc: str) -> None:
    src = _module(f"Haskell: ``Cardano.Ledger.Coin`` ({COIN}).", f'def f():\n    """{doc}"""')
    audit = _audit(tmp_path, index, src)
    assert not audit.failures, [c.render(tmp_path) for c in audit.failures]


HASKELL = """\
{-# LANGUAGE GADTs #-}
module Example.Decls (
  module Other,
) where

-- | ``fake`` is only mentioned in a comment: fake :: Int
data Rec = Rec
  { recA :: Int
  , recB, recC :: Bool
  }
  | Other !Int
  deriving (Eq, Show)
  deriving newtype (Plain.ToCBOR)

data Msg a where
  MsgPing
    :: Msg Int
  MsgPong :: Int -> Msg Int

class
  ( Show a
  , Eq a
  ) =>
  Thing a
  where
  type Assoc a :: Type
  thingName :: a -> String

instance
  Ord k =>
  Thing (Map.Map k v)
  where
  thingName _ = "map"

deriving instance Show (Msg a)

pattern P :: Int -> Rec
pattern P {pField} <- Other pField

(<+>) :: Int -> Int -> Int
a <+> b = a + b

applyIt
  cfg
  (Rec x _ _) =
    go x
  where
    go y
      | y > 0 = cfg
      | otherwise = "applyIt is not declared here"

useOnly = applyIt 1 thingName
"""

#: Name -> the lines that declare it in ``HASKELL``.
DECLARED = {
    "Decls": [2],
    "Rec": [7],
    "recA": [8],
    "recB": [9],
    "recC": [9],
    "Other": [11],
    "Eq": [12],
    "Show": [12, 35],
    "ToCBOR": [13],
    "Msg": [15, 35],
    "MsgPing": [16],
    "MsgPong": [18],
    "Thing": [24, 31],
    "Assoc": [26],
    "thingName": [27, 33],
    "Map": [31],
    "P": [37, 38],
    "pField": [38],
    "(<+>)": [40, 41],
    "applyIt": [43],
    "go": [48],
    "useOnly": [52],
}


def test_declarations_of_a_haskell_source() -> None:
    """Heads, not uses: comments, strings, contexts and call sites declare nothing."""
    got = {k: v for k, v in declarations(HASKELL).by_name.items() if v}
    assert got == DECLARED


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
