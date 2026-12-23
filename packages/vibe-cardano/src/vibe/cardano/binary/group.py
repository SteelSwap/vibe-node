"""CBOR groups: ``Cardano.Ledger.Binary.Group``.

A *group* is several fields written inline in an enclosing list, without a
header of their own (the operational certificate's four fields inside a Praos
header body, for example). ``EncCBORGroup``/``DecCBORGroup`` write and read
the fields; ``list_len`` is how many they are, so ``ToGroup``/``FromGroup``
(``vibe.cardano.binary.coders``) count them. ``CBORGroup`` wraps a group as a
standalone value: a definite list of exactly ``list_len`` items.

Haskell: vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Group.hs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, Self, runtime_checkable

from vibe.cardano.binary.decoder import decode_record_named
from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.encoder import Encoder

__all__ = ["CBORGroup", "DecCBORGroup", "EncCBORGroup", "group_record"]


@runtime_checkable
class EncCBORGroup(Protocol):
    """Haskell: ``class EncCBORGroup a`` (Group.hs:39-42)."""

    def enc_cbor_group(self, e: Encoder) -> None:
        """Write the fields, with no header. Haskell: ``encCBORGroup``."""
        ...

    @classmethod
    def list_len(cls) -> int:
        """How many fields the group writes. Haskell: ``listLen :: Proxy a -> Word``."""
        ...


@runtime_checkable
class DecCBORGroup(Protocol):
    """Haskell: ``class DecCBORGroup a`` (Group.hs:51-52)."""

    @classmethod
    def dec_cbor_group(cls, d: Decoder) -> Self:
        """Read the fields, with no header. Haskell: ``decCBORGroup``."""
        ...


def group_record(d: Decoder, cls: Any) -> Any:
    """A definite list of exactly ``cls.list_len()`` fields, read as the group.

    Haskell: ``groupRecord = decodeRecordNamed "CBORGroup" (listLenInt . asProxy)
    decCBORGroup`` (Group.hs:30-32).
    """
    n = cls.list_len()
    return decode_record_named(d, "CBORGroup", lambda _: n, cls.dec_cbor_group)


@dataclass(frozen=True, slots=True)
class CBORGroup:
    """A group as a value of its own. Haskell: ``newtype CBORGroup a`` (Group.hs:20-28)."""

    value: Any

    def enc_cbor(self, e: Encoder) -> None:
        """``encodeListLen (listLen a) <> encCBORGroup a``."""
        e.encode_list_len(type(self.value).list_len())
        self.value.enc_cbor_group(e)

    @classmethod
    def decode(cls, d: Decoder, group_cls: Any) -> CBORGroup:
        """``CBORGroup <$> groupRecord``."""
        return cls(group_record(d, group_cls))
