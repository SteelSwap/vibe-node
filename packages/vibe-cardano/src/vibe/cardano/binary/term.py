"""Generic CBOR terms: cborg's ``Codec.CBOR.Term`` and ``decodeTerm``.

``Cardano.Ledger.Binary.Decoding.Decoder.decodeTerm`` is ``fromPlainDecoder
C.decodeTerm`` (Decoder.hs:1708-1709): it reads any well-formed data item and
is not version-gated. It is the reference the differential fuzz compares the
token reader against (oracle ``decodeTerm``), and the decoder used wherever
Haskell keeps an opaque ``Term``.

Unlike cborg's recursive definition, this implementation keeps an explicit
stack, so nesting depth is bounded only by memory (LIVE-9: real preview
blocks carry Plutus data 500 deep and metadata 16,053 deep, which the Haskell
node accepts).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from vibe.cardano.binary.decoding import TokenType
from vibe.cardano.binary.reader import TOKEN_TYPES, CborReader

__all__ = ["Term", "TermKind", "decode_term"]

_MAX_INT = (1 << 63) - 1

# The chunks of an indefinite string, read as cborg reads them.
_plain_bytes = CborReader.decode_bytes
_plain_string = CborReader.decode_string


class TermKind(Enum):
    """The constructors of cborg's ``Codec.CBOR.Term.Term``."""

    INT = "TInt"
    INTEGER = "TInteger"
    BYTES = "TBytes"
    BYTES_I = "TBytesI"
    STRING = "TString"
    STRING_I = "TStringI"
    LIST = "TList"
    LIST_I = "TListI"
    MAP = "TMap"
    MAP_I = "TMapI"
    TAGGED = "TTagged"
    BOOL = "TBool"
    NULL = "TNull"
    SIMPLE = "TSimple"
    HALF = "THalf"
    FLOAT = "TFloat"
    DOUBLE = "TDouble"


@dataclass(frozen=True, slots=True)
class Term:
    """A decoded CBOR data item, one ``kind`` per cborg ``Term`` constructor.

    ``value`` is an ``int`` (``TInt``/``TInteger``/``TSimple``), ``bytes``
    (``TBytes``/``TBytesI``, the chunks concatenated), ``str``
    (``TString``/``TStringI``), a ``tuple[Term, ...]`` (``TList``/``TListI``),
    a ``tuple[tuple[Term, Term], ...]`` (``TMap``/``TMapI``, wire order kept),
    ``(tag, Term)`` (``TTagged``), ``bool``, ``None`` or ``float``.
    """

    kind: TermKind
    value: object


_NULL = Term(TermKind.NULL, None)


def _int_term(v: int) -> Term:
    # cborg decodeTerm: TInt when the value fits in a Haskell Int, else TInteger.
    if -_MAX_INT - 1 <= v <= _MAX_INT:
        return Term(TermKind.INT, v)
    return Term(TermKind.INTEGER, v)


def decode_term(r: CborReader, build: bool = True) -> Term | None:
    """Decode one complete data item as a ``Term`` (or skip it when ``build`` is false).

    Acceptance follows cborg ``decodeTerm``: integers of any width, bignums
    only as ``0xc2``/``0xc3`` + definite bytes (``TInteger``), indefinite byte
    and text strings whose chunks are definite strings of the same major type,
    definite and indefinite arrays and maps, tags of any width (a tag written
    as ``0xd8 0x02`` is ``TTagged 2``, not a bignum), simple values, floats.
    A stray break or an initial byte with additional information 28-30 fails.

    The stack machine is fed by ``CborReader.read_token`` (cbor2's
    ``CBORTokenReader``, which parses heads and definite string payloads,
    UTF-8 included). The cborg-specific forms (bignums, indefinite string
    chunks, ``0xf8 nn`` below 32, half floats) go through the reader's
    primitives so ``decode_term`` and those primitives cannot disagree.

    Haskell: ``Cardano.Ledger.Binary.Decoding.Decoder.decodeTerm``
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:1708-1709),
    i.e. cborg ``Codec.CBOR.Term.decodeTerm``.
    """
    # Each frame: [kind, remaining (None = indefinite), items, tag]
    stack: list[list] = []
    T = TokenType
    types = TOKEN_TYPES
    # Dispatch needs only the initial byte. A head cut short still fails at
    # the token's start with "end of input": either ``read_token`` or the
    # reader primitive the branch calls (``_initial``) reports it.
    initial = r._peek_byte
    read = r.read_token
    while True:
        tt = types[initial()]
        term: Term | None
        if tt is T.UINT or tt is T.NINT or tt is T.UINT64 or tt is T.NINT64:
            v = read().value
            term = _int_term(v) if build else None
        elif tt is T.BYTES:
            b = read().value
            term = Term(TermKind.BYTES, b) if build else None
        elif tt is T.STRING:
            s = read().value
            term = Term(TermKind.STRING, s) if build else None
        elif tt is T.LIST_LEN or tt is T.LIST_LEN64:
            tok = read()
            n = tok.argument
            if n > _MAX_INT:
                r._fail_at(tok.start, "expected list len")
            if n:
                stack.append([TermKind.LIST, n, [], None])
                continue
            term = Term(TermKind.LIST, ()) if build else None
        elif tt is T.MAP_LEN or tt is T.MAP_LEN64:
            tok = read()
            n = tok.argument
            if n > _MAX_INT:
                r._fail_at(tok.start, "expected map len")
            if n:
                stack.append([TermKind.MAP, 2 * n, [], None])
                continue
            term = Term(TermKind.MAP, ()) if build else None
        elif tt is T.TAG or tt is T.TAG64:
            tag = read().argument
            stack.append([TermKind.TAGGED, 1, [], tag])
            continue
        elif tt is T.LIST_LEN_INDEF:
            read()
            stack.append([TermKind.LIST_I, None, [], None])
            continue
        elif tt is T.MAP_LEN_INDEF:
            read()
            stack.append([TermKind.MAP_I, None, [], None])
            continue
        elif tt is T.INTEGER:
            v = r.decode_integer()
            term = Term(TermKind.INTEGER, v) if build else None
        elif tt is T.BYTES_INDEF:
            read()
            chunks = []
            # cborg's chunks are plain definite strings at every version: the
            # unbound ``CborReader`` method, not ``VersionedDecoder.decode_bytes``,
            # which takes an indefinite string from version 12 (oracle:
            # ``5f5f4101ffff`` fails at 1 with "expected bytes" at v12 too).
            while not r.decode_break_or():
                chunks.append(_plain_bytes(r))
            term = Term(TermKind.BYTES_I, b"".join(chunks)) if build else None
        elif tt is T.STRING_INDEF:
            read()
            parts = []
            while not r.decode_break_or():
                parts.append(_plain_string(r))
            term = Term(TermKind.STRING_I, "".join(parts)) if build else None
        elif tt is T.BOOL:
            bv = read().value
            term = Term(TermKind.BOOL, bv) if build else None
        elif tt is T.NULL:
            read()
            term = _NULL
        elif tt is T.SIMPLE:
            sv = r.decode_simple()
            term = Term(TermKind.SIMPLE, sv) if build else None
        elif tt is T.FLOAT16:
            hv = r.decode_float()
            term = Term(TermKind.HALF, hv) if build else None
        elif tt is T.FLOAT32:
            fv = read().value
            term = Term(TermKind.FLOAT, fv) if build else None
        elif tt is T.FLOAT64:
            dv = read().value
            term = Term(TermKind.DOUBLE, dv) if build else None
        elif tt is T.BREAK:
            # A break is only legal where an indefinite container may end.
            top = stack[-1] if stack else None
            if top is None or top[1] is not None:
                r.fail("unexpected break")
            if top[0] is TermKind.MAP_I and len(top[2]) % 2:
                r.fail("unexpected break")
            read()
            stack.pop()
            term = _finish(top) if build else None
            term = _reduce(stack, term, build)
            if not stack:
                return term
            continue
        else:
            r.fail("invalid token encoding")

        term = _reduce(stack, term, build)
        if not stack:
            return term


def _finish(frame: list) -> Term:
    kind, _, items, tag = frame
    if kind is TermKind.TAGGED:
        return Term(kind, (tag, items[0]))
    if kind is TermKind.MAP or kind is TermKind.MAP_I:
        return Term(kind, tuple(zip(items[0::2], items[1::2], strict=True)))
    return Term(kind, tuple(items))


def _reduce(stack: list[list], term: Term | None, build: bool) -> Term | None:
    """Push a finished item into its parent, closing every definite parent it completes."""
    while stack:
        top = stack[-1]
        if build:
            top[2].append(term)
        if top[1] is None:
            return None
        top[1] -= 1
        if top[1]:
            return None
        stack.pop()
        term = _finish(top) if build else None
    return term
