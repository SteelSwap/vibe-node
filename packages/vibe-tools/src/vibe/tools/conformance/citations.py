"""Contract citation audit: every Haskell citation resolves at the 11.2.4 pins.

The rework plan's Conventions (S0b ruling, 2026-12-26: "When a contract
module is verified") require that every module, function and line range a
contract module cites "exists at the 11.2.4 pins and names that symbol (a
citation audit over ``vendor/``)". This module is that audit. It reads the
docstrings (module, class, function and bare attribute strings) and the
``#:`` attribute doc comments of the given Python files, finds three kinds of
citation, and checks each one against the vendored Haskell checkouts listed in
``vendor/pins.toml``:

File citation, with or without lines
    ``Coin.hs:93-112``, ``Core/PParams.hs:204-219``,
    ``vendor/cardano-ledger/.../Coin.hs``, ``ouroboros-consensus-diffusion/.../Forge.hs:477-489``,
    ``Coin.hs:100-101, 119, 150, 222``, and one-letter aliases a docstring
    defines (````P```` = ``vendor/.../Praos.hs``, then ``P:256``).
    A partial path is resolved against the full paths and Haskell module names
    the same Python file mentions, earliest first (the convention "``API.hs``
    below"), then against the whole vendored tree, where it must be unique.
    Every range must lie inside the file, and every range of the citation
    must hold the head of a declaration of a symbol the citation is about: an
    identifier written in double backticks (or the last part of a dotted
    Haskell name) in the same sentence before the citation, else the one the
    previous citation in the same docstring used. When one of those names is
    declared in the cited file (other than as its module name), it is the
    cited definition and nothing else counts. Only when none is (the sentence
    names nothing, or only names used there or defined elsewhere) may a range
    hold any name the docstring writes in double backticks, or the documented
    Python object's own name.

Module citation
    A dotted name under a vendored root (``Cardano.``, ``Ouroboros.``,
    ``PlutusCore.``, ``Network.Mux``, ``Control.State.Transition``, ...),
    with ``O.C.`` read as ``Ouroboros.Consensus.``, must be a ``.hs`` module in
    the vendored tree.

Function citation
    A dotted name whose last part is not a module (``Cardano.Ledger.Shelley.LedgerState.Types.UTxOState``)
    must name a symbol of that module: the module's file declares it, or a
    vendored module it imports does (a re-export).

Declarations (M7.0.0 tightening; :func:`declarations`)
    A name is declared on the line of its type signature, of an equation of it
    (top-level, method or local; an equation whose arguments run over several
    lines counts on its first line), of its ``data``/``newtype``/``type``/
    ``class``/``pattern`` head, of a data constructor or record field, of the
    ``module`` header (its last component), or of an instance head that names
    it: ``instance``, ``deriving instance``, ``type``/``data instance``, an
    associated type in an instance body, and each class of a ``deriving``
    clause (the derived instance's head). A class context (before ``=>``),
    a ``via`` type, a use in a body, a comment or a pragma declares nothing.
    Names match whole, never as a substring: underscores and primes are
    ignored and case after the first letter (``to_compact`` is ``toCompact``),
    but a capitalised name (type, constructor, class) never matches a
    lower-case one (value, method), so ``Inject`` is not ``inject``. The
    documented Python object's own name matches without regard to case
    (``TIP`` is ``tip``).

A dotted name whose two top components exist nowhere in the vendored tree
(``System.FS.API`` from fs-api, ``Control.ResourceRegistry``) is reported as
*unvendored*: it cannot be checked at the pins, and it is not a failure.

The checkouts must be at their pinned commits (``git rev-parse HEAD`` in each
``vendor/<x>`` equals ``pins.toml``), or the audit stops. Two pins are second
checkouts read for one package only (``pins.toml`` notes):
``vendor/cardano-ledger-protocol`` for ``libs/cardano-protocol`` and
``vendor/cardano-base-leios`` for ``cardano-crypto-leios``. A partial path or
module name resolves to those packages there and to every other package in
the primary checkout.

Limits
    The declaration scan is line-based (comments and pragmas removed), not a
    Haskell parser: Template Haskell, CPP branches and declarations a
    quasi-quote generates are not seen, and a case alternative ``x | guard``
    reads as an equation of ``x``. A range that holds another genuine
    declaration of the same name (the ``EncCBOR`` instance of another type,
    another instance's ``decCBOR``) still passes, and so does a range holding
    another docstring name when the sentence names nothing the file declares. Before the tightening the
    check was name occurrence (an equal token, or a containing one of six or
    more characters): shifting every ranged citation of the verified ledger
    and Plutus contract modules by 30 lines left 301 of 585 passing, now 94
    of 583; by 200 lines 122 of 311, now 5.

Usage::

    python -m vibe.tools.conformance.citations [--root DIR] [-v] FILE...

Exit status 1 when any citation fails.
"""

from __future__ import annotations

import argparse
import ast
import bisect
import io
import re
import subprocess
import sys
import tokenize
import tomllib
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

__all__ = [
    "Audit",
    "Citation",
    "Declarations",
    "PinError",
    "VendorIndex",
    "audit_files",
    "declarations",
    "doc_blocks",
    "haskell_spellings",
    "main",
    "strip_comments",
]

#: Second checkouts, read for one package directory only (``vendor/pins.toml`` notes).
SECONDARY: dict[str, tuple[str, str]] = {
    # secondary checkout -> (primary checkout, the package read from the secondary)
    "vendor/cardano-ledger-protocol": ("vendor/cardano-ledger", "libs/cardano-protocol"),
    "vendor/cardano-base-leios": ("vendor/cardano-base", "cardano-crypto-leios"),
}

#: Top-level Haskell module roots whose dotted names are module citations.
MODULE_ROOTS = (
    "Cardano",
    "Ouroboros",
    "PlutusCore",
    "PlutusLedgerApi",
    "PlutusTx",
    "UntypedPlutusCore",
    "Network.Mux",
    "Network.TypedProtocol",
    "Control.State.Transition",
    "Control.ResourceRegistry",
    "System.FS",
    "Test.Cardano",
    "Test.Ouroboros",
    "Test.Consensus",
)

#: Identifiers too common to show that a range names a particular symbol.
STOP_WORDS = frozenset(
    """
    data newtype type class instance where deriving pattern let in case of if then
    else do module import qualified as hiding forall family via stock anyclass
    Int Integer Word Word8 Word16 Word32 Word64 Natural Bool Maybe Just Nothing
    Either Left Right Text ByteString ShortByteString Map Set Seq StrictMaybe
    SJust SNothing IO NoThunks NFData Rational Double Float
    Char String True False None self cls era blk hash slot proxy Proxy Type Generic
    Haskell Python CBOR JSON NEW the and for not with from hs
    """.split()
)

_ID = r"[A-Za-z_][A-Za-z0-9_']*"
_RANGES = r"\d+(?:\s*-\s*\d+)?(?:\s*,\s*\d+(?:\s*-\s*\d+)?)*"
_SEG = r"(?:[A-Za-z0-9_'-]+|\.\.\.|\*)"
_FILE_RE = re.compile(
    rf"(?<![\w/.-])(?P<file>(?:{_SEG}/)*[A-Za-z0-9_'-]+\.hs)(?![\w-])(?::(?P<lines>{_RANGES}))?"
)
#: ````P```` = <path>: a name for a file, a directory or a source outside ``vendor/``.
_ALIAS_DEF_RE = re.compile(r"``(?P<alias>[A-Z]{1,4}|[\w'-]+\.hs)``\s*=\s*(?P<def>[^\n]*)")
#: An alias for a source outside vendor/: ``RR`` = resource-registry 0.4.0.0, ...
_PACKAGE_VERSION_RE = re.compile(r"^[a-z][\w-]*\s+\d+(?:\.\d+)+")
_PATH_RE = re.compile(r"^``?(?P<p>[\w.-]+(?:/[\w.'-]+)+)|^(?P<q>[\w.-]+(?:/[\w.'-]+)+)")
#: ````X.hs```` (<path>): a short name for a file whose basename differs.
_NAMED_AS_RE = re.compile(r"``(?P<a>[\w'-]+\.hs)``\s*\((?P<path>[\w.-]+(?:/[\w.'-]+)+\.hs)\)")
#: ``(<path>, ``X.hs`` below)`` and ``<path>, cited below as ``X.hs``: a short name for one file.
_SHORT_DEF_RE = re.compile(
    r"(?P<path>[\w.-]+(?:/[\w.'-]+)+\.hs)[),;:]*\s*\(?"
    r"(?:(?:cited\s+(?:below\s+)?as|hereafter)\s+``(?P<a1>[\w/.'-]+\.hs|[A-Z]{1,4})``"
    r"|``(?P<a2>[\w/.'-]+\.hs|[A-Z]{1,4})``\s+below)"
)
#: ``Shelley.Transition.mkShelleyTransitionConfig``: a qualified name; its last part.
_QUALIFIED_RE = re.compile(r"(?<![\w.])(?:[A-Z][\w']*\.)+([A-Za-z_][\w']*)")
#: ``(⭒)``: an operator, matched in the cited text as written.
_OPERATOR_RE = re.compile(r"\(([^\w\s(),`'\\]+)\)")
#: ``no ``X``'' / ``has no X``: the text says the module does not exist.
_ABSENT_BEFORE_RE = re.compile(r"(?:\bno|\bnot)\s+(?:``)?$", re.I)
_ROOTS = "|".join(re.escape(r) for r in sorted(MODULE_ROOTS, key=len, reverse=True))
_DOTTED_RE = re.compile(
    rf"(?<![\w.])(?P<name>(?:O\.C\.(?:[A-Z][\w']*\.)*[A-Z][\w']*|(?:{_ROOTS})(?:\.[A-Z][\w']*)*)(?:\.{_ID})?)"
)
_BACKTICK_RE = re.compile(r"``(.+?)``", re.S)
_SENTENCE_END_RE = re.compile(r"(?:[.;:]\s+(?=[A-Z*(`])|\n\s*\n|\n\s*[*-]\s|\n\s*#:)")
_HS_IMPORT_RE = re.compile(r"^import\s+(?:qualified\s+)?([A-Z][\w.']*)", re.M)


class PinError(RuntimeError):
    """A vendored checkout is not at its pinned commit."""


@dataclass(frozen=True)
class Citation:
    """One citation found in a Python file, with the audit's verdict."""

    source: Path
    line: int
    kind: str  # "file" | "module" | "function" | "absent"
    text: str
    target: str | None = None  # vendor-relative path it resolved to
    symbols: tuple[str, ...] = ()
    problem: str | None = None  # None: checked and fine
    unvendored: bool = False
    level: str | None = None  # where the symbol came from: "sentence" | "docstring"

    @property
    def ok(self) -> bool:
        return self.problem is None

    def render(self, root: Path) -> str:
        where = f"{_rel(self.source, root)}:{self.line}"
        verdict = "unvendored" if self.unvendored else (self.problem or "ok")
        if self.ok and self.level:
            verdict += f" ({self.level}: {self.symbols[0]})"
        tgt = f" -> {self.target}" if self.target else ""
        return f"{where}: [{self.kind}] {self.text}{tgt}: {verdict}"


@dataclass
class Audit:
    """Every citation found, split by verdict."""

    citations: list[Citation] = field(default_factory=list)

    @property
    def failures(self) -> list[Citation]:
        return [c for c in self.citations if not c.ok and not c.unvendored]

    @property
    def unvendored(self) -> list[Citation]:
        return [c for c in self.citations if c.unvendored]

    @property
    def checked(self) -> list[Citation]:
        return [c for c in self.citations if not c.unvendored]


def _rel(p: Path, root: Path) -> str:
    try:
        return str(p.relative_to(root))
    except ValueError:
        return str(p)


def haskell_spellings(name: str) -> set[str]:
    """Normalised spellings a Python name may have in Haskell.

    ``to_compact`` -> ``tocompact`` (``toCompact``), ``CompactCoin`` ->
    ``compactcoin``, ``TIP`` -> ``tip``. Matching is on lower case with
    underscores and primes removed, so snake_case and camelCase agree.
    """
    return {name.replace("_", "").replace("'", "").lower()}


def _norm(token: str) -> str:
    return token.replace("_", "").replace("'", "").lower()


class VendorIndex:
    """The ``.hs`` files of the pinned checkouts, by path suffix."""

    def __init__(self, root: Path, *, check_pins: bool = True) -> None:
        self.root = root
        pins = tomllib.loads((root / "vendor" / "pins.toml").read_text())
        self.checkouts: list[str] = [p["path"] for p in pins["pin"]]
        if check_pins:
            self._check_heads({p["path"]: p["commit"] for p in pins["pin"]})
        files: list[str] = []
        for co in self.checkouts:
            base = root / co
            if not base.is_dir():
                raise PinError(f"{co} is not checked out")
            for f in base.rglob("*.hs"):
                rel = f.relative_to(root).as_posix()
                if "/dist-newstyle/" in rel or "/.stack-work/" in rel:
                    continue
                if self._shadowed(rel):
                    continue
                files.append(rel)
        self.files = sorted(files)
        self._lines: dict[str, list[str]] = {}
        self._pkg: dict[str, bool] = {}
        self._decls: dict[str, Declarations] = {}

    def _check_heads(self, commits: dict[str, str]) -> None:
        for co, commit in commits.items():
            try:
                head = subprocess.run(
                    ["git", "-C", str(self.root / co), "rev-parse", "HEAD"],
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
            except (OSError, subprocess.CalledProcessError) as e:
                raise PinError(f"{co}: cannot read HEAD ({e})") from e
            if head != commit:
                raise PinError(f"{co} is at {head}, pins.toml pins {commit}")

    @staticmethod
    def _shadowed(rel: str) -> bool:
        """True for a file the pins say to read from the other checkout."""
        for secondary, (primary, package) in SECONDARY.items():
            if rel.startswith(secondary + "/"):
                return not rel.startswith(f"{secondary}/{package}/")
            if rel.startswith(f"{primary}/{package}/"):
                return True
        return False

    @cached_property
    def _by_name(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = defaultdict(list)
        for f in self.files:
            out[f.rsplit("/", 1)[-1]].append(f)
        return out

    @cached_property
    def _dirs(self) -> set[str]:
        out: set[str] = set()
        for f in self.files:
            parts = f.split("/")
            for i in range(1, len(parts)):
                out.add("/".join(parts[i - 1 : i + 1]))
        return out

    def match(self, partial: str) -> list[str]:
        """Vendored files whose path ends with ``partial`` (``...`` and ``*`` are wildcards)."""
        partial = partial.lstrip("/")
        if partial.startswith("vendor/") and "..." not in partial and "*" not in partial:
            return [partial] if partial in self.files or (self.root / partial).is_file() else []
        name = partial.rsplit("/", 1)[-1]
        pat = re.compile(
            "(?:^|/)"
            + "/".join(
                ".*" if s == "..." else "[^/]+" if s == "*" else re.escape(s)
                for s in partial.split("/")
            )
            + "$"
        )
        return [f for f in self._by_name.get(name, []) if pat.search(f)]

    def module_files(self, module: str) -> list[str]:
        """Files defining Haskell module ``module`` (library sources first)."""
        rel = module.replace(".", "/") + ".hs"
        # Anchored at a source directory: ``Cardano.Ledger`` is not
        # ``Ouroboros/Consensus/Cardano/Ledger.hs``.
        hits = [
            h
            for h in self.match(rel)
            if not h.removesuffix("/" + rel).rsplit("/", 1)[-1][:1].isupper()
        ]
        if not module.startswith("Test."):
            lib = [h for h in hits if not re.search(r"/(?:test|tests|testlib|bench)/", h)]
            hits = lib or hits
        return hits

    def namespace_vendored(self, module: str) -> bool:
        """Whether the module's top two components exist anywhere in the tree."""
        parts = module.split(".")
        return "/".join(parts[:2]) in self._dirs if len(parts) >= 2 else False

    def lines(self, rel: str) -> list[str]:
        if rel not in self._lines:
            self._lines[rel] = (self.root / rel).read_text(errors="replace").splitlines()
        return self._lines[rel]

    def package_of(self, rel: str) -> str:
        """The package directory (holding a ``.cabal`` file) of a vendored file."""
        d = (self.root / rel).parent
        while d != self.root and d.name != "vendor":
            key = d.relative_to(self.root).as_posix()
            if key not in self._pkg:
                self._pkg[key] = any(d.glob("*.cabal"))
            if self._pkg[key]:
                return key
            d = d.parent
        return rel.split("/", 2)[1] if rel.startswith("vendor/") else ""

    def text(self, rel: str, ranges: Iterable[tuple[int, int]]) -> str:
        lines = self.lines(rel)
        return "\n".join("\n".join(lines[a - 1 : b]) for a, b in ranges)

    def tokens(self, rel: str, ranges: Iterable[tuple[int, int]] | None = None) -> set[str]:
        lines = self.lines(rel)
        if ranges is None:
            text = "\n".join(lines)
        else:
            text = "\n".join("\n".join(lines[a - 1 : b]) for a, b in ranges)
        return {_norm(t) for t in re.findall(_ID, text)}

    def declarations(self, rel: str) -> Declarations:
        """The names the file declares, with the lines of their heads (:func:`declarations`)."""
        if rel not in self._decls:
            self._decls[rel] = declarations("\n".join(self.lines(rel)))
        return self._decls[rel]


# --- Haskell declarations ------------------------------------------------------------

#: Characters of a Haskell operator symbol.
_SYMBOL_CHARS = frozenset("!#$%&*+./<=>?@\\^|-~:")
_KEYWORDS = frozenset(
    """
    case class data default deriving do else foreign if import in infix infixl infixr
    instance let mdo module newtype of pattern proc rec then type where forall
    """.split()
)
_VAR = r"[a-z_][\w']*"
_CON = r"[A-Z][\w']*"
#: A possibly qualified constructor or class (``Plain.ToCBOR``); group ``n`` is its last part.
_QCON = rf"(?:[A-Z][\w']*\.)*(?P<n>{_CON})"
#: An operator character: ASCII symbols and any Unicode symbol (``⭒``).
_OPCH = r"[^\w\s()\[\]{},;`'\"]"
_OP = rf"\({_OPCH}+\)"
#: ``name ::``, ``a, b ::``, ``(op) ::``: a type signature (value, method, GADT constructor).
_SIG_RE = re.compile(
    rf"^(?P<names>(?:{_VAR}|{_CON}|{_OP})(?:\s*,\s*(?:{_VAR}|{_CON}|{_OP}))*)\s*::"
)
#: ``name pat pat = ...`` or ``name pat | guard``: an equation (a definition at any depth).
_EQN_RE = re.compile(
    rf"^(?P<name>{_VAR}|{_OP})(?P<args>[\w'\s()\[\],@~!:{{}}.\"#-]*?)\s*(?:=(?![=>])|\|(?![|]))"
)
#: ``x <op> y = ...`` and ``x `op` y = ...``: an infix equation.
_INFIX_EQN_RE = re.compile(
    rf"^[\w'(\[]\S*\s+(?:(?P<op>{_OPCH}+)|`(?P<name>{_VAR})`)\s+[\w'(\[_~!][^=]*?=(?![=>])"
)
#: Reserved symbols, never a user-defined operator.
_RESERVED_OPS = frozenset(("=", "<-", "->", "::", "|", "\\", "@", "~", "=>", ".."))
_FIELD_RE = re.compile(rf"[{{,]\s*(?P<names>{_VAR}(?:\s*,\s*{_VAR})*)\s*::")
_CONSTR_RE = re.compile(
    rf"(?<![!#$%&*+./<=>?@\\^|~:-])(?:=|\|)(?![!#$%&*+./<=>?@\\^|~:-])\s*"
    rf"(?:forall\b[^.]*\.\s*)?(?:(?:\([^()]*\)|{_CON}(?:\s+{_VAR})*)\s*=>\s*)?"
    rf"(?P<con>{_CON}|\(:[!#$%&*+./<=>?@\\^|~:-]*\))"
)


@dataclass
class Declarations:
    """Where a Haskell file declares each name (1-based lines of the heads).

    ``by_name`` maps the name as written. A name is declared on a line holding
    its type signature, an equation of it (top-level or local), its
    ``data``/``newtype``/``type``/``class``/``pattern`` head, a data
    constructor or record field of a data declaration, or an instance head
    that names it (``instance``, ``deriving instance``, a class in a
    ``deriving`` clause, ``type``/``data instance``).
    """

    by_name: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    #: The line of the ``module`` header (it declares the module's last component).
    module_lines: set[int] = field(default_factory=set)

    def add(self, name: str, line: int) -> None:
        if name in _KEYWORDS:
            return
        lines = self.by_name[name]
        if not lines or lines[-1] != line:
            lines.append(line)

    @cached_property
    def _loose(self) -> dict[tuple[bool, str], list[int]]:
        out: dict[tuple[bool, str], list[int]] = defaultdict(list)
        for name, lines in self.by_name.items():
            out[(_upper(name), _norm(name))].extend(lines)
        return out

    @cached_property
    def _loosest(self) -> dict[str, list[int]]:
        out: dict[str, list[int]] = defaultdict(list)
        for name, lines in self.by_name.items():
            out[_norm(name)].extend(lines)
        return out

    def lines_of(self, symbol: str, *, python_name: bool = False) -> list[int]:
        """The lines that declare ``symbol``: the whole name, never a part of it.

        Underscores and primes are ignored and case is ignored after the
        first letter (``to_compact`` is ``toCompact``), but a capitalised name
        is a type, constructor or class and a lower-case one a value, so
        ``Inject`` is not the method ``inject``. A Python object's own name
        (``python_name``) is matched without regard to case (``TIP``, ``tip``).
        """
        if symbol.startswith("("):
            return sorted(self.by_name.get(symbol, ()))
        if python_name:
            return sorted(self._loosest.get(_norm(symbol), ()))
        return sorted(self._loose.get((_upper(symbol), _norm(symbol)), ()))

    def declares_any(self, symbols: Iterable[str]) -> bool:
        """Whether the file declares one of ``symbols`` other than as its module name."""
        return any(set(self.lines_of(s)) - self.module_lines for s in symbols)


def _upper(name: str) -> bool:
    return name.lstrip("_")[:1].isupper()


def strip_comments(text: str) -> str:
    """``text`` with Haskell comments (``--``, nested ``{- -}``, pragmas) blanked, lines kept."""
    out = list(text)
    n = len(text)
    i = 0
    depth = 0
    while i < n:
        c = text[i]
        if depth:
            if text.startswith("{-", i):
                depth += 1
                out[i] = out[i + 1] = " "
                i += 2
            elif text.startswith("-}", i):
                depth -= 1
                out[i] = out[i + 1] = " "
                i += 2
            else:
                if c != "\n":
                    out[i] = " "
                i += 1
            continue
        if text.startswith("{-", i):
            depth = 1
            out[i] = out[i + 1] = " "
            i += 2
            continue
        if c == '"' and not (i and text[i - 1] == "'" and text[i + 1 : i + 2] == "'"):
            j = i + 1
            while j < n and text[j] not in '"\n':
                j += 2 if text[j] == "\\" else 1
            i = j + 1
            continue
        if text.startswith("--", i) and (i == 0 or text[i - 1] not in _SYMBOL_CHARS):
            j = i
            while j < n and text[j] == "-":
                j += 1
            if j >= n or text[j] not in _SYMBOL_CHARS:
                k = text.find("\n", i)
                k = n if k < 0 else k
                out[i:k] = " " * (k - i)
                i = k
                continue
        i += 1
    return "".join(out)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _block_end(lines: list[str], i: int) -> int:
    """One past the last line of the declaration starting at line index ``i``.

    The declaration goes on while lines are indented deeper than its first
    line; blank lines inside it are kept when a deeper line follows them.
    """
    ind = _indent(lines[i])
    j = i + 1
    end = j
    while j < len(lines):
        if lines[j].strip():
            if _indent(lines[j]) <= ind:
                break
            end = j + 1
        j += 1
    return end


def _span(lines: list[str], i: int, end: int) -> tuple[str, list[int]]:
    """Lines ``i..end-1`` joined, with the offset where each starts."""
    starts = []
    pos = 0
    for k in range(i, end):
        starts.append(pos)
        pos += len(lines[k]) + 1
    return "\n".join(lines[i:end]), starts


def _line_at(starts: list[int], first: int, offset: int) -> int:
    """The 1-based line of ``offset`` in a span whose first line is ``first``."""
    return first + bisect.bisect_right(starts, offset) - 1


_DECL_KW_RE = re.compile(
    r"\s*(?P<kw>data|newtype|type|class|instance)\b(?:\s+(?P<sub>family|instance|role|data)\b)?"
)
_STANDALONE_DERIVING_RE = re.compile(
    r"\s*deriving\b(?:\s+(?:stock|newtype|anyclass)\b|\s+via\b.*?)?\s+instance\b", re.S
)
_HEAD_END_RE = re.compile(r"\bwhere\b|::|(?<![!#$%&*+./<=>?@\\^|~:-])=(?![!#$%&*+./<=>?@\\^|~:-])")


def _head(out: Declarations, text: str, starts: list[int], ln: int, at: int, every: bool) -> None:
    """Declare the name(s) of the head ``text[at:]`` (up to ``where`` or ``=``).

    The context ends at the last ``=>``. ``every``: an instance head, which
    declares every type and class it names; else the first name is declared.
    """
    rest = text[at:]
    cut = _HEAD_END_RE.search(rest)
    head = rest[: cut.start()] if cut else rest
    ctx = head.rfind("=>")
    hstart = ctx + 2 if ctx >= 0 else 0
    names = re.finditer(rf"(?<![\w'.]){_QCON}|(?P<o>{_OP})", head[hstart:])
    for m in names:
        g = "n" if m.group("n") else "o"
        out.add(m.group(g), _line_at(starts, ln, at + hstart + m.start(g)))
        if not every:
            break


def declarations(source: str) -> Declarations:
    """Every name a Haskell source declares, and the lines of the declaring heads."""
    lines = strip_comments(source).splitlines()
    out = Declarations()
    for i, raw in enumerate(lines):
        t = raw.strip()
        if not t:
            continue
        ln = i + 1
        word = t.split(None, 1)[0]
        if word in ("data", "newtype", "type", "class", "instance"):
            m = _DECL_KW_RE.match(raw)
            if m is None or (m.group("kw") == "type" and m.group("sub") == "role"):
                continue
            end = _block_end(lines, i)
            text, starts = _span(lines, i, end)
            kw = m.group("kw")
            # An indented ``data``/``type`` is an associated one; in an instance
            # body it is a data/type instance, so every type it names counts.
            is_instance = (
                kw == "instance"
                or m.group("sub") == "instance"
                or (kw != "class" and m.group("sub") != "family" and _indent(raw) > 0)
            )
            _head(out, text, starts, ln, m.end(), every=is_instance)
            if kw in ("data", "newtype"):
                _constructors(out, text, starts, ln)
        elif word == "deriving" and (m := _STANDALONE_DERIVING_RE.match(raw)):
            text, starts = _span(lines, i, _block_end(lines, i))
            _head(out, text, starts, ln, m.end(), every=True)
            continue
        elif word == "module":
            # The module header declares the module (its last component is what a
            # citation of ``A.B.C`` names): ``module A.B.C (exports) where``. An
            # indented ``module X`` is a re-export in the export list: nothing.
            if _indent(raw) == 0 and (m := re.match(r"module\s+(?P<name>[A-Z][\w'.]*)", t)):
                out.add(m.group("name").rsplit(".", 1)[-1], ln)
                out.module_lines.add(ln)
        elif word == "pattern":
            m = re.match(rf"pattern\s+(?P<names>(?:{_CON}|{_OP})(?:\s*,\s*(?:{_CON}|{_OP}))*)", t)
            if m:
                for name in re.split(r"\s*,\s*", m.group("names")):
                    out.add(name, ln)
                # A record pattern synonym declares its fields: ``pattern P {a, b} <- ...``.
                if f := re.match(r"\s*\{(?P<fields>[^}]*)\}", t[m.end() :]):
                    for name in re.findall(_VAR, f.group("fields")):
                        out.add(name, ln)
        elif word == "foreign":
            m = re.search(rf"\s(?P<name>{_VAR})\s*::", t)
            if m:
                out.add(m.group("name"), ln)
        else:
            _value(out, lines, i, re.sub(r"^(?:where|let|default)\s+", "", t))
        # ``deriving`` clauses: each class they name gets an instance on its line.
        for d in re.finditer(r"\bderiving\b", raw):
            if not _STANDALONE_DERIVING_RE.match(raw[d.start() :]):
                _deriving(out, lines, i, d.end())
    return out


def _value(out: Declarations, lines: list[str], i: int, body: str) -> None:
    """A signature or equation at the start of ``body`` (line index ``i``)."""
    ln = i + 1
    if m := _SIG_RE.match(body):
        for name in re.split(r"\s*,\s*", m.group("names")):
            out.add(name, ln)
    elif m := _EQN_RE.match(body):
        args = re.sub(r'"[^"]*"', "", m.group("args"))
        # Not an expression: no operators among the arguments, no record update.
        if not re.search(r"[!$%&*+/<>?\\^|]", args) and not re.match(r"\s*\{", args):
            out.add(m.group("name"), ln)
    elif (m := _INFIX_EQN_RE.match(body)) and m.group("op") not in _RESERVED_OPS:
        out.add(f"({m.group('op')})" if m.group("op") else m.group("name"), ln)
    elif m := re.match(
        rf"(?P<name>{_VAR}|{_CON}|{_OP})(?P<args>[\w'\s()\[\],@~!:{{}}.-]*)$", body
    ):
        # ``name`` then ``:: T`` on the next line, or ``name args`` then ``| guard = ...``.
        nxt = next((x for x in lines[i + 1 :] if x.strip()), "")
        if nxt.strip().startswith("::") and not m.group("args").strip():
            out.add(m.group("name"), ln)
        elif (
            not _upper(m.group("name"))
            and m.group("name") not in _KEYWORDS
            and _equation_follows(lines, i, m.group("args"))
        ):
            out.add(m.group("name"), ln)


def _equation_follows(lines: list[str], i: int, args: str) -> bool:
    """Whether ``name args`` on line ``i`` is the head of an equation laid out over lines.

    The deeper-indented lines after it hold more patterns and then the
    equation's ``=`` (or a guard ``|``), with nothing but patterns before it.
    """
    ind = _indent(lines[i])
    text = args
    for nxt in lines[i + 1 : i + 30]:
        if not nxt.strip():
            continue
        if _indent(nxt) <= ind:
            return False
        stripped = nxt.strip()
        if stripped.startswith("|") and not stripped.startswith("||"):
            return not re.search(r"[!$%&*+/<>?\\^|=]", text)
        m = re.match(
            r"(?P<pats>[^=|]*?)(?<![!#$%&*+./<=>?@\\^|~:-])(?:=(?![=>])|\|(?![|]))", stripped
        )
        if m:
            pats = text + " " + m.group("pats")
            return not re.search(r"[!$%&*+/<>?\\^|]", re.sub(r'"[^"]*"', "", pats))
        if not re.fullmatch(r"[\w'\s()\[\],@~!:{}.\"#-]*", stripped):
            return False
        text += " " + stripped
    return False


def _constructors(out: Declarations, text: str, starts: list[int], ln: int) -> None:
    """Data constructors and record fields of a ``data``/``newtype`` block.

    The ``deriving`` clauses come after the constructors, so the scan stops at
    the first one. GADT constructors (``C :: ...``) are signatures (:func:`_value`).
    """
    d = re.search(r"\bderiving\b", text)
    body = text[: d.start()] if d else text
    for m in _CONSTR_RE.finditer(body):
        out.add(m.group("con"), _line_at(starts, ln, m.start("con")))
    for m in _FIELD_RE.finditer(body):
        for f in re.finditer(_VAR, m.group("names")):
            out.add(f.group(0), _line_at(starts, ln, m.start("names") + f.start()))


def _deriving(out: Declarations, lines: list[str], i: int, col: int) -> None:
    """The classes of a ``deriving`` clause at line index ``i``, after column ``col``.

    ``deriving (Eq, Show)``, ``deriving newtype EncCBOR``, ``deriving (Show) via Quiet T``:
    the classes before ``via``; the ``via`` type declares nothing.
    """
    text, starts = _span(lines, i, min(len(lines), i + 40))
    m = re.compile(r"\s*(?:(?:stock|newtype|anyclass)\b\s*)?").match(text, col)
    pos = m.end() if m else col
    if text[pos : pos + 1] == "(":
        depth = 0
        j = pos
        while j < len(text):
            if text[j] == "(":
                depth += 1
            elif text[j] == ")":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        clause = text[pos + 1 : j]
        # Each comma-separated item names its class first (``Generic``, ``ToCBOR``).
        k = pos + 1
        for item in clause.split(","):
            c = re.search(_QCON, item)
            if c:
                out.add(c.group("n"), _line_at(starts, i + 1, k + c.start("n")))
            k += len(item) + 1
    elif c := re.compile(_QCON).match(text, pos):
        out.add(c.group("n"), _line_at(starts, i + 1, c.start("n")))


# --- docstring and doc-comment extraction ------------------------------------


@dataclass(frozen=True)
class DocBlock:
    """A docstring or ``#:`` comment run, with the Python object it documents."""

    text: str
    line: int  # 1-based line of the first character of ``text``
    owner: str | None  # documented class/function/attribute name; None for the module
    literal: str | None = None  # the documented attribute's value, if a string constant


def _string_blocks(tree: ast.Module) -> Iterator[DocBlock]:
    def strings(body: list[ast.stmt], owner: str | None) -> Iterator[DocBlock]:
        prev: str | None = owner
        prev_value: str | None = None
        for i, node in enumerate(body):
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                doc_owner = owner if i == 0 else prev
                literal = None if i == 0 else prev_value
                yield DocBlock(node.value.value, node.value.lineno, doc_owner, literal)
            prev_value = None
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                yield from strings(node.body, node.name)
                prev = node.name
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names = [t.id for t in targets if isinstance(t, ast.Name)]
                names += [t.attr for t in targets if isinstance(t, ast.Attribute)]
                prev = names[0] if names else prev
                value = node.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    prev_value = value.value

    yield from strings(tree.body, None)


def _comment_blocks(source: str, tree: ast.Module) -> Iterator[DocBlock]:
    """Runs of ``#:`` comments (Sphinx attribute docs), owned by the next assignment."""
    assigned: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name):
                    assigned.setdefault(node.lineno, t.id)
                elif isinstance(t, ast.Attribute):
                    assigned.setdefault(node.lineno, t.attr)
    run: list[tuple[int, str]] = []

    def flush() -> Iterator[DocBlock]:
        if run:
            start = run[0][0]
            nxt = run[-1][0] + 1
            yield DocBlock("\n".join(t for _, t in run), start, assigned.get(nxt))
            run.clear()

    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT and tok.string.startswith("#:"):
            if run and tok.start[0] != run[-1][0] + 1:
                yield from flush()
            run.append((tok.start[0], tok.string[2:]))
        elif tok.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT):
            yield from flush()
    yield from flush()


def doc_blocks(source: str) -> list[DocBlock]:
    """Docstrings and ``#:`` comment runs of a Python source, in file order."""
    tree = ast.parse(source)
    return sorted([*_string_blocks(tree), *_comment_blocks(source, tree)], key=lambda b: b.line)


# --- the audit -------------------------------------------------------------------


def _parse_ranges(spec: str) -> list[tuple[int, int]]:
    out = []
    for part in spec.split(","):
        a, _, b = (x.strip() for x in part.partition("-"))
        out.append((int(a), int(b) if b else int(a)))
    return out


def _candidates(text: str) -> list[str]:
    """Identifiers a sentence names: backticked identifiers, last parts of dotted names."""
    out: list[str] = []
    for code in _BACKTICK_RE.findall(text):
        code = re.sub(r"[\w./-]+\.hs\b", " ", code)  # file names are not symbols
        code = re.sub(r"\b(?:[A-Z][\w']*\.)+(?=[A-Za-z_{])", "", code)
        for tok in re.findall(_ID, code):
            if len(tok) > 1 and tok not in STOP_WORDS:
                out.append(tok)
    for m in _DOTTED_RE.finditer(_BACKTICK_RE.sub(" ", text)):
        last = m.group("name").rsplit(".", 1)[-1]
        if len(last) > 1 and last not in STOP_WORDS:
            out.append(last)
    for m in _QUALIFIED_RE.finditer(_BACKTICK_RE.sub(" ", text)):
        if len(m.group(1)) > 1 and m.group(1) not in STOP_WORDS:
            out.append(m.group(1))
    out.extend(f"({op})" for op in _OPERATOR_RE.findall(text))
    return out


def _join_wrapped(text: str) -> tuple[str, list[int]]:
    """Join paths wrapped after a ``/`` (``.../Diffusion/\\n    Topology.hs``).

    Returns the joined text and the joined offsets where a newline was
    removed, so that line numbers can still be computed.
    """
    out: list[str] = []
    joins: list[int] = []
    pos = 0
    length = 0
    for m in re.finditer(r"/\n[ \t]*(?=[\w.])", text):
        out.append(text[pos : m.start() + 1])
        length += m.start() + 1 - pos
        joins.append(length)
        pos = m.end()
    out.append(text[pos:])
    return "".join(out), joins


def _sentence_before(text: str, start: int, floor: int) -> str:
    """Text from the last sentence boundary (or ``floor``) up to ``start``.

    Code spans are found in the whole text, not in the window: a ``floor``
    inside a span (the previous citation was a file name written as code,
    "``X.hs`` below") would otherwise pair the span's closing backticks with
    the next opening ones and hide every boundary after it.
    """
    for m in _BACKTICK_RE.finditer(text, 0, start):
        if m.start() < floor < m.end():
            floor = m.end()
            break
        if m.start() >= floor:
            break
    window = text[floor:start]
    # Ignore boundaries inside double-backtick code spans.
    masked = _BACKTICK_RE.sub(lambda m: "x" * len(m.group(0)), window)
    ends = [m.end() for m in _SENTENCE_END_RE.finditer(masked)]
    return window[ends[-1] :] if ends else window


@dataclass
class _FileContext:
    """Per-Python-file resolution context: files the file names, earliest first."""

    paths: list[str] = field(default_factory=list)
    # name -> ("file", vendored file) | ("dir", vendored directory) | ("unvendored", None)
    aliases: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    unvendored: list[str] = field(default_factory=list)  # module names not in vendor/

    def add(self, path: str) -> None:
        if path not in self.paths:
            self.paths.append(path)


_TEST_PATH_RE = re.compile(r"/(?:test|tests|testlib|bench|test-lib)/|/Test/")


def _prefer(
    hits: list[str], pools: Iterable[list[str]], package_of: Callable[[str], str]
) -> tuple[list[str], bool]:
    """Narrow several suffix matches with the files the docstring names.

    ``pools`` are tried in order (mentions before the citation in the same
    docstring, nearest first; then the rest of that docstring; then the whole
    Python file in document order). A file named in a pool wins; failing that,
    the files in the package (directory of the ``.cabal`` file) of the first
    named file that shares one. Library sources beat test sources. The flag
    says whether a named file decided it.
    """
    if len(hits) <= 1:
        return hits, False
    pools = [list(p) for p in pools]
    for pool in pools:
        for p in pool:
            if p in hits:
                return [p], True
    lib = [h for h in hits if not _TEST_PATH_RE.search(h)]
    hits = lib or hits
    for pool in pools:
        for p in pool:
            same = [h for h in hits if package_of(h) == package_of(p)]
            if same:
                return same, False
    return hits, False


def _declared_in(
    decls: Declarations, a: int, b: int, syms: Iterable[str], *, python_name: bool = False
) -> str | None:
    """The first of ``syms`` whose declaration (:class:`Declarations`) is on lines ``a..b``."""
    for s in syms:
        if any(a <= x <= b for x in decls.lines_of(s, python_name=python_name)):
            return s
    return None


def _where_declared(decls: Declarations, syms: Iterable[str], *, python_name: bool = False) -> str:
    """``X at 12, 40; Y nowhere in the file``: a hint for a failing citation."""
    parts = []
    for s in syms:
        lines = decls.lines_of(s, python_name=python_name)
        shown = ", ".join(map(str, lines[:4])) + (", ..." if len(lines) > 4 else "")
        parts.append(f"{s} at {shown}" if lines else f"{s} nowhere in the file")
    return "; ".join(parts)


class _Auditor:
    def __init__(self, index: VendorIndex) -> None:
        self.index = index

    def _module(self, name: str) -> tuple[str, list[str]]:
        name = re.sub(r"^O\.C\.", "Ouroboros.Consensus.", name)
        return name, self.index.module_files(name)

    def _mentions(self, text: str) -> list[tuple[int, str]]:
        """Files a text names unambiguously (full paths, unique partial paths, modules)."""
        out: list[tuple[int, str]] = []
        for m in _FILE_RE.finditer(text):
            f = m.group("file")
            if "/" in f:
                hits = self.index.match(f)
                if len(hits) == 1:
                    out.append((m.start(), hits[0]))
        for m in _DOTTED_RE.finditer(text):
            _, hits = self._module(m.group("name"))
            if hits:
                out.append((m.start(), hits[0]))
            else:
                mod = m.group("name").rpartition(".")[0]
                _, hits = self._module(mod) if mod else ("", [])
                if hits:
                    out.append((m.start(), hits[0]))
        out.sort()
        return out

    def _collect_context(self, blocks: list[DocBlock]) -> _FileContext:
        ctx = _FileContext()
        for b in blocks:
            text = _join_wrapped(b.text)[0]
            for m in _ALIAS_DEF_RE.finditer(text):
                target = self._alias_target(m.group("def"))
                if target:
                    ctx.aliases.setdefault(m.group("alias"), target)
            for m in _SHORT_DEF_RE.finditer(text):
                hits = self.index.match(m.group("path"))
                if len(hits) == 1:
                    ctx.aliases.setdefault(m.group("a1") or m.group("a2"), ("file", hits[0]))
            for m in _NAMED_AS_RE.finditer(text):
                target = self._alias_target(m.group("path"))
                if target and m.group("path").rsplit("/", 1)[-1] != m.group("a"):
                    ctx.aliases.setdefault(m.group("a"), target)
            for _, p in self._mentions(text):
                ctx.add(p)
            for m in _DOTTED_RE.finditer(b.text):
                if "." not in m.group("name"):
                    continue
                c = self._dotted(Path(), 0, m.group("name"))
                if c.unvendored and c.text not in ctx.unvendored:
                    ctx.unvendored.append(c.text)
        return ctx

    def _alias_target(self, definition: str) -> tuple[str, str | None] | None:
        m = _PATH_RE.match(definition.strip())
        if not m:
            return ("unvendored", None) if _PACKAGE_VERSION_RE.match(definition.strip()) else None
        p = (m.group("p") or m.group("q")).rstrip(".")
        if p.endswith(".hs"):
            hits = self.index.match(p)
            return ("file", hits[0]) if len(hits) == 1 else ("unvendored", None)
        if p.startswith("vendor/") and (self.index.root / p).is_dir():
            return ("dir", p)
        return ("unvendored", None)

    def audit(self, path: Path) -> list[Citation]:
        source = path.read_text()
        blocks = doc_blocks(source)
        tree = ast.parse(source)
        api = [
            n.value.value
            for n in tree.body
            if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "__haskell_api__" for t in n.targets)
            and isinstance(n.value, ast.Constant)
        ]
        ctx = self._collect_context(blocks)
        out: list[Citation] = []
        for name in api:
            c = self._dotted(path, _marker_line(source), name, marker=True)
            if c.unvendored:
                ctx.unvendored.insert(0, name)
            out.append(c)
        for b in blocks:
            out.extend(self._block(path, b, ctx))
        return out

    def _dotted(self, path: Path, line: int, raw: str, *, marker: bool = False) -> Citation:
        name, hits = self._module(raw)
        if hits:
            return Citation(path, line, "module", raw, target=hits[0])
        if marker and not any(name == r or name.startswith(r + ".") for r in MODULE_ROOTS):
            return Citation(path, line, "module", raw, unvendored=True)
        mod, _, sym = name.rpartition(".")
        if mod:
            mhits = self.index.module_files(mod)
            if mhits:
                problem = (
                    None
                    if self._defines(mhits, sym)
                    else f"{sym} not found in {mod} or the modules it imports"
                )
                return Citation(
                    path, line, "function", raw, target=mhits[0], symbols=(sym,), problem=problem
                )
        if not self.index.namespace_vendored(name):
            return Citation(path, line, "module", raw, unvendored=True)
        return Citation(path, line, "module", raw, problem="no such module at the pins")

    def _absent(self, path: Path, line: int, raw: str) -> Citation:
        """A module the text says does not exist: check that it does not."""
        name, hits = self._module(raw)
        problem = f"said to be absent, but {hits[0]} exists" if hits else None
        return Citation(path, line, "absent", raw, problem=problem)

    def _unvendored_file(self, f: str, ctx: _FileContext) -> bool:
        """``f`` belongs to a module the Python file names that is not vendored.

        Either way round: ``Types.hs`` of ``System.FS.API.Types``, or
        ``fs-api/src/System/FS/API/Types.hs``; and a file no vendored path ends
        with whose directories are that module's (``API/Lazy.hs`` beside
        ``System.FS.API``).
        """
        tail = "/" + f.lstrip("/")
        if not self.index.match(f):
            # A library outside vendor/ altogether (base's Data/Fixed.hs).
            mod = ".".join(p for p in tail.removesuffix(".hs").split("/") if p[:1].isupper())
            rooted = any(mod == r or mod.startswith(r + ".") for r in MODULE_ROOTS)
            if mod.count(".") >= 1 and not rooted and not self.index.namespace_vendored(mod):
                return True
        for m in ctx.unvendored:
            mod = "/" + m.replace(".", "/") + ".hs"
            if mod.endswith(tail) or tail.endswith(mod):
                return True
            if tail.count("/") == 1 and m.rsplit(".", 1)[-1] + ".hs" == tail[1:]:
                return True
            dirs = tail.strip("/").split("/")[:-1]
            if dirs and not self.index.match(f) and dirs[0] in m.split("."):
                return True
        return False

    def _defines(self, files: list[str], sym: str) -> bool:
        """``sym`` is declared in one of ``files`` or a vendored module they import."""
        for f in files:
            if self.index.declarations(f).lines_of(sym):
                return True
        # One level of re-export: the modules the file imports.
        for f in files:
            for imp in _HS_IMPORT_RE.findall("\n".join(self.index.lines(f))):
                for g in self.index.module_files(imp):
                    if self.index.declarations(g).lines_of(sym):
                        return True
        return False

    def _block(self, path: Path, b: DocBlock, ctx: _FileContext) -> Iterator[Citation]:
        text, joins = _join_wrapped(b.text)
        mentions = self._mentions(text)
        block_syms = tuple(dict.fromkeys(_candidates(text)))
        outside = [  # definitions of names for sources outside vendor/
            m.span()
            for m in _ALIAS_DEF_RE.finditer(text)
            if self._alias_target(m.group("def")) == ("unvendored", None)
        ]
        events: list[tuple[int, int, str, re.Match[str]]] = []
        for m in _FILE_RE.finditer(text):
            if any(s <= m.start() < e for s, e in outside):
                events.append((m.start(), m.end(), "outside", m))
                continue
            events.append((m.start(), m.end(), "file", m))
        for alias in ctx.aliases:
            if alias.endswith(".hs"):
                continue  # used as a file name, found by _FILE_RE
            pat = rf"(?<![\w`/.-]){re.escape(alias)}\s*:\s*(?P<lines>{_RANGES})"
            for m in re.finditer(pat, text):
                events.append((m.start(), m.end(), "alias", m))
        file_spans = [(s, e) for s, e, _, _ in events]
        for m in _DOTTED_RE.finditer(text):
            if "." not in m.group("name") or any(s <= m.start() < e for s, e in file_spans):
                continue
            if text[m.end() : m.end() + 2] in (".{", ".*", ".<"):
                # a namespace (``Cardano.Ledger.{Shelley,Conway}``, ``Cardano.Ledger.<Era>.Era``)
                continue
            events.append((m.start(), m.end(), "dotted", m))
        events.sort(key=lambda e: e[0])
        prev_end = 0
        prev_syms: tuple[str, ...] = ()
        for start, end, kind, m in events:
            line = b.line + text.count("\n", 0, start) + bisect.bisect_right(joins, start)
            if kind == "dotted":
                if _ABSENT_BEFORE_RE.search(text[max(0, start - 8) : start]):
                    yield self._absent(path, line, m.group("name"))
                else:
                    yield self._dotted(path, line, m.group("name"))
                continue
            shown = m.group(0)
            if kind == "outside":
                yield Citation(path, line, "file", shown, unvendored=True)
                continue
            f = shown.split(":")[0].strip() if kind == "alias" else m.group("file")
            head, _, rest = f.partition("/")
            alias = ctx.aliases.get(f) or (ctx.aliases.get(head) if rest else None)
            if alias and alias[0] == "dir" and alias[1] and f != head:
                f = f"{alias[1]}/{rest}"
                alias = None
            if alias and alias[0] == "unvendored":
                yield Citation(path, line, "file", shown, unvendored=True)
                prev_end = end
                continue
            if alias:
                hits = [alias[1]] if alias[1] else []
            else:
                before = [p for pos, p in reversed(mentions) if pos < start]
                after = [p for pos, p in mentions if pos > start]
                hits, named = _prefer(
                    self.index.match(f), [before, after, ctx.paths], self.index.package_of
                )
                if not named and not f.startswith("vendor/") and self._unvendored_file(f, ctx):
                    yield Citation(path, line, "file", shown, unvendored=True)
                    prev_end = end
                    continue
            sentence = _sentence_before(text, start, prev_end)
            syms = tuple(dict.fromkeys(_candidates(sentence))) or prev_syms
            prev_end, prev_syms = end, syms
            yield self._file(
                path, line, shown, f, hits, m.group("lines"), syms, block_syms, b.owner
            )

    def _file(
        self,
        path: Path,
        line: int,
        shown: str,
        f: str,
        hits: list[str],
        spec: str | None,
        syms: tuple[str, ...],
        block_syms: tuple[str, ...],
        owner: str | None = None,
    ) -> Citation:
        if not hits:
            return Citation(path, line, "file", shown, problem=f"no file {f} at the pins")
        if not spec:
            if len(hits) > 1:
                return Citation(
                    path,
                    line,
                    "file",
                    shown,
                    problem=f"ambiguous: {len(hits)} files match ({', '.join(hits[:3])})",
                )
            return Citation(path, line, "file", shown, target=hits[0])
        ranges = _parse_ranges(spec)
        levels: list[tuple[str, tuple[str, ...], bool]] = [
            ("sentence", syms, False),
            ("docstring", block_syms, False),
        ]
        if owner:
            levels.append(("docstring", (owner,), True))
        problems: list[str] = []
        for target in hits:
            n = len(self.index.lines(target))
            bad = [(a, c) for a, c in ranges if a < 1 or c < a or c > n]
            if bad:
                problems.append(f"range {bad[0][0]}-{bad[0][1]} outside {target} ({n} lines)")
                continue
            decls = self.index.declarations(target)
            # Every range must hold the head of a symbol the text names. When
            # the sentence (or the previous citation) names a symbol this file
            # declares, that is the cited definition: only its head counts, so
            # a range off it cannot pass on another name of the docstring.
            tiers = levels[:1] if decls.declares_any(syms) else levels
            found: list[tuple[str, str]] = []
            for a, c in ranges:
                hit = next(
                    (
                        (level, h)
                        for level, cands, py in tiers
                        if cands and (h := _declared_in(decls, a, c, cands, python_name=py))
                    ),
                    None,
                )
                if hit is None:
                    break
                found.append(hit)
            else:
                level = "docstring" if any(lv == "docstring" for lv, _ in found) else "sentence"
                return Citation(
                    path, line, "file", shown, target=target, symbols=(found[0][1],), level=level
                )
            a, c = ranges[len(found)]
            named = (syms or block_syms)[:6]
            where = _where_declared(decls, named)
            if owner and not syms and owner not in named:
                where = "; ".join(
                    x for x in (where, _where_declared(decls, (owner,), python_name=True)) if x
                )
            span = f"{a}-{c}" if a != c else f"{a}"
            problems.append(
                f"lines {span} of {target} declare none of "
                f"{', '.join(named) or owner or 'no symbol'}"
                + (f" (declared: {where})" if where else "")
            )
        if len(hits) > 3:
            return Citation(
                path,
                line,
                "file",
                shown,
                symbols=syms,
                problem=f"ambiguous: {len(hits)} files match {f} and none declares "
                + (", ".join((syms or block_syms)[:6]) or owner or "a symbol"),
            )
        return Citation(
            path, line, "file", shown, target=hits[0], symbols=syms, problem="; ".join(problems)
        )


def _marker_line(source: str) -> int:
    for i, line in enumerate(source.splitlines(), 1):
        if line.startswith("__haskell_api__"):
            return i
    return 1


def audit_files(files: Iterable[Path], index: VendorIndex) -> Audit:
    """Audit every citation in ``files``."""
    auditor = _Auditor(index)
    audit = Audit()
    for f in files:
        audit.citations.extend(auditor.audit(f))
    return audit


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m vibe.tools.conformance.citations")
    ap.add_argument("--root", type=Path, default=Path.cwd(), help="repository root")
    ap.add_argument("-v", "--verbose", action="store_true", help="list every citation")
    ap.add_argument("files", nargs="+", type=Path)
    args = ap.parse_args(argv)
    root = args.root.resolve()
    try:
        index = VendorIndex(root)
    except PinError as e:
        print(f"citations: {e}", file=sys.stderr)
        return 2
    files = [f if f.is_absolute() else root / f for f in args.files]
    expanded = [g for f in files for g in (sorted(f.rglob("*.py")) if f.is_dir() else [f])]
    audit = audit_files(expanded, index)
    shown = audit.citations if args.verbose else [*audit.failures, *audit.unvendored]
    for c in shown:
        print(c.render(root))
    print(
        f"{len(audit.checked)} citations checked, {len(audit.failures)} failed, "
        f"{len(audit.unvendored)} unvendored"
    )
    return 1 if audit.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
