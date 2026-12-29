"""Addresses and account (reward) addresses: the contract for ``Cardano.Ledger.Address``.

The value types are vibe's records of Haskell's sum (``Addr``, ``AccountAddress``);
their bytes are parsed by the pycardano fork's strict address decoder
(``vibe.cardano.core_types.Address``), which follows ``decodeAddrStateLenientT``
(``A`` below, :655-675) at the decoder's protocol version.

Haskell counterpart (11.2.4 pins, ``A`` =
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Address.hs).

Network ids are ledger base types' ``Network`` (``Testnet`` = 0, ``Mainnet`` = 1,
an ``IntEnum``; ``vibe.cardano.ledger.core.base_types``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoding import Decoder, DecoderErrorCustom
from vibe.cardano.core_types import Address, Credential, decode_context
from vibe.cardano.ledger.core.base_types import Network
from vibe.cardano.ledger.core.credential import (
    Ptr,
    StakeRefBase,
    StakeReference,
    StakeRefNull,
    StakeRefPtr,
    credential_hash,
    is_script_hash_obj,
    key_hash_obj,
    script_hash_obj,
)

__haskell_api__ = "Cardano.Ledger.Address"


@dataclass(frozen=True, slots=True)
class ShelleyAddr:
    """A Shelley-family address: network, payment credential and stake reference.

    Haskell: the ``Addr Network (Credential Payment) StakeReference`` constructor of
    ``data Addr`` (A:167-170). Named ``ShelleyAddr`` here because ``Addr`` is the
    name of the sum type below.
    """

    network: Network
    payment: Credential
    stake: StakeReference


@dataclass(frozen=True, slots=True)
class BootstrapAddress:
    """A Byron address, kept as its serialised bytes.

    Haskell: ``newtype BootstrapAddress = BootstrapAddress {unBootstrapAddress ::
    Byron.Address}`` (A:391-395). The Byron address structure is Byron ledger's
    (DEFER-LOW); only its bytes (``putAddr``, A:278-280) and its network matter
    to the Shelley-based ledger.
    """

    raw: bytes


@dataclass(frozen=True, slots=True)
class AddrBootstrap:
    """Haskell: the ``AddrBootstrap BootstrapAddress`` constructor of ``data Addr`` (A:169)."""

    bootstrap: BootstrapAddress


Addr = ShelleyAddr | AddrBootstrap
"""An address that can own a UTxO entry.

Haskell: ``data Addr = Addr Network (Credential Payment) StakeReference |
AddrBootstrap BootstrapAddress`` (A:167-170).
"""


@dataclass(frozen=True, slots=True)
class AccountId:
    """The staking credential that identifies an account.

    Haskell: ``newtype AccountId = AccountId {unAccountId :: Credential Staking}``
    (A:189-191); its CBOR is the credential's (``deriving newtype``).

    Attributes:
        credential: ``unAccountId``.
    """

    credential: Credential


@dataclass(frozen=True, slots=True)
class AccountAddress:
    """A reward (account) address.

    Haskell: ``data AccountAddress = AccountAddress {aaNetworkId :: !Network, aaId ::
    !AccountId}`` (A:183-187); the deprecated ``RewardAccount`` pattern is the same
    value, with ``raCredential = unAccountId . aaId`` (A:193-195).
    """

    network_id: Network
    account_id: AccountId


RewardAccount = AccountAddress
"""Haskell: ``pattern RewardAccount`` (deprecated alias of ``AccountAddress``, A:194-195)."""


def get_network(addr: Addr) -> Network:
    """Haskell: ``getNetwork`` (A:173-178).

    A Byron address is on mainnet unless its attributes carry a network magic
    (``aaNetworkMagic``: ``NetworkMainOrStage`` is ``Mainnet``, ``NetworkTestnet``
    ``Testnet``).
    """
    if isinstance(addr, ShelleyAddr):
        return addr.network
    with decode_context(9):
        wire = Address.from_primitive(addr.bootstrap.raw)
    return Network.MAINNET if 2 not in (wire.byron_attributes or {}) else Network.TESTNET


def bootstrap_key_hash(addr: BootstrapAddress) -> bytes:
    """The key hash a Byron address commits to: its 28-byte ``addrRoot``.

    Haskell: ``bootstrapKeyHash (BootstrapAddress byronAddress) = KeyHash (addrRoot
    byronAddress)`` (A:400-409). The witness that spends the output must hash to it
    (``bootstrapWitKeyHash``, :func:`vibe.cardano.ledger.core.keys.bootstrap_wit_key_hash`).
    The address bytes are Byron's ``DecCBOR Address`` (the CRC-protected triple,
    :func:`vibe.cardano.ledger.eras.byron.chain.common.decode_address`).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.ledger.eras.byron.binary import BYRON_PROT_VER
    from vibe.cardano.ledger.eras.byron.chain.common import decode_address

    return decode_full(BYRON_PROT_VER, "Address", decode_address, addr.raw).root


def bootstrap_address_attrs_size(addr: BootstrapAddress) -> int:
    """The derivation path's payload length plus the unknown attributes' lengths.

    ``maybe 0 payloadLen derivationPath + Byron.unknownAttributesLength attrs`` (A:334-340):
    attribute 1's value is the CBOR of the ``HDAddressPayload`` bytes (``decodeFull`` in the
    decoder's local ``go``, Byron AddrAttributes.hs:135-138), attribute 2 the network
    magic, and every other key is an unparsed field counted by its value's byte length
    (``unknownAttributesLength``, Byron Attributes.hs:140-142).
    """
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import Version

    with decode_context(9):
        wire = Address.from_primitive(addr.raw)
    total = 0
    for k, v in (wire.byron_attributes or {}).items():
        if k == 1:
            total += len(VersionedDecoder(bytes(v), Version(1)).decode_bytes())
        elif k != 2:
            total += len(bytes(v))
    return total


def bootstrap_address_ord(addr: BootstrapAddress) -> tuple[Any, ...]:
    """Byron's derived ``Ord Address`` (``deriving newtype Ord``, A:391-395) as a sort key.

    ``Address {addrRoot, addrAttributes, addrType}`` compares the root hash's bytes, then
    ``Attributes {attrData = AddrAttributes {aaVKDerivationPath, aaNetworkMagic},
    attrRemain}``: the derivation path (``Nothing`` first, then its payload bytes), the
    network magic (``NetworkMainOrStage`` before ``NetworkTestnet magic``), the unparsed
    fields as an ascending ``Map Word8 LByteString``; then the type (``ATVerKey`` before
    ``ATRedeem``). Haskell (cardano-ledger 8af7a3a9): eras/byron/ledger/impl/src/Cardano/
    Chain/Common/Address.hs (``Address``), AddrAttributes.hs (``AddrAttributes``,
    ``NetworkMagic``), Attributes.hs (``Attributes``, ``UnparsedFields``).
    """
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import Version

    with decode_context(9):
        wire = Address.from_primitive(addr.raw)
    attrs = wire.byron_attributes or {}
    path: tuple[Any, ...] = (0,)
    magic: tuple[Any, ...] = (0,)
    rest = []
    for k in sorted(attrs):
        v = bytes(attrs[k])
        if k == 1:
            path = (1, VersionedDecoder(v, Version(1)).decode_bytes())
        elif k == 2:
            magic = (1, VersionedDecoder(v, Version(1)).decode_word32())
        else:
            rest.append((k, v))
    return (bytes(wire.payload_hash or b""), path, magic, rest, int(wire.byron_type or 0))


def is_bootstrap_addr_bytes(raw: bytes) -> bool:
    """Whether address bytes are a Byron address (``AddrBootstrap``).

    Haskell: ``isBootstrapCompactAddr`` tests the header's bit 7 (A:972-973). The bytes are
    an accepted address's, and every accepted header with bit 7 set has nibble 8
    (``decodeAddrStateLenientT`` rejects the others, A:655-665), so the nibble test here
    is the same predicate.
    """
    return raw[0] >> 4 == 8


def payment_credential_of_bytes(raw: bytes) -> Credential | None:
    """The payment credential of a Shelley address's bytes; ``None`` for a Byron address.

    The header's bit 4 marks a script (``ScriptHashObj``) and the 28 bytes after the
    header are the hash (``Addr _ pay _``, ``putAddr``, A:278-299). The UTxO's addresses
    were accepted when they were created, so this reads the header and nothing else:
    ``addrTxOutL`` of a ``CompactAddr`` is ``decompactAddr`` (A:431-440), which does not
    re-judge them.
    """
    if is_bootstrap_addr_bytes(raw):
        return None
    h = raw[1:29]
    return script_hash_obj(h) if raw[0] & 0x10 else key_hash_obj(h)


def _put_word7s(n: int) -> bytes:
    """``putVariableLengthWord64`` (A:372-373): 7-bit groups, high group first."""
    groups = [n & 0x7F]
    n >>= 7
    while n:
        groups.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(groups))


def serialise_addr(addr: Addr) -> bytes:
    """The address bytes (header byte, credentials, pointer or Byron CBOR).

    Haskell: ``serialiseAddr = toStrict . runPut . putAddr`` (A:142-143, 278-304):
    bit 4 marks a script payment credential, bit 5 a script stake credential or no
    stake reference, bit 6 a non-base address, bit 0 the network.
    """
    if isinstance(addr, AddrBootstrap):
        return addr.bootstrap.raw
    header = addr.network | (0x10 if is_script_hash_obj(addr.payment) else 0)
    body = credential_hash(addr.payment)
    stake = addr.stake
    if isinstance(stake, StakeRefBase):
        header |= 0x20 if is_script_hash_obj(stake.credential) else 0
        body += credential_hash(stake.credential)
    elif isinstance(stake, StakeRefPtr):
        header |= 0x40
        p = stake.ptr
        body += _put_word7s(p.slot_no) + _put_word7s(p.tx_ix) + _put_word7s(p.cert_ix)
    else:
        header |= 0x60
    return bytes((header,)) + body


def _from_wire(raw: bytes, wire: Address) -> Addr:
    if wire.is_byron:
        return AddrBootstrap(BootstrapAddress(raw))
    pay = wire.payment_part
    payment = key_hash_obj(pay) if raw[0] & 0x10 == 0 else script_hash_obj(pay)
    part = wire.staking_part
    stake: StakeReference
    if raw[0] & 0x40 == 0:
        stake = StakeRefBase(key_hash_obj(part) if raw[0] & 0x20 == 0 else script_hash_obj(part))
    elif raw[0] & 0x20:
        stake = StakeRefNull()
    else:
        stake = StakeRefPtr(Ptr(part.slot, part.tx_index, part.cert_index))
    return ShelleyAddr(Network(raw[0] & 0x01), payment, stake)


def _decode(raw: bytes, version: int) -> Addr:
    try:
        with decode_context(version):
            wire = Address.from_primitive(bytes(raw))
    except Exception as e:  # the fork's DeserializeException / DecodingException
        raise DecoderErrorCustom("Addr", str(e)) from e
    return _from_wire(bytes(raw), wire)


def decode_addr(raw: bytes) -> Addr:
    """Parse address bytes strictly (trailing bytes fail).

    Haskell: ``decodeAddr`` (A:589-594) = ``decodeAddrStateLenientT False False``: a
    pointer must fit ``Word32``/``Word16``/``Word16`` and nothing may follow, the
    rules the fork applies from protocol version 9.

    Raises:
        DecoderErrorCustom: on malformed bytes; ``message`` is the text Haskell
            ``fail``s with (``Decoding Hash: Not enough bytes supplied: 0. Expected: 28``).
    """
    return _decode(raw, 9)


def from_cbor_both_addr(d: Decoder) -> tuple[Addr, bytes]:
    """Decode a CBOR address and also return its compact bytes.

    Version-gated: from 9 rigorous with garbage pointers rejected, at 7-8
    rigorous with pointers normalised, below 7 the backwards-compatible decoder
    (the fork's ``_decode_shelley_address_cbor`` follows the same gates). A
    normalised pointer address re-serialises (``cAddrNormalized``, A:468-475).
    Below 7 the compact bytes are the consumed prefix only: the trailing garbage
    the backwards decoder accepts is dropped (``sbsCropped``,
    ``fromCborBackwardsBothAddr``, A:495-502). For a Shelley address that prefix is
    ``serialiseAddr`` of the decoded value; a Byron address consumes its whole
    buffer (``decodeBootstrapAddress``, A:700-703).

    A malformed address is ``fail`` in the CBOR ``Decoder`` (``decodeAddrStateLenientT``
    runs there), so it is cborg's ``DeserialiseFailure`` with Haskell's text at the
    offset just after the address bytes, as the 11.2.4 ledger oracle reports it.

    Haskell: ``fromCborBothAddr`` (A:459-476); ``DecCBOR Addr`` = ``fromCborAddr``
    (A:379-381, 447-449).
    """
    raw = d.decode_byte_array()  # decCBOR @ShortByteString (A:484, 497)
    version = int(d.version)
    # The fork decodes versions 2-11; its gates are at 7 and 9, so clamping is exact.
    try:
        addr = _decode(raw, min(max(version, 2), 11))
    except DecoderErrorCustom as e:
        d.fail(e.message)
    if isinstance(addr, ShelleyAddr) and (isinstance(addr.stake, StakeRefPtr) or version < 7):
        return addr, serialise_addr(addr)
    return addr, raw


def _bytes_consumed(raw: bytes, addr: Addr) -> int:
    """How many bytes of ``raw`` the lenient ``decodeAddrStateLenientT True True`` read.

    A Byron address takes its whole buffer (``decodeBootstrapAddress``, A:700-703); a
    Shelley one its header, the 28-byte payment hash and its stake reference: a 28-byte
    hash, nothing, or the three ``decodeVariableLengthWord64`` groups of a pointer
    (``decodePtrLenient``, A:780-788), each ending at a byte without the high bit.
    """
    if isinstance(addr, AddrBootstrap):
        return len(raw)
    n = 1 + 28
    if isinstance(addr.stake, StakeRefBase):
        return n + 28
    if isinstance(addr.stake, StakeRefPtr):
        for _ in range(3):
            while raw[n] & 0x80:
                n += 1
            n += 1
    return n


def from_cbor_backwards_both_addr(d: Decoder) -> tuple[Addr, bytes]:
    """Decode a CBOR address the pre-Babbage way and return the bytes it consumed.

    The ledger state's ``TxOut`` decoder uses it at every version
    (``decShareCBOR`` of ``BabbageTxOut``, Babbage/TxOut.hs:534-541): a pointer is read
    as three ``Word64`` and normalised to ``Ptr 0 0 0`` when one is out of range, and
    bytes after the address are ignored and dropped (``sbsCropped``). Unlike
    ``fromCborBothAddr`` the compact bytes are not re-serialised for a pointer: they are
    the consumed prefix of the original bytes as they are.

    Haskell: ``fromCborBackwardsBothAddr`` (A:495-503) =
    ``decodeAddrStateLenientT True True`` (A:655-675) over ``decCBOR @ShortByteString``.
    """
    raw = d.decode_byte_array()
    try:
        addr = _decode(raw, 2)  # the fork's gates below 7 are exactly the lenient ones
    except DecoderErrorCustom as e:
        d.fail(e.message)
    return addr, raw[: _bytes_consumed(raw, addr)]


def serialise_account_address(acct: AccountAddress) -> bytes:
    """Haskell: ``serialiseAccountAddress`` (A:146-148), ``putAccountAddress`` (A:306-316)."""
    cred = acct.account_id.credential
    header = 0xE0 | acct.network_id | (0x10 if is_script_hash_obj(cred) else 0)
    return bytes((header,)) + credential_hash(cred)


def decode_account_address(raw: bytes) -> AccountAddress:
    """Parse reward-account bytes strictly.

    Haskell: ``decodeAccountAddress`` (A:906-911), ``decodeAccountAddressT``
    (A:933-948); ``decodeRewardAccount`` is its deprecated alias (A:919-924).

    Raises:
        DecoderErrorCustom: with Haskell's ``fail`` text.
    """
    raw = bytes(raw)
    if not raw:
        raise DecoderErrorCustom(
            "AccountAddress", "Decoding Header: Not enough bytes for decoding"
        )
    header = raw[0]
    if header & 0b11101110 != 0b11100000:
        raise DecoderErrorCustom(
            "AccountAddress", f"Invalid header for the account address: 0b{header:b}"
        )
    if len(raw) < 29:
        raise DecoderErrorCustom(
            "AccountAddress",
            f"Decoding Hash: Not enough bytes supplied: {len(raw) - 1}. Expected: 28",
        )
    if len(raw) > 29:
        raise DecoderErrorCustom(
            "AccountAddress", f"Decoding AccountAddress: Left over bytes: {len(raw) - 29}"
        )
    h = raw[1:29]
    cred = script_hash_obj(h) if header & 0x10 else key_hash_obj(h)
    return AccountAddress(Network(header & 0x01), AccountId(cred))


def from_cbor_account_address(d: Decoder) -> AccountAddress:
    """``decodeAccountAddress`` of the bytes, inside the CBOR ``Decoder``.

    A malformed account address is ``fail`` there: cborg's ``DeserialiseFailure``
    with Haskell's text at the offset just after the bytes.

    Haskell: ``DecCBOR AccountAddress`` = ``fromCborAccountAddress`` (A:387-389, 913-916).
    """
    raw = d.decode_byte_array()  # decCBOR @ShortByteString (A:915)
    try:
        return decode_account_address(raw)
    except DecoderErrorCustom as e:
        d.fail(e.message)
