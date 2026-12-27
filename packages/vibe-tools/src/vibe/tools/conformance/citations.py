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
    Every range must lie inside the file, and the cited lines must name the
    symbol the citation is about: an identifier written in double backticks
    (or the last part of a dotted Haskell name) in the same sentence before the
    citation, else the one the previous citation in the same docstring used,
    else the documented Python object's own name in Haskell spelling.

Module citation
    A dotted name under a vendored root (``Cardano.``, ``Ouroboros.``,
    ``PlutusCore.``, ``Network.Mux``, ``Control.State.Transition``, ...),
    with ``O.C.`` read as ``Ouroboros.Consensus.``, must be a ``.hs`` module in
    the vendored tree.

Function citation
    A dotted name whose last part is not a module (``Cardano.Ledger.Shelley.LedgerState.Types.UTxOState``)
    must name a symbol of that module: the identifier occurs in the module's
    file, or in a vendored module it imports (a re-export).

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
    "Names the symbol" means the symbol's identifier occurs in the cited lines
    (an equal token, or a token containing it when it has six or more
    characters). A range that drifted onto other lines that use the same name
    (an instance, a call, ``encodeListLen`` for ``encodeList``) still passes;
    the audit does not check that the range holds the symbol's definition.
    Until it does (``docs/development/milestones.md``, S0/S4 held-off rows),
    a module's flip also lists by hand the citations whose symbol is defined
    outside the range, or whose range starts on a blank line.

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
    "PinError",
    "VendorIndex",
    "audit_files",
    "doc_blocks",
    "haskell_spellings",
    "main",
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
    """Text from the last sentence boundary (or ``floor``) up to ``start``."""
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


def _matches(found: set[str], raw: str, syms: Iterable[str]) -> str | None:
    """A symbol is named by a token equal to it, or containing it (6+ characters).

    An operator (``(⭒)``) is named when the cited text contains it.
    """
    for s in syms:
        if s.startswith("("):
            if s[1:-1] in raw:
                return s
            continue
        if s.startswith("="):  # the documented string constant, as written
            if s[1:] in raw:
                return s
            continue
        n = _norm(s)
        if n in found:
            return s
        if len(n) >= 6 and any(n in t for t in found):
            return s
    return None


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
        want = _norm(sym)
        for f in files:
            if want in self.index.tokens(f):
                return True
        # One level of re-export: the modules the file imports.
        for f in files:
            for imp in _HS_IMPORT_RE.findall("\n".join(self.index.lines(f))):
                for g in self.index.module_files(imp):
                    if want in self.index.tokens(g):
                        return True
        return False

    def _block(self, path: Path, b: DocBlock, ctx: _FileContext) -> Iterator[Citation]:
        text, joins = _join_wrapped(b.text)
        mentions = self._mentions(text)
        block_syms = tuple(dict.fromkeys(_candidates(text)))
        if b.owner:
            block_syms += (b.owner,)
        if b.literal and len(b.literal) >= 4:
            block_syms += ("=" + b.literal,)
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
            yield self._file(path, line, shown, f, hits, m.group("lines"), syms, block_syms)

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
        problems: list[str] = []
        for target in hits:
            n = len(self.index.lines(target))
            bad = [(a, c) for a, c in ranges if a < 1 or c < a or c > n]
            if bad:
                problems.append(f"range {bad[0][0]}-{bad[0][1]} outside {target} ({n} lines)")
                continue
            found = self.index.tokens(target, ranges)
            raw = self.index.text(target, ranges)
            for level, cands in (("sentence", syms), ("docstring", block_syms)):
                hit = _matches(found, raw, cands) if cands else None
                if hit:
                    return Citation(
                        path, line, "file", shown, target=target, symbols=(hit,), level=level
                    )
            named = ", ".join((syms or block_syms)[:6]) or "no symbol"
            problems.append(f"lines {spec} of {target} name none of {named}")
        if len(hits) > 3:
            return Citation(
                path,
                line,
                "file",
                shown,
                symbols=syms,
                problem=f"ambiguous: {len(hits)} files match {f} and none names "
                + (", ".join((syms or block_syms)[:6]) or "a symbol"),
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
