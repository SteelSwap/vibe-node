"""``readMaybe`` of an iproute ``IPv4``/``IPv6``: what ``FromJSON IPv4``/``IPv6`` runs.

cardano-base's ``Cardano.Base.IP`` parses a relay address with
``readMaybe (T.unpack txt)``. The ``Read`` instances are iproute 1.7.15's
(``Data.IP.Addr``: ``readsPrec _ = parseIPv4`` / ``parseIPv6``, the parsers
``ip4``, ``ip4'``, ``octet``, ``skipSpaces``, ``termination``, ``ip6``,
``ip6'``, ``hex``, ``colon2``, ``format``, ``ip4Embedded'``), written with
appar 0.1.8's ``Text.Appar.Parser`` combinators. This module ports both
exactly, because their semantics are not a textbook grammar:

* appar's ``<|>`` (``mplus``) runs the right parser on the input *the left one
  failed at*, not on the input it started from; only ``try`` restores it.
* ``many p`` is base's default ``some p <|> pure []``: when ``p`` fails after
  consuming input, ``many`` succeeds with ``[]`` at the failure point. So a
  trailing ``:`` or a fifth hex digit after the last IPv6 group is swallowed
  (``"::1:"`` and ``"a:b:c:d:e:f:0:1:12345"`` both read).
* ``skipSpaces`` skips only ``' '``. An IPv4 address must then end
  (``termination``); an IPv6 address need not, and ``readMaybe`` itself
  (``readEither``: ``lift P.skipSpaces``, then the rest must be empty) accepts
  any trailing ``isSpace`` characters, Unicode spaces included.

The vectors are measured: tests/conformance/vectors/node/genesis/payloads.json
(``vibe.tools.oracle.genesis_payload_oracle``).

m7.4.18 (genesis-initial-state) writes this.
"""

from __future__ import annotations

import ipaddress
import unicodedata
from collections.abc import Callable
from typing import Any

__all__ = ["haskell_is_space", "read_ipv4", "read_ipv6"]

# A parser: (input, position) -> (succeeded, value, position after).
_P = Callable[[str, int], tuple[bool, Any, int]]


def haskell_is_space(c: str) -> bool:
    """GHC's ``Data.Char.isSpace``: the Latin-1 spaces, else general category ``Zs``."""
    o = ord(c)
    if o <= 0x377:
        return o == 32 or 9 <= o <= 13 or o == 0xA0
    return unicodedata.category(c) == "Zs"


def _is_digit(c: str) -> bool:
    return "0" <= c <= "9"


def _is_hex_digit(c: str) -> bool:
    return "0" <= c <= "9" or "a" <= c <= "f" or "A" <= c <= "F"


# -- appar 0.1.8 Text.Appar.Parser --------------------------------------------


def _satisfy(pred: Callable[[str], bool]) -> _P:
    def p(s: str, i: int) -> tuple[bool, Any, int]:
        if i >= len(s):
            return False, None, len(s)
        if pred(s[i]):
            return True, s[i], i + 1
        return False, None, i

    return p


def _char(c: str) -> _P:
    return _satisfy(lambda x: x == c)


def _try(q: _P) -> _P:
    def p(s: str, i: int) -> tuple[bool, Any, int]:
        ok, v, j = q(s, i)
        return (True, v, j) if ok else (False, None, i)

    return p


def _alt(*qs: _P) -> _P:
    """``q1 <|> q2 <|> ...`` (left-nested ``mplus``): each runs where the last failed."""

    def p(s: str, i: int) -> tuple[bool, Any, int]:
        j = i
        for q in qs:
            ok, v, j = q(s, j)
            if ok:
                return True, v, j
        return False, None, j

    return p


def _many(q: _P) -> _P:
    """``many q`` = ``some q <|> pure []``: never fails, stops where ``q`` failed."""

    def p(s: str, i: int) -> tuple[bool, Any, int]:
        out: list[Any] = []
        while True:
            ok, v, j = q(s, i)
            if not ok:
                return True, out, j
            out.append(v)
            i = j

    return p


def _some(q: _P) -> _P:
    def p(s: str, i: int) -> tuple[bool, Any, int]:
        ok, v, j = q(s, i)
        if not ok:
            return False, None, j
        _, rest, k = _many(q)(s, j)
        return True, [v, *rest], k

    return p


def _option(x: Any, q: _P) -> _P:
    return _alt(q, lambda s, i: (True, x, i))


def _sep_by1(q: _P, sep: _P) -> _P:
    """``sepBy1 p sep = (:) <$> p <*> many (sep *> p)``."""

    def sep_then(s: str, i: int) -> tuple[bool, Any, int]:
        ok, _, j = sep(s, i)
        if not ok:
            return False, None, j
        return q(s, j)

    def p(s: str, i: int) -> tuple[bool, Any, int]:
        ok, v, j = q(s, i)
        if not ok:
            return False, None, j
        _, rest, k = _many(sep_then)(s, j)
        return True, [v, *rest], k

    return p


def _many_till(q: _P, end: _P) -> _P:
    """``manyTill p end = scan where scan = [] <$ end <|> (:) <$> p <*> scan``."""

    def p(s: str, i: int) -> tuple[bool, Any, int]:
        out: list[Any] = []
        while True:
            ok, _, j = end(s, i)
            if ok:
                return True, out, j
            ok, v, k = q(s, j)
            if not ok:
                return False, None, k
            out.append(v)
            i = k

    return p


def _left(q: _P, r: _P) -> _P:
    """``q <* r``."""

    def p(s: str, i: int) -> tuple[bool, Any, int]:
        ok, v, j = q(s, i)
        if not ok:
            return False, None, j
        ok, _, k = r(s, j)
        return (True, v, k) if ok else (False, None, k)

    return p


# -- iproute 1.7.15 Data.IP.Addr ----------------------------------------------


def _skip_spaces(s: str, i: int) -> int:
    """``skipSpaces = void $ many (char ' ')``."""
    while i < len(s) and s[i] == " ":
        i += 1
    return i


def _octet(s: str, i: int) -> tuple[bool, Any, int]:
    """``0 <$ char '0' <|> (toInt =<< (:) <$> oneOf ['1'..'9'] <*> many digit)``."""
    if i < len(s) and s[i] == "0":
        return True, 0, i + 1
    if not (i < len(s) and "1" <= s[i] <= "9"):
        return False, None, min(i, len(s))
    j = i + 1
    while j < len(s) and _is_digit(s[j]):
        j += 1
    n = 0
    for d in s[i:j]:  # toInt: fails as soon as the value passes 255
        n = n * 10 + ord(d) - 48
        if n > 255:
            return False, None, j
    return True, n, j


def _ip4_body(check_termination: bool) -> _P:
    """``ip4' checkTermination``: four octets; with termination, spaces then the end."""

    def p(s: str, i: int) -> tuple[bool, Any, int]:
        out = []
        for k in range(4):
            if k:
                ok, _, i = _char(".")(s, i)
                if not ok:
                    return False, None, i
            ok, v, i = _octet(s, i)
            if not ok:
                return False, None, i
            out.append(v)
        if check_termination:
            i = _skip_spaces(s, i)
            if i != len(s):
                return False, None, i
        return True, out, i

    return p


def _hex(s: str, i: int) -> tuple[bool, Any, int]:
    """``hex``: ``some hexDigit``, at most four (else ``fail`` after the digits)."""
    ok, ds, j = _some(_satisfy(_is_hex_digit))(s, i)
    if not ok:
        return False, None, j
    if len(ds) > 4:
        return False, None, j
    return True, int("".join(ds), 16), j


def _colon2(s: str, i: int) -> tuple[bool, Any, int]:
    """``colon2 = void $ string "::"`` (``char`` then ``char``: a lone ``:`` is consumed)."""
    ok, _, j = _char(":")(s, i)
    if not ok:
        return False, None, j
    ok, _, k = _char(":")(s, j)
    return (True, None, k) if ok else (False, None, k)


def _format(bs1: list[int], bs2: list[int]) -> _P:
    def p(s: str, i: int) -> tuple[bool, Any, int]:
        if len(bs1) > 7 or len(bs2) > 7 or 8 - len(bs1) - len(bs2) <= 0:
            return False, None, i
        return True, [*bs1, *([0] * (8 - len(bs1) - len(bs2))), *bs2], i

    return p


def _seq(*steps: Callable[[list[Any]], _P]) -> _P:
    """A ``do`` block: each step gets the values so far; a failure stops where it failed."""

    def p(s: str, i: int) -> tuple[bool, Any, int]:
        vals: list[Any] = []
        v: Any = None
        for step in steps:
            ok, v, i = step(vals)(s, i)
            if not ok:
                return False, None, i
            vals.append(v)
        return True, v, i

    return p


def _const(q: _P) -> Callable[[list[Any]], _P]:
    return lambda _vals: q


def _check8(rs: list[int]) -> _P:
    """``check bs = when (length bs /= 8) (fail "IPv6 address4")``, returning ``rs``."""
    return lambda s, i: (True, rs, i) if len(rs) == 8 else (False, None, i)


def _ip4_to_ip6(e: list[int]) -> list[int]:
    a, b, c, d = e
    return [(a << 8) | b, (c << 8) | d]


_HEX_COLON = _sep_by1(_hex, _char(":"))
_HEX_COLON2 = _many_till(_left(_hex, _char(":")), _char(":"))
_BEFORE_EMBEDDED = _many(_try(_left(_hex, _char(":"))))


def _ip4_embedded(check_termination: bool) -> _P:
    ip4b = _ip4_body(check_termination)
    first = _try(
        _seq(
            _const(_colon2),
            _const(_BEFORE_EMBEDDED),
            _const(ip4b),
            lambda v: _format([], v[1] + _ip4_to_ip6(v[2])),
        )
    )
    second = _try(
        _seq(
            _const(_many_till(_try(_left(_hex, _char(":"))), _char(":"))),
            _const(_option([], _BEFORE_EMBEDDED)),
            _const(ip4b),
            lambda v: _format(v[0], v[1] + _ip4_to_ip6(v[2])),
        )
    )
    third = _try(
        _seq(
            _const(_BEFORE_EMBEDDED),
            _const(ip4b),
            lambda v: _check8(v[0] + _ip4_to_ip6(v[1])),
        )
    )
    return _alt(first, second, third)


def _ip6_arr(check_termination: bool) -> _P:
    return _alt(
        _ip4_embedded(check_termination),
        _seq(
            _const(_colon2),
            _const(_option([], _HEX_COLON)),
            lambda v: _format([], v[1]),
        ),
        _try(_seq(_const(_HEX_COLON), lambda v: _check8(v[0]))),
        _seq(
            _const(_HEX_COLON2),
            _const(_option([], _HEX_COLON)),
            lambda v: _format(v[0], v[1]),
        ),
    )


_IP6_ARR = _ip6_arr(True)
_IP4_BODY = _ip4_body(True)


def _read_rest_ok(s: str, j: int) -> bool:
    """``readMaybe``: after ``readsPrec``, ``lift P.skipSpaces`` and nothing left."""
    return all(haskell_is_space(c) for c in s[j:])


def read_ipv4(s: str) -> ipaddress.IPv4Address | None:
    """``readMaybe s :: Maybe IPv4`` (``ip4 = skipSpaces >> toIPv4 <$> ip4' True``)."""
    ok, v, j = _IP4_BODY(s, _skip_spaces(s, 0))
    if not ok or not _read_rest_ok(s, j):
        return None
    return ipaddress.IPv4Address(bytes(v))


def read_ipv6(s: str) -> ipaddress.IPv6Address | None:
    """``readMaybe s :: Maybe IPv6`` (``ip6 = skipSpaces >> toIPv6 <$> ip6arr``)."""
    ok, v, j = _IP6_ARR(s, _skip_spaces(s, 0))
    if not ok or not _read_rest_ok(s, j):
        return None
    return ipaddress.IPv6Address(b"".join(g.to_bytes(2, "big") for g in v))
