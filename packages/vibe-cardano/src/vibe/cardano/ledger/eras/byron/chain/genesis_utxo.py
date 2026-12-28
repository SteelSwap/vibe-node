"""``Cardano.Chain.UTxO.GenesisUTxO``: the Byron UTxO the genesis balances create.

``genesisUtxo`` turns every genesis balance into one output: the address and
the lovelace, at ``TxInUtxo (serializeCborHash address) 0``. The pseudo
transaction id is the Blake2b-256 hash of the address's CBOR (``fromTxOut``),
so it is not the id of any real transaction. The balances are the AVVM
balances (redeem addresses built from the ``avvmDistr`` keys) followed by the
non-AVVM balances (``nonAvvmBalances``, base58 Byron addresses).

vibe builds the non-AVVM half. A redeem address needs ``makeRedeemAddress``
(the redeem verification key, ``Address'`` hashing), which vibe does not
have, so a genesis with AVVM balances raises :class:`AvvmBalancesNotBuilt`
(the Byron ledger, M7.4.27; gap "the Byron genesis UTxO is built from the
non-AVVM balances only", docs/specs/gaps/consensus.md). The node's devnets
and preview/preprod have no AVVM balances.

Haskell (cardano-ledger 8af7a3a9,
vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain):

* ``genesisUtxo`` (UTxO/GenesisUTxO.hs:16-40);
* ``fromBalances``, ``fromTxOut`` (UTxO/UTxO.hs:120-131): ``TxInUtxo
  (coerce . serializeCborHash $ txOutAddress out) 0``; a duplicate address
  is a ``panic``;
* ``CompactTxOut`` (UTxO/Compact.hs): the ``CompactAddress`` is the
  serialized address (``toCompactAddress = CompactAddress . serialize'``);
* ``decodeAddressBase58`` (Common/Address.hs:233-244): base58 (Bitcoin
  alphabet) then ``decodeFull'`` of the ``Address`` CBOR;
* ``ToCBOR Address`` (Common/Address.hs:157-159): ``encodeCrcProtected
  (addrRoot, addrAttributes, addrType)`` (Common/CBOR.hs:106-110);
  ``EncCBOR (Attributes AddrAttributes)`` (Common/AddrAttributes.hs:88-120,
  ``encCBORAttributes`` Common/Attributes.hs:192-211);
* ``GenesisNonAvvmBalances`` (Genesis/NonAvvmBalances.hs:45-62): ``Map
  Address Lovelace`` from the JSON object (keys ``fromObjectKey`` =
  ``decodeAddressBase58``).

Created by plan module 3.16 (m7.3.16-cardano-initial-state).
"""

from __future__ import annotations

import hashlib
import zlib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderErrorCustom, Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.eras.byron.binary import BYRON_PROT_VER
from vibe.cardano.ledger.eras.byron.chain import common as byron_common
from vibe.cardano.ledger.eras.byron.chain import utxo as byron_utxo
from vibe.cardano.ledger.eras.byron.chain.common import (
    ADDR_TYPE_REDEEM,
    MAX_LOVELACE_VAL,
    decode_address,
)

# The Byron ``Address`` and ``TxIn`` (``Cardano.Chain.Common``/``UTxO``), not the
# Shelley ones of ``vibe.cardano.core_types``.
ByronAddress = byron_common.Address
ByronTxIn = byron_utxo.TxIn

__all__ = [
    "AvvmBalancesNotBuilt",
    "CompactTxOut",
    "UnbuiltGenesisUTxO",
    "decode_address_base58",
    "decode_base58",
    "encode_address",
    "genesis_non_avvm_balances",
    "genesis_utxo",
    "is_redeem_address",
]

BYRON_LEDGER_OWNER = "m7.4.27-byron-ledger-pbft"

_BITCOIN_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_BITCOIN_ALPHABET)}


class AvvmBalancesNotBuilt(NotImplementedError):
    """A Byron genesis with AVVM balances: their redeem addresses are not built.

    ``makeRedeemAddress`` (Common/Address.hs:291-300) needs the Byron redeem
    verification key and ``Address'`` hashing, which are the Byron ledger's
    (M7.4.27). Not a validity verdict: no network vibe runs has AVVM balances.
    """

    def __init__(self, n: int) -> None:
        super().__init__(
            f"genesisUtxo: {n} AVVM balance(s) need makeRedeemAddress ({BYRON_LEDGER_OWNER})"
        )


class UnbuiltGenesisUTxO(Mapping[ByronTxIn, "CompactTxOut"]):
    """The genesis UTxO of an AVVM genesis: raises :class:`AvvmBalancesNotBuilt` when read.

    Haskell's ``genesisUtxo`` is a lazy value: a Byron-era chain (mainnet)
    never forces it until its Byron/Shelley translation. vibe keeps the same
    laziness so that building the Byron genesis state does not fail; only
    reading the UTxO does.
    """

    def __init__(self, n_avvm: int) -> None:
        self._n_avvm = n_avvm

    def __getitem__(self, key: ByronTxIn) -> CompactTxOut:
        raise AvvmBalancesNotBuilt(self._n_avvm)

    def __iter__(self) -> Iterator[ByronTxIn]:
        raise AvvmBalancesNotBuilt(self._n_avvm)

    def __len__(self) -> int:
        raise AvvmBalancesNotBuilt(self._n_avvm)


@dataclass(frozen=True, slots=True)
class CompactTxOut:
    """``CompactTxOut { ctxoAddress :: CompactAddress, ctxoValue :: Lovelace }``.

    ``address`` is the serialized Byron address (``toCompactAddress``), the
    bytes a Shelley bootstrap address holds after the Byron/Shelley
    translation (``fromBoostrapCompactAddress``).
    """

    address: bytes
    lovelace: int


def decode_base58(text: str) -> bytes | None:
    """``decodeBase58 bitcoinAlphabet``: ``None`` for a character outside the alphabet.

    Each leading ``1`` is a zero byte; the rest is the big-endian number.
    """
    n = 0
    for c in text:
        i = _B58_INDEX.get(c)
        if i is None:
            return None
        n = n * 58 + i
    zeros = len(text) - len(text.lstrip("1"))
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\x00" * zeros + body


def decode_address_base58(text: str) -> ByronAddress:
    """``decodeAddressBase58``: base58, then ``decodeFull' byronProtVer`` of the ``Address``.

    Raises the ``DecoderError`` Haskell returns (``DecoderErrorCustom
    "Address" "Invalid base58 representation of address"`` for bad base58).
    """
    raw = decode_base58(text)
    if raw is None:
        raise DecoderErrorCustom("Address", "Invalid base58 representation of address")
    return decode_full(BYRON_PROT_VER, "Address", decode_address, raw)


def _encode_attributes(e: Encoder, addr: ByronAddress) -> None:
    """``encCBORAttributes``: the known fields over ``attrRemain``, as a ``Map Word8 LByteString``."""
    fields = dict(addr.attributes.remain)
    data = addr.attributes.data
    if data.derivation_path is not None:
        sub = Encoder(Version(1))
        sub.encode_bytes(data.derivation_path)  # serialize byronProtVer HDAddressPayload
        fields[1] = sub.result()
    if data.network_magic is not None:
        sub = Encoder(Version(1))
        sub.encode_word(data.network_magic)  # serialize byronProtVer Word32
        fields[2] = sub.result()
    e.encode_map_len(len(fields))
    for k in sorted(fields):
        e.encode_word(k)
        e.encode_bytes(fields[k])


def encode_address(addr: ByronAddress) -> bytes:
    """``serialize' byronProtVer addr``: ``[tag24(bytes body), crc32 body]``.

    ``body`` is ``[root, attributes, addrType]``.
    """
    body = Encoder(Version(1))
    body.encode_list_len(3)
    body.encode_bytes(addr.root)
    _encode_attributes(body, addr)
    body.encode_word(addr.addr_type)
    raw = body.result()
    e = Encoder(Version(1))
    e.encode_list_len(2)
    e.encode_tag(24)
    e.encode_bytes(raw)
    e.encode_word(zlib.crc32(raw))
    return e.result()


def is_redeem_address(serialized: bytes) -> bool:
    """``isRedeemAddress`` of a serialized Byron address (``addrType == ATRedeem``)."""
    return decode_full(BYRON_PROT_VER, "Address", decode_address, serialized).addr_type == (
        ADDR_TYPE_REDEEM
    )


def _lovelace(v: Any) -> int:
    """``FromJSON m Lovelace``: a ``Word64`` (canonical JSON string or number), at most 45e15."""
    from vibe.cardano.node.protocol._ghc_read import read_either_natural

    value = read_either_natural(v) if isinstance(v, str) else v
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 2**64:
        raise ValueError(f"nonAvvmBalances: not a Word64 Lovelace: {v!r}")
    if value > MAX_LOVELACE_VAL:
        raise ValueError(f"Lovelace value, {value}, exceeds maximum, {MAX_LOVELACE_VAL}")
    return value


def genesis_non_avvm_balances(document: Mapping[str, Any]) -> dict[bytes, int]:
    """``unGenesisNonAvvmBalances . configNonAvvmBalances``: serialized address to lovelace.

    The keys are decoded as Haskell's ``Map Address Lovelace`` keys (so two
    spellings of one address are one entry, the later value winning, as
    ``Map.fromList``) and kept as their serialization, in the map's order
    (``Ord Address`` is the derived order of ``(root, attributes, type)``;
    the UTxO is keyed by the hash, so the order only matters for duplicates).
    """
    balances: dict[bytes, int] = {}
    for key, value in (document.get("nonAvvmBalances") or {}).items():
        balances[encode_address(decode_address_base58(key))] = _lovelace(value)
    return balances


def genesis_utxo(document: Mapping[str, Any]) -> Mapping[ByronTxIn, CompactTxOut]:
    """``genesisUtxo``: one output per genesis balance at ``TxInUtxo (hash address) 0``.

    ``document`` is the Byron genesis file as plain data (``GenesisData``'s
    JSON, :class:`vibe.cardano.node.protocol.byron.ByronGenesisData`'s
    ``document``). With AVVM balances the result is an
    :class:`UnbuiltGenesisUTxO`, which raises :class:`AvvmBalancesNotBuilt`
    when read.
    """
    avvm = document.get("avvmDistr") or {}
    if avvm:
        return UnbuiltGenesisUTxO(len(avvm))
    utxo: dict[ByronTxIn, CompactTxOut] = {}
    for addr, lovelace in genesis_non_avvm_balances(document).items():
        txin = ByronTxIn(hashlib.blake2b(addr, digest_size=32).digest(), 0)
        if txin in utxo:
            raise RuntimeError("fromBalances: duplicate Address in initial balances")
        utxo[txin] = CompactTxOut(addr, lovelace)
    return utxo
