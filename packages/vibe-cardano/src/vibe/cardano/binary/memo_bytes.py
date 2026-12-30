"""Original-bytes memoization: the contract for ``Cardano.Ledger.MemoBytes``.

Every hash the ledger computes (TxId, script integrity, auxiliary data, header
hash) is taken over the bytes the value was *received* in, never over a
re-encoding. ``MemoBytes`` pairs a decoded value with those bytes:

* a decoder memoizes the exact slice it consumed (``decode_memoized``, through
  ``Decoder.with_slice``), however non-canonical the encoding was;
* a value vibe builds itself (forging, tests) is serialised once at a version
  and memoizes those bytes (``mk_memoized``);
* re-encoding a ``MemoBytes`` splices its bytes back unchanged
  (``enc_cbor`` = ``encodePreEncoded``), and ``safe_hash`` is Blake2b-256 of them.

The bytes are always a ``bytes`` copy, never a ``memoryview`` into the block
or message they came from, so a UTxO or mempool entry never keeps a whole
block buffer alive (Haskell copies into a ``ShortByteString`` for the same
reason: ``mkMemoBytesForce``, Internal.hs:234-240).

Haskell counterparts (11.2.4 pins):

* ``Cardano.Ledger.MemoBytes`` / ``Cardano.Ledger.MemoBytes.Internal``:
  vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/MemoBytes/Internal.hs
* ``Cardano.Ledger.Hashes`` (``SafeHash``, ``SafeToHash``, ``HashAnnotated``):
  vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Hashes.hs

This is a contract module (imports only the standard library and other
contracts); the encoder and coders it needs are imported lazily.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic, NewType, Protocol, TypeVar

from vibe.cardano.binary.decoding import Decoder, Version, decode_full_decoder

__haskell_api__ = "Cardano.Ledger.MemoBytes"

__all__ = [
    "MemoBytes",
    "Memoized",
    "SafeHash",
    "SafeToHash",
    "cast_safe_hash",
    "contents_eq",
    "decode_memo_bytes",
    "decode_memoized",
    "eq_raw_type",
    "extract_hash",
    "get_memo_bytes_hash",
    "get_memo_bytes_type",
    "get_memo_raw_bytes",
    "get_memo_raw_type",
    "get_memo_safe_hash",
    "hash_annotated",
    "memo_bytes",
    "mk_memo_bytes",
    "mk_memoized",
    "original_bytes",
    "original_bytes_size",
    "unsafe_make_safe_hash",
]

T = TypeVar("T")
RawT_co = TypeVar("RawT_co", covariant=True)

SafeHash = NewType("SafeHash", bytes)
"""A 32-byte Blake2b-256 hash taken over original bytes.

Haskell: ``newtype SafeHash i = SafeHash (Hash.Hash HASH i)`` with ``type HASH =
Blake2b_256`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Hashes.hs:121,309).
The phantom index ``i`` (``EraIndependentTxBody`` etc.) is not modelled; the
named ``NewType``s in ``vibe.cardano.ledger.core.keys`` and
``vibe.cardano.ledger.core.tx_in`` carry that distinction instead.
"""


def _blake2b_256(b: bytes) -> SafeHash:
    return SafeHash(hashlib.blake2b(b, digest_size=32).digest())


@dataclass(frozen=True, slots=True)
class MemoBytes(Generic[T]):
    """A decoded value together with the exact bytes it was decoded from.

    Equality compares both the bytes and the value, as Haskell's ``Eq`` instance
    does (Internal.hs:183-185); ordering compares the bytes first, then the
    value (``Ord``, Internal.hs:187-189). The hash is not stored: ``safe_hash``
    computes it from ``original_bytes`` (Haskell memoizes it lazily in ``mbHash``).

    Haskell: ``data MemoBytes t = MemoBytes {mbRawType, mbBytes, mbHash}``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/MemoBytes/Internal.hs:112-116).

    Attributes:
        raw_type: The decoded value (``mbRawType``).
        original_bytes: The bytes it was decoded from or encoded to (``mbBytes``,
            exposed through ``SafeToHash.originalBytes``, Internal.hs:199-202).
            Always ``bytes``: a ``bytearray`` or ``memoryview`` is copied.
    """

    raw_type: T
    original_bytes: bytes

    def __post_init__(self) -> None:
        if type(self.original_bytes) is not bytes:
            object.__setattr__(self, "original_bytes", bytes(self.original_bytes))

    def safe_hash(self) -> SafeHash:
        """Blake2b-256 of ``original_bytes``.

        Haskell: ``mbHash``, computed by ``mkMemoBytesStrict`` through
        ``makeHashWithExplicitProxys`` (Internal.hs:216-222; Hashes.hs:347-359), and
        read by ``getMemoSafeHash`` (Internal.hs:308-309).
        """
        return _blake2b_256(self.original_bytes)

    def original_bytes_size(self) -> int:
        """Length of ``original_bytes``.

        Haskell: ``SafeToHash.originalBytesSize`` for ``MemoBytes``
        (Internal.hs:199-202).
        """
        return len(self.original_bytes)

    def enc_cbor(self, e: Any) -> None:
        """Write the original bytes back unchanged.

        Haskell: ``instance EncCBOR (MemoBytes t)`` = ``encodePreEncoded``
        (Internal.hs:167-168).
        """
        e.encode_pre_encoded(self.original_bytes)

    def _key(self) -> tuple[bytes, Any]:
        return (self.original_bytes, self.raw_type)

    def __lt__(self, other: MemoBytes[T]) -> bool:
        return self._key() < other._key()

    def __le__(self, other: MemoBytes[T]) -> bool:
        return self._key() <= other._key()

    def __gt__(self, other: MemoBytes[T]) -> bool:
        return self._key() > other._key()

    def __ge__(self, other: MemoBytes[T]) -> bool:
        return self._key() >= other._key()


class Memoized(Protocol[RawT_co]):
    """A type that is a ``MemoBytes`` of its raw form (a Haskell newtype over it).

    Concrete memoized types (``ConwayTxBody``, ``AlonzoTxWits``, ``Header``, ...)
    expose their ``MemoBytes`` through ``memo``.

    Haskell: ``class Memoized t`` with ``getMemoBytes`` / ``wrapMemoBytes``
    (Internal.hs:272-294); ``getMemoRawType`` (Internal.hs:312-313).
    """

    @property
    def memo(self) -> MemoBytes[RawT_co]:
        """Haskell: ``getMemoBytes``."""
        ...


def mk_memo_bytes(raw_type: T, original_bytes: bytes) -> MemoBytes[T]:
    """Pair a value with bytes the caller vouches for (no re-encoding).

    The bytes are copied to ``bytes`` (``mkMemoBytesForce``). Like the Haskell
    constructor this is unchecked; decoders call it with the slice they consumed.

    Haskell: ``mkMemoBytes`` / ``mkMemoBytesStrict`` / ``mkMemoBytesForce``
    (Internal.hs:212-240).
    """
    return MemoBytes(raw_type, bytes(original_bytes))


def mk_memoized(version: Version, raw_type: T) -> MemoBytes[T]:
    """Serialise ``raw_type`` at ``version`` and memoize those bytes.

    Used when vibe builds a value itself (forging, tests), never when it received
    the bytes. ``raw_type`` must have an ``EncCBOR`` encoder (an ``enc_cbor``
    method, or a primitive ``vibe.cardano.binary.encoder.enc_cbor`` knows);
    the bytes are what cborg writes (``serialize``).

    Haskell: ``mkMemoized :: Version -> RawType t -> t`` (Internal.hs:296-297);
    ``mkMemoizedEra`` uses the era's ``eraProtVerLow`` (Internal.hs:299-300).
    """
    from vibe.cardano.binary.encoder import serialize

    return MemoBytes(raw_type, serialize(version, raw_type))


def memo_bytes(version: Version, coder: Any) -> MemoBytes[Any]:
    """Memoize the value a Coders ``Encode`` describes, with its bytes at ``version``.

    Haskell: ``memoBytes v t = mkMemoBytes (runE t) (serialize v (encode t))``
    (Internal.hs:244-245).
    """
    from vibe.cardano.binary.coders import encode, run_e
    from vibe.cardano.binary.encoder import serialize_encoding

    return MemoBytes(run_e(coder), serialize_encoding(version, lambda e: encode(e, coder)))


def decode_memoized(d: Decoder, raw_decoder: Callable[[Decoder], T]) -> MemoBytes[T]:
    """Decode a raw value and memoize the exact slice it was decoded from.

    Haskell: ``decodeMemoized`` (Internal.hs:302-306): ``decodeAnnotated`` then
    ``mkMemoBytesForce``; also the ``DecCBOR (Annotator (MemoBytes t))``
    instance (Internal.hs:174-181), which slices the same bytes.
    """
    value, raw = d.with_slice(raw_decoder)
    return MemoBytes(value, bytes(raw))


def decode_memo_bytes(
    version: Version, data: bytes, raw_decoder: Callable[[Decoder], T], label: str = "MemoBytes"
) -> MemoBytes[T]:
    """Decode all of ``data`` as a memoized value (the MemPack ``unpackMemoBytesM`` path).

    Raises the ``decode_full_decoder`` errors on a bad or partial decode.

    Haskell: ``decodeMemoBytes v bs`` = ``decodeFullAnnotator v (typeRep) decCBOR``
    (Internal.hs:145-160).
    """
    return decode_full_decoder(version, label, lambda d: decode_memoized(d, raw_decoder), data)


def get_memo_raw_type(t: Memoized[T]) -> T:
    """The decoded value inside a memoized type (a plain field projection).

    Haskell: ``getMemoRawType`` (Internal.hs:312-313).
    """
    return t.memo.raw_type


def get_memo_safe_hash(t: Memoized[Any]) -> SafeHash:
    """Haskell: ``getMemoSafeHash`` (Internal.hs:308-309)."""
    return t.memo.safe_hash()


def get_memo_raw_bytes(t: Memoized[Any]) -> bytes:
    """Haskell: ``getMemoRawBytes`` (Internal.hs:316-317)."""
    return t.memo.original_bytes


def get_memo_bytes_type(m: MemoBytes[T]) -> T:
    """Haskell: ``getMemoBytesType`` (Internal.hs:264-265)."""
    return m.raw_type


def get_memo_bytes_hash(m: MemoBytes[Any]) -> SafeHash:
    """Haskell: ``getMemoBytesHash`` (Internal.hs:268-269)."""
    return m.safe_hash()


def contents_eq(x: MemoBytes[Any], y: MemoBytes[Any]) -> bool:
    """Equal values, whatever their bytes. Haskell: ``contentsEq`` (Internal.hs:260-261)."""
    return x.raw_type == y.raw_type


def eq_raw_type(x: Memoized[Any], y: Memoized[Any]) -> bool:
    """Haskell: ``eqRawType`` (Internal.hs:328-334)."""
    return x.memo.raw_type == y.memo.raw_type


# ---------------------------------------------------------------------------
# SafeToHash / HashAnnotated (Hashes.hs:309-398)
# ---------------------------------------------------------------------------


class SafeToHash(Protocol):
    """A value that keeps its own serialisation. Haskell: ``class SafeToHash t`` (Hashes.hs:347-356).

    ``MemoBytes`` and every ``Memoized`` type qualify; so do ``bytes``
    (``instance SafeToHash ByteString``) through ``original_bytes``.
    """

    @property
    def original_bytes(self) -> bytes:
        """Haskell: ``originalBytes``."""
        ...


def original_bytes(x: object) -> bytes:
    """The bytes a value is hashed over. Haskell: ``originalBytes`` (Hashes.hs:349).

    ``bytes`` are their own serialisation; a ``Memoized`` type gives its
    ``memo``'s bytes; anything else must have an ``original_bytes`` attribute.
    """
    if isinstance(x, bytes):
        return x
    memo = getattr(x, "memo", None)
    if isinstance(memo, MemoBytes):
        return memo.original_bytes
    return x.original_bytes  # type: ignore[attr-defined]


def original_bytes_size(x: object) -> int:
    """Haskell: ``originalBytesSize`` (Hashes.hs:351-352)."""
    return len(original_bytes(x))


def hash_annotated(x: object) -> SafeHash:
    """Blake2b-256 of ``original_bytes(x)``.

    Haskell: ``hashAnnotated`` = ``makeHashWithExplicitProxys`` (Hashes.hs:354-381).
    """
    return _blake2b_256(original_bytes(x))


def extract_hash(h: SafeHash) -> bytes:
    """Haskell: ``extractHash`` (Hashes.hs:328-329)."""
    return bytes(h)


def unsafe_make_safe_hash(h: bytes) -> SafeHash:
    """A ``SafeHash`` from 32 hash bytes. Haskell: ``unsafeMakeSafeHash`` (Hashes.hs:333-334)."""
    if len(h) != 32:
        raise ValueError(f"a SafeHash is 32 bytes, got {len(h)}")
    return SafeHash(bytes(h))


def cast_safe_hash(h: SafeHash) -> SafeHash:
    """Change the (unmodelled) index of a ``SafeHash``. Haskell: ``castSafeHash`` (Hashes.hs:397-398)."""
    return h
