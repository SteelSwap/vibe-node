"""The textual UPLC syntax: a parser and a pretty-printer. **Test support only.**

The node never parses text: scripts arrive flat-encoded. This module exists so
the plutus-conformance corpus (``.uplc`` inputs and ``.uplc.expected``
outputs) can be compared with flat-decoded programs up to alpha-equivalence,
and so tests can write programs readably.

Haskell (plutus-core 1.71.0.0, under ``vendor/plutus/plutus-core/``):

* ``UntypedPlutusCore.Parser`` (``untyped-plutus-core/src/UntypedPlutusCore/Parser.hs``:
  ``term`` :103-140, ``program`` :143-151, ``constrTerm`` with its Word64 bound
  :78-89, the version gates on ``constr``/``case`` :81, :93);
* ``PlutusCore.Parser.ParserCommon`` (whitespace with ``--`` and nested
  ``{- -}`` comments, ``name`` with its ``-<unique>`` suffix and the
  text-to-unique map :207-247, ``version`` :197-204);
* ``PlutusCore.Parser.Type.defaultUni`` (:138-158) and
  ``PlutusCore.Parser.Builtin`` (constants: signed integers, ``#hex``
  byte strings, Haskell string literals, ``()``, ``True``/``False``, lists,
  arrays, pairs, ``Data`` (``Constr``/``Map``/``List``/``I``/``B``), canonical
  ``Value`` literals, ``0x`` BLS12-381 points);
* ``PlutusCore.Name.Unique`` (identifier characters :75-87).

The parser goes straight to de Bruijn form, as ``deBruijnTerm`` does after a
Haskell parse (variables are resolved by unique, innermost binder first); a
free variable raises :class:`~vibe.cardano.plutus.core.term.FreeVariableError`,
which the conformance runner also reports as a decode error.

Known simplifications (none affects a corpus program that has a flat sibling):
BLS12-381 point literals are kept as unvalidated compressed bytes
(:class:`BlsPointLiteral`; module 5.5b owns the curve checks), and parse error
messages are not Haskell's. The parser recurses on syntactic nesting, which
is fine for hand-written test inputs but not for attacker-controlled depth.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.plutus.core.data import B, Constr, Data, I, List, Map
from vibe.cardano.plutus.core.default_fun import builtin_by_name
from vibe.cardano.plutus.core.term import (
    PLC_VERSION_110,
    Apply,
    Builtin,
    Case,
    Constant,
    Delay,
    Error,
    Force,
    FreeVariableError,
    LamAbs,
    Program,
    Term,
    Var,
    Version,
)
from vibe.cardano.plutus.core.term import (
    Constr as ConstrTerm,
)
from vibe.cardano.plutus.core.universe import (
    DefaultUni,
    Uni,
    UniApply,
    atom_by_name,
    kind_arity,
    pretty_uni,
)
from vibe.cardano.plutus.core.value import (
    Value,
    ValueBuildError,
    build_value_with,
    is_key,
    is_quantity,
)

__all__ = [
    "BlsPointLiteral",
    "ParseError",
    "parse_program",
    "pretty_program",
    "pretty_term",
]

_WORD64_MAX = 2**64 - 1


class ParseError(ValueError):
    """The text is not a well-formed UPLC program (``ParserErrorBundle``)."""


@dataclass(frozen=True, slots=True)
class BlsPointLiteral:
    """A ``0x…`` BLS12-381 point literal, kept as its unvalidated compressed bytes.

    Haskell uncompresses (and validates) it while parsing
    (``conBLS12_381_G1_Element``/``G2``, Parser/Builtin.hs:118-131); that
    needs the curve code of module 5.5b.
    """

    uni: DefaultUni
    compressed: bytes


# --- the parser ------------------------------------------------------------------------


def parse_program(text: str) -> Program:
    """Parse a textual UPLC program into de Bruijn form (``parseProgram`` then ``deBruijnTerm``).

    Raises :class:`ParseError` or :class:`FreeVariableError`.
    """
    return _Parser(text).program()


def _is_ident_start(c: str) -> bool:
    """``isIdentifierStartingChar``: an ASCII letter or ``_``."""
    return (c.isascii() and c.isalpha()) or c == "_"


def _is_ident_char(c: str) -> bool:
    """``isIdentifierChar``: an identifier start, a digit, or ``'``."""
    return _is_ident_start(c) or (c.isascii() and c.isdigit()) or c == "'"


def _is_quoted_ident_char(c: str) -> bool:
    """``isQuotedIdentifierChar``: printable ASCII other than a backquote, space excluded."""
    return c.isascii() and c.isprintable() and not c.isspace() and c != "`"


class _Parser:
    """A recursive-descent port of the megaparsec grammar."""

    def __init__(self, text: str) -> None:
        self.s = text
        self.i = 0
        self.version: Version | None = None
        # ParserState: unsuffixed name text -> unique (uniqueForName).
        self.uniques: dict[str, int] = {}
        self.next_unique = 0  # Quote's freshUnique starts at 0
        # Uniques of the enclosing binders, outermost first.
        self.scope: list[int] = []

    # -- lexical helpers --

    def fail(self, msg: str) -> ParseError:
        return ParseError(f"offset {self.i}: {msg}")

    def ws(self) -> None:
        """``whitespace``: spaces, ``--`` line comments, nested ``{- -}`` block comments."""
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c.isspace():
                self.i += 1
            elif s.startswith("--", self.i):
                nl = s.find("\n", self.i)
                self.i = len(s) if nl < 0 else nl + 1
            elif s.startswith("{-", self.i):
                depth = 0
                while True:
                    if self.i >= len(s):
                        raise self.fail("unterminated block comment")
                    if s.startswith("{-", self.i):
                        depth += 1
                        self.i += 2
                    elif s.startswith("-}", self.i):
                        depth -= 1
                        self.i += 2
                        if depth == 0:
                            break
                    else:
                        self.i += 1
            else:
                return

    def peek(self) -> str:
        return self.s[self.i] if self.i < len(self.s) else ""

    def symbol(self, tok: str) -> bool:
        """``symbol tok``: match ``tok`` then whitespace; consume nothing on a mismatch."""
        if self.s.startswith(tok, self.i):
            self.i += len(tok)
            self.ws()
            return True
        return False

    def expect(self, tok: str) -> None:
        if not self.symbol(tok):
            raise self.fail(f"expected {tok!r}")

    def char(self, c: str) -> None:
        """``char c`` (no trailing whitespace)."""
        if self.peek() != c:
            raise self.fail(f"expected {c!r}")
        self.i += 1

    def decimal(self) -> int:
        """``Lex.decimal`` (no trailing whitespace)."""
        start = self.i
        while self.i < len(self.s) and self.s[self.i] in "0123456789":
            self.i += 1
        if start == self.i:
            raise self.fail("expected a decimal number")
        return _int_from_decimal(self.s[start : self.i])

    # -- programs and terms --

    def program(self) -> Program:
        self.ws()
        self.expect("(")
        self.expect("program")
        major = self.decimal()
        self.char(".")
        minor = self.decimal()
        self.char(".")
        patch = self.decimal()
        self.ws()
        self.version = Version(major, minor, patch)
        term = self.term()
        self.char(")")
        self.ws()
        if self.i != len(self.s):
            raise self.fail("trailing input after the program")
        return Program(self.version, term)

    def term(self) -> Term:
        self.ws()
        if self.symbol("["):
            fun = self.term()
            args = [self.term()]
            while self.peek() != "]":
                args.append(self.term())
            self.char("]")
            self.ws()
            for a in args:  # mkIterApp
                fun = Apply(fun, a)
            return fun
        if self.symbol("("):
            t = self.keyword_term()
            self.char(")")
            self.ws()
            return t
        return self.var()

    def keyword_term(self) -> Term:
        if self.symbol("builtin"):
            start = self.i
            while self.i < len(self.s) and _is_ident_char(self.s[self.i]):
                self.i += 1
            name = self.s[start : self.i]
            fun = builtin_by_name(name)
            if fun is None:
                raise self.fail(f"unknown builtin function {name!r}")
            self.ws()
            return Builtin(fun)
        if self.symbol("lam"):
            unique = self.name()
            self.ws()
            self.scope.append(unique)
            try:
                body = self.term()
            finally:
                self.scope.pop()
            return LamAbs(body)
        if self.symbol("constr"):
            if self.version is not None and self.version < PLC_VERSION_110:
                raise self.fail("'constr' is not allowed before version 1.1.0")
            tag = self.decimal()
            if tag > _WORD64_MAX:
                raise self.fail("constr tag too large: must be a legal Word64 value")
            self.ws()
            fields = []
            while self.peek() != ")":
                fields.append(self.term())
            return ConstrTerm(tag, tuple(fields))
        if self.symbol("con"):
            uni = self.uni()
            if kind_arity(uni) != 0:
                raise self.fail("a constant's type must have kind *")
            return Constant(uni, self.constant_of(uni, parens=True))
        if self.symbol("delay"):
            return Delay(self.term())
        if self.symbol("force"):
            return Force(self.term())
        if self.symbol("error"):
            return Error()
        if self.symbol("case"):
            scrutinee = self.term()
            branches = []
            while self.peek() != ")":
                branches.append(self.term())
            if self.version is not None and self.version < PLC_VERSION_110:
                raise self.fail("'case' is not allowed before version 1.1.0")
            return Case(scrutinee, tuple(branches))
        raise self.fail("expected a term keyword")

    def name(self) -> int:
        """``name``: an identifier with an optional ``-<unique>`` suffix; returns its unique."""
        s = self.s
        start = self.i
        if self.peek() == "`":
            self.i += 1
            q = self.i
            while self.i < len(s) and _is_quoted_ident_char(s[self.i]):
                self.i += 1
            if q == self.i:
                raise self.fail("empty quoted name")
            text = s[q : self.i]
            self.char("`")
        elif self.peek() and _is_ident_start(self.peek()):
            while self.i < len(s) and _is_ident_char(s[self.i]):
                self.i += 1
            text = s[start : self.i]
        else:
            raise self.fail("expected a name")
        if self.peek() == "-" and self.i + 1 < len(s) and s[self.i + 1].isdigit():
            self.i += 1
            return self.decimal()
        unique = self.uniques.get(text)
        if unique is None:
            unique = self.next_unique
            self.next_unique += 1
            self.uniques[text] = unique
        return unique

    def var(self) -> Term:
        unique = self.name()
        self.ws()
        for pos in range(len(self.scope) - 1, -1, -1):
            if self.scope[pos] == unique:
                return Var(len(self.scope) - pos)
        raise FreeVariableError(0)

    # -- types and constants --

    def uni(self) -> Uni:
        """``defaultUni``: an atom name or a parenthesised, kind-checked application."""
        if self.symbol("("):
            head = self.uni()
            args: list[Uni] = []
            while self.peek() != ")":
                args.append(self.uni())
            self.char(")")
            self.ws()
            for a in args:  # tryUniApply
                if kind_arity(head) < 1 or kind_arity(a) != 0:
                    raise self.fail("kind mismatch in a type application")
                head = UniApply(head, a)
            return head
        start = self.i
        while self.i < len(self.s) and (_is_ident_char(self.s[self.i])):
            self.i += 1
        atom = atom_by_name(self.s[start : self.i])
        if atom is None:
            raise self.fail(f"unknown type {self.s[start : self.i]!r}")
        self.ws()
        return atom

    def constant_of(self, uni: Uni, *, parens: bool) -> object:
        """``constantOf expectParens uni`` (Parser/Builtin.hs:135-155)."""
        if isinstance(uni, UniApply):
            fun = uni.fun
            if isinstance(fun, UniApply):  # (pair a b)
                self.expect("(")
                a = self.constant_of(fun.arg, parens=False)
                self.expect(",")
                b = self.constant_of(uni.arg, parens=False)
                self.char(")")
                self.ws()
                return (a, b)
            return self.list_of(lambda: self.constant_of(uni.arg, parens=False))
        if uni is DefaultUni.Integer:
            return self.integer()
        if uni is DefaultUni.ByteString:
            return self.hex_bytes("#")
        if uni is DefaultUni.String:
            return self.string()
        if uni is DefaultUni.Unit:
            self.expect("(")
            self.expect(")")
            return ()
        if uni is DefaultUni.Bool:
            if self.symbol("True"):
                return True
            if self.symbol("False"):
                return False
            raise self.fail("expected True or False")
        if uni is DefaultUni.Data:
            if parens:
                self.expect("(")
                d = self.data()
                self.char(")")
                self.ws()
                return d
            return self.data()
        if uni is DefaultUni.Value:
            return self.value()
        if uni in (DefaultUni.BLS12_381_G1_Element, DefaultUni.BLS12_381_G2_Element):
            return BlsPointLiteral(uni, self.hex_bytes("0x"))
        raise self.fail("Constants of type bls12_381_mlresult are not supported")

    def list_of(self, item) -> list | tuple:
        """``conList``: ``[ item, item, ... ]`` (``sepBy`` on ``,``)."""
        self.expect("[")
        items = []
        if self.peek() != "]":
            items.append(item())
            while self.symbol(","):
                items.append(item())
        self.char("]")
        self.ws()
        return tuple(items)

    def integer(self) -> int:
        """``conInteger = Lex.signed whitespace (lexeme Lex.decimal)``."""
        sign = 1
        c = self.peek()
        if c and c in "+-":
            sign = -1 if c == "-" else 1
            self.i += 1
            self.ws()
        n = self.decimal()
        self.ws()
        return sign * n

    def hex_bytes(self, prefix: str) -> bytes:
        """``conBS`` (``#``) and ``con0xBS`` (``0x``): pairs of hex digits."""
        if not self.s.startswith(prefix, self.i):
            raise self.fail(f"expected {prefix!r}")
        self.i += len(prefix)
        start = self.i
        while self.i < len(self.s) and self.s[self.i] in "0123456789abcdefABCDEF":
            self.i += 1
        digits = self.s[start : self.i]
        if len(digits) % 2:
            raise self.fail("odd number of hex digits")
        self.ws()
        return bytes.fromhex(digits)

    def string(self) -> str:
        """``conText``: ``"`` Haskell character literals ``"``; surrogates become U+FFFD (``T.pack``)."""
        self.char('"')
        out: list[str] = []
        while True:
            if self.i >= len(self.s):
                raise self.fail("unterminated string")
            c = self.s[self.i]
            if c == '"':
                self.i += 1
                break
            if c == "\\":
                out.append(self.escape())
            else:
                out.append(c)
                self.i += 1
        self.ws()
        return "".join("\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in out)

    def escape(self) -> str:
        """One escape sequence of ``readLitChar`` (GHC ``Text.Read.Lex.lexChar``)."""
        s = self.s
        self.i += 1  # the backslash
        if self.i >= len(s):
            raise self.fail("bad escape")
        c = s[self.i]
        if c in _SIMPLE_ESCAPES:
            self.i += 1
            return _SIMPLE_ESCAPES[c]
        if c.isdigit():
            return self._numeric_escape(10, "0123456789")
        if c == "x":
            self.i += 1
            return self._numeric_escape(16, "0123456789abcdefABCDEF")
        if c == "o":
            self.i += 1
            return self._numeric_escape(8, "01234567")
        if c == "^" and self.i + 1 < len(s) and "@" <= s[self.i + 1] <= "_":
            self.i += 2
            return chr(ord(s[self.i - 1]) - ord("@"))
        for name, code in _ASCII_ESCAPES:  # longest names first (SOH before SO)
            if s.startswith(name, self.i):
                self.i += len(name)
                return chr(code)
        raise self.fail("bad escape")

    def _numeric_escape(self, base: int, digits: str) -> str:
        start = self.i
        while self.i < len(self.s) and self.s[self.i] in digits:
            self.i += 1
        if start == self.i:
            raise self.fail("bad numeric escape")
        n = int(self.s[start : self.i], base)
        if n > 0x10FFFF:
            raise self.fail("numeric escape out of range")
        return chr(n)

    def data(self) -> Data:
        """``conDataNoParens``: ``Constr n [..]``, ``Map [(k, v)]``, ``List [..]``, ``I n``, ``B #..``."""
        if self.symbol("Constr"):
            tag = self.integer()
            return Constr(tag, self.list_of(self.data))  # type: ignore[arg-type]
        if self.symbol("Map"):
            return Map(self.list_of(self._data_pair))  # type: ignore[arg-type]
        if self.symbol("List"):
            return List(self.list_of(self.data))  # type: ignore[arg-type]
        if self.symbol("I"):
            return I(self.integer())
        if self.symbol("B"):
            return B(self.hex_bytes("#"))
        raise self.fail("expected a Data constructor")

    def _data_pair(self) -> tuple[Data, Data]:
        self.expect("(")
        k = self.data()
        self.expect(",")
        v = self.data()
        self.char(")")
        self.ws()
        return (k, v)

    def value(self) -> Value:
        """``conValue`` (Parser/Builtin.hs:158-220): a canonical ``Value`` literal."""

        def inner_entry() -> tuple[bytes, int]:
            self.expect("(")
            token = self.hex_bytes("#")
            if not is_key(token):
                raise self.fail("Token ID too long")
            self.expect(",")
            q = self.integer()
            self.char(")")
            self.ws()
            if q == 0:
                raise self.fail("Token quantities of zero are not allowed")
            if not is_quantity(q):
                raise self.fail("Quantity out of bounds")
            return token, q

        def outer_entry() -> tuple[bytes, list[tuple[bytes, int]]]:
            self.expect("(")
            currency = self.hex_bytes("#")
            if not is_key(currency):
                raise self.fail("Currency ID too long")
            self.expect(",")
            tokens = self.list_of(inner_entry)
            self.char(")")
            self.ws()
            if not tokens:
                raise self.fail("Empty token list not allowed")
            return currency, list(tokens)

        outer = self.list_of(outer_entry)
        try:
            return build_value_with("Invalid literal value", list(outer))
        except ValueBuildError as exc:
            raise self.fail(str(exc)) from None


# Python refuses int <-> str conversions above 4300 digits by default
# (sys.int_max_str_digits); Plutus integers are unbounded, so convert in chunks
# instead of changing the process-wide limit.
_CHUNK = 4000
_CHUNK_BASE = 10**_CHUNK


def _int_from_decimal(digits: str) -> int:
    """``int(digits)`` for any number of digits."""
    v = 0
    head = len(digits) % _CHUNK or _CHUNK
    v = int(digits[:head])
    for i in range(head, len(digits), _CHUNK):
        v = v * _CHUNK_BASE + int(digits[i : i + _CHUNK])
    return v


def _int_to_decimal(n: int) -> str:
    """``str(n)`` for any magnitude."""
    if -_CHUNK_BASE < n < _CHUNK_BASE:
        return str(n)
    sign = "-" if n < 0 else ""
    n = abs(n)
    chunks: list[str] = []
    while n >= _CHUNK_BASE:
        n, r = divmod(n, _CHUNK_BASE)
        chunks.append(str(r).zfill(_CHUNK))
    chunks.append(str(n))
    return sign + "".join(reversed(chunks))


_SIMPLE_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    '"': '"',
    "'": "'",
}

_ASCII_NAMES = (
    "NUL SOH STX ETX EOT ENQ ACK BEL BS HT LF VT FF CR SO SI DLE DC1 DC2 DC3 DC4 "
    "NAK SYN ETB CAN EM SUB ESC FS GS RS US SP"
).split()
_ASCII_ESCAPES = sorted(
    [(name, code) for code, name in enumerate(_ASCII_NAMES[:-1])] + [("SP", 32), ("DEL", 127)],
    key=lambda nc: -len(nc[0]),
)


# --- the pretty-printer ------------------------------------------------------------------


def pretty_program(program: Program) -> str:
    """Render a program in the classic textual syntax, naming binders ``i0``, ``i1``, … by depth.

    Diagnostic output; parsing it back gives an alpha-equivalent program.
    """
    return f"(program {program.version} {pretty_term(program.term)})"


def pretty_term(term: Term) -> str:
    """Render a term (iterative, so deep terms print)."""
    out: list[str] = []
    # Entries: a Term with its depth, or a literal string to emit.
    stack: list[object] = [(term, 0)]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            out.append(item)
            continue
        t, depth = item  # type: ignore[misc]
        tt = type(t)
        if tt is Var:
            out.append(f"i{depth - t.index}" if 1 <= t.index <= depth else f"free{t.index}")
        elif tt is LamAbs:
            out.append(f"(lam i{depth} ")
            stack.append(")")
            stack.append((t.body, depth + 1))
        elif tt is Apply:
            out.append("[")
            stack += ["]", (t.arg, depth), " ", (t.fun, depth)]
        elif tt is Delay or tt is Force:
            out.append(f"({'delay' if tt is Delay else 'force'} ")
            stack += [")", (t.term, depth)]
        elif tt is Constant:
            out.append(f"(con {pretty_uni(t.uni)} {_pretty_value(t.uni, t.value, True)})")
        elif tt is Builtin:
            out.append(f"(builtin {t.fun.pretty_name})")
        elif tt is Error:
            out.append("(error)")
        elif tt is ConstrTerm:
            out.append(f"(constr {t.tag}")
            stack.append(")")
            for f in reversed(t.fields):
                stack += [(f, depth), " "]
        elif tt is Case:
            out.append("(case ")
            stack.append(")")
            for b in reversed(t.branches):
                stack += [(b, depth), " "]
            stack.append((t.scrutinee, depth))
    return "".join(out)


def _pretty_value(uni: Uni, value: object, parens: bool) -> str:
    if isinstance(uni, UniApply):
        fun = uni.fun
        if isinstance(fun, UniApply):
            a, b = value  # type: ignore[misc]
            return f"({_pretty_value(fun.arg, a, False)}, {_pretty_value(uni.arg, b, False)})"
        return "[" + ", ".join(_pretty_value(uni.arg, x, False) for x in value) + "]"  # type: ignore[attr-defined]
    if uni is DefaultUni.Integer:
        return _int_to_decimal(value)  # type: ignore[arg-type]
    if uni is DefaultUni.ByteString:
        return "#" + value.hex()  # type: ignore[attr-defined]
    if uni is DefaultUni.String:
        return _show_string(value)  # type: ignore[arg-type]
    if uni is DefaultUni.Unit:
        return "()"
    if uni is DefaultUni.Bool:
        return "True" if value else "False"
    if uni is DefaultUni.Data:
        d = _pretty_data(value)  # type: ignore[arg-type]
        return f"({d})" if parens else d
    if uni is DefaultUni.Value:
        return (
            "["
            + ", ".join(
                f"(#{c.hex()}, [" + ", ".join(f"(#{t.hex()}, {q})" for t, q in toks) + "])"
                for c, toks in value.entries  # type: ignore[attr-defined]
            )
            + "]"
        )
    if isinstance(value, BlsPointLiteral):
        return "0x" + value.compressed.hex()
    return repr(value)


def _pretty_data(d: Data) -> str:
    if isinstance(d, Constr):
        return f"Constr {d.tag} [" + ", ".join(_pretty_data(f) for f in d.fields) + "]"
    if isinstance(d, Map):
        return (
            "Map ["
            + ", ".join(f"({_pretty_data(k)}, {_pretty_data(v)})" for k, v in d.entries)
            + "]"
        )
    if isinstance(d, List):
        return "List [" + ", ".join(_pretty_data(x) for x in d.items) + "]"
    if isinstance(d, I):
        return f"I {_int_to_decimal(d.value)}"
    return f"B #{d.value.hex()}"


def _show_string(s: str) -> str:
    """A Haskell-style string literal that :meth:`_Parser.string` reads back.

    Characters outside printable ASCII become ``\\x`` escapes; a hex digit
    right after such an escape is escaped too, so the escape cannot run on.
    """
    out = ['"']
    after_hex_escape = False
    for ch in s:
        o = ord(ch)
        if ch in '"\\':
            out.append("\\" + ch)
            after_hex_escape = False
        elif 32 <= o < 127 and not (after_hex_escape and ch in _HEX_DIGITS):
            out.append(ch)
            after_hex_escape = False
        else:
            out.append(f"\\x{o:x}")
            after_hex_escape = True
    out.append('"')
    return "".join(out)


_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
