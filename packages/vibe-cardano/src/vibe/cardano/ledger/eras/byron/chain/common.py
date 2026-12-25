"""``Cardano.Chain.Common``: attributes, addresses, lovelace and the other shared Byron types.

Decoders only, each a port of the Haskell ``DecCBOR`` instance at
``byronProtVer``. Haskell (``CC`` =
vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Common):

* ``Attributes``: ``decCBORAttributes`` (CC/Attributes.hs:213-235): a
  ``Map Word8 LByteString`` (definite, strictly ascending keys at version 1),
  folded from the right (``foldrM``) through the updater; ``dropAttributes``
  (:237-238) and ``dropEmptyAttributes`` (:241-244);
* ``Attributes AddrAttributes`` (CC/AddrAttributes.hs:121-140): key 1 the
  HD payload (``decodeFull byronProtVer``, ``decodeBytesCanonical``), key 2
  the network magic (``decodeWord32Canonical``), any other key kept unparsed;
* ``Address`` (CC/Address.hs:172-180): ``decodeCrcProtected`` of
  ``(AddressHash Address', Attributes AddrAttributes, AddrType)``;
  ``AddrType`` (CC/AddrSpendingData.hs:108-113): ``decodeWord8Canonical``,
  0 or 2;
* ``Lovelace`` (CC/Lovelace.hs:107-111, 179-187): a ``Word64`` at most
  ``maxLovelaceVal = 45e15``, else ``DecoderErrorCustom "Lovelace"``;
* ``ChainDifficulty`` (CC/ChainDifficulty.hs:47-50): ``[Word64]``;
* ``LovelacePortion`` (CC/LovelacePortion.hs:78-83, 104): a ``Word64`` at
  most ``1e15``;
* ``TxFeePolicy`` (CC/TxFeePolicy.hs:93-99) and ``TxSizeLinear``
  (CC/TxSizeLinear.hs:70-79);
* ``MerkleRoot`` (CC/Merkle.hs:88-89): a ``Hash``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from types import MappingProxyType
from typing import TypeVar

from vibe.cardano.binary.decoder import decode_map, enforce_size
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderErrorCustom,
    DecoderErrorSizeMismatch,
    DecoderErrorUnknownTag,
)
from vibe.cardano.ledger.eras.byron.binary import (
    BYRON_PROT_VER,
    decode_bytes_canonical,
    decode_crc_protected,
    decode_full_byron,
    decode_known_cbor_data_item,
    decode_tuple,
    decode_word8_canonical,
    decode_word32_canonical,
    drop_bytes,
    drop_map,
    drop_word8,
)
from vibe.cardano.ledger.eras.byron.crypto import (
    ADDRESS_HASH_SIZE,
    decode_abstract_hash,
    decode_hash,
)

__all__ = [
    "ADDR_TYPE_REDEEM",
    "ADDR_TYPE_VER_KEY",
    "LOVELACE_PORTION_DENOMINATOR",
    "MAX_LOVELACE_VAL",
    "AddrAttributes",
    "Address",
    "Attributes",
    "TxSizeLinear",
    "decode_addr_attributes",
    "decode_addr_type",
    "decode_address",
    "decode_attributes",
    "decode_chain_difficulty",
    "decode_lovelace",
    "decode_lovelace_portion",
    "decode_merkle_root",
    "decode_tx_fee_policy",
    "decode_tx_size_linear",
    "decode_unit_attributes",
    "drop_attributes",
    "drop_empty_attributes",
]

T = TypeVar("T")

MAX_LOVELACE_VAL = 45_000_000_000_000_000
"""``maxLovelaceVal = 45e15`` (CC/Lovelace.hs:179-180)."""
LOVELACE_PORTION_DENOMINATOR = 1_000_000_000_000_000
"""``lovelacePortionDenominator = 1e15`` (CC/LovelacePortion.hs:104)."""
ADDR_TYPE_VER_KEY = 0
"""``ATVerKey`` (CC/AddrSpendingData.hs:101-106)."""
ADDR_TYPE_REDEEM = 2
"""``ATRedeem``; tag 1 was scripts and never appeared on chain."""

_WORD64 = 1 << 64


# ---------------------------------------------------------------------------
# Attributes
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Attributes[A]:
    """``Attributes h``: the known data and the fields it did not parse.

    Haskell: ``data Attributes h = Attributes { attrData, attrRemain }``
    (CC/Attributes.hs:80-87); ``attrRemain`` is ``UnparsedFields (Map Word8
    LByteString)``.
    """

    data: A
    remain: Mapping[int, bytes] = field(default_factory=lambda: MappingProxyType({}))


def _decode_raw_attributes(d: Decoder) -> dict[int, bytes]:
    # decCBOR @(Map Word8 LByteString): decodeMap at byronProtVer (definite,
    # strictly ascending keys), values fromStrict <$> decodeBytes.
    return decode_map(d, lambda d: d.decode_word8(), lambda d: bytes(d.decode_bytes()))


def decode_attributes(
    d: Decoder, init: T, updater: Callable[[Decoder, int, bytes, T], T | None]
) -> Attributes[T]:
    """``decCBORAttributes initval updater`` (CC/Attributes.hs:213-235).

    ``updater(d, key, value, acc)`` returns the new data, or ``None`` to keep
    the field unparsed (``Nothing``); it fails on ``d`` as the Haskell updater
    fails in the ``Decoder``. Entries are folded from the right (``foldrM``
    over ``M.toList``: the largest key first).
    """
    raw = _decode_raw_attributes(d)
    data = init
    remain = dict(raw)
    for k in sorted(raw, reverse=True):
        new = updater(d, k, raw[k], data)
        if new is not None:
            data = new
            del remain[k]
    return Attributes(data, MappingProxyType(remain))


def decode_unit_attributes(d: Decoder) -> Attributes[None]:
    """``DecCBOR (Attributes ())`` = ``decCBORAttributes () (\\_ _ _ -> pure Nothing)``
    (CC/Attributes.hs:129-130).
    """
    return decode_attributes(d, None, lambda _d, _k, _v, _acc: None)


def drop_attributes(d: Decoder) -> None:
    """``dropAttributes = dropMap dropWord8 dropBytes`` (CC/Attributes.hs:237-238)."""
    drop_map(d, drop_word8, drop_bytes)


def drop_empty_attributes(d: Decoder) -> None:
    """``dropEmptyAttributes``: a definite map of length 0, else
    ``DecoderErrorSizeMismatch "Attributes" 0 len`` (CC/Attributes.hs:241-244).
    """
    n = d.decode_map_len()
    if n != 0:
        raise DecoderErrorSizeMismatch("Attributes", 0, n)


@dataclass(frozen=True, slots=True)
class AddrAttributes:
    """``AddrAttributes`` (CC/AddrAttributes.hs:47-51).

    Attributes:
        derivation_path: ``aaVKDerivationPath``: the ``HDAddressPayload`` bytes, or ``None``.
        network_magic: ``aaNetworkMagic``: ``NetworkTestnet`` magic, ``None`` for
            ``NetworkMainOrStage``.
    """

    derivation_path: bytes | None = None
    network_magic: int | None = None


def _addr_attributes_updater(
    d: Decoder, key: int, value: bytes, acc: AddrAttributes
) -> AddrAttributes | None:
    if key == 1:
        # decodeFull byronProtVer v :: HDAddressPayload (decodeBytesCanonical)
        path = decode_full_byron(
            d, BYRON_PROT_VER, "HDAddressPayload", decode_bytes_canonical, value
        )
        return AddrAttributes(path, acc.network_magic)
    if key == 2:
        magic = decode_full_byron(
            d, BYRON_PROT_VER, "NetworkMagic", decode_word32_canonical, value
        )
        return AddrAttributes(acc.derivation_path, magic)
    return None


def decode_addr_attributes(d: Decoder) -> Attributes[AddrAttributes]:
    """``DecCBOR (Attributes AddrAttributes)`` (CC/AddrAttributes.hs:121-140)."""
    return decode_attributes(d, AddrAttributes(), _addr_attributes_updater)


def decode_addr_type(d: Decoder) -> int:
    """``DecCBOR AddrType``: ``decodeWord8Canonical``, 0 or 2, else
    ``DecoderErrorUnknownTag "AddrType"`` (CC/AddrSpendingData.hs:108-113).
    """
    tag = decode_word8_canonical(d)
    if tag not in (ADDR_TYPE_VER_KEY, ADDR_TYPE_REDEEM):
        raise DecoderErrorUnknownTag("AddrType", tag)
    return tag


@dataclass(frozen=True, slots=True)
class Address:
    """A Byron address (CC/Address.hs:141-147).

    Attributes:
        root: ``addrRoot``, the 28-byte ``AddressHash Address'``.
        attributes: ``addrAttributes``.
        addr_type: ``addrType``: :data:`ADDR_TYPE_VER_KEY` or :data:`ADDR_TYPE_REDEEM`.
    """

    root: bytes
    attributes: Attributes[AddrAttributes]
    addr_type: int


_ADDRESS_TUPLE = "(AbstractHash Blake2b_224 Address',Attributes AddrAttributes,AddrType)"


def _address_tuple(d: Decoder) -> Address:
    def body(d: Decoder) -> Address:
        root = decode_abstract_hash(d, ADDRESS_HASH_SIZE)
        attributes = decode_addr_attributes(d)
        return Address(root, attributes, decode_addr_type(d))

    return decode_tuple(d, 3, body)


def decode_address(d: Decoder) -> Address:
    """``DecCBOR Address`` = ``decodeCrcProtected`` of the triple (CC/Address.hs:172-180)."""
    return decode_crc_protected(d, _ADDRESS_TUPLE, _address_tuple)


# ---------------------------------------------------------------------------
# Lovelace, ChainDifficulty, LovelacePortion, MerkleRoot
# ---------------------------------------------------------------------------


def decode_lovelace(d: Decoder) -> int:
    """``DecCBOR Lovelace``: ``mkLovelace`` of a ``Word64`` (CC/Lovelace.hs:107-111, 184-187)."""
    c = d.decode_word64()
    if c > MAX_LOVELACE_VAL:
        raise DecoderErrorCustom(
            "Lovelace", f"Lovelace value, {c}, exceeds maximum, {MAX_LOVELACE_VAL}"
        )
    return c


def decode_chain_difficulty(d: Decoder) -> int:
    """``DecCBOR ChainDifficulty``: ``enforceSize "ChainDifficulty" 1``, a ``Word64``
    (CC/ChainDifficulty.hs:47-50).
    """
    enforce_size(d, "ChainDifficulty", 1)
    return d.decode_word64()


def decode_lovelace_portion(d: Decoder) -> int:
    """``DecCBOR LovelacePortion`` (CC/LovelacePortion.hs:78-83)."""
    nominator = d.decode_word64()
    if nominator > LOVELACE_PORTION_DENOMINATOR:
        d.fail("LovelacePortion: value out of bounds [0..1e15]")
    return nominator


def decode_merkle_root(d: Decoder) -> bytes:
    """``DecCBOR (MerkleRoot a) = MerkleRoot <$> decCBOR`` (CC/Merkle.hs:88-89)."""
    return decode_hash(d)


# ---------------------------------------------------------------------------
# TxFeePolicy
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TxSizeLinear:
    """``TxSizeLinear a b``: fee ``a + b * size`` (CC/TxSizeLinear.hs:46-50)."""

    a: int
    b: Fraction


def _round_half_even(x: Fraction) -> int:
    # Haskell's ``round`` (RealFrac): halves go to the even neighbour, as Python's.
    return round(x)


def decode_tx_size_linear(d: Decoder) -> TxSizeLinear:
    """``DecCBOR TxSizeLinear`` (CC/TxSizeLinear.hs:70-79).

    Both coefficients are ``Nano`` (``Fixed E9``, an ``Integer`` count of
    nanos). ``a`` is ``mkLovelace . round``: ``round`` to ``Word64`` wraps
    modulo 2^64 (``fromInteger``), then ``mkLovelace`` bounds it, its error
    wrapped as ``DecoderErrorCustom "TxSizeLinear"``.
    """
    enforce_size(d, "TxSizeLinear", 2)
    a = _round_half_even(Fraction(d.decode_integer(), 10**9)) % _WORD64
    if a > MAX_LOVELACE_VAL:
        raise DecoderErrorCustom(
            "TxSizeLinear", f"Lovelace value, {a}, exceeds maximum, {MAX_LOVELACE_VAL}"
        )
    b = Fraction(d.decode_integer(), 10**9)
    return TxSizeLinear(a, b)


def decode_tx_fee_policy(d: Decoder) -> TxSizeLinear:
    """``DecCBOR TxFeePolicy``: ``[0, tag24 TxSizeLinear]``, any other tag
    ``DecoderErrorUnknownTag "TxFeePolicy"`` (CC/TxFeePolicy.hs:93-99).
    """
    enforce_size(d, "TxFeePolicy", 2)
    tag = d.decode_word8()
    if tag != 0:
        raise DecoderErrorUnknownTag("TxFeePolicy", tag)
    return decode_known_cbor_data_item(d, "TxSizeLinear", decode_tx_size_linear)
