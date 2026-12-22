"""MemPack primitives: the binary format of the UTxO in the ledger state and in LedgerDB tables.

``Data.MemPack`` is the serialization library cardano-ledger uses for the in-memory
(and on-disk tables) form of ``TxIn`` and ``TxOut``: ``encodeMemPack`` wraps the
packed bytes in a CBOR byte string (``UTxOState`` encodes its UTxO map with MemPack
keys and values, LedgerDB tables do the same). This module ports the primitives the
ledger instances are built from:

* ``Word8``/``Word16``/``Word32``/``Word64``: fixed width, native byte order
  (little-endian on every platform cardano-node supports);
* ``VarLen``: big-endian groups of 7 bits, the high bit set on every byte but the
  last. Unpacking accepts redundant leading ``0x80`` bytes and only rejects a
  first byte whose spare bits are set once the maximum length is reached, so a
  non-minimal input decodes; packing always emits the minimal form;
* ``Length``: a ``VarLen Word`` that must not have the sign bit set and must not
  exceed the bytes left in the buffer;
* ``ShortByteString`` / ``ByteArray``: ``Length`` then the bytes;
* ``Tag``: one ``Word8``.

``unpack`` fails unless the whole buffer is consumed.

Haskell: ``Data.MemPack`` from the ``mempack`` package (0.2.2.1 on Hackage; it is
not vendored, the line numbers below are of ``src/Data/MemPack.hs`` in the
``mempack-0.2.2.1`` release tarball): ``MemPack Word8`` :574-590, ``Word16``
:592-608, ``Word64`` :628-645, ``ShortByteString`` :1051-1059,
``unpackGuardedLengthM`` :980-992, ``VarLen`` :1531-1648, ``Length`` :1658-1681,
``Tag`` :1694-1716, ``unpackWithFail`` (full consumption) :1477-1496. The CBOR
wrapping is ``encodeMemPack``/``decodeMemPack``
(vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding.hs:109-110,
vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:275-276).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

__all__ = [
    "MemPackError",
    "Packer",
    "Unpacker",
    "unpack_full",
    "var_len_size",
]

A = TypeVar("A")

_WORD_BITS = 64


class MemPackError(ValueError):
    """An ``unpackM`` failure (``SomeError`` in Haskell): malformed or short input."""


def var_len_size(x: int) -> int:
    """``packedVarLenByteCount``: bytes needed for ``x`` (MemPack.hs:1612-1619)."""
    bits = x.bit_length()
    q, r = divmod(bits, 7)
    if q == 0 and r == 0:
        return 1
    return q if r == 0 else q + 1


class Packer:
    """``Pack``: an append-only buffer."""

    __slots__ = ("buf",)

    def __init__(self) -> None:
        self.buf = bytearray()

    def tag(self, t: int) -> None:
        """``packTagM`` (MemPack.hs:1711-1713)."""
        self.buf.append(t)

    def word8(self, x: int) -> None:
        self.buf.append(x)

    def word16(self, x: int) -> None:
        self.buf += x.to_bytes(2, "little")

    def word64(self, x: int) -> None:
        self.buf += x.to_bytes(8, "little")

    def raw(self, b: bytes) -> None:
        """Fixed-size bytes with no length (``PackedBytes``, ``Hash``)."""
        self.buf += b

    def var_len(self, x: int) -> None:
        """``packM (VarLen x)``: 7-bit groups, most significant first (MemPack.hs:1621-1632)."""
        n = var_len_size(x)
        shift = (n - 1) * 7
        while shift > 0:
            self.buf.append(((x >> shift) & 0x7F) | 0x80)
            shift -= 7
        self.buf.append(x & 0x7F)

    def length(self, n: int) -> None:
        """``packM (Length n)`` = ``VarLen Word`` (MemPack.hs:1668-1672)."""
        self.var_len(n)

    def short_bytes(self, b: bytes) -> None:
        """``packM ShortByteString``: ``Length`` then the bytes (MemPack.hs:1051-1059)."""
        self.var_len(len(b))
        self.buf += b

    def result(self) -> bytes:
        return bytes(self.buf)


class Unpacker:
    """``Unpack``: a cursor over a buffer; every read checks the bytes left."""

    __slots__ = ("data", "pos")

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def _advance(self, n: int) -> int:
        """``guardAdvanceUnpack`` (MemPack.hs:1185-1199)."""
        i = self.pos
        if i + n > len(self.data):
            raise MemPackError(
                f"Ran out of bytes: reading {n} at offset {i} of a {len(self.data)} byte buffer"
            )
        self.pos = i + n
        return i

    def tag(self) -> int:
        """``unpackTagM``."""
        return self.data[self._advance(1)]

    word8 = tag

    def word16(self) -> int:
        i = self._advance(2)
        return int.from_bytes(self.data[i : i + 2], "little")

    def word64(self) -> int:
        i = self._advance(8)
        return int.from_bytes(self.data[i : i + 8], "little")

    def raw(self, n: int) -> bytes:
        i = self._advance(n)
        return self.data[i : i + n]

    def var_len(self, bits: int, name: str) -> int:
        """``unpackM :: VarLen WordN`` for ``bits`` in 16, 32 or 64 (MemPack.hs:1534-1611).

        At most ``ceil(bits / 7)`` bytes are read. If the last allowed byte is reached,
        the first byte must not carry bits beyond ``bits`` (``unpack7BitVarLenLast``).
        Leading ``0x80`` bytes are accepted.
        """
        max_bytes = -(-bits // 7)
        spare = max_bytes * 7 - bits
        # mask of the first byte's continuation bit plus the spare high bits
        mask = (0xFF << (7 - spare)) & 0xFF
        acc = 0
        first = 0
        for k in range(max_bytes):
            b = self.word8()
            if k == 0:
                first = b
            acc = (acc << 7) | (b & 0x7F)
            if not b & 0x80:
                if k == max_bytes - 1 and first & mask != 0x80:
                    raise MemPackError(
                        f"Unexpected bits for {name} were set in the first byte of "
                        f"'VarLen': 0x{first:x}"
                    )
                return acc
        raise MemPackError("Too many bytes.")

    def length(self) -> int:
        """``unpackM :: Length``: a ``VarLen Word``, sign bit clear (MemPack.hs:1673-1677)."""
        w = self.var_len(_WORD_BITS, "Word")
        if w >> (_WORD_BITS - 1):
            raise MemPackError(f"Attempt to unpack negative length was detected: {w - 2**64}")
        return w

    def short_bytes(self) -> bytes:
        """``unpackM :: ShortByteString`` (``unpackSizedByteArrayM``, MemPack.hs:1124-1159)."""
        n = self.length()
        return self.raw(n)

    def at_end(self) -> bool:
        return self.pos == len(self.data)


def unpack_full(name: str, unpacker: Callable[[Unpacker], A], data: bytes) -> A:
    """``unpackWithFail``: run ``unpacker`` and require the whole buffer to be consumed.

    Haskell: ``unpackWithFail`` / ``unpackFailNotFullyConsumed`` (MemPack.hs:1477-1500).
    """
    u = Unpacker(data)
    value = unpacker(u)
    if not u.at_end():
        raise MemPackError(
            f"Buffer of length {len(data)} was not fully consumed while unpacking {name}: "
            f"{u.pos} bytes read"
        )
    return value
