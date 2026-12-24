"""The tip monitor's CBOR, all of it, behind one narrow interface (m7.0.7b, VNODE-643).

Every byte the chain-sync follower (:mod:`vibe.tools.oracle.tipmon_follow`)
encodes or decodes goes through the three functions here, so the
implementation can be swapped without touching the follower:

* :func:`dumps` encodes ``int``, ``bool``, ``None``, ``bytes``, ``str``,
  ``list``/``tuple``, ``dict``, :class:`Tag` and :class:`IndefiniteList`,
  with minimal heads. Lengths are definite (what cborg's
  ``encodeListLen``/``encodeMapLen``/``encodeWord`` produce for the
  handshake, chain-sync and keep-alive messages a client sends) except for an
  :class:`IndefiniteList`: the chain-sync codec writes ``MsgFindIntersect``'s
  points with its own ``encodeList``, an indefinite-length array when there
  is at least one point (``encodeListLenIndef`` ... ``encodeBreak``,
  ChainSync/Codec.hs:204-207);
* :func:`loads` decodes exactly one item and rejects trailing bytes;
* :func:`load_prefix` decodes the first item of a buffer and returns where it
  ends, raising :class:`Incomplete` when the buffer stops inside the item. A
  mux SDU stream carries messages back to back and a message can span SDUs,
  so the follower decodes one message at a time from a growing buffer, as
  typed-protocols' incremental CBOR decoder does.

This implementation is a strict subset written on the standard library, so
the monitor runs on the devnet's toolbox image (plain ``python3``) and stays
independent of the CBOR code of the node under test. It rejects, with
:class:`CBORError`: reserved additional information (28-30), indefinite
lengths on integers, tags and simple values, a ``break`` outside an
indefinite item, indefinite strings whose chunks are not definite strings of
the same major type, text that is not UTF-8, floats, simple values other than
false/true/null, duplicate or unhashable map keys, nesting deeper than
:data:`MAX_DEPTH`, and trailing bytes (:func:`loads`). Indefinite-length
arrays, maps and strings are accepted only with ``indefinite=True``: the
messages' own frames are definite (cborg's ``decodeListLen`` and
``decodeMapLen`` refuse indefinite lengths, ChainSync/Codec.hs:146,
Handshake/Codec.hs:157-161), while the header bytes inside a ``MsgRollForward``
are the ledger's to decode. Integer heads need not be minimal (cborg's
``decodeWord`` accepts any width). Tags are never interpreted: ``#6.2``
(a bignum) is a :class:`Tag`, not an ``int``, so the follower's integer
checks reject it as cborg's ``decodeWord`` does.

Swapping (the CBOR choice is Elder's, 2026-12-24): a cbor2-backed module with
the same three functions and the same two exceptions passes the same tests
(``tests/conformance/tipmon/test_tipmon_cbor.py`` checks this interface and
cross-checks it against cbor2): ``dumps`` is ``cbor2.dumps`` with
:class:`Tag` mapped to ``cbor2.CBORTag``; ``load_prefix`` runs a
``cbor2.CBORDecoder`` over the buffer from ``start`` and reports
``fp.tell()``, mapping ``CBORDecodeEOF`` to :class:`Incomplete`, with
``allow_indefinite=indefinite`` and ``allow_duplicate_keys=False``. Two things
need care: cbor2 interprets semantic tags (``#6.2`` becomes an ``int``,
``#6.1`` a datetime) unless every such tag gets a ``semantic_decoders``
entry that keeps it a tag, and it cannot write an indefinite-length array,
so :class:`IndefiniteList` is written by hand (``0x9f``, the items,
``0xff``). The checks cbor2 does not make (floats, simple values) stay as a
post-pass. A throwaway cbor2-backed module built that way passed these tests
in the m7.0.7b review.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

__all__ = [
    "MAX_DEPTH",
    "CBORError",
    "Incomplete",
    "IndefiniteList",
    "Tag",
    "dumps",
    "load_prefix",
    "loads",
]

#: Deepest nesting accepted (a Conway header nests about 4 levels).
MAX_DEPTH = 64


class CBORError(ValueError):
    """Malformed CBOR, or CBOR outside the subset."""


class Incomplete(ValueError):  # noqa: N818 - a state of the buffer, not an error
    """The buffer ends inside the item: more bytes are needed."""


@dataclass(frozen=True, slots=True)
class Tag:
    """A tagged item (major type 6), e.g. ``Tag(24, header_bytes)`` (CBOR-in-CBOR)."""

    tag: int
    value: object


class IndefiniteList(tuple):
    """An array :func:`dumps` writes with an indefinite length (``0x9f`` ... ``0xff``)."""

    __slots__ = ()


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    if n < 0x100:
        return bytes([major << 5 | 24, n])
    if n < 0x10000:
        return bytes([major << 5 | 25]) + struct.pack(">H", n)
    if n < 0x100000000:
        return bytes([major << 5 | 26]) + struct.pack(">I", n)
    if n < 0x10000000000000000:
        return bytes([major << 5 | 27]) + struct.pack(">Q", n)
    raise CBORError(f"integer {n} does not fit in 64 bits")


def _encode(x: object, out: list[bytes], depth: int) -> None:
    if depth > MAX_DEPTH:
        raise CBORError("nesting too deep")
    if x is True:
        out.append(b"\xf5")
    elif x is False:
        out.append(b"\xf4")
    elif x is None:
        out.append(b"\xf6")
    elif isinstance(x, int):
        out.append(_head(0, x) if x >= 0 else _head(1, -1 - x))
    elif isinstance(x, (bytes, bytearray, memoryview)):
        b = bytes(x)
        out.append(_head(2, len(b)))
        out.append(b)
    elif isinstance(x, str):
        b = x.encode("utf-8")
        out.append(_head(3, len(b)))
        out.append(b)
    elif isinstance(x, IndefiniteList):
        out.append(b"\x9f")
        for item in x:
            _encode(item, out, depth + 1)
        out.append(b"\xff")
    elif isinstance(x, (list, tuple)):
        out.append(_head(4, len(x)))
        for item in x:
            _encode(item, out, depth + 1)
    elif isinstance(x, dict):
        out.append(_head(5, len(x)))
        for k, v in x.items():
            _encode(k, out, depth + 1)
            _encode(v, out, depth + 1)
    elif isinstance(x, Tag):
        out.append(_head(6, x.tag))
        _encode(x.value, out, depth + 1)
    else:
        raise CBORError(f"cannot encode {type(x).__name__}")


def dumps(x: object) -> bytes:
    """Encode ``x``: minimal heads, definite lengths, maps in insertion order."""
    out: list[bytes] = []
    _encode(x, out, 0)
    return b"".join(out)


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

_BREAK = object()


class _Decoder:
    __slots__ = ("buf", "end", "indefinite")

    def __init__(self, buf: bytes, indefinite: bool) -> None:
        self.buf = buf
        self.end = len(buf)
        self.indefinite = indefinite

    def _take(self, i: int, n: int) -> int:
        if i + n > self.end:
            raise Incomplete
        return i + n

    def _arg(self, ai: int, i: int) -> tuple[int | None, int]:
        """The head's argument (``None`` for an indefinite length) and the next offset."""
        if ai < 24:
            return ai, i
        if ai <= 27:
            size = 1 << (ai - 24)
            j = self._take(i, size)
            return int.from_bytes(self.buf[i:j], "big"), j
        if ai == 31:
            return None, i
        raise CBORError(f"reserved additional information {ai}")

    def item(self, i: int, depth: int) -> tuple[object, int]:
        if depth > MAX_DEPTH:
            raise CBORError("nesting too deep")
        if i >= self.end:
            raise Incomplete
        ib = self.buf[i]
        major, ai = ib >> 5, ib & 31
        i += 1
        if major == 7:
            return self._simple(ai, i)
        n, i = self._arg(ai, i)
        if major == 0:
            if n is None:
                raise CBORError("indefinite-length unsigned integer")
            return n, i
        if major == 1:
            if n is None:
                raise CBORError("indefinite-length negative integer")
            return -1 - n, i
        if major in (2, 3):
            return self._string(major, n, i, depth)
        if major == 4:
            return self._array(n, i, depth)
        if major == 5:
            return self._map(n, i, depth)
        # major 6
        if n is None:
            raise CBORError("indefinite-length tag")
        v, i = self.item(i, depth + 1)
        if v is _BREAK:
            raise CBORError("break as a tagged item")
        return Tag(n, v), i

    def _simple(self, ai: int, i: int) -> tuple[object, int]:
        if ai == 20:
            return False, i
        if ai == 21:
            return True, i
        if ai == 22:
            return None, i
        if ai == 31:
            return _BREAK, i
        if ai in (25, 26, 27):
            raise CBORError("floats are outside the subset")
        raise CBORError(f"simple value {ai} is outside the subset")

    def _need_indefinite(self, what: str) -> None:
        if not self.indefinite:
            raise CBORError(f"indefinite-length {what} where the message needs a definite one")

    def _string(self, major: int, n: int | None, i: int, depth: int) -> tuple[object, int]:
        if n is not None:
            j = self._take(i, n)
            raw = self.buf[i:j]
            return (raw if major == 2 else _utf8(raw)), j
        self._need_indefinite("string")
        chunks = []
        while True:
            if i >= self.end:
                raise Incomplete
            if self.buf[i] == 0xFF:
                i += 1
                break
            if self.buf[i] >> 5 != major or self.buf[i] & 31 == 31:
                raise CBORError("an indefinite string chunk is not a definite string of its type")
            c, i = self.item(i, depth + 1)
            chunks.append(c)
        if major == 2:
            return b"".join(chunks), i  # type: ignore[arg-type]
        return "".join(chunks), i  # type: ignore[arg-type]

    def _array(self, n: int | None, i: int, depth: int) -> tuple[object, int]:
        out: list[object] = []
        if n is None:
            self._need_indefinite("array")
            while True:
                v, i = self.item(i, depth + 1)
                if v is _BREAK:
                    return out, i
                out.append(v)
        if n > self.end - i:
            # Each item takes at least one byte: a length the buffer cannot
            # hold is cut short (or garbage, caught by the caller's size limit).
            raise Incomplete
        for _ in range(n):
            v, i = self.item(i, depth + 1)
            if v is _BREAK:
                raise CBORError("break inside a definite-length array")
            out.append(v)
        return out, i

    def _map(self, n: int | None, i: int, depth: int) -> tuple[object, int]:
        out: dict[object, object] = {}
        count = 0
        if n is None:
            self._need_indefinite("map")
        elif 2 * n > self.end - i:
            raise Incomplete
        while n is None or count < n:
            k, i = self.item(i, depth + 1)
            if k is _BREAK:
                if n is None:
                    return out, i
                raise CBORError("break inside a definite-length map")
            v, i = self.item(i, depth + 1)
            if v is _BREAK:
                raise CBORError("break where a map value belongs")
            try:
                if k in out:
                    raise CBORError(f"duplicate map key {k!r}")
                out[k] = v
            except TypeError:
                raise CBORError(f"unhashable map key {type(k).__name__}") from None
            count += 1
        return out, i


def _utf8(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise CBORError(f"text string is not UTF-8: {e}") from None


def load_prefix(
    data: bytes | bytearray | memoryview, start: int = 0, *, indefinite: bool = False
) -> tuple[object, int]:
    """Decode the item at ``data[start:]``; return it and the offset just past it.

    Raises :class:`Incomplete` when ``data`` ends inside the item and
    :class:`CBORError` when it is malformed or outside the subset.
    """
    d = _Decoder(bytes(data), indefinite)
    v, end = d.item(start, 0)
    if v is _BREAK:
        raise CBORError("break outside an indefinite-length item")
    return v, end


def loads(data: bytes | bytearray | memoryview, *, indefinite: bool = False) -> object:
    """Decode exactly one item; trailing bytes or a cut-off item are a :class:`CBORError`."""
    try:
        v, end = load_prefix(data, 0, indefinite=indefinite)
    except Incomplete:
        raise CBORError("the data ends inside the item") from None
    if end != len(data):
        raise CBORError(f"{len(data) - end} trailing byte(s) after the item")
    return v
