"""Versioned CBOR encoder for the ledger-state codecs (interim).

A port of the parts of ``Cardano.Ledger.Binary.Encoding.Encoder`` the ledger state
needs: cborg's shortest-form token writers plus the version-dependent collection
encoders. Haskell's ``Map`` and ``Set`` iterate in ascending ``Ord``; Python maps do
not, so the collection writers take the Haskell ``Ord`` as a sort key.

Version rules (Encoder.hs):

* ``encodeMap`` / ``encodeVMap`` (:396-439): from version 2 a map of more than
  ``lengthThreshold`` = 23 entries is indefinite-length, otherwise definite.
* ``encodeSet`` (:466-480): the same length rule; tag 258 from version 9 (and below 2).
* ``encodeSeq`` / ``encodeStrictSeq`` (:510-518): the same length rule at every version;
  ``encodeList`` (:499-508) too from version 2, always indefinite below.
* ``encodeRational`` (EncCBOR ``Rational``): tag 30 from version 9.

The serialization system (S1) owns a general encoder; once it lands these codecs
move onto it and this module goes.

Haskell: vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/Encoder.hs,
vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/EncCBOR.hs.
"""

from __future__ import annotations

import struct
from collections.abc import Callable, Iterable, Mapping
from fractions import Fraction
from typing import Any, TypeVar

from vibe.cardano.ledger.core.state.state_map import StateMap, StateSet

__all__ = ["Enc", "LENGTH_THRESHOLD"]

K = TypeVar("K")
V = TypeVar("V")
A = TypeVar("A")

LENGTH_THRESHOLD = 23
"""``lengthThreshold`` (Encoder.hs:441-443)."""

_SET_TAG = 258


def _head(buf: bytearray, major: int, value: int) -> None:
    mt = major << 5
    if value < 24:
        buf.append(mt | value)
    elif value < 0x100:
        buf += bytes((mt | 24, value))
    elif value < 0x10000:
        buf.append(mt | 25)
        buf += value.to_bytes(2, "big")
    elif value < 0x100000000:
        buf.append(mt | 26)
        buf += value.to_bytes(4, "big")
    else:
        buf.append(mt | 27)
        buf += value.to_bytes(8, "big")


class Enc:
    """An ``Encoding`` being built at a fixed protocol ``version``."""

    __slots__ = ("buf", "version")

    def __init__(self, version: int) -> None:
        self.version = version
        self.buf = bytearray()

    def result(self) -> bytes:
        return bytes(self.buf)

    # -- tokens --------------------------------------------------------------

    def word(self, x: int) -> None:
        """``encodeWord``..``encodeWord64``."""
        if not 0 <= x < 2**64:
            raise ValueError(f"{x} is not a Word64")
        _head(self.buf, 0, x)

    def integer(self, x: int) -> None:
        """``encodeInteger``: uint, negative int, or bignum beyond 64 bits."""
        if 0 <= x < 2**64:
            _head(self.buf, 0, x)
        elif -(2**64) <= x < 0:
            _head(self.buf, 1, -1 - x)
        else:
            n = x if x > 0 else -1 - x
            payload = n.to_bytes((n.bit_length() + 7) // 8, "big")
            _head(self.buf, 6, 2 if x > 0 else 3)
            _head(self.buf, 2, len(payload))
            self.buf += payload

    def bytes_(self, b: bytes) -> None:
        _head(self.buf, 2, len(b))
        self.buf += b

    def text(self, s: str) -> None:
        raw = s.encode("utf-8")
        _head(self.buf, 3, len(raw))
        self.buf += raw

    def list_len(self, n: int) -> None:
        _head(self.buf, 4, n)

    def map_len(self, n: int) -> None:
        _head(self.buf, 5, n)

    def tag(self, t: int) -> None:
        _head(self.buf, 6, t)

    def null(self) -> None:
        self.buf.append(0xF6)

    def bool_(self, b: bool) -> None:
        self.buf.append(0xF5 if b else 0xF4)

    def float32(self, x: float) -> None:
        """``encodeFloat``: cborg writes a single-precision float (``TkFloat32``)."""
        self.buf.append(0xFA)
        self.buf += struct.pack(">f", x)

    def raw(self, b: bytes) -> None:
        """``encodePreEncoded``."""
        self.buf += b

    # -- composites ------------------------------------------------------------

    def rational(self, r: Fraction) -> None:
        """``EncCBOR Rational``: ``[n, d]``, tagged 30 from version 9."""
        if self.version >= 9:
            self.tag(30)
        self.list_len(2)
        self.integer(r.numerator)
        self.integer(r.denominator)

    def _var_len(self, major: int, n: int, body: Callable[[], None]) -> None:
        if self.version >= 2 and n > LENGTH_THRESHOLD:
            self.buf.append((major << 5) | 31)
            body()
            self.buf.append(0xFF)
        else:
            _head(self.buf, major, n)
            body()

    def map_(
        self,
        m: Mapping[K, V],
        enc_key: Callable[[Enc, K], None],
        enc_value: Callable[[Enc, V], None],
        key: Callable[[K], Any] | None = None,
    ) -> None:
        """``encodeMap`` / ``encodeVMap``: entries in ascending Haskell ``Ord`` (``key``).

        A ``StateMap`` whose ``key_order`` is ``key`` is scanned with its own
        ``ordered_items`` (a store streams it) instead of being sorted here.
        """
        if isinstance(m, StateMap) and key is not None and m.key_order is key:
            self.map_ascending(len(m), m.ordered_items(), enc_key, enc_value)
            return
        items = sorted(
            m.items(), key=(lambda kv: kv[0]) if key is None else (lambda kv: key(kv[0]))
        )
        self.map_ascending(len(items), items, enc_key, enc_value)

    def map_ascending(
        self,
        n: int,
        items: Iterable[tuple[K, V]],
        enc_key: Callable[[Enc, K], None],
        enc_value: Callable[[Enc, V], None],
    ) -> None:
        """``encodeMap`` of ``n`` entries that ``items`` yields already in ascending ``Ord``.

        Streams ``items`` (a ledger table is never collected into a list); fails if
        it yields a different number of entries than ``n``.
        """

        def body() -> None:
            count = 0
            for k, v in items:
                enc_key(self, k)
                enc_value(self, v)
                count += 1
            if count != n:
                raise ValueError(f"map_ascending: header says {n} entries, got {count}")

        if self.version >= 2:
            self._var_len(5, n, body)
        else:
            self.map_len(n)
            body()

    def set_(
        self,
        s: Iterable[A],
        enc_elem: Callable[[Enc, A], None],
        key: Callable[[A], Any] | None = None,
    ) -> None:
        """``encodeSet``: ascending Haskell ``Ord``; tag 258 from version 9 and below 2.

        A ``StateSet`` whose ``key_order`` is ``key`` is scanned with its own
        ``ordered`` (a store streams it) instead of being sorted here.
        """
        if isinstance(s, StateSet) and key is not None and s.key_order is key:
            n = len(s)
            items: Iterable[A] = s.ordered()
        else:
            items = sorted(s, key=key)  # type: ignore[arg-type]
            n = len(items)  # type: ignore[arg-type]

        def body() -> None:
            count = 0
            for x in items:
                enc_elem(self, x)
                count += 1
            if count != n:
                raise ValueError(f"set_: header says {n} elements, got {count}")

        if self.version >= 9 or self.version < 2:
            self.tag(_SET_TAG)
        if self.version >= 2:
            self._var_len(4, n, body)
        else:
            self.list_len(n)
            body()

    def seq(self, xs: Iterable[A], enc_elem: Callable[[Enc, A], None]) -> None:
        """``encodeSeq`` / ``encodeStrictSeq``: insertion order, variable length above 23."""
        items = list(xs)

        def body() -> None:
            for x in items:
                enc_elem(self, x)

        self._var_len(4, len(items), body)

    def list_(self, xs: Iterable[A], enc_elem: Callable[[Enc, A], None]) -> None:
        """``encodeList`` (Encoder.hs:499-508): as ``seq`` from version 2, always indefinite below."""
        items = list(xs)
        if self.version < 2:
            self.buf.append(0x9F)
            for x in items:
                enc_elem(self, x)
            self.buf.append(0xFF)
            return
        self.seq(items, enc_elem)

    def strict_maybe(self, x: A | None, enc: Callable[[Enc, A], None]) -> None:
        """``encodeStrictMaybe``: ``[]`` or ``[x]``."""
        if x is None:
            self.list_len(0)
        else:
            self.list_len(1)
            enc(self, x)

    def null_maybe(self, x: A | None, enc: Callable[[Enc, A], None]) -> None:
        """``encodeNullMaybe`` / ``encodeNullStrictMaybe``: ``null`` or the value."""
        if x is None:
            self.null()
        else:
            enc(self, x)
