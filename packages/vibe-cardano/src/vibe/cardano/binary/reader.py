"""CBOR token reader with cborg's acceptance rules (the layer under the versioned decoder).

cardano-ledger-binary wraps cborg (``Codec.CBOR.Decoding`` / ``Codec.CBOR.Read``):
every unversioned primitive in ``Cardano.Ledger.Binary.Decoding.Decoder`` is
``fromPlainDecoder C.decodeX`` (Decoder.hs:1368-1724). This module reproduces
what those cborg primitives accept and reject, token by token, over an
in-memory ``bytes`` buffer with byte offsets:

* integers: ``decodeWord*``/``decodeInt*`` accept any argument width (a value
  of 1 encoded as ``0x1801`` is fine); only the ``*Canonical`` variants demand
  the shortest form. Range checks follow the Haskell result type (``Word8`` ..
  ``Word64``, ``Int8`` .. ``Int64``; ``Word``/``Int`` are 64-bit);
* ``decodeInteger`` takes major types 0 and 1 and the bignum tags in their
  one-byte form only (``0xc2``/``0xc3``) followed by a *definite* byte string;
  leading zero bytes are accepted;
* additional information 28-30 is never a valid token;
* definite and indefinite containers, tags, simple values, half/single/double
  floats; text must be valid UTF-8.

The reader never recurses (LIVE-9: the preview chain carries values nested
thousands deep that the Haskell node accepts).

cborg is a Hackage dependency of cardano-ledger-binary and is not vendored.
The 11.2.4 build plan resolves it to cborg-0.2.10.0 (cardano-ledger-binary
needs ``>=0.2.10``, cardano-node ``^>=0.2.4``, and the Hackage index-state
predates 0.3.0.0). Behaviour that the ledger-binary wrappers do not show is
cited from that release's ``src/Codec/CBOR/Read.hs``: the token-type table
(``decodeTokenTypeTable``, Read.hs:1461-1501), ``tryConsumeInteger`` and
``readBigUInt``/``readBigNInt`` (Read.hs:1758-1849, 2667-2703; the
non-canonical ``ConsumeInteger`` never checks ``isBigIntRepCanonical``,
Read.hs:1030-1037), ``tryConsumeBytes`` (definite only, Read.hs:1853-1885),
``tryConsumeDouble`` (Read.hs:2412-2418) and ``tryConsumeSimple``
(``0xf8`` takes any byte, Read.hs:2429-2458). The 11.2.4 ledger oracle
confirmed the corpus rows that depend on these (m7.0.10,
``tests/binary/golden/primitive_decoders.oracle.jsonl``).
"""

from __future__ import annotations

import mmap
import struct
from typing import NoReturn

from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure, TokenType

__all__ = ["CborReader", "TOKEN_TYPES"]

_MAX_INT = (1 << 63) - 1
_MAX_WORD = (1 << 64) - 1

_UNPACK_HALF = struct.Struct(">e").unpack_from
_UNPACK_FLOAT = struct.Struct(">f").unpack_from
_UNPACK_DOUBLE = struct.Struct(">d").unpack_from


def _token_type_table() -> tuple[TokenType, ...]:
    """Build cborg's ``tokenTypeTable`` for a 64-bit machine (``Codec.CBOR.Read``)."""
    t: list[TokenType] = [TokenType.INVALID] * 256
    for major, small, wide, indef in (
        (0x00, TokenType.UINT, TokenType.UINT64, None),
        (0x20, TokenType.NINT, TokenType.NINT64, None),
        (0x40, TokenType.BYTES, TokenType.BYTES, TokenType.BYTES_INDEF),
        (0x60, TokenType.STRING, TokenType.STRING, TokenType.STRING_INDEF),
        (0x80, TokenType.LIST_LEN, TokenType.LIST_LEN64, TokenType.LIST_LEN_INDEF),
        (0xA0, TokenType.MAP_LEN, TokenType.MAP_LEN64, TokenType.MAP_LEN_INDEF),
        (0xC0, TokenType.TAG, TokenType.TAG64, None),
    ):
        for ai in range(0x1B):
            t[major + ai] = small
        t[major + 0x1B] = wide
        if indef is not None:
            t[major + 0x1F] = indef
    t[0xC2] = TokenType.INTEGER
    t[0xC3] = TokenType.INTEGER
    for b in range(0xE0, 0xF4):
        t[b] = TokenType.SIMPLE
    t[0xF4] = TokenType.BOOL
    t[0xF5] = TokenType.BOOL
    t[0xF6] = TokenType.NULL
    t[0xF7] = TokenType.SIMPLE
    t[0xF8] = TokenType.SIMPLE
    t[0xF9] = TokenType.FLOAT16
    t[0xFA] = TokenType.FLOAT32
    t[0xFB] = TokenType.FLOAT64
    t[0xFF] = TokenType.BREAK
    return tuple(t)


TOKEN_TYPES: tuple[TokenType, ...] = _token_type_table()
"""``TokenType`` of every initial byte, as cborg's ``peekTokenType`` reports it."""

_ARG_WIDTH = {24: 1, 25: 2, 26: 4, 27: 8}


class CborReader:
    """A cursor over a CBOR byte string with cborg's token semantics.

    Every ``decode_*`` method consumes exactly one token (or one token group,
    such as a definite byte string) and raises ``DecoderErrorDeserialiseFailure``
    when the next token is not of the expected kind, does not fit the result
    type, or runs past the end of the input. There is no backtracking: like a
    cborg ``Decoder``, a failure aborts the whole decode.

    Haskell: cborg ``Codec.CBOR.Decoding`` primitives as lifted by
    ``Cardano.Ledger.Binary.Decoding.Decoder`` (Decoder.hs:1368-1724).
    """

    __slots__ = ("_data", "_end", "_pos")

    def __init__(self, data: bytes | bytearray | memoryview | mmap.mmap, offset: int = 0) -> None:
        # Slices handed out by ``with_slice`` must be independent ``bytes`` so a
        # memoized value never pins a whole block buffer. An ``mmap`` (a snapshot
        # file, read-only) is read in place: indexing gives an ``int`` and slicing a
        # new ``bytes``, exactly as ``bytes`` does, so nothing below changes and the
        # file's pages stay file-backed (reclaimable) instead of a copy on the heap.
        self._data: bytes | mmap.mmap = (
            data if type(data) is bytes or type(data) is mmap.mmap else bytes(data)
        )
        self._end = len(self._data)
        self._pos = offset

    # ------------------------------------------------------------------
    # Failure and low-level helpers
    # ------------------------------------------------------------------

    def fail(self, message: str) -> NoReturn:
        """Abort the decode, like ``fail`` in a cborg ``Decoder``.

        The label is filled in by ``decode_full_decoder``.
        """
        raise DecoderErrorDeserialiseFailure("", self._pos, message)

    def _eof(self) -> NoReturn:
        self.fail("end of input")

    def _initial(self) -> int:
        p = self._pos
        if p >= self._end:
            self._eof()
        return self._data[p]

    def _arg(self, ib: int, what: str) -> int:
        """Consume the initial byte ``ib`` (already peeked) and its argument."""
        ai = ib & 0x1F
        p = self._pos + 1
        if ai < 24:
            self._pos = p
            return ai
        width = _ARG_WIDTH.get(ai)
        if width is None:
            self.fail(f"expected {what}")
        q = p + width
        if q > self._end:
            self._eof()
        self._pos = q
        return int.from_bytes(self._data[p:q], "big")

    def _arg_canonical(self, ib: int, what: str) -> int:
        """``_arg`` that also rejects a wider-than-necessary argument (cborg ``*Canonical``)."""
        ai = ib & 0x1F
        v = self._arg(ib, what)
        if (
            (ai == 24 and v < 24)
            or (ai == 25 and v <= 0xFF)
            or (ai == 26 and v <= 0xFFFF)
            or (ai == 27 and v <= 0xFFFFFFFF)
        ):
            self.fail(f"non-canonical {what}")
        return v

    def _take(self, n: int) -> bytes:
        p = self._pos
        q = p + n
        if q > self._end:
            self._eof()
        self._pos = q
        return self._data[p:q]

    # ------------------------------------------------------------------
    # Position and peeking
    # ------------------------------------------------------------------

    def offset(self) -> int:
        """Haskell: ``peekByteOffset`` (Decoder.hs:1716-1717)."""
        return self._pos

    def peek_available(self) -> int:
        """Bytes left in the input. Haskell: ``peekAvailable`` (Decoder.hs:1712-1713)."""
        return self._end - self._pos

    def at_end(self) -> bool:
        """True when the whole input has been consumed."""
        return self._pos >= self._end

    def peek_token_type(self) -> TokenType:
        """Haskell: ``peekTokenType`` (Decoder.hs:1720-1721); cborg ``tokenTypeTable``."""
        return TOKEN_TYPES[self._initial()]

    # ------------------------------------------------------------------
    # Unsigned and signed integers
    # ------------------------------------------------------------------

    def decode_word(self) -> int:
        """Major type 0, any width, up to 2^64-1. Haskell: ``decodeWord`` (Decoder.hs:1660-1661)."""
        ib = self._initial()
        if ib < 0x18:
            self._pos += 1
            return ib
        if ib > 0x1B:
            self.fail("expected word")
        return self._arg(ib, "word")

    def _bounded_word(self, limit: int, what: str) -> int:
        v = self.decode_word()
        if v > limit:
            self.fail(f"expected {what}")
        return v

    def decode_word8(self) -> int:
        """Haskell: ``decodeWord8`` (Decoder.hs:1688-1689); cborg range-checks the value."""
        return self._bounded_word(0xFF, "word8")

    def decode_word16(self) -> int:
        """Haskell: ``decodeWord16`` (Decoder.hs:1664-1665)."""
        return self._bounded_word(0xFFFF, "word16")

    def decode_word32(self) -> int:
        """Haskell: ``decodeWord32`` (Decoder.hs:1672-1673)."""
        return self._bounded_word(0xFFFFFFFF, "word32")

    def decode_word64(self) -> int:
        """Haskell: ``decodeWord64`` (Decoder.hs:1680-1681)."""
        return self.decode_word()

    def decode_word_canonical(self) -> int:
        """Shortest-form major type 0 only. Haskell: ``decodeWordCanonical`` (Decoder.hs:1696-1697)."""
        ib = self._initial()
        if ib > 0x1B:
            self.fail("expected word")
        return self._arg_canonical(ib, "word")

    def decode_neg_word(self) -> int:
        """Major type 1; returns the raw argument ``n`` of ``-1 - n``.

        Haskell: ``decodeNegWord`` (Decoder.hs:1515-1516).
        """
        ib = self._initial()
        if not 0x20 <= ib <= 0x3B:
            self.fail("expected negative int")
        return self._arg(ib, "negative int")

    def decode_int(self) -> int:
        """Major type 0 or 1 within ``[-2^63, 2^63-1]``. Haskell: ``decodeInt`` (Decoder.hs:1419-1420)."""
        ib = self._initial()
        if ib <= 0x1B:
            v = self._arg(ib, "int")
            if v > _MAX_INT:
                self.fail("expected int")
            return v
        if 0x20 <= ib <= 0x3B:
            n = self._arg(ib, "int")
            if n > _MAX_INT:
                self.fail("expected int")
            return -1 - n
        self.fail("expected int")

    def _bounded_int(self, bits: int, what: str) -> int:
        v = self.decode_int()
        lim = 1 << (bits - 1)
        if not -lim <= v < lim:
            self.fail(f"expected {what}")
        return v

    def decode_int8(self) -> int:
        """Haskell: ``decodeInt8`` (Decoder.hs:1447-1448)."""
        return self._bounded_int(8, "int8")

    def decode_int16(self) -> int:
        """Haskell: ``decodeInt16`` (Decoder.hs:1423-1424)."""
        return self._bounded_int(16, "int16")

    def decode_int32(self) -> int:
        """Haskell: ``decodeInt32`` (Decoder.hs:1431-1432)."""
        return self._bounded_int(32, "int32")

    def decode_int64(self) -> int:
        """Haskell: ``decodeInt64`` (Decoder.hs:1439-1440)."""
        return self.decode_int()

    def decode_integer(self) -> int:
        """Arbitrary-precision integer.

        Major types 0 and 1 at any width, or a bignum: the one-byte tag header
        ``0xc2`` (positive) / ``0xc3`` (negative) followed by a *definite* byte
        string, big-endian, leading zeros accepted. A bignum tag written in a
        wider header (``0xd8 0x02``) or an indefinite byte string is rejected,
        as cborg's ``tryConsumeInteger`` only matches ``0xc2``/``0xc3`` and
        ``tryConsumeBytes`` only definite strings.

        Haskell: ``decodeInteger`` (Decoder.hs:1459-1460) = cborg ``decodeInteger``.
        """
        ib = self._initial()
        if ib <= 0x1B:
            return self._arg(ib, "integer")
        if 0x20 <= ib <= 0x3B:
            return -1 - self._arg(ib, "integer")
        if ib == 0xC2 or ib == 0xC3:
            self._pos += 1
            hb = self._initial()
            if not 0x40 <= hb <= 0x5B:
                self.fail("expected integer")
            n = int.from_bytes(self._take(self._arg(hb, "integer")), "big")
            return n if ib == 0xC2 else -1 - n
        self.fail("expected integer")

    # ------------------------------------------------------------------
    # Floats and simple values
    # ------------------------------------------------------------------

    def decode_float(self) -> float:
        """Half or single precision. Haskell: ``decodeFloat`` (Decoder.hs:1407-1408)."""
        ib = self._initial()
        p = self._pos
        if ib == 0xF9:
            self._take(3)
            return _UNPACK_HALF(self._data, p + 1)[0]
        if ib == 0xFA:
            self._take(5)
            return _UNPACK_FLOAT(self._data, p + 1)[0]
        self.fail("expected float")

    def decode_double(self) -> float:
        """Half, single or double precision. Haskell: ``decodeDouble`` (Decoder.hs:1399-1400)."""
        ib = self._initial()
        if ib == 0xFB:
            p = self._pos
            self._take(9)
            return _UNPACK_DOUBLE(self._data, p + 1)[0]
        if ib == 0xF9 or ib == 0xFA:
            return self.decode_float()
        self.fail("expected double")

    def decode_bool(self) -> bool:
        """Haskell: ``decodeBool`` (Decoder.hs:1368-1369)."""
        ib = self._initial()
        if ib == 0xF5:
            self._pos += 1
            return True
        if ib == 0xF4:
            self._pos += 1
            return False
        self.fail("expected bool")

    def decode_null(self) -> None:
        """Haskell: ``decodeNull`` (Decoder.hs:1531-1532)."""
        if self._initial() != 0xF6:
            self.fail("expected null")
        self._pos += 1

    def decode_simple(self) -> int:
        """Simple value: ``0xe0``-``0xf7`` or ``0xf8 n``. Haskell: ``decodeSimple`` (Decoder.hs:1543-1544)."""
        ib = self._initial()
        if 0xE0 <= ib <= 0xF7:
            self._pos += 1
            return ib - 0xE0
        if ib == 0xF8:
            return self._take(2)[1]
        self.fail("expected simple")

    def decode_break_or(self) -> bool:
        """Consume a break (``0xff``) if it is next. Haskell: ``decodeBreakOr`` (Decoder.hs:1372-1373)."""
        if self._initial() == 0xFF:
            self._pos += 1
            return True
        return False

    # ------------------------------------------------------------------
    # Byte and text strings (cborg: definite only; indefinite start tokens apart)
    # ------------------------------------------------------------------

    def decode_bytes(self) -> bytes:
        """A definite-length byte string. Haskell: cborg ``decodeBytes`` (``Plain.decodeBytes``)."""
        ib = self._initial()
        if not 0x40 <= ib <= 0x5B:
            self.fail("expected bytes")
        n = self._arg(ib, "bytes")
        if n > _MAX_INT:
            self.fail("expected bytes")
        return self._take(n)

    def decode_bytes_indef(self) -> None:
        """The start of an indefinite byte string (``0x5f``). Haskell: ``decodeBytesIndef`` (Decoder.hs:1395-1396)."""
        if self._initial() != 0x5F:
            self.fail("expected indefinite bytes")
        self._pos += 1

    def decode_string(self) -> str:
        """A definite-length UTF-8 text string. Haskell: cborg ``decodeString``."""
        ib = self._initial()
        if not 0x60 <= ib <= 0x7B:
            self.fail("expected string")
        n = self._arg(ib, "string")
        if n > _MAX_INT:
            self.fail("expected string")
        raw = self._take(n)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            self.fail("invalid UTF-8")

    def decode_string_indef(self) -> None:
        """The start of an indefinite text string (``0x7f``). Haskell: ``decodeStringIndef`` (Decoder.hs:1567-1568)."""
        if self._initial() != 0x7F:
            self.fail("expected indefinite string")
        self._pos += 1

    # ------------------------------------------------------------------
    # Arrays, maps and tags
    # ------------------------------------------------------------------

    def _len(self, lo: int, what: str) -> int:
        ib = self._initial()
        if not lo <= ib <= lo + 0x1B:
            self.fail(f"expected {what}")
        n = self._arg(ib, what)
        if n > _MAX_INT:
            self.fail(f"expected {what}")
        return n

    def decode_list_len(self) -> int:
        """A definite array header, any width. Haskell: ``decodeListLen`` (Decoder.hs:1475-1476)."""
        return self._len(0x80, "list len")

    def decode_list_len_indef(self) -> None:
        """The start of an indefinite array (``0x9f``). Haskell: ``decodeListLenIndef`` (Decoder.hs:1487-1488)."""
        if self._initial() != 0x9F:
            self.fail("expected indefinite list")
        self._pos += 1

    def decode_list_len_or_indef(self) -> int | None:
        """``None`` for ``0x9f``. Haskell: ``decodeListLenOrIndef`` (Decoder.hs:1495-1496)."""
        if self._initial() == 0x9F:
            self._pos += 1
            return None
        return self._len(0x80, "list len or indef")

    def decode_list_len_of(self, n: int) -> None:
        """A definite array header of exactly ``n``. Haskell: ``decodeListLenOf`` (Decoder.hs:1491-1492)."""
        got = self.decode_list_len()
        if got != n:
            self.fail(f"expected list of length {n}")

    def decode_map_len(self) -> int:
        """A definite map header, any width. Haskell: ``decodeMapLen`` (Decoder.hs:1499-1500)."""
        return self._len(0xA0, "map len")

    def decode_map_len_indef(self) -> None:
        """The start of an indefinite map (``0xbf``). Haskell: ``decodeMapLenIndef`` (Decoder.hs:1507-1508)."""
        if self._initial() != 0xBF:
            self.fail("expected indefinite map")
        self._pos += 1

    def decode_map_len_or_indef(self) -> int | None:
        """``None`` for ``0xbf``. Haskell: ``decodeMapLenOrIndef`` (Decoder.hs:1511-1512)."""
        if self._initial() == 0xBF:
            self._pos += 1
            return None
        return self._len(0xA0, "map len or indef")

    def decode_tag(self) -> int:
        """A tag header, any width (``0xc2``/``0xc3`` included). Haskell: ``decodeTag`` (Decoder.hs:1632-1633)."""
        ib = self._initial()
        if not 0xC0 <= ib <= 0xDB:
            self.fail("expected tag")
        return self._arg(ib, "tag")

    def decode_tag64(self) -> int:
        """Haskell: ``decodeTag64`` (Decoder.hs:1636-1637)."""
        return self.decode_tag()

    # ------------------------------------------------------------------
    # Skipping
    # ------------------------------------------------------------------

    def skip_term(self) -> None:
        """Consume one complete data item without building it, iteratively.

        Accepts exactly what ``decode_term`` accepts.
        """
        from vibe.cardano.binary.term import decode_term

        decode_term(self, build=False)
