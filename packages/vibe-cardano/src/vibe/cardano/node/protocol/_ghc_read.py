"""GHC's ``readEither :: String -> Either String Natural``, ported from base.

cardano-prelude's canonical-json ``FromJSON m Natural`` (Byron genesis
``blockVersionData`` fields such as ``slotDuration``) is
``parseJSString (readEither . Text.unpack)``
(cardano-prelude 0.2.2.0 ``Cardano.Prelude.Json.Canonical``), so a Natural in
the Byron genesis is whatever GHC's ``Read Natural`` accepts in the string.
The node is built with GHC 9.6.7, which ships base 4.18.3.0; this module ports
that base, cited by module and function:

* ``Text.Read.readEither``: ``readPrec`` then ``lift skipSpaces``; exactly one
  parse that consumes the whole input is ``Right``; none is
  ``"Prelude.read: no parse"``, several ``"Prelude.read: ambiguous parse"``.
* ``GHC.Read``: ``instance Read Natural`` is ``readsPrec`` of ``Integer``
  with the negative results filtered out (so ``"-0"`` is 0, ``"-1"`` fails
  after parsing); ``instance Read Integer`` is ``readNumber convertInt``;
  ``readNumber`` is ``parens`` around one lexeme, or the ``Symbol "-"``
  lexeme then one more; ``convertInt`` takes a ``Number`` whose
  ``numberToInteger`` is ``Just``; ``parens``/``paren'`` take any number of
  ``(``…``)`` around it, with spaces before each token
  (``skipSpacesThenP``).
* ``Text.Read.Lex``: ``lex = skipSpaces >> lexToken``; ``lexNumber`` is
  ``lexHexOct <++ lexDecNumber`` (``0x``/``0X`` hex, ``0o``/``0O`` octal,
  no ``0b``; decimal digits with an optional ``.digits`` fraction and an
  ``e``/``E`` exponent, which ``numberToInteger`` refuses); ``lexSymbol``
  munches ``isSymbolChar`` characters, so ``-`` is the sign only when no
  other symbol character follows it; ``valDig`` digits are ASCII only.
* ``GHC.Unicode.isSpace``: below U+0378, space, ``\\t``..``\\r`` and U+00A0;
  above, general category ``Space``.

ReadP is a list-of-successes parser; every alternative this grammar can take
is kept below, and the lexer is deterministic on the inputs that matter (one
lexeme or none), so the ported results are exactly ReadP's.
"""

from __future__ import annotations

import unicodedata

__all__ = ["NO_PARSE", "AMBIGUOUS_PARSE", "read_either_natural"]

NO_PARSE = "Prelude.read: no parse"
AMBIGUOUS_PARSE = "Prelude.read: ambiguous parse"

_PUNC = ",;()[]{}`"  # Text.Read.Lex.isPuncChar
_SYMBOL_CATEGORIES = frozenset({"Sm", "Sc", "Sk", "So", "Pd"})


def _is_space(c: str) -> bool:
    """``GHC.Unicode.isSpace``."""
    o = ord(c)
    if o <= 0x377:
        return o == 32 or 9 <= o <= 13 or o == 0xA0
    return unicodedata.category(c) == "Zs"


def _is_symbol_char(c: str) -> bool:
    """``Text.Read.Lex.isSymbolChar``."""
    if c in _PUNC:
        return False
    cat = unicodedata.category(c)
    if cat in _SYMBOL_CATEGORIES:
        return True
    if cat == "Po":
        return c not in "'\""
    if cat == "Pc":
        return c != "_"
    return False


def _skip_spaces(s: str, i: int) -> int:
    """``ReadP.skipSpaces`` / ``GHC.Read.skipSpacesThenP``."""
    while i < len(s) and _is_space(s[i]):
        i += 1
    return i


def _digits(s: str, i: int, base: int) -> int:
    """``lexDigits base``'s maximal scan (``valDig``: ASCII digits only); the end index."""
    allowed = "01234567" if base == 8 else "0123456789" if base == 10 else "0123456789abcdefABCDEF"
    while i < len(s) and s[i] in allowed:
        i += 1
    return i


def _lex(s: str, i: int) -> tuple[str, int | None, int] | None:
    """``Text.Read.Lex.lex`` reduced to what ``readNumber convertInt`` looks at:
    ``("number", value, end)`` for a ``Number`` (``value`` is
    ``numberToInteger``, ``None`` for a fraction or exponent), ``("minus", None,
    end)`` for ``Symbol "-"``, ``("other", None, end)`` for any other lexeme,
    ``None`` when nothing lexes. Every ``lexToken`` alternative that can start
    at ``s[i]`` yields at most one lexeme here.
    """
    i = _skip_spaces(s, i)
    n = len(s)
    if i >= n:
        return ("other", None, i)  # lexEOF
    c = s[i]
    if "0" <= c <= "9":
        # lexNumber = lexHexOct <++ lexDecNumber
        if c == "0" and i + 1 < n and s[i + 1] in "xXoO":
            base = 16 if s[i + 1] in "xX" else 8
            j = _digits(s, i + 2, base)
            if j > i + 2:
                return ("number", int(s[i + 2 : j], base), j)
        j = _digits(s, i, 10)
        value: int | None = int(s[i:j])
        # lexFrac <++ return Nothing: '.' then at least one digit.
        if j + 1 < n and s[j] == "." and "0" <= s[j + 1] <= "9":
            j = _digits(s, j + 1, 10)
            value = None
        # lexExp <++ return Nothing: 'e'/'E', an optional sign, at least one digit.
        if j < n and s[j] in "eE":
            k = j + 1
            if k < n and s[k] in "+-":
                k += 1
            if k < n and "0" <= s[k] <= "9":
                j = _digits(s, k, 10)
                value = None
        return ("number", value, j)
    if _is_symbol_char(c):
        j = i
        while j < n and _is_symbol_char(s[j]):
            j += 1
        return ("minus" if s[i:j] == "-" else "other", None, j)
    # lexPunc, lexId, lexString, lexLitChar: never a Number or Symbol "-".
    return ("other", None, i + 1)


def _number(s: str, i: int) -> list[tuple[int, int]]:
    """The body of ``readNumber convertInt``: a lexeme, or ``-`` then a lexeme."""
    tok = _lex(s, i)
    if tok is None:
        return []
    kind, value, j = tok
    if kind == "minus":
        nxt = _lex(s, j)
        if nxt is None or nxt[0] != "number" or nxt[1] is None:
            return []
        return [(-nxt[1], nxt[2])]
    if kind == "number" and value is not None:
        return [(value, j)]
    return []


def _parens(s: str, i: int) -> list[tuple[int, int]]:
    """``GHC.Read.parens``: ``optional = skipSpacesThenP (p +++ mandatory)``,
    ``mandatory = paren' optional``.
    """
    i = _skip_spaces(s, i)
    results = _number(s, i)
    if i < len(s) and s[i] == "(":
        for value, j in _parens(s, i + 1):
            j = _skip_spaces(s, j)
            if j < len(s) and s[j] == ")":
                results.append((value, j + 1))
    return results


def read_either_natural(s: str) -> int | str:
    """``readEither @Natural s``: the value, or the error ``String``."""
    full = [v for v, j in _parens(s, 0) if v >= 0 and _skip_spaces(s, j) == len(s)]
    if len(full) == 1:
        return full[0]
    return NO_PARSE if not full else AMBIGUOUS_PARSE
