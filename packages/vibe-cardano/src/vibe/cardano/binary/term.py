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

``Term`` also carries cborg's derived ``Eq`` and ``Ord`` (``deriving (Eq, Ord,
Show, Read)``, Codec/CBOR/Term.hs:64-82), so maps and sets keyed by a ``Term``
(``decode_map``, ``decode_set``) order and collapse as ``Data.Map`` and
``Data.Set`` do. cborg is a Hackage dependency, not vendored: the 11.2.4 build
plan resolves it to cborg-0.2.10.0 (infra/ledger-oracle/cabal.project.freeze).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from vibe.cardano.binary.decoding import TokenType
from vibe.cardano.binary.reader import TOKEN_TYPES, CborReader

__all__ = ["Term", "TermKind", "compare_term", "decode_term"]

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


# Constructor order of ``data Term`` (Term.hs:64-82): the derived ``Ord``
# compares constructors by this index before it looks at any field.
_INDEX = {k: i for i, k in enumerate(TermKind)}
_SEQS = frozenset({TermKind.LIST, TermKind.LIST_I})
_MAPS = frozenset({TermKind.MAP, TermKind.MAP_I})
_CHUNKED = frozenset({TermKind.BYTES_I, TermKind.STRING_I})
_FLOATS = frozenset({TermKind.HALF, TermKind.FLOAT, TermKind.DOUBLE})


@dataclass(frozen=True, slots=True, eq=False)
class Term:
    """A decoded CBOR data item, one ``kind`` per cborg ``Term`` constructor.

    ``value`` is an ``int`` (``TInt``/``TInteger``/``TSimple``), ``bytes``
    (``TBytes``), ``str`` (``TString``), a ``tuple`` of the non-empty chunks
    (``tuple[bytes, ...]`` for ``TBytesI``, ``tuple[str, ...]`` for
    ``TStringI``), a ``tuple[Term, ...]`` (``TList``/``TListI``), a
    ``tuple[tuple[Term, Term], ...]`` (``TMap``/``TMapI``, wire order kept),
    ``(tag, Term)`` (``TTagged``), ``bool``, ``None`` or ``float``.

    An indefinite string keeps its chunks, as cborg's ``TBytesI !LBS.ByteString``
    and ``TStringI !LT.Text`` do: ``decodeBytesIndefLen`` builds the lazy string
    with ``LBS.fromChunks`` (``LT.fromChunks`` for text), which drops empty
    chunks, and ``encodeTerm`` writes ``LBS.toChunks`` back (Term.hs:95-102,
    203-217). Equality and order see only the content, as a lazy string's do.

    ``==`` and ``hash`` are cborg's derived ``Eq`` (``_term_eq``); ``<``,
    ``<=``, ``>`` and ``>=`` are its derived ``Ord``. GHC derives only
    ``compare`` for a type of more than three constructors (GHC 9.6
    ``GHC.Tc.Deriv.Generate.gen_Ord_binds``, Note [Game plan for deriving
    Ord]); the four operators are the class defaults over ``compare``
    (``x > y = case compare x y of GT -> True; _ -> False``). A NaN float on
    either side makes ``compare`` answer GT, so ``>`` holds both ways and
    ``decodeMapSkel``'s ``newKey > previousKey`` accepts a NaN key.
    """

    kind: TermKind
    value: object

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Term):
            return NotImplemented
        return _term_eq(self, other)

    def __ne__(self, other: object) -> bool:
        if not isinstance(other, Term):
            return NotImplemented
        return not _term_eq(self, other)

    def __hash__(self) -> int:
        return hash(tuple(_hash_tokens(self)))

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Term):
            return NotImplemented
        return compare_term(self, other) < 0

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Term):
            return NotImplemented
        return compare_term(self, other) <= 0

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Term):
            return NotImplemented
        return compare_term(self, other) > 0

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Term):
            return NotImplemented
        return compare_term(self, other) >= 0


def _join(kind: TermKind, chunks: tuple) -> bytes | str:
    return (b"" if kind is TermKind.BYTES_I else "").join(chunks)


def _cmp(x: object, y: object) -> int:
    # ``compare`` for Int, Integer, Word8, Word64, Bool, ByteString (memcmp,
    # shorter prefix first) and Text (code points: text-2.0 compares UTF-8 bytes).
    return -1 if x < y else (1 if x > y else 0)  # type: ignore[operator]


def _cmp_float(x: float, y: float) -> int:
    # GHC.Classes ``instance Ord Double``/``Float``: ``compare x y = if x < y
    # then LT else if x == y then EQ else GT``, so a NaN on either side is GT.
    return -1 if x < y else (0 if x == y else 1)


def compare_term(a: Term, b: Term) -> int:
    """The derived ``compare :: Term -> Term -> Ordering`` of cborg: -1, 0 or 1.

    Constructors compare by declaration order (``TInt`` < ``TInteger`` < ...
    < ``TDouble``, Term.hs:64-81); within one constructor the fields compare
    left to right: ``TTagged`` by tag, then term; lists and maps
    lexicographically (``instance Ord [a]``, a pair by key then value); an
    indefinite string by its content, whatever the chunking. Iterative, so
    nesting depth is bounded only by memory.
    """
    # Work items are pairs of terms, or an int: a result held back until every
    # item pushed after it compared equal (a list's length, a tag).
    work: list[object] = [(a, b)]
    while work:
        item = work.pop()
        if type(item) is int:
            if item:
                return item
            continue
        x, y = item  # type: ignore[misc]
        k = x.kind
        if k is not y.kind:
            return -1 if _INDEX[k] < _INDEX[y.kind] else 1
        vx, vy = x.value, y.value
        if k in _SEQS:
            work.append(_cmp(len(vx), len(vy)))
            work.extend(zip(reversed(vx[: len(vy)]), reversed(vy[: len(vx)]), strict=True))
        elif k in _MAPS:
            work.append(_cmp(len(vx), len(vy)))
            n = min(len(vx), len(vy))
            for i in range(n - 1, -1, -1):
                (kx, ex), (ky, ey) = vx[i], vy[i]
                work.append((ex, ey))
                work.append((kx, ky))
        elif k is TermKind.TAGGED:
            (tx, ix), (ty, iy) = vx, vy
            work.append((ix, iy))
            work.append(_cmp(tx, ty))
        elif k is TermKind.NULL:
            continue
        else:
            if k in _CHUNKED:
                c = _cmp(_join(k, vx), _join(k, vy))
            elif k in _FLOATS:
                c = _cmp_float(vx, vy)
            else:
                c = _cmp(vx, vy)
            if c:
                return c
    return 0


def _term_eq(a: Term, b: Term) -> bool:
    """The derived ``(==)`` of cborg's ``Term``: the same constructor, equal fields.

    Floats use IEEE ``==`` (a NaN is unequal to itself, -0.0 equals 0.0); an
    indefinite string compares by content, as a lazy string does. Iterative.
    """
    work: list[tuple[Term, Term]] = [(a, b)]
    while work:
        x, y = work.pop()
        k = x.kind
        if k is not y.kind:
            return False
        vx, vy = x.value, y.value
        if k in _SEQS:
            if len(vx) != len(vy):
                return False
            work.extend(zip(vx, vy, strict=True))
        elif k in _MAPS:
            if len(vx) != len(vy):
                return False
            for (kx, ex), (ky, ey) in zip(vx, vy, strict=True):
                work.append((kx, ky))
                work.append((ex, ey))
        elif k is TermKind.TAGGED:
            if vx[0] != vy[0]:
                return False
            work.append((vx[1], vy[1]))
        elif k in _CHUNKED:
            if _join(k, vx) != _join(k, vy):
                return False
        elif not vx == vy:  # IEEE for floats: no identity shortcut for NaN
            return False
    return True


def _hash_tokens(t: Term):
    """The pre-order tokens of ``t``; equal terms (``_term_eq``) give equal tokens."""
    work = [t]
    while work:
        x = work.pop()
        k = x.kind
        v = x.value
        if k in _SEQS:
            yield k, len(v)
            work.extend(reversed(v))
        elif k in _MAPS:
            yield k, len(v)
            for key, val in reversed(v):
                work.append(val)
                work.append(key)
        elif k is TermKind.TAGGED:
            yield k, v[0]
            work.append(v[1])
        elif k in _CHUNKED:
            yield k, _join(k, v)
        else:
            yield k, v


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
    # Each frame: [kind, remaining (None = indefinite), items, tag]. An
    # indefinite list or map keeps the parity of its item count in the tag
    # slot (``_reduce`` flips it), so a map's dangling key is refused at the
    # break in both modes, without a list in skip mode.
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
            stack.append([TermKind.LIST_I, None, [], 0])
            continue
        elif tt is T.MAP_LEN_INDEF:
            read()
            stack.append([TermKind.MAP_I, None, [], 0])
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
            # ``LBS.fromChunks`` drops the empty chunks (decodeBytesIndefLen).
            while not r.decode_break_or():
                b = _plain_bytes(r)
                if b:
                    chunks.append(b)
            term = Term(TermKind.BYTES_I, tuple(chunks)) if build else None
        elif tt is T.STRING_INDEF:
            read()
            parts = []
            # ``LT.fromChunks`` drops the empty chunks (decodeStringIndefLen).
            while not r.decode_break_or():
                s = _plain_string(r)
                if s:
                    parts.append(s)
            term = Term(TermKind.STRING_I, tuple(parts)) if build else None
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
            # A break is only legal where an indefinite container may end, and
            # in a map only between entries: after a key, cborg's
            # ``decodeMapIndefLen`` reads the value with ``decodeTerm``, which
            # peeks the break and fails at it (Term.hs:197, 244-250).
            top = stack[-1] if stack else None
            if top is None or top[1] is not None:
                r.fail("unexpected break")
            if top[3] and top[0] is TermKind.MAP_I:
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
            top[3] ^= 1  # item-count parity of an indefinite list or map
            return None
        top[1] -= 1
        if top[1]:
            return None
        stack.pop()
        term = _finish(top) if build else None
    return term
