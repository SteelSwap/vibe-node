"""Haskell's ``show`` of a cborg ``Term``, character for character.

Haskell code puts ``show t`` of a CBOR term into error texts that go on the
wire. The node-to-client version-data decoder answers a malformed proposal
with ``Left ("unknown encoding: " ++ show t)``
(vendor/ouroboros-network/cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs:144-148),
and the handshake server sends that text back in
``MsgRefuse (HandshakeDecodeError v text)``
(ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake/Client.hs:208-210,
Codec.hs:252-256). A reply byte-identical to the Haskell node's needs the same
text.

cborg declares ``data Term = TInt !Int | TInteger !Integer | TBytes !ByteString
| TBytesI !LazyByteString | TString !Text | TStringI !LazyText | TList ![Term]
| TListI ![Term] | TMap ![(Term, Term)] | TMapI ![(Term, Term)] | TTagged
!Word64 !Term | TBool !Bool | TNull | TSimple !Word8 | THalf !Float | TFloat
!Float | TDouble !Double deriving (Eq, Ord, Show, Read)`` (cborg
``Codec.CBOR.Term``). The derived ``Show`` writes a constructor application
as ``Con arg`` and wraps it in parentheses at precedence 11 or more; each
argument is shown at precedence 11. The argument instances are GHC's:

* ``Int``/``Integer``: decimal, a negative value in parentheses at
  precedence above 6 (``showSignedInt``, GHC.Show);
* ``ByteString`` (strict and lazy): ``show`` of the bytes as a ``String`` of
  the characters 0-255 (bytestring ``Data.ByteString.Internal``
  ``showsPrec p ps = showsPrec p (unpackChars ps)``), so the chunks of a
  ``TBytesI`` do not show;
* ``Text`` (strict and lazy): ``show`` of the unpacked ``String`` (text
  ``Data.Text.Show``);
* ``String``: ``showLitString`` (GHC.Show), escapes below;
* lists ``[a,b]`` and pairs ``(a,b)`` with no spaces, elements at precedence 0;
* ``Bool``: ``True``/``False``; ``Word8``/``Word64``: decimal;
* ``Float``/``Double``: ``showSignedFloat showFloat`` (GHC.Float): the
  shortest digits that read back to the same value (``floatToDigits``), fixed
  notation when the decimal exponent is 0..7 and ``d.ddde<n>`` otherwise,
  ``NaN``, ``Infinity``, and a negative value or ``-0.0`` in parentheses at
  precedence above 6. ``THalf`` holds a ``Float``.

The functions here are iterative: version data come from the remote peer, so
nesting depth is bounded only by the 5760-byte handshake limit, which is more
than Python's recursion limit.
"""

from __future__ import annotations

import math
import struct

from vibe.cardano.binary.term import Term, TermKind

__all__ = ["float_to_digits", "show_double", "show_float", "show_string", "show_term"]

# GHC.Show.asciiTab: the names of the control characters 0-32.
_ASCII_TAB = (
    "NUL SOH STX ETX EOT ENQ ACK BEL BS HT LF VT FF CR SO SI "
    "DLE DC1 DC2 DC3 DC4 NAK SYN ETB CAN EM SUB ESC FS GS RS US SP"
).split()

# GHC.Show.showLitChar's special escapes.
_SPECIAL = {
    "\a": "\\a",
    "\b": "\\b",
    "\f": "\\f",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\v": "\\v",
}


def _plain(c: str) -> bool:
    """Whether ``showLitString`` writes ``c`` unchanged (so it starts its own output)."""
    return " " <= c < "\x7f" and c != "\\" and c != '"'


def show_string(s: str) -> str:
    """``show :: String -> String``: ``'"' : showLitString s "\\""``.

    GHC.Show ``showLitString`` / ``showLitChar``: ``"`` and ``\\`` are escaped,
    printable ASCII is kept, ``\\DEL`` and the control characters use their
    names (``\\NUL`` .. ``\\US``) or ``\\a \\b \\f \\n \\r \\t \\v``, and a
    character above ``\\DEL`` is ``\\`` and its decimal code point. ``\\&``
    follows a numeric escape that a digit follows, and ``\\SO`` that an ``H``
    follows (``protectEsc``).
    """
    out = ['"']
    n = len(s)
    for i, c in enumerate(s):
        nxt = s[i + 1] if i + 1 < n else '"'
        o = ord(c)
        if c == '"':
            out.append('\\"')
        elif o > 0x7F:
            out.append(f"\\{o}")
            if _plain(nxt) and "0" <= nxt <= "9":
                out.append("\\&")
        elif o == 0x7F:
            out.append("\\DEL")
        elif c == "\\":
            out.append("\\\\")
        elif c >= " ":
            out.append(c)
        elif c in _SPECIAL:
            out.append(_SPECIAL[c])
        elif c == "\x0e":
            out.append("\\SO")
            if nxt == "H":
                out.append("\\&")
        else:
            out.append("\\" + _ASCII_TAB[o])
    out.append('"')
    return "".join(out)


def _show_signed_int(n: int, prec: int) -> str:
    """GHC.Show ``showSignedInt`` / ``showsPrec`` of ``Integer``."""
    return f"({n})" if n < 0 and prec > 6 else str(n)


def _digits_to_string(digits: str, e: int) -> str:
    """GHC.Float ``formatRealFloatAlt FFGeneric Nothing`` of ``0.<digits> * 10^e``."""
    if e < 0 or e > 7:
        # FFExponent, Nothing
        if digits == "0":
            return "0.0e0"
        if len(digits) == 1:
            return f"{digits}.0e{e - 1}"
        return f"{digits[0]}.{digits[1:]}e{e - 1}"
    # FFFixed, Nothing
    if e <= 0:
        return "0." + "0" * (-e) + digits
    if len(digits) <= e:
        return digits + "0" * (e - len(digits)) + ".0"
    return digits[:e] + "." + digits[e:]


def _decode_float(x: float, single: bool) -> tuple[int, int, int, int]:
    """``(f, e, p, min_exp)`` with ``x = f * 2^e``, as ``floatToDigits`` adjusts them.

    ``f`` is the significand with the hidden bit for a normal number and the raw
    significand for a subnormal one, whose exponent is then ``min_exp``
    (GHC.Float ``floatToDigits``: ``decodeFloat`` and the ``minExp`` fix-up).
    ``p`` is ``floatDigits`` (24 or 53), ``min_exp`` is ``fst floatRange - p``.
    """
    if single:
        bits = struct.unpack(">I", struct.pack(">f", x))[0]
        exp_bits, mant, p, min_exp = (bits >> 23) & 0xFF, bits & 0x7FFFFF, 24, -125 - 24
    else:
        bits = struct.unpack(">Q", struct.pack(">d", x))[0]
        exp_bits, mant, p, min_exp = (bits >> 52) & 0x7FF, bits & ((1 << 52) - 1), 53, -1021 - 53
    if exp_bits == 0:
        return mant, min_exp, p, min_exp
    # A normal number: the hidden bit set, exponent bias and fraction width removed.
    return mant | (1 << (p - 1)), exp_bits + min_exp - 1, p, min_exp


def float_to_digits(x: float, single: bool) -> tuple[list[int], int]:
    """GHC.Float ``floatToDigits 10`` of a non-negative finite ``x``.

    Burger and Dybvig's free-format algorithm with GHC's exclusive bounds: the
    digits ``d1 d2 ..`` and ``k`` with ``x = 0.d1d2.. * 10^k``, the fewest
    digits strictly inside the rounding interval (so ``1e23 :: Double`` shows
    as ``9.999999999999999e22``, where a round-half-even reader takes
    ``1e23``).
    """
    if x == 0:
        return [0], 0
    f, e, p, min_exp = _decode_float(x, single)
    if e >= 0:
        be = 1 << e
        if f == 1 << (p - 1):
            r, s, m_up, m_dn = f * be * 2 * 2, 2 * 2, be * 2, be
        else:
            r, s, m_up, m_dn = f * be * 2, 2, be, be
    elif e > min_exp and f == 1 << (p - 1):
        r, s, m_up, m_dn = f * 2 * 2, (1 << (-e + 1)) * 2, 2, 1
    else:
        r, s, m_up, m_dn = f * 2, (1 << (-e)) * 2, 1, 1
    # k: the least n with (r + m_up) / s <= 10^n (GHC's estimate k0 is never
    # above it and ``fixup`` only counts up, so both give this n).
    k = len(str((r + m_up) // s)) - 1 if r + m_up >= s else -len(str(s // (r + m_up)))
    while True:
        lhs, rhs = (r + m_up, 10**k * s) if k >= 0 else (10 ** (-k) * (r + m_up), s)
        if lhs <= rhs:
            break
        k += 1
    while True:
        j = k - 1
        lhs, rhs = (r + m_up, 10**j * s) if j >= 0 else (10 ** (-j) * (r + m_up), s)
        if lhs > rhs:
            break
        k = j
    if k >= 0:
        rn, sn, mup, mdn = r, s * 10**k, m_up, m_dn
    else:
        bk = 10 ** (-k)
        rn, sn, mup, mdn = r * bk, s, m_up * bk, m_dn * bk
    ds: list[int] = []
    while True:
        dn, rn = divmod(rn * 10, sn)
        mup *= 10
        mdn *= 10
        low, high = rn < mdn, rn + mup > sn
        if low and not high:
            ds.append(dn)
            break
        if high and not low:
            ds.append(dn + 1)
            break
        if low and high:
            ds.append(dn if rn * 2 < sn else dn + 1)
            break
        ds.append(dn)
    return ds, k


def _show_real(x: float, prec: int, single: bool) -> str:
    """GHC.Float ``showSignedFloat showFloat``."""
    if math.isnan(x):
        return "NaN"
    if x < 0 or (x == 0 and math.copysign(1.0, x) < 0):
        body = "-" + _show_real(-x, 0, single)
        return f"({body})" if prec > 6 else body
    if math.isinf(x):
        return "Infinity"
    if x == 0:
        return "0.0"
    ds, e = float_to_digits(x, single)
    return _digits_to_string("".join(map(str, ds)), e)


def show_float(x: float, prec: int = 0) -> str:
    """``showsPrec prec (x :: Float)``; ``x`` must be a ``Float`` value."""
    return _show_real(x, prec, single=True)


def show_double(x: float, prec: int = 0) -> str:
    """``showsPrec prec (x :: Double)``."""
    return _show_real(x, prec, single=False)


def show_term(term: Term, prec: int = 0) -> str:
    """``showsPrec prec term ""`` for cborg's derived ``Show Term``.

    Haskell: ``instance Show Term`` (cborg ``Codec.CBOR.Term``, ``deriving Show``),
    as used by ``show t`` in ``nodeToClientCodecCBORTerm``
    (cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs:147-148).
    """
    out: list[str] = []
    # Work items: a str to emit, or (term, precedence).
    work: list[object] = [(term, prec)]
    while work:
        item = work.pop()
        if type(item) is str:
            out.append(item)
            continue
        t, p = item  # type: ignore[misc]
        k = t.kind
        v = t.value
        con = k.value
        # Every constructor but TNull takes arguments.
        if k is TermKind.NULL:
            out.append(con)
            continue
        paren = p >= 11
        if paren:
            out.append("(")
            work.append(")")
        out.append(con + " ")
        if k is TermKind.INT or k is TermKind.INTEGER:
            out.append(_show_signed_int(v, 11))
        elif k is TermKind.BYTES:
            out.append(show_string(v.decode("latin-1")))
        elif k is TermKind.BYTES_I:
            # A lazy ByteString shows its content, not its chunks.
            out.append(show_string(b"".join(v).decode("latin-1")))
        elif k is TermKind.STRING:
            out.append(show_string(v))
        elif k is TermKind.STRING_I:
            out.append(show_string("".join(v)))
        elif k is TermKind.BOOL:
            out.append("True" if v else "False")
        elif k is TermKind.SIMPLE:
            out.append(str(v))
        elif k is TermKind.HALF or k is TermKind.FLOAT:
            out.append(show_float(v, 11))
        elif k is TermKind.DOUBLE:
            out.append(show_double(v, 11))
        elif k is TermKind.TAGGED:
            tag, inner = v
            out.append(f"{tag} ")
            work.append((inner, 11))
        elif k is TermKind.LIST or k is TermKind.LIST_I:
            # showList: "[" elements at precedence 0, comma separated, "]".
            pending: list[object] = ["["]
            for i, x in enumerate(v):
                if i:
                    pending.append(",")
                pending.append((x, 0))
            pending.append("]")
            work.extend(reversed(pending))
        else:  # TMap / TMapI: a list of pairs
            pending = ["["]
            for i, (a, b) in enumerate(v):
                if i:
                    pending.append(",")
                pending.extend(["(", (a, 0), ",", (b, 0), ")"])
            pending.append("]")
            work.extend(reversed(pending))
    return "".join(out)
