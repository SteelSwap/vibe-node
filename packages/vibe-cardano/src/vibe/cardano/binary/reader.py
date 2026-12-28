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

The heads themselves are parsed by ``cbor2.CBORTokenReader`` (the cbor2 6.x
fork, Rust core, m7.1.1c): it reads one RFC 8949 head at a time, with the
payload of a definite string, and reports absolute ``start``/``end`` offsets
and whether the argument is in preferred (shortest) form. It keeps no
container state, so nesting is entirely this module's business and nothing
recurses (LIVE-9: the preview chain carries values nested thousands deep
that the Haskell node accepts). The token reader is run with its defaults,
``allow_indefinite=True`` and ``allow_non_preferred=True``, because cborg's
non-canonical decoders accept both.

What stays here, because it is cborg's rule rather than RFC 8949's:

* the expected-type check on the initial byte, done before the token is
  read, so a wrong token fails as cborg does (``expected word`` and so on)
  rather than with whatever error its payload would raise;
* the cborg ``TokenType`` table (``0xc2``/``0xc3`` peek as ``TypeInteger``);
* bignums (a tag head plus a definite byte string, read as two tokens);
* ``0xf8 nn`` with ``nn < 32``: cborg's ``decodeSimple`` takes any byte after
  ``0xf8`` (Read.hs:2429-2458), RFC 8949 section 3.3 calls it not
  well-formed and cbor2 rejects it, so that one form is read by hand;
* half-precision floats are converted with ``struct`` from the token's
  argument bits, which keeps a signalling NaN's payload as the pure-Python
  reader did (cbor2's own conversion quiets it); single and double precision
  use the token's value, which is bit-identical to ``struct``.

cbor2 errors (``CBORDecodeError`` and its ``CBORDecodeEOF`` subclass) become
``DecoderErrorDeserialiseFailure`` with cborg's offset and message rather than
cbor2's (``read_token``): every malformed input therefore still surfaces as a
``DecoderError``, at the byte and with the words the Haskell node reports.
Range and length failures (``expected word8``, ``non-canonical word``,
``expected list len``) are reported at the failing token's start, as cborg
does.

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

from cbor2 import CBORDecodeEOF, CBORDecodeError, CBORToken, CBORTokenReader

from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure, TokenType

__all__ = ["CborReader", "TOKEN_TYPES"]

_MAX_INT = (1 << 63) - 1
_MAX_WORD = (1 << 64) - 1
# Head length (initial byte plus argument) by additional information 0-27.
_HEAD_LENGTH = (1,) * 24 + (2, 3, 5, 9)
# Head length by initial byte; 1 for additional information 28-31.
_HEAD_SIZE = tuple(_HEAD_LENGTH[ib & 0x1F] if ib & 0x1F <= 27 else 1 for ib in range(256))

_PACK_HALF_BITS = struct.Struct(">H").pack
_UNPACK_HALF = struct.Struct(">e").unpack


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


def half_from_bits(bits: int) -> float:
    """An IEEE 754 binary16 value from its 16 bits, as cborg's ``THalf`` holds it."""
    return _UNPACK_HALF(_PACK_HALF_BITS(bits))[0]


class CborReader:
    """A cursor over a CBOR byte string with cborg's token semantics.

    Every ``decode_*`` method consumes exactly one token (or one token group,
    such as a definite byte string) and raises ``DecoderErrorDeserialiseFailure``
    when the next token is not of the expected kind, does not fit the result
    type, or runs past the end of the input. There is no backtracking: like a
    cborg ``Decoder``, a failure aborts the whole decode.

    The cursor is a ``cbor2.CBORTokenReader`` over the same ``bytes`` object;
    its ``position`` is the offset of the next token.

    Haskell: cborg ``Codec.CBOR.Decoding`` primitives as lifted by
    ``Cardano.Ledger.Binary.Decoding.Decoder`` (Decoder.hs:1368-1724).
    """

    __slots__ = ("_data", "_end", "_tr")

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
        # CBORTokenReader keeps a reference to this bytes object (no copy).
        self._tr = CBORTokenReader(self._data, min(offset, self._end))

    # ------------------------------------------------------------------
    # Failure and low-level helpers
    # ------------------------------------------------------------------

    def fail(self, message: str) -> NoReturn:
        """Abort the decode, like ``fail`` in a cborg ``Decoder``.

        The label is filled in by ``decode_full_decoder``.
        """
        raise DecoderErrorDeserialiseFailure("", self._tr.position, message)

    def _fail_at(self, offset: int, message: str) -> NoReturn:
        raise DecoderErrorDeserialiseFailure("", offset, message)

    def _eof(self) -> NoReturn:
        self.fail("end of input")

    def _initial(self) -> int:
        """The initial byte of the next token, without consuming it.

        Fails with ``end of input`` at the token's start when the input ends
        inside the token's head, before any type check, because cborg does:
        the 11.2.4 ledger oracle answers ``decodeWord`` on ``3a00`` with
        ``DeserialiseFailure 0 "end of input"``, not ``expected word``
        (m7.1.1c fix; corpus row ``word-head-short-wrong-type``).
        """
        p = self._tr.position
        if p >= self._end:
            self._eof()
        ib = self._data[p]
        if p + _HEAD_SIZE[ib] > self._end:
            self._eof()
        return ib

    def _peek_byte(self) -> int:
        """The initial byte of the next token, needing only that byte (cborg ``peekTokenType``)."""
        p = self._tr.position
        if p >= self._end:
            self._eof()
        return self._data[p]

    def read_token(self) -> CBORToken:
        """Consume the next head (and a definite string's payload) as a ``CBORToken``.

        A cbor2 error becomes ``DecoderErrorDeserialiseFailure`` with cborg's
        offset and message, not cbor2's (cbor2 reports every failure at the
        token's start, in its own words):

        * input ending inside the head: ``end of input`` at the token's start;
        * a definite byte or text string whose head is complete but whose
          payload is cut short: ``end of input`` at the offset after the head,
          where cborg's ``tryConsumeBytes`` (Read.hs:1853-1885) and
          ``tryConsumeString`` stand when they ask for the payload;
        * a definite string longer than ``maxBound :: Int``: ``expected bytes``
          / ``expected string`` at the token's start;
        * invalid UTF-8 in a definite text string: ``invalid UTF8`` at the
          token's start (cborg ``decodeString``).

        All four were confirmed against the 11.2.4 ledger oracle (m7.1.1c fix;
        ``golden/primitive_decoders.oracle.jsonl``). Breaks are returned as
        tokens: whether a break is allowed where it stands is the caller's rule.
        """
        try:
            return self._tr.read_token()
        except CBORDecodeError as e:
            # A failed read leaves the position at the token's start.
            raise self._cborg_failure(self._tr.position, e) from e

    def _cborg_failure(self, p: int, e: CBORDecodeError) -> DecoderErrorDeserialiseFailure:
        """Map a cbor2 error on the token at ``p`` to cborg's ``DeserialiseFailure``."""
        data = self._data
        ib = data[p] if p < self._end else 0
        major, ai = ib >> 5, ib & 0x1F
        if (major == 2 or major == 3) and ai <= 27:
            hl = _HEAD_LENGTH[ai]
            if p + hl <= self._end:
                # The head is complete: the length is too large, the payload is
                # cut short, or (text only) the payload is not UTF-8.
                n = int.from_bytes(data[p + 1 : p + hl], "big") if hl > 1 else ai
                if n > _MAX_INT:
                    return DecoderErrorDeserialiseFailure(
                        "", p, "expected bytes" if major == 2 else "expected string"
                    )
                if isinstance(e, CBORDecodeEOF):
                    return DecoderErrorDeserialiseFailure("", p + hl, "end of input")
                if major == 3:
                    return DecoderErrorDeserialiseFailure("", p, "invalid UTF8")
        if isinstance(e, CBORDecodeEOF):
            return DecoderErrorDeserialiseFailure("", p, "end of input")
        return DecoderErrorDeserialiseFailure("", getattr(e, "offset", p), str(e))

    # ------------------------------------------------------------------
    # Position and peeking
    # ------------------------------------------------------------------

    def offset(self) -> int:
        """Haskell: ``peekByteOffset`` (Decoder.hs:1716-1717)."""
        return self._tr.position

    def peek_available(self) -> int:
        """Bytes left in the input. Haskell: ``peekAvailable`` (Decoder.hs:1712-1713)."""
        return self._end - self._tr.position

    def at_end(self) -> bool:
        """True when the whole input has been consumed."""
        return self._tr.position >= self._end

    def peek_token_type(self) -> TokenType:
        """Haskell: ``peekTokenType`` (Decoder.hs:1720-1721); cborg ``tokenTypeTable``."""
        return TOKEN_TYPES[self._peek_byte()]

    # ------------------------------------------------------------------
    # Unsigned and signed integers
    # ------------------------------------------------------------------

    def decode_word(self) -> int:
        """Major type 0, any width, up to 2^64-1. Haskell: ``decodeWord`` (Decoder.hs:1660-1661)."""
        if self._initial() > 0x1B:
            self.fail("expected word")
        return self.read_token().argument  # type: ignore[return-value]

    def _bounded_word(self, limit: int, what: str) -> int:
        # cborg names the sized decoder in both failures: a token that is not
        # an unsigned integer and one out of range are "expected word8" etc.
        # (11.2.4 oracle: a negative Byron header size is "expected word32").
        p = self._tr.position
        if self._initial() > 0x1B:
            self.fail(f"expected {what}")
        v = self.decode_word()
        if v > limit:
            self._fail_at(p, f"expected {what}")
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
        if self._initial() > 0x1B:
            self.fail("expected word")
        t = self.read_token()
        if not t.preferred:
            self._fail_at(t.start, "non-canonical word")
        return t.argument  # type: ignore[return-value]

    def decode_neg_word(self) -> int:
        """Major type 1; returns the raw argument ``n`` of ``-1 - n``.

        Haskell: ``decodeNegWord`` (Decoder.hs:1515-1516).
        """
        if not 0x20 <= self._initial() <= 0x3B:
            self.fail("expected negative int")
        return self.read_token().argument  # type: ignore[return-value]

    def decode_int(self) -> int:
        """Major type 0 or 1 within ``[-2^63, 2^63-1]``. Haskell: ``decodeInt`` (Decoder.hs:1419-1420)."""
        ib = self._initial()
        if ib <= 0x1B or 0x20 <= ib <= 0x3B:
            t = self.read_token()
            if t.argument > _MAX_INT:  # type: ignore[operator]
                self._fail_at(t.start, "expected int")
            return t.value
        self.fail("expected int")

    def _bounded_int(self, bits: int, what: str) -> int:
        p = self._tr.position
        v = self.decode_int()
        lim = 1 << (bits - 1)
        if not -lim <= v < lim:
            self._fail_at(p, f"expected {what}")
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
        if ib <= 0x1B or 0x20 <= ib <= 0x3B:
            return self.read_token().value
        if ib == 0xC2 or ib == 0xC3:
            p = self._tr.position
            self.read_token()
            if not 0x40 <= self._initial() <= 0x5B:
                # cborg matches the tag and its byte string as one token, so a
                # wrong token after the tag fails at the tag (oracle: ``c2f6``
                # fails at 0), and so does a length beyond ``maxBound :: Int``.
                self._fail_at(p, "expected integer")
            try:
                payload = self.read_token().value
            except DecoderErrorDeserialiseFailure as e:
                if e.message == "expected bytes":
                    self._fail_at(p, "expected integer")
                raise
            n = int.from_bytes(payload, "big")
            return n if ib == 0xC2 else -1 - n
        self.fail("expected integer")

    # ------------------------------------------------------------------
    # Floats and simple values
    # ------------------------------------------------------------------

    def decode_float(self) -> float:
        """Half or single precision. Haskell: ``decodeFloat`` (Decoder.hs:1407-1408)."""
        ib = self._initial()
        if ib == 0xF9:
            return half_from_bits(self.read_token().argument)  # type: ignore[arg-type]
        if ib == 0xFA:
            return self.read_token().value
        self.fail("expected float")

    def decode_double(self) -> float:
        """Half, single or double precision. Haskell: ``decodeDouble`` (Decoder.hs:1399-1400)."""
        ib = self._initial()
        if ib == 0xFB:
            return self.read_token().value
        if ib == 0xF9 or ib == 0xFA:
            return self.decode_float()
        self.fail("expected double")

    def decode_bool(self) -> bool:
        """Haskell: ``decodeBool`` (Decoder.hs:1368-1369)."""
        ib = self._initial()
        if ib == 0xF5 or ib == 0xF4:
            return self.read_token().value
        self.fail("expected bool")

    def decode_null(self) -> None:
        """Haskell: ``decodeNull`` (Decoder.hs:1531-1532)."""
        if self._initial() != 0xF6:
            self.fail("expected null")
        self.read_token()

    def decode_simple(self) -> int:
        """Simple value: ``0xe0``-``0xf7`` or ``0xf8 n``. Haskell: ``decodeSimple`` (Decoder.hs:1543-1544).

        ``0xf8`` followed by a byte below 32 is not well-formed CBOR (RFC 8949
        section 3.3) and cbor2 rejects it, but cborg's ``tryConsumeSimple``
        takes any byte (Read.hs:2429-2458), so that form is read here by hand.
        """
        ib = self._initial()
        if 0xE0 <= ib <= 0xF7:
            return self.read_token().argument  # type: ignore[return-value]
        if ib == 0xF8:
            p = self._tr.position  # ``_initial`` checked that both bytes are there
            nn = self._data[p + 1]
            if nn < 32:
                self._tr.position = p + 2
                return nn
            return self.read_token().argument  # type: ignore[return-value]
        self.fail("expected simple")

    def decode_break_or(self) -> bool:
        """Consume a break (``0xff``) if it is next. Haskell: ``decodeBreakOr`` (Decoder.hs:1372-1373)."""
        if self._initial() == 0xFF:
            self.read_token()
            return True
        return False

    # ------------------------------------------------------------------
    # Byte and text strings (cborg: definite only; indefinite start tokens apart)
    # ------------------------------------------------------------------

    def decode_bytes(self) -> bytes:
        """A definite-length byte string. Haskell: cborg ``decodeBytes`` (``Plain.decodeBytes``)."""
        if not 0x40 <= self._initial() <= 0x5B:
            self.fail("expected bytes")
        return self.read_token().value

    def decode_byte_array(self) -> bytes:
        """A definite-length byte string read as a ``ByteArray``: cborg ``decodeByteArray``.

        The same bytes as :meth:`decode_bytes`, but cborg's ``ConsumeByteArray`` fails
        with ``expected string``, not ``expected bytes``: on a token of another kind, on
        an indefinite-length byte string, and on a length above ``maxBound :: Int``.
        A payload cut short is still ``end of input``. ``decCBOR @ShortByteString``
        reads with it (cardano-ledger-binary DecCBOR.hs:428-431), so every address,
        account address and Plutus script read in CBOR fails this way; the 11.2.4
        ledger oracle gives
        ``expected string`` for a text, integer, null, array, map, tag 24 or
        indefinite-length byte string where address bytes are due (the fork's frozen
        ``conway_tx_decode.json``, rows ``s5 address item ...``).
        """
        if not 0x40 <= self._initial() <= 0x5B:
            self.fail("expected string")
        try:
            return self.read_token().value
        except DecoderErrorDeserialiseFailure as e:
            if e.message == "expected bytes":  # a length above maxBound :: Int
                raise DecoderErrorDeserialiseFailure("", e.offset, "expected string") from None
            raise

    def decode_bytes_indef(self) -> None:
        """The start of an indefinite byte string (``0x5f``). Haskell: ``decodeBytesIndef`` (Decoder.hs:1395-1396)."""
        if self._initial() != 0x5F:
            self.fail("expected bytes start")
        self.read_token()

    def decode_string(self) -> str:
        """A definite-length UTF-8 text string. Haskell: cborg ``decodeString``."""
        if not 0x60 <= self._initial() <= 0x7B:
            self.fail("expected string")
        return self.read_token().value

    def decode_string_indef(self) -> None:
        """The start of an indefinite text string (``0x7f``). Haskell: ``decodeStringIndef`` (Decoder.hs:1567-1568)."""
        if self._initial() != 0x7F:
            self.fail("expected string start")
        self.read_token()

    # ------------------------------------------------------------------
    # Arrays, maps and tags
    # ------------------------------------------------------------------

    def _len(self, lo: int, what: str) -> int:
        if not lo <= self._initial() <= lo + 0x1B:
            self.fail(f"expected {what}")
        t = self.read_token()
        n = t.argument
        if n > _MAX_INT:  # type: ignore[operator]
            self._fail_at(t.start, f"expected {what}")
        return n  # type: ignore[return-value]

    def decode_list_len(self) -> int:
        """A definite array header, any width. Haskell: ``decodeListLen`` (Decoder.hs:1475-1476)."""
        return self._len(0x80, "list len")

    def decode_list_len_indef(self) -> None:
        """The start of an indefinite array (``0x9f``). Haskell: ``decodeListLenIndef`` (Decoder.hs:1487-1488)."""
        if self._initial() != 0x9F:
            self.fail("expected list start")
        self.read_token()

    def decode_list_len_or_indef(self) -> int | None:
        """``None`` for ``0x9f``. Haskell: ``decodeListLenOrIndef`` (Decoder.hs:1495-1496)."""
        if self._initial() == 0x9F:
            self.read_token()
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
            self.fail("expected map start")
        self.read_token()

    def decode_map_len_or_indef(self) -> int | None:
        """``None`` for ``0xbf``. Haskell: ``decodeMapLenOrIndef`` (Decoder.hs:1511-1512)."""
        if self._initial() == 0xBF:
            self.read_token()
            return None
        return self._len(0xA0, "map len or indef")

    def decode_tag(self) -> int:
        """A tag header, any width (``0xc2``/``0xc3`` included). Haskell: ``decodeTag`` (Decoder.hs:1632-1633)."""
        if not 0xC0 <= self._initial() <= 0xDB:
            self.fail("expected tag")
        return self.read_token().argument  # type: ignore[return-value]

    def decode_tag64(self) -> int:
        """Haskell: ``decodeTag64`` (Decoder.hs:1636-1637)."""
        return self.decode_tag()

    # ------------------------------------------------------------------
    # Skipping
    # ------------------------------------------------------------------

    def skip_term(self) -> None:
        """Consume one complete data item without building it, iteratively.

        Accepts exactly what ``decode_term`` accepts. This is deliberately not
        ``CBORTokenReader.skip_item``: that one follows RFC 8949 (it rejects
        ``0xf8 nn`` below 32 and takes any tag content after ``0xc2``/``0xc3``),
        while cborg's ``decodeTerm`` reads a bignum's byte string and takes any
        simple byte.
        """
        from vibe.cardano.binary.term import decode_term

        decode_term(self, build=False)

    def skip_well_formed(self) -> None:
        """Consume one well-formed data item (RFC 8949 section 3) without judging it.

        For slicing out an item that another decoder then decodes in full (the
        pycardano fork's transaction decoder, m7.1.11): unlike :meth:`skip_term` it
        applies none of ``decodeTerm``'s rules, so it passes what the item's own
        decoder may accept, such as plutus-core ``decodeData``'s bignum over
        indefinite byte chunks. It is ``CBORTokenReader.skip_item``; its one stricter
        point, ``0xf8 nn`` below 32, is refused by every ledger decoder that reads a
        simple value (``decodeBool``, ``decodeNull``).

        Input that ends inside the item fails where cborg does, at the token the
        input ends in (``end of input`` at that token's start, or after the head
        of a definite string whose payload is cut short), not at the item's
        start: a typed cborg decoder reads the item token by token and stops at
        the first token it cannot complete (cborg ``Codec.CBOR.Read``, e.g.
        ``tryConsumeBytes``, Read.hs:1853-1885). The tokens are
        walked again with :meth:`read_token`, which maps each failure to cborg's
        offset and message; no ``decodeTerm`` rule is applied on the way.

        Raises:
            DecoderErrorDeserialiseFailure: the item is not well-formed (at the
                offending head) or the input ends inside it (``end of input``).
        """
        start = self._tr.position
        try:
            self._tr.skip_item()
        except CBORDecodeEOF:
            self._fail_at_cut(start)
        except CBORDecodeError as e:
            self._fail_at(getattr(e, "offset", self._tr.position), str(e))

    def _fail_at_cut(self, start: int) -> NoReturn:
        """The cborg failure of an item at ``start`` that the input ends inside.

        ``skip_item`` met no malformed head before the input ran out, so every
        token from ``start`` to the end of the input belongs to the item: reading
        them in turn ends in the failure of the token the input is cut in (at the
        end itself, ``end of input`` at the input's length).
        """
        self._tr.position = start
        while True:
            self.read_token()
