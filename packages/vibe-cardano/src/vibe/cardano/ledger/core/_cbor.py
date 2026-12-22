"""Interim cborg-compatible CBOR primitives for the ledger base types.

The ledger codecs must accept and reject exactly what Haskell's ``cborg``
decoder (driven by ``cardano-ledger-binary``) accepts and rejects. Generic
Python CBOR libraries hide the distinctions that matter here (definite vs
indefinite lengths, unsigned vs negative vs bignum integers, trailing bytes),
so this module implements the handful of ``cborg`` primitives the base types
need, token by token.

This is a stop-gap until the serialization system's
``vibe.cardano.binary.decoding`` (m7.1.1, the port of
``Cardano.Ledger.Binary.Decoding``) lands; then these codecs move onto it and
this module is deleted.

Semantics ported (cborg 0.2.x, ``Codec.CBOR.Decoding`` / ``Codec.CBOR.Read``):

* Integers in non-shortest form are accepted (``cborg`` is not canonical by
  default); additional-info values 28-30 are malformed.
* ``decodeWordN`` accepts major type 0 only and fails above ``maxBound``.
* ``decodeInteger`` accepts major types 0 and 1 and the bignum tags 2 and 3
  (definite byte string content).
* ``decodeListLenOrIndef``/``decodeMapLenOrIndef`` accept definite and
  indefinite arrays/maps; ``decodeMapLen`` accepts definite maps only;
  ``decodeBreakOr`` consumes a break code if present.
* Byte and text strings are definite only before protocol version 12 and
  definite-or-indefinite from 12 on (``decodeBytes``/``decodeString`` in
  vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:358-363,1555-1560).
* ``decodeFullDecoder`` fails when bytes are left over.
"""

from __future__ import annotations

__all__ = [
    "CborDecodeError",
    "Reader",
    "enc_bytes",
    "enc_integer",
    "enc_break",
    "enc_list_len",
    "enc_list_len_indef",
    "enc_map_len",
    "enc_map_len_indef",
    "enc_tag",
    "enc_text",
    "enc_uint",
]


class CborDecodeError(ValueError):
    """A ``DecoderError`` from ``decodeFullDecoder`` (malformed or rejected input)."""


# ---------------------------------------------------------------------------
# Encoding (cborg's encoder always emits the shortest head)
# ---------------------------------------------------------------------------


def _head(major: int, value: int) -> bytes:
    mt = major << 5
    if value < 24:
        return bytes([mt | value])
    if value < 0x100:
        return bytes([mt | 24, value])
    if value < 0x10000:
        return bytes([mt | 25]) + value.to_bytes(2, "big")
    if value < 0x100000000:
        return bytes([mt | 26]) + value.to_bytes(4, "big")
    return bytes([mt | 27]) + value.to_bytes(8, "big")


def enc_uint(value: int) -> bytes:
    """``encodeWord``/``encodeWord64``: major type 0, shortest form."""
    if not 0 <= value < 2**64:
        raise ValueError(f"{value} is not a Word64")
    return _head(0, value)


def enc_integer(value: int) -> bytes:
    """``encodeInteger``: uint, negative int, or bignum (tags 2/3) beyond 64 bits."""
    if 0 <= value < 2**64:
        return _head(0, value)
    if -(2**64) <= value < 0:
        return _head(1, -1 - value)
    if value > 0:
        payload = value.to_bytes((value.bit_length() + 7) // 8, "big")
        return _head(6, 2) + _head(2, len(payload)) + payload
    n = -1 - value
    payload = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return _head(6, 3) + _head(2, len(payload)) + payload


def enc_bytes(value: bytes) -> bytes:
    """``encodeBytes``: definite byte string."""
    return _head(2, len(value)) + value


def enc_text(value: str) -> bytes:
    """``encodeString``: definite UTF-8 text string."""
    raw = value.encode("utf-8")
    return _head(3, len(raw)) + raw


def enc_list_len(n: int) -> bytes:
    """``encodeListLen``: definite array header."""
    return _head(4, n)


def enc_list_len_indef() -> bytes:
    """``encodeListLenIndef``: indefinite array header."""
    return b"\x9f"


def enc_map_len(n: int) -> bytes:
    """``encodeMapLen``: definite map header."""
    return _head(5, n)


def enc_map_len_indef() -> bytes:
    """``encodeMapLenIndef``: indefinite map header."""
    return b"\xbf"


def enc_break() -> bytes:
    """``encodeBreak``."""
    return b"\xff"


def enc_tag(tag: int) -> bytes:
    """``encodeTag``."""
    return _head(6, tag)


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

_INDEF = -1


class Reader:
    """A position over one CBOR input, with ``cborg``-style primitive decoders.

    ``version`` is the decoder's major protocol version
    (``getDecoderVersion``); it switches the string decoders as Haskell does.
    """

    __slots__ = ("data", "pos", "version")

    def __init__(self, data: bytes, version: int) -> None:
        self.data = bytes(data)
        self.pos = 0
        self.version = version

    # -- low level ----------------------------------------------------------

    def _byte(self) -> int:
        if self.pos >= len(self.data):
            raise CborDecodeError("end of input")
        b = self.data[self.pos]
        self.pos += 1
        return b

    def _take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise CborDecodeError("end of input")
        out = self.data[self.pos : self.pos + n]
        self.pos += n
        return out

    def _peek(self) -> int:
        if self.pos >= len(self.data):
            raise CborDecodeError("end of input")
        return self.data[self.pos]

    def _head(self) -> tuple[int, int]:
        """Read an initial byte and argument; ``_INDEF`` for additional info 31."""
        ib = self._byte()
        major, ai = ib >> 5, ib & 0x1F
        if ai < 24:
            return major, ai
        if ai == 24:
            return major, self._byte()
        if ai == 25:
            return major, int.from_bytes(self._take(2), "big")
        if ai == 26:
            return major, int.from_bytes(self._take(4), "big")
        if ai == 27:
            return major, int.from_bytes(self._take(8), "big")
        if ai == 31 and major in (2, 3, 4, 5, 7):
            return major, _INDEF
        raise CborDecodeError(f"malformed initial byte 0x{ib:02x}")

    def finish(self) -> None:
        """``decodeFullDecoder``: no bytes may be left over."""
        if self.pos != len(self.data):
            raise CborDecodeError(f"{len(self.data) - self.pos} bytes left over")

    # -- primitives ---------------------------------------------------------

    def decode_word(self, max_value: int = 2**64 - 1) -> int:
        """``decodeWord``/``decodeWord8/16/32/64``: major type 0 within ``max_value``."""
        major, value = self._head()
        if major != 0 or value == _INDEF:
            raise CborDecodeError(f"expected unsigned integer, got major type {major}")
        if value > max_value:
            raise CborDecodeError(f"{value} exceeds {max_value}")
        return value

    def decode_integer(self) -> int:
        """``decodeInteger``: major 0, major 1, or a tag 2/3 bignum."""
        major, value = self._head()
        if major == 0:
            return value
        if major == 1:
            return -1 - value
        if major == 6 and value in (2, 3):
            bmajor, blen = self._head()
            if bmajor != 2 or blen == _INDEF:
                raise CborDecodeError("bignum content must be a definite byte string")
            n = int.from_bytes(self._take(blen), "big")
            return n if value == 2 else -1 - n
        raise CborDecodeError(f"expected integer, got major type {major}")

    def decode_int64(self) -> int:
        """``decodeInt64``: major 0 or 1 within ``Int64`` (no bignums)."""
        major, value = self._head()
        if major == 0 and value != _INDEF and value <= 2**63 - 1:
            return value
        if major == 1 and value != _INDEF and value <= 2**63 - 1:
            return -1 - value
        raise CborDecodeError(f"expected Int64, got major type {major}")

    def decode_list_len_or_indef(self) -> int | None:
        """``decodeListLenOrIndef``: the length, or ``None`` for an indefinite array."""
        major, value = self._head()
        if major != 4:
            raise CborDecodeError(f"expected list, got major type {major}")
        return None if value == _INDEF else value

    def decode_map_len_or_indef(self) -> int | None:
        """``decodeMapLenOrIndef``: the length, or ``None`` for an indefinite map."""
        major, value = self._head()
        if major != 5:
            raise CborDecodeError(f"expected map, got major type {major}")
        return None if value == _INDEF else value

    def decode_map_len(self) -> int:
        """``decodeMapLen``: a definite map header only."""
        length = self.decode_map_len_or_indef()
        if length is None:
            raise CborDecodeError("expected definite-length map")
        return length

    def decode_break_or(self) -> bool:
        """``decodeBreakOr``: consume a break code if it is next."""
        if self._peek() == 0xFF:
            self.pos += 1
            return True
        return False

    def decode_tag(self) -> int:
        """``decodeTag64``."""
        major, value = self._head()
        if major != 6:
            raise CborDecodeError(f"expected tag, got major type {major}")
        return value

    def _string_chunks(self, want_major: int) -> list[bytes]:
        """The raw chunks of a definite string (one chunk) or an indefinite one."""
        major, length = self._head()
        if major != want_major:
            raise CborDecodeError(f"expected major type {want_major}, got {major}")
        if length != _INDEF:
            return [self._take(length)]
        if self.version < 12:
            raise CborDecodeError("indefinite-length string before protocol version 12")
        chunks = []
        while not self.decode_break_or():
            cmajor, clen = self._head()
            if cmajor != want_major or clen == _INDEF:
                raise CborDecodeError("bad chunk in indefinite-length string")
            chunks.append(self._take(clen))
        return chunks

    def decode_bytes(self) -> bytes:
        """``decodeBytes`` (definite before v12; definite or indefinite from v12)."""
        return b"".join(self._string_chunks(2))

    def decode_string(self) -> str:
        """``decodeString``: UTF-8 text, same length rules as :meth:`decode_bytes`.

        An indefinite string is decoded chunk by chunk, each chunk as a
        definite UTF-8 string (``decodeStringIndefLen`` runs
        ``decodeStringDefinite`` per chunk, Decoder.hs:1573-1581), so a
        multi-byte character split across two chunks is rejected.
        """
        try:
            return "".join(c.decode("utf-8") for c in self._string_chunks(3))
        except UnicodeDecodeError as exc:
            raise CborDecodeError("invalid UTF-8 in text string") from exc

    def skip(self) -> None:
        """Skip one well-formed data item (``decodeTerm`` without building it)."""
        major, value = self._head()
        if major in (0, 1) or (major == 7 and value != _INDEF):
            return
        if major in (2, 3):
            if value != _INDEF:
                self._take(value)
                return
            while not self.decode_break_or():
                cmajor, clen = self._head()
                if cmajor != major or clen == _INDEF:
                    raise CborDecodeError("bad chunk in indefinite-length string")
                self._take(clen)
            return
        if major == 6:
            self.skip()
            return
        if major == 7:
            raise CborDecodeError("unexpected break")
        per_entry = 2 if major == 5 else 1
        if value == _INDEF:
            while not self.decode_break_or():
                for _ in range(per_entry):
                    self.skip()
        else:
            for _ in range(value * per_entry):
                self.skip()

    # -- ledger combinators ---------------------------------------------------

    def end_list_like(self, name: str, length: int | None, expected: int) -> None:
        """Tail of ``decodeListLikeT`` + ``matchSize`` (Decoder.hs:690-698, 1358-1366).

        Definite length must equal ``expected``; an indefinite list must end
        with a break ("Excess terms in array" otherwise).
        """
        if length is None:
            if not self.decode_break_or():
                raise CborDecodeError(f"{name}: Excess terms in array")
        elif length != expected:
            raise CborDecodeError(f"{name}: size mismatch, expected {expected}, got {length}")
