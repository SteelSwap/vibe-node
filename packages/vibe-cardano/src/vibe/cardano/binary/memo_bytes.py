"""Original-bytes memoization: the contract for ``Cardano.Ledger.MemoBytes``.

Every hash the ledger computes (TxId, script integrity, auxiliary data, header
hash) is taken over the bytes the value was *received* in, never over a
re-encoding. ``MemoBytes`` pairs a decoded value with those bytes. Module
m7.1.3 (memobytes-coders) fills the stubs in place.

Haskell counterparts (11.2.4 pins):

* ``Cardano.Ledger.MemoBytes`` / ``Cardano.Ledger.MemoBytes.Internal``:
  vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/MemoBytes/Internal.hs
* ``Cardano.Ledger.Hashes`` (``SafeHash``, ``SafeToHash``, ``HashAnnotated``):
  vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Hashes.hs
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, NewType, Protocol, TypeVar

from vibe.cardano.binary.decoding import Decoder, Version

__haskell_api__ = "Cardano.Ledger.MemoBytes"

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


@dataclass(frozen=True, slots=True)
class MemoBytes(Generic[T]):
    """A decoded value together with the exact bytes it was decoded from.

    Equality compares both the bytes and the value, as Haskell's ``Eq`` instance
    does (Internal.hs:183-184). The hash is not stored: ``safe_hash`` computes it
    from ``original_bytes`` (Haskell memoizes it lazily in ``mbHash``).

    Haskell: ``data MemoBytes t = MemoBytes {mbRawType, mbBytes, mbHash}``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/MemoBytes/Internal.hs:112-116).

    Attributes:
        raw_type: The decoded value (``mbRawType``).
        original_bytes: The bytes it was decoded from or encoded to (``mbBytes``,
            exposed through ``SafeToHash.originalBytes``, Internal.hs:200-202).
    """

    raw_type: T
    original_bytes: bytes

    def safe_hash(self) -> SafeHash:
        """Blake2b-256 of ``original_bytes``.

        Haskell: ``mbHash``, computed by ``mkMemoBytesStrict`` through
        ``makeHashWithExplicitProxys`` (Internal.hs:216-222; Hashes.hs:349-359), and
        read by ``getMemoSafeHash`` (Internal.hs:308-309).
        """
        raise NotImplementedError("m7.1.3 memobytes-coders")

    def original_bytes_size(self) -> int:
        """Length of ``original_bytes``.

        Haskell: ``SafeToHash.originalBytesSize`` for ``MemoBytes``
        (Internal.hs:200-202).
        """
        raise NotImplementedError("m7.1.3 memobytes-coders")


class Memoized(Protocol[RawT_co]):
    """A type that is a ``MemoBytes`` of its raw form (a Haskell newtype over it).

    Concrete memoized types (``ConwayTxBody``, ``AlonzoTxWits``, ``Header``, ...)
    expose their ``MemoBytes`` through ``memo``.

    Haskell: ``class Memoized t`` with ``getMemoBytes`` / ``wrapMemoBytes``
    (Internal.hs:272-293); ``getMemoRawType`` (Internal.hs:312-313).
    """

    @property
    def memo(self) -> MemoBytes[RawT_co]:
        """Haskell: ``getMemoBytes`` (Internal.hs:278)."""
        ...


def mk_memo_bytes(raw_type: T, original_bytes: bytes) -> MemoBytes[T]:
    """Pair a value with bytes the caller vouches for (no re-encoding).

    Haskell: ``mkMemoBytes`` / ``mkMemoBytesStrict`` (Internal.hs:212-222). Like the
    Haskell constructor this is unchecked; decoders call it with the slice they
    consumed.
    """
    raise NotImplementedError("m7.1.3 memobytes-coders")


def mk_memoized(version: Version, raw_type: T) -> MemoBytes[T]:
    """Serialise ``raw_type`` at ``version`` and memoize those bytes.

    Used when vibe builds a value itself (forging, tests), never when it received
    the bytes. The encoder for ``raw_type`` is the one registered by its owning
    module.

    Haskell: ``mkMemoized :: Version -> RawType t -> t`` (Internal.hs:296-297);
    ``mkMemoizedEra`` uses the era's ``eraProtVerLow`` (Internal.hs:299-300).
    """
    raise NotImplementedError("m7.1.3 memobytes-coders")


def decode_memoized(d: Decoder, raw_decoder: Callable[[Decoder], T]) -> MemoBytes[T]:
    """Decode a raw value and memoize the exact slice it was decoded from.

    Haskell: ``decodeMemoized`` (Internal.hs:302-306).
    """
    raise NotImplementedError("m7.1.3 memobytes-coders")


def get_memo_raw_type(t: Memoized[T]) -> T:
    """The decoded value inside a memoized type (a plain field projection).

    Haskell: ``getMemoRawType`` (Internal.hs:312-313).
    """
    return t.memo.raw_type
