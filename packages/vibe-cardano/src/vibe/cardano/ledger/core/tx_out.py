"""The compact, MemPack-encoded ``TxOut`` held in the ledger state's UTxO.

Haskell keeps every unspent output in one of the compact constructors of
``BabbageTxOut`` (``AlonzoTxOut`` and ``ShelleyTxOut`` for older eras), whose MemPack
encoding is what ``UTxOState`` and the LedgerDB tables store (rework plan §2.3,
conflict 19: m7.1.8 owns the *wire* ``BabbageTxOut``; this module owns the in-state
form and the conversion into it, ``mk_tx_out``).

``CompactTxOut`` holds exactly the MemPack bytes (the canonical re-packing of what
was unpacked), so the per-output cost in memory is one ``bytes`` object; the fields
are parsed on demand. ``CompactTxOut.from_mempack`` accepts and rejects what the
era's ``unpackM`` accepts and rejects, including the decode of a native reference
script (``MemPack (Timelock era)`` runs the CBOR decoder at the era's lowest
protocol version).

MemPack layout (tag byte first):

====  ==================================  ===============================================
tag   constructor                         fields
====  ==================================  ===============================================
0     ``TxOutCompact'``                   ``CompactAddr``, ``CompactForm Value``
1     ``TxOutCompactDH'``                 address, value, ``DataHash`` (32 raw bytes)
2     ``TxOut_AddrHash28_AdaOnly``        staking ``Credential``, ``Addr28Extra``, coin
3     ``TxOut_AddrHash28_AdaOnly_DH32``   as 2, then ``DataHash32``
4     ``TxOutCompactDatum``               address, value, ``BinaryData``
5     ``TxOutCompactRefScript``           address, value, ``Datum``, ``Script``
====  ==================================  ===============================================

Shelley to Mary (``ShelleyTxOut``) have only tag 0; Shelley and Allegra values are
``CompactForm Coin`` (tag 0 then ``VarLen``, the same bytes as an ada-only
``CompactValue``). Alonzo (``AlonzoTxOut``) has tags 0 to 3.

Haskell: ``MemPack (BabbageTxOut era)``
(vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:163-218),
``mkTxOut`` (TxOut.hs:436-472); ``MemPack (AlonzoTxOut era)``, ``Addr28Extra``,
``DataHash32``, ``encodeAddress28``/``decodeAddress28``
(vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxOut.hs:97-142,
164-206, 260-293); ``MemPack (ShelleyTxOut era)``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/TxOut.hs:65-78);
``MemPack CompactValue`` and ``to``
(vendor/cardano-ledger/eras/mary/impl/src/Cardano/Ledger/Mary/Value.hs:458-490, 613-741);
``MemPack (CompactForm Coin)``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Coin.hs:156-167);
``MemPack (Credential kr)``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs:105-120);
``MemPack (Datum era)``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/Data.hs:278-296);
``MemPack TxIn`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/TxIn.hs:73-80).
"""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from vibe.cardano.binary.encoder import Encoder, encode_map
from vibe.cardano.core_types import Credential, TxIn, TxOut
from vibe.cardano.ledger.core.credential import (
    key_hash_obj,
    script_hash_obj,
)
from vibe.cardano.ledger.core.mempack import MemPackError, Packer, Unpacker, unpack_full
from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes

__all__ = [
    "CompactTxOut",
    "MemPackError",
    "TxOutEra",
    "compact_multi_asset_rep",
    "compact_value_fields",
    "enc_babbage_tx_out",
    "enc_compact_tx_out",
    "enc_tx_out_cbor",
    "from_compact_multi_asset",
    "mk_tx_out",
    "pack_tx_in",
    "tx_out_field_spans",
    "tx_out_from_wire",
    "unpack_tx_in",
]

_WORD64_BITS: Final = 64
_WORD32_BITS: Final = 32
_HASH28: Final = 28
_HASH32: Final = 32


class TxOutEra(enum.IntEnum):
    """Which era's ``TxOut`` MemPack instance applies; the value is ``eraProtVerLow``.

    The protocol version also drives the CBOR decode of a native script
    (``unpackMemoBytesM (eraProtVerLow @era)``, Allegra/Scripts.hs:277-280).
    """

    SHELLEY = 2
    ALLEGRA = 3
    MARY = 4
    ALONZO = 5
    BABBAGE = 7
    CONWAY = 9


# Highest constructor tag each era's unpackM accepts (ShelleyTxOut: 0, AlonzoTxOut: 0-3,
# BabbageTxOut: 0-5).
_MAX_TAG: Final = {
    TxOutEra.SHELLEY: 0,
    TxOutEra.ALLEGRA: 0,
    TxOutEra.MARY: 0,
    TxOutEra.ALONZO: 3,
    TxOutEra.BABBAGE: 5,
    TxOutEra.CONWAY: 5,
}

# PlutusScript MemPack tags per era (Alonzo/Scripts.hs:679-689, Babbage/Scripts.hs:134-150,
# Conway/Scripts.hs:184-200): language index V1=0, V2=1, V3=2.
_PLUTUS_LANGS: Final = {TxOutEra.BABBAGE: 2, TxOutEra.CONWAY: 3}


# ---------------------------------------------------------------------------
# TxIn
# ---------------------------------------------------------------------------


def pack_tx_in(txin: TxIn) -> bytes:
    """``packM (TxIn txId txIx)``: the 32 hash bytes then the ``Word16`` index (TxIn.hs:73-80)."""
    return tx_in_id_bytes(txin) + txin.index.to_bytes(2, "little")


def _unpack_tx_in(u: Unpacker) -> TxIn:
    return TxIn(u.raw(_HASH32), u.word16())  # type: ignore[arg-type]


def unpack_tx_in(data: bytes) -> TxIn:
    """``unpack :: TxIn``: exactly 34 bytes."""
    return unpack_full("TxIn", _unpack_tx_in, data)


# ---------------------------------------------------------------------------
# Field unpackers (each checks exactly what Haskell's unpackM checks)
# ---------------------------------------------------------------------------


def _credential(u: Unpacker, p: Packer) -> Credential:
    tag = u.tag()
    h = u.raw(_HASH28)
    if tag == 0:
        cred: Credential = script_hash_obj(h)
    elif tag == 1:
        cred = key_hash_obj(h)
    else:
        raise MemPackError(f"Unrecognized Tag: {tag} while decoding Credential")
    p.tag(tag)
    p.raw(h)
    return cred


def _compact_coin_tagged(u: Unpacker, p: Packer) -> int:
    """``MemPack (CompactForm Coin)``: tag 0 then ``VarLen Word64`` (Coin.hs:156-167)."""
    tag = u.tag()
    if tag != 0:
        raise MemPackError(f"Unrecognized Tag: {tag} while decoding CompactForm Coin")
    c = u.var_len(_WORD64_BITS, "Word64")
    p.tag(0)
    p.var_len(c)
    return c


def _compact_value(u: Unpacker, p: Packer) -> int:
    """``MemPack CompactValue`` (Value.hs:462-490); returns the ada."""
    tag = u.tag()
    if tag == 0:
        c = u.var_len(_WORD64_BITS, "Word64")
        p.tag(0)
        p.var_len(c)
        return c
    if tag == 1:
        c = u.var_len(_WORD64_BITS, "Word64")
        n = u.var_len(_WORD32_BITS, "Word32")
        rep = u.short_bytes()
        p.tag(1)
        p.var_len(c)
        p.var_len(n)
        p.short_bytes(rep)
        return c
    raise MemPackError(f"Unrecognized Tag: {tag} while decoding CompactValue")


def _value(u: Unpacker, p: Packer, era: TxOutEra) -> int:
    if era < TxOutEra.MARY:
        return _compact_coin_tagged(u, p)
    return _compact_value(u, p)


def _datum(u: Unpacker, p: Packer) -> None:
    """``MemPack (Datum era)`` (Data.hs:278-296): 0 none, 1 hash, 2 inline ``BinaryData``."""
    tag = u.tag()
    p.tag(tag)
    if tag == 0:
        return
    if tag == 1:
        p.raw(u.raw(_HASH32))
    elif tag == 2:
        p.short_bytes(u.short_bytes())
    else:
        raise MemPackError(f"Unrecognized Tag: {tag} while decoding Datum")


def _script(u: Unpacker, p: Packer, era: TxOutEra) -> None:
    """``MemPack (AlonzoScript era)`` (Alonzo/Scripts.hs:518-532)."""
    tag = u.tag()
    p.tag(tag)
    if tag == 0:
        raw = u.short_bytes()
        _validate_timelock(raw, int(era))
        p.short_bytes(raw)
    elif tag == 1:
        lang = u.tag()
        if lang >= _PLUTUS_LANGS[era]:
            raise MemPackError(f"Unrecognized Tag: {lang} while decoding PlutusScript")
        p.tag(lang)
        p.short_bytes(u.short_bytes())
    else:
        raise MemPackError(f"Unrecognized Tag: {tag} while decoding AlonzoScript")


def _unpack_tx_out(u: Unpacker, era: TxOutEra) -> bytes:
    p = Packer()
    tag = u.tag()
    if tag > _MAX_TAG[era]:
        raise MemPackError(f"Unrecognized Tag: {tag} while decoding TxOut")
    p.tag(tag)
    if tag in (2, 3):
        _credential(u, p)
        p.raw(u.raw(32))  # Addr28Extra: four native Word64, stored as they are
        _compact_coin_tagged(u, p)
        if tag == 3:
            p.raw(u.raw(32))  # DataHash32
        return p.result()
    p.short_bytes(u.short_bytes())  # CompactAddr: unvalidated ShortByteString
    _value(u, p, era)
    if tag == 1:
        p.raw(u.raw(_HASH32))
    elif tag == 4:
        p.short_bytes(u.short_bytes())  # BinaryData
    elif tag == 5:
        _datum(u, p)
        _script(u, p, era)
    return p.result()


# ---------------------------------------------------------------------------
# Native script check (MemPack (Timelock era) decodes the CBOR)
# ---------------------------------------------------------------------------


def _validate_timelock(raw: bytes, version: int) -> None:
    """``unpackMemoBytesM (eraProtVerLow @era)``: the bytes must decode as a ``Timelock``.

    Interim structural decoder of ``DecCBOR (Annotator (TimelockRaw era))``
    (vendor/cardano-ledger/eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs:246-259),
    run by ``decodeMemoBytes`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/MemoBytes/Internal.hs:137-160)
    with full consumption. The Timelock type and codec are m7.1.6's; this check is
    replaced by its decoder when it lands.
    """
    from vibe.cardano.binary.decoder import (
        decode_full,
        decode_record_sum,
        decode_seq,
    )
    from vibe.cardano.binary.decoding import Decoder, DecoderError

    def timelock(d: Decoder) -> None:
        def body(d: Decoder, tag: int) -> tuple[int, None]:
            if tag == 0:
                d.decode_fixed_sized(_HASH28)  # type: ignore[attr-defined]
                return 2, None
            if tag in (1, 2):
                decode_seq(d, timelock)
                return 2, None
            if tag == 3:
                d.decode_int()
                decode_seq(d, timelock)
                return 3, None
            if tag in (4, 5):
                d.decode_word64()
                return 2, None
            d.fail(f"Unknown tag {tag} for TimelockRaw")
            raise AssertionError  # unreachable

        decode_record_sum(d, "TimelockRaw", body)

    try:
        decode_full(version, "Timelock", timelock, raw)
    except (DecoderError, ValueError) as e:  # decodeMemoBytes' failure is unpack's failure
        raise MemPackError(f"Timelock: {e}") from e


# ---------------------------------------------------------------------------
# CompactTxOut
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CompactTxOut:
    """An output in its in-state compact form, held as its MemPack bytes.

    Construct with ``from_mempack`` (validating) or ``mk_tx_out`` (from address,
    value, datum and script, choosing the constructor as Haskell's ``mkTxOut``).
    """

    packed: bytes

    @classmethod
    def from_mempack(cls, data: bytes, era: TxOutEra = TxOutEra.CONWAY) -> CompactTxOut:
        """``unpack``: decode, validate and store the canonical re-packing.

        Raises ``MemPackError`` where the era's ``unpackM`` fails (unknown tag, short
        buffer, bad ``VarLen``, undecodable native script, bytes left over).
        """
        return cls(unpack_full("TxOut", lambda u: _unpack_tx_out(u, era), bytes(data)))

    def mempack(self) -> bytes:
        """``pack``."""
        return self.packed

    @property
    def tag(self) -> int:
        """The constructor tag (table in the module docstring)."""
        return self.packed[0]

    def _addr_span(self) -> tuple[int, int]:
        u = Unpacker(self.packed)
        u.tag()
        n = u.length()
        return u.pos, u.pos + n

    def compact_addr(self) -> bytes:
        """The serialized address (``viewCompactTxOut``'s ``CompactAddr``).

        For the ``AddrHash28`` forms it is rebuilt from the staking credential and
        ``Addr28Extra`` (``decodeAddress28``, Alonzo/TxOut.hs:127-142).
        """
        if self.tag in (2, 3):
            stake_tag = self.packed[1]
            stake = self.packed[2:30]
            extra = self.packed[30:62]
            return _decode_address28(stake_tag, stake, extra)
        lo, hi = self._addr_span()
        return self.packed[lo:hi]

    def coin(self) -> int:
        """The lovelace of the output (``compactCoinTxOutL``)."""
        u = Unpacker(self.packed)
        tag = u.tag()
        if tag in (2, 3):
            u.raw(1 + _HASH28 + 32)
            u.tag()
            return u.var_len(_WORD64_BITS, "Word64")
        u.short_bytes()
        u.tag()
        return u.var_len(_WORD64_BITS, "Word64")

    def value(self, era: TxOutEra = TxOutEra.CONWAY) -> tuple[int, dict[bytes, dict[bytes, int]]]:
        """``fromCompact`` of the output's value: the lovelace and the multi-asset map.

        Before Mary the value is a ``CompactForm Coin`` (no assets). The
        ``AddrHash28`` forms (tags 2, 3) are ada-only. A multi-asset
        ``CompactValue`` is read back by :func:`from_compact_multi_asset`
        (Haskell's ``from``, Mary/Value.hs:763-830).
        """
        if self.tag in (2, 3) or era < TxOutEra.MARY:
            return self.coin(), {}
        u = Unpacker(self.packed)
        u.tag()
        u.short_bytes()
        if u.tag() == 0:
            return u.var_len(_WORD64_BITS, "Word64"), {}
        c = u.var_len(_WORD64_BITS, "Word64")
        n = u.var_len(_WORD32_BITS, "Word32")
        return c, from_compact_multi_asset(n, u.short_bytes())

    def staking_credential(self) -> Credential | None:
        """The staking credential if the address is a base address (``StakeRefBase``).

        Pointer, enterprise and bootstrap addresses carry no credential stake in
        Conway (``applyUTxOConwayInstantStake``, Conway/State/Stake.hs:99-117).
        """
        if self.tag in (2, 3):
            h = self.packed[2:30]
            return key_hash_obj(h) if self.packed[1] == 1 else script_hash_obj(h)
        lo, hi = self._addr_span()
        if hi - lo != 1 + 2 * _HASH28:
            return None
        header = self.packed[lo]
        if header >> 4 > 3:
            return None
        h = self.packed[lo + 1 + _HASH28 : hi]
        return script_hash_obj(h) if header & 0x20 else key_hash_obj(h)

    def _after_value(self) -> Unpacker:
        """An unpacker positioned after the address and value of tags 0, 1, 4 and 5."""
        u = Unpacker(self.packed)
        u.tag()
        u.short_bytes()
        _compact_value(u, Packer())
        return u

    def datum(self) -> _NoDatum | DatumHash | InlineDatum:
        """The output's datum: ``datumTxOutF`` of the compact constructors.

        Tags 0 and 2 have none, 1 and 3 a datum hash (3 as ``DataHash32``,
        ``decodeDataHash32``), 4 an inline ``BinaryData``, 5 its ``Datum`` field
        (``getDatumBabbageTxOut``, Babbage/TxOut.hs:756-765; ``decodeDataHash32``,
        Alonzo/TxOut.hs:208-216).
        """
        tag = self.tag
        if tag in (0, 2):
            return NO_DATUM
        if tag == 3:
            u = Unpacker(self.packed)
            u.tag()
            u.tag()
            u.raw(_HASH28 + 32)
            u.tag()
            u.var_len(_WORD64_BITS, "Word64")
            return DatumHash(_decode_data_hash32(u.raw(32)))
        u = self._after_value()
        if tag == 1:
            return DatumHash(u.raw(_HASH32))
        if tag == 4:
            return InlineDatum(u.short_bytes())
        d = u.tag()  # tag 5: MemPack (Datum era)
        if d == 0:
            return NO_DATUM
        if d == 1:
            return DatumHash(u.raw(_HASH32))
        return InlineDatum(u.short_bytes())

    def data_hash(self) -> bytes | None:
        """``dataHashTxOutL``: the datum hash, ``None`` for no datum or an inline one."""
        d = self.datum()
        return d.data_hash if isinstance(d, DatumHash) else None

    def reference_script(self) -> NativeScript | PlutusScript | None:
        """``referenceScriptTxOutL`` (``referenceScriptBabbageTxOutL``, Babbage/TxOut.hs:274-286): only tag 5 (``TxOutCompactRefScript``)
        holds one.

        The native script is its original CBOR bytes (``Timelock`` is ``MemoBytes``),
        a Plutus script its language index and flat bytes (``MemPack (AlonzoScript
        era)``, Alonzo/Scripts.hs:518-532).
        """
        if self.tag != 5:
            return None
        u = self._after_value()
        d = u.tag()
        if d == 1:
            u.raw(_HASH32)
        elif d == 2:
            u.short_bytes()
        if u.tag() == 0:
            return NativeScript(u.short_bytes())
        lang = u.tag()
        return PlutusScript(lang, u.short_bytes())


def compact_value_fields(out: CompactTxOut) -> tuple[int, int, bytes]:
    """The output's ``CompactForm (Value era)``: ``(coin, number of assets, rep)``.

    Tags 2 and 3 (the ``AddrHash28`` forms) are ada-only (``CompactValueAdaOnly``); the
    others carry a ``MemPack CompactValue`` after the address (Mary/Value.hs:462-490):
    tag 0 the coin alone, tag 1 the coin, the asset count and the flat representation
    (``CompactValueMultiAsset``). ``n == 0`` means no multi-asset.
    """
    u = Unpacker(out.packed)
    tag = u.tag()
    if tag in (2, 3):
        u.raw(1 + _HASH28 + 32)
        u.tag()
        return u.var_len(_WORD64_BITS, "Word64"), 0, b""
    u.short_bytes()
    vtag = u.tag()
    coin = u.var_len(_WORD64_BITS, "Word64")
    if vtag == 0:
        return coin, 0, b""
    n = u.var_len(_WORD32_BITS, "Word32")
    return coin, n, u.short_bytes()


def enc_babbage_tx_out(e: Any, out: CompactTxOut) -> None:
    """``EncCBOR (BabbageTxOut era)`` (Babbage/TxOut.hs:514-519, ``encodeTxOut`` :594-609).

    ``TxOutCompact`` (tags 0 and 2): ``[addr, value]``; ``TxOutCompactDH`` (1 and 3):
    ``[addr, value, dataHash]``; ``TxOutCompactDatum`` (4) and ``TxOutCompactRefScript``
    (5): the ``Keyed`` map ``{0: addr, 1: value, 2: datum (omitted when NoDatum), 3:
    #6.24(script)}``. The address is the ``CompactAddr`` bytes, the value
    ``EncCBOR MaryValue``, the datum ``[0, hash]`` or ``[1, #6.24(bytes)]``
    (``EncCBOR (Datum era)``, Babbage/TxOut.hs; Alonzo/TxOut.hs), the script the nested
    CBOR of ``EncCBOR (AlonzoScript era)``: ``[0, timelock]`` or ``[language + 1, bytes]``
    (Alonzo/Scripts.hs). ``e`` is a :class:`vibe.cardano.binary.encoder.Encoder`.
    """
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.eras.mary.value import value_of_compact_tx_out

    tag = out.tag
    addr = out.compact_addr()
    value = value_of_compact_tx_out(out)
    if tag in (0, 2):
        e.encode_list_len(2)
        e.encode_bytes(addr)
        value.enc_cbor(e)
        return
    datum = out.datum()
    if tag in (1, 3):
        assert isinstance(datum, DatumHash)
        e.encode_list_len(3)
        e.encode_bytes(addr)
        value.enc_cbor(e)
        e.encode_bytes(datum.data_hash)
        return
    script = out.reference_script()
    n = 2 + (0 if isinstance(datum, _NoDatum) else 1) + (0 if script is None else 1)
    e.encode_map_len(n)
    e.encode_word(0)
    e.encode_bytes(addr)
    e.encode_word(1)
    value.enc_cbor(e)
    if isinstance(datum, DatumHash):
        e.encode_word(2)
        e.encode_list_len(2)
        e.encode_word(0)
        e.encode_bytes(datum.data_hash)
    elif isinstance(datum, InlineDatum):
        e.encode_word(2)
        e.encode_list_len(2)
        e.encode_word(1)
        e.encode_tag(24)
        e.encode_bytes(datum.binary_data)
    if script is not None:
        inner = Encoder(e.version)
        inner.encode_list_len(2)
        if isinstance(script, NativeScript):
            inner.encode_word(0)
            inner.encode_pre_encoded(script.script_bytes)
        else:
            inner.encode_word(script.language + 1)
            inner.encode_bytes(script.script_bytes)
        e.encode_word(3)
        e.encode_tag(24)
        e.encode_bytes(inner.result())


# ---------------------------------------------------------------------------
# Address28 / DataHash32 (Alonzo/TxOut.hs)
# ---------------------------------------------------------------------------


def _encode_address28(network: int, payment_is_key: bool, payment_hash: bytes) -> bytes:
    """``encodeAddress28`` (Alonzo/TxOut.hs:260-285), packed as four native ``Word64``."""
    a = int.from_bytes(payment_hash[0:8], "big")
    b = int.from_bytes(payment_hash[8:16], "big")
    c = int.from_bytes(payment_hash[16:24], "big")
    d32 = int.from_bytes(payment_hash[24:28], "big")
    d = (d32 << 32) | (2 if network == 1 else 0) | (1 if payment_is_key else 0)
    return b"".join(w.to_bytes(8, "little") for w in (a, b, c, d))


def _decode_address28(stake_tag: int, stake: bytes, extra: bytes) -> bytes:
    """``decodeAddress28`` (Alonzo/TxOut.hs:127-142): rebuild the base address bytes."""
    a, b, c, d = (int.from_bytes(extra[i : i + 8], "little") for i in range(0, 32, 8))
    network = 1 if d & 2 else 0
    payment_is_key = bool(d & 1)
    payment = (
        a.to_bytes(8, "big")
        + b.to_bytes(8, "big")
        + c.to_bytes(8, "big")
        + (d >> 32).to_bytes(4, "big")
    )
    addr_type = (0 if payment_is_key else 1) | (0 if stake_tag == 1 else 2)
    return bytes([(addr_type << 4) | network]) + payment + stake


def _encode_data_hash32(h: bytes) -> bytes:
    """``encodeDataHash32`` (Alonzo/TxOut.hs:287-293): big-endian words, packed native."""
    return b"".join(
        int.from_bytes(h[i : i + 8], "big").to_bytes(8, "little") for i in range(0, 32, 8)
    )


def _decode_data_hash32(raw: bytes) -> bytes:
    """``decodeDataHash32`` (Alonzo/TxOut.hs:208-216): the inverse of ``_encode_data_hash32``."""
    return b"".join(
        int.from_bytes(raw[i : i + 8], "little").to_bytes(8, "big") for i in range(0, 32, 8)
    )


# ---------------------------------------------------------------------------
# CompactValue `to` (Mary/Value.hs:613-741)
# ---------------------------------------------------------------------------


def compact_multi_asset_rep(multi_asset: Mapping[bytes, Mapping[bytes, int]]) -> tuple[int, bytes]:
    """``to``'s ``CompactValueMultiAsset`` payload: the asset count and the flat rep.

    Region A: quantities (``Word64``), B: policy-id offsets (``Word16``), C: asset-name
    offsets (``Word16``), all native byte order and ordered by asset name descending
    (stable over the policy-ascending flattening); D: the distinct policy ids
    ascending; E: the distinct asset names descending. Raises ``ValueError`` for a
    quantity outside ``Word64`` (Haskell's ``Nothing``).
    """
    triples = [
        (pid, name, q)
        for pid in sorted(multi_asset)
        for name, q in sorted(multi_asset[pid].items())
    ]
    n = len(triples)
    abc = n * 12
    pids = sorted({t[0] for t in triples})
    pid_off = {pid: abc + i * _HASH28 for i, pid in enumerate(pids)}
    names_desc = sorted({t[1] for t in triples}, reverse=True)
    name_off: dict[bytes, int] = {}
    off = abc + len(pids) * _HASH28
    for name in names_desc:
        name_off[name] = off
        off += len(name)
    prepared = []
    for pid, name, q in triples:
        if not 0 <= q < 2**64:
            raise ValueError(f"asset quantity {q} is outside Word64")
        prepared.append((pid_off[pid], name_off[name], q))
    prepared.sort(key=lambda t: t[1])  # sortOn (\(_, x, _) -> x): stable
    rep = bytearray(off)
    for i, (po, no, q) in enumerate(prepared):
        rep[8 * i : 8 * i + 8] = q.to_bytes(8, "little")
        rep[8 * n + 2 * i : 8 * n + 2 * i + 2] = po.to_bytes(2, "little")
        rep[10 * n + 2 * i : 10 * n + 2 * i + 2] = no.to_bytes(2, "little")
    for pid in pids:
        rep[pid_off[pid] : pid_off[pid] + _HASH28] = pid
    for name in names_desc:
        rep[name_off[name] : name_off[name] + len(name)] = name
    return n, bytes(rep)


def from_compact_multi_asset(n: int, rep: bytes) -> dict[bytes, dict[bytes, int]]:
    """``from (CompactValueMultiAsset c numAssets rep)``'s multi-asset (Mary/Value.hs:763-830).

    The inverse of :func:`compact_multi_asset_rep`. For each index ``i < n``: the
    quantity (``Word64`` at ``8i``), the policy-id offset (``Word16`` at ``8n + 2i``)
    and the asset-name offset (``Word16`` at ``10n + 2i``), native (little-endian)
    order. A policy id is the 28 bytes at its offset; an asset name runs from its
    offset to the next distinct offset in first-occurrence order (``nubOrd``), the
    last one to the end of the rep, as ``Word16`` differences (``assetLens``, so a
    length wraps as Haskell's does). ``valueFromList`` then sums repeated assets and
    drops zero quantities and empty policies (``insertMultiAsset (+)``, :855-892,
    934-938). A well-formed rep (the only kind ``to`` writes) names each asset once.
    """
    end = len(rep) & 0xFFFF  # fromIntegral (SBS.length rep) :: Word16
    raw = [
        (
            int.from_bytes(rep[8 * n + 2 * i : 8 * n + 2 * i + 2], "little"),
            int.from_bytes(rep[10 * n + 2 * i : 10 * n + 2 * i + 2], "little"),
            int.from_bytes(rep[8 * i : 8 * i + 8], "little"),
        )
        for i in range(n)
    ]
    ixs = list(dict.fromkeys(a for _, a, _ in raw))
    lens = {a: (b - a) & 0xFFFF for a, b in zip(ixs, [*ixs[1:], end], strict=True)}
    out: dict[bytes, dict[bytes, int]] = {}
    for p, a, q in raw:
        pid = rep[p : p + _HASH28]
        name = rep[a : a + lens[a]]
        assets = out.setdefault(pid, {})
        total = assets.get(name, 0) + q
        if total:
            assets[name] = total
        else:
            assets.pop(name, None)
        if not assets:
            del out[pid]
    return out


def _enc_value(e: Encoder, coin: int, multi_asset: Mapping[bytes, Mapping[bytes, int]]) -> None:
    """``EncCBOR MaryValue`` (Mary/Value.hs:354-362): the coin alone, else ``[coin, multiAsset]``.

    ``MultiAsset`` is the ``Map PolicyID (Map AssetName Integer)`` codec
    (``encodeMap``, keys ascending; ``AssetName`` orders as its bytes).
    """
    if not multi_asset:
        e.encode_integer(coin)
        return
    e.encode_list_len(2)
    e.encode_integer(coin)
    encode_map(
        e,
        lambda e, pid: e.encode_bytes(pid),
        lambda e, assets: encode_map(
            e, lambda e, n: e.encode_bytes(n), lambda e, q: e.encode_integer(q), assets
        ),
        multi_asset,
    )


def _enc_datum(e: Encoder, datum: object) -> None:
    """``EncCBOR (Datum era)`` (Plutus/Data.hs:297-301): ``[0, hash]`` or ``[1, #6.24(bytes)]``.

    ``Datum d`` is ``EncCBOR BinaryData``: ``encodeTag 24 <> encCBOR sbs`` (Data.hs:217-218).
    """
    e.encode_list_len(2)
    if isinstance(datum, DatumHash):
        e.encode_word(0)
        e.encode_bytes(datum.data_hash)
    else:
        assert isinstance(datum, InlineDatum)
        e.encode_word(1)
        e.encode_tag(24)
        e.encode_bytes(datum.binary_data)


def _script_bytes(script: NativeScript | PlutusScript) -> bytes:
    """``toCBOR (AlonzoScript era)`` (Alonzo/Scripts.hs:709-726): ``[0, timelock]`` or ``[lang, bytes]``.

    ``Timelock`` is ``MemoBytes``, written as its original bytes; a Plutus
    script's tag is its language plus one (V1 1, V2 2, V3 3).
    """
    from vibe.cardano.binary.decoding import Version

    e = Encoder(Version(0))
    e.encode_list_len(2)
    if isinstance(script, NativeScript):
        e.encode_word(0)
        e.encode_pre_encoded(script.script_bytes)
    else:
        e.encode_word(script.language + 1)
        e.encode_bytes(script.script_bytes)
    return e.result()


def enc_tx_out_cbor(e: Encoder, out: CompactTxOut, era: TxOutEra) -> None:
    """``EncCBOR`` of the era's ``TxOut`` from its compact form (the UTxO query results).

    * ``ShelleyTxOut`` (Shelley/TxOut.hs:153-157) and ``AlonzoTxOut``
      (Alonzo/TxOut.hs:378-388): ``[addr, value]``, or ``[addr, value, dataHash]``
      for the ``TxOutCompactDH`` forms (tags 1 and 3);
    * ``BabbageTxOut`` (Babbage/TxOut.hs:514-519): tags 0-3 as Alonzo, tags 4 and 5
      ``encodeTxOut`` (:594-608): a map ``{0: addr, 1: value, 2: datum, 3:
      #6.24(script)}`` without the datum when it is ``NoDatum`` and without the
      script when there is none (``Keyed``, a definite map of the present keys).

    The address is ``encCBOR CompactAddr`` (its bytes), the value
    ``encCBOR (CompactForm Coin)`` (a ``Word64``) before Mary and ``EncCBOR
    MaryValue`` of ``fromCompact`` from Mary on (:func:`_enc_value`).
    """
    tag = out.tag
    addr = out.compact_addr()
    coin, multi_asset = out.value(era)

    def value(e: Encoder) -> None:
        if era < TxOutEra.MARY:
            e.encode_word(coin)
        else:
            _enc_value(e, coin, multi_asset)

    if tag in (0, 2):
        e.encode_list_len(2)
        e.encode_bytes(addr)
        value(e)
        return
    if tag in (1, 3):
        datum = out.datum()
        assert isinstance(datum, DatumHash)
        e.encode_list_len(3)
        e.encode_bytes(addr)
        value(e)
        e.encode_bytes(datum.data_hash)
        return
    datum = out.datum()
    script = out.reference_script()
    e.encode_map_len(2 + (datum is not NO_DATUM) + (script is not None))
    e.encode_word(0)
    e.encode_bytes(addr)
    e.encode_word(1)
    value(e)
    if datum is not NO_DATUM:
        e.encode_word(2)
        _enc_datum(e, datum)
    if script is not None:
        e.encode_word(3)
        e.encode_tag(24)
        e.encode_bytes(_script_bytes(script))


# ---------------------------------------------------------------------------
# EncCBOR (BabbageTxOut era) (Babbage/TxOut.hs:514-519, 594-609)
# ---------------------------------------------------------------------------


def enc_compact_tx_out(out: CompactTxOut, era: TxOutEra = TxOutEra.CONWAY) -> bytes:
    """``serialize' (eraProtVerLow @era) txOut``: the CBOR Haskell writes for an in-state output.

    ``EncCBOR (BabbageTxOut era)`` (Babbage/TxOut.hs:514-519) matches the pattern
    synonyms in order, so the ``AddrHash28`` forms (tags 2 and 3) encode like the
    compact ones they view as (``viewCompactTxOut``, :352-375):

    * ``TxOutCompactRefScript`` (tag 5) and ``TxOutCompactDatum`` (tag 4): the map form,
      ``encodeTxOut`` (:594-609): ``Keyed`` with key 0 the address, 1 the value
      (``fromCompact``), 2 the datum unless ``NoDatum`` (``[0, hash]`` or
      ``[1, #6.24(bytes)]``, ``EncCBOR (Datum era)``, Plutus/Data.hs:297-301) and 3 the
      reference script as nested CBOR (``#6.24(bytes)`` of ``[0, timelock]`` or
      ``[1|2|3, binary]``, ``encodeScript``, Alonzo/Scripts.hs:723-726);
    * ``TxOutCompactDH`` (tags 1 and 3): ``[address, value, datum hash]``;
    * ``TxOutCompact`` (tags 0 and 2): ``[address, value]``.

    The value is ``encCBOR (MaryValue c ma)`` (Mary/Value.hs:354-362): the coin alone
    without assets, else ``[coin, {policy: {name: quantity}}]`` with the maps in key
    order (``Map``'s ``EncCBOR``). Only the Babbage-family outputs are written (Alonzo
    and earlier encode differently, and the Conway UTxO holds none of them).

    One port of the instance: this is :func:`enc_babbage_tx_out` (M7.4.21) into a fresh
    encoder at ``era``'s version.
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    if era < TxOutEra.BABBAGE:
        raise ValueError(f"enc_compact_tx_out writes BabbageTxOut, not a {era.name} TxOut")
    e = Encoder(Version(int(era)))
    enc_babbage_tx_out(e, out)
    return e.result()


# ---------------------------------------------------------------------------
# mkTxOut (Babbage/TxOut.hs:436-472)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _NoDatum:
    pass


NO_DATUM: Final = _NoDatum()


@dataclass(frozen=True, slots=True)
class DatumHash:
    """``DatumHash !DataHash``."""

    data_hash: bytes


@dataclass(frozen=True, slots=True)
class InlineDatum:
    """``Datum !(BinaryData era)``: the serialized Plutus data."""

    binary_data: bytes


@dataclass(frozen=True, slots=True)
class NativeScript:
    """``NativeScript`` (a ``Timelock``): its serialized bytes."""

    script_bytes: bytes


@dataclass(frozen=True, slots=True)
class PlutusScript:
    """``PlutusScript``: language index (0 = V1, 1 = V2, 2 = V3) and the flat bytes."""

    language: int
    script_bytes: bytes


def _pack_datum(p: Packer, datum: object) -> None:
    if isinstance(datum, _NoDatum):
        p.tag(0)
    elif isinstance(datum, DatumHash):
        p.tag(1)
        p.raw(datum.data_hash)
    elif isinstance(datum, InlineDatum):
        p.tag(2)
        p.short_bytes(datum.binary_data)
    else:
        raise TypeError(f"not a Datum: {datum!r}")


def _pack_value(p: Packer, coin: int, multi_asset: Mapping[bytes, Mapping[bytes, int]]) -> None:
    if not multi_asset:
        p.tag(0)
        p.var_len(coin)
        return
    n, rep = compact_multi_asset_rep(multi_asset)
    p.tag(1)
    p.var_len(coin)
    p.var_len(n)
    p.short_bytes(rep)


def mk_tx_out(
    addr: bytes,
    coin: int,
    multi_asset: Mapping[bytes, Mapping[bytes, int]] | None = None,
    datum: object = NO_DATUM,
    script: NativeScript | PlutusScript | None = None,
    era: TxOutEra = TxOutEra.CONWAY,
) -> CompactTxOut:
    """``mkTxOut``: pick the compact constructor Haskell picks for ``era``.

    ``addr`` is the serialized address (the wire ``CompactAddr``); ``multi_asset``
    maps policy id to asset name to quantity (zero quantities already removed, as
    ``MultiAsset`` normalizes them). From Alonzo, an ada-only output to a Shelley base
    address (types 0 to 3) with no datum or only a datum hash, and no script, becomes
    ``TxOut_AddrHash28_AdaOnly`` / ``..._DataHash32``; anything else keeps its
    address bytes (Babbage/TxOut.hs:436-472, the ``AlonzoTxOut`` pattern
    vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxOut.hs:315-333).
    Shelley to Mary have the single constructor ``TxOutCompact`` (tag 0) whatever the
    address (the ``ShelleyTxOut`` pattern,
    vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/TxOut.hs:139-145).
    A field the era's ``TxOut`` cannot hold raises ``ValueError``.
    """
    if not 0 <= coin < 2**64:
        raise ValueError(f"coin {coin} is outside Word64")
    ma = {pid: dict(assets) for pid, assets in (multi_asset or {}).items() if assets}
    if era < TxOutEra.ALONZO:
        if script is not None or not isinstance(datum, _NoDatum):
            raise ValueError(f"a {era.name} TxOut has no datum or reference script")
        if ma and era < TxOutEra.MARY:
            raise ValueError(f"a {era.name} TxOut holds only ada")
        p = Packer()
        p.tag(0)
        p.short_bytes(addr)
        _pack_value(p, coin, ma)  # CompactForm Coin and ada-only CompactValue share bytes
        return CompactTxOut(p.result())
    if era < TxOutEra.BABBAGE and (script is not None or isinstance(datum, InlineDatum)):
        raise ValueError("an Alonzo TxOut has no inline datum or reference script")
    header = addr[0] if addr else 0xFF
    is_base = len(addr) == 1 + 2 * _HASH28 and header >> 4 <= 3 and header & 0x0F <= 1
    p = Packer()
    if script is None and not ma and is_base and isinstance(datum, (_NoDatum, DatumHash)):
        network = header & 0x0F
        payment_is_key = not header & 0x10
        stake_is_key = not header & 0x20
        p.tag(3 if isinstance(datum, DatumHash) else 2)
        p.tag(1 if stake_is_key else 0)
        p.raw(addr[1 + _HASH28 :])
        p.raw(_encode_address28(network, payment_is_key, addr[1 : 1 + _HASH28]))
        p.tag(0)
        p.var_len(coin)
        if isinstance(datum, DatumHash):
            p.raw(_encode_data_hash32(datum.data_hash))
        return CompactTxOut(p.result())
    if script is not None:
        p.tag(5)
        p.short_bytes(addr)
        _pack_value(p, coin, ma)
        _pack_datum(p, datum)
        if isinstance(script, NativeScript):
            p.tag(0)
            p.short_bytes(script.script_bytes)
        else:
            p.tag(1)
            p.tag(script.language)
            p.short_bytes(script.script_bytes)
        return CompactTxOut(p.result())
    tag = {_NoDatum: 0, DatumHash: 1, InlineDatum: 4}[type(datum)]
    p.tag(tag)
    p.short_bytes(addr)
    _pack_value(p, coin, ma)
    if isinstance(datum, DatumHash):
        p.raw(datum.data_hash)
    elif isinstance(datum, InlineDatum):
        p.short_bytes(datum.binary_data)
    return CompactTxOut(p.result())


# ---------------------------------------------------------------------------
# From the wire TxOut (m7.1.8; rework plan §2.3, conflict 19)
# ---------------------------------------------------------------------------


def tx_out_field_spans(raw: bytes) -> dict[int, tuple[int, int]]:
    """Where each field of the encoded output ``raw`` sits: ``{field: (start, end)}``.

    The array form has its fields by position (0 address, 1 value, 2 datum hash), the
    map form by key (0 address, 1 value, 2 datum, 3 reference script); a repeated key
    gives its last occurrence, as ``SparseKeyed`` applies the fields in order
    (Babbage/TxOut.hs:618-676). Only extents are read (``skip_term``); what the fields
    hold is the fork's decoder's to judge (``ledger.eras.conway.tx_out``).

    Raises:
        DecoderError: if ``raw`` is not one well-formed array or map.
    """
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import TokenType, Version

    d = VersionedDecoder(raw, Version(9))
    spans: dict[int, tuple[int, int]] = {}
    if d.peek_token_type() in (TokenType.MAP_LEN, TokenType.MAP_LEN64, TokenType.MAP_LEN_INDEF):
        n = d.decode_map_len_or_indef()
        i = 0
        while (i < n) if n is not None else not d.decode_break_or():
            uint = d.peek_token_type() in (TokenType.UINT, TokenType.UINT64)
            key = d.decode_word() if uint else None
            if key is None:
                d.skip_term()
            start = d.offset()
            d.skip_term()
            if key is not None:
                spans[key] = (start, d.offset())
            i += 1
        return spans
    n = d.decode_list_len_or_indef()
    i = 0
    while (i < n) if n is not None else not d.decode_break_or():
        start = d.offset()
        d.skip_term()
        spans[i] = (start, d.offset())
        i += 1
    return spans


def _multi_asset_of(value: object) -> dict[bytes, dict[bytes, int]]:
    """The wire ``MultiAsset`` as plain bytes, without zero quantities or empty policies.

    A decoded ``MultiAsset`` never holds them (``decodeMultiAsset`` prunes them below
    version 9 and refuses them from 9, Mary/Value.hs:331-352); one built in Python is
    pruned the same way (``pruneZeroMultiAsset``).
    """
    out: dict[bytes, dict[bytes, int]] = {}
    for pid, assets in getattr(value, "multi_asset", {}).items():
        kept = {bytes(name): int(q) for name, q in assets.items() if q != 0}
        if kept:
            out[bytes(pid)] = kept
    return out


def tx_out_from_wire(
    out: TxOut,
    era: TxOutEra = TxOutEra.CONWAY,
    *,
    compact_addr: bytes | None = None,
) -> CompactTxOut:
    """``mkTxOut`` of a decoded wire output: its compact in-state form for ``era``.

    The address bytes are Haskell's ``CompactAddr`` of the decode: by default those of
    ``fromCborBothAddr`` at the era's lowest protocol version (``from_cbor_both_addr``,
    Address.hs:459-476: the original bytes, re-serialised for a pointer or below 7);
    the ledger state's decoder passes the ones ``fromCborBackwardsBothAddr`` kept
    (``compact_addr``). The value is the decoded ``MaryValue`` (a ``Coin`` before Mary),
    the datum the decoded ``DatumHash`` or the inline datum's ``BinaryData`` bytes (the
    bytes inside tag 24, ``makeBinaryData``, Plutus/Data.hs:220-239), the reference
    script a native script's original bytes (``Timelock`` is ``MemoBytes``) or a Plutus
    script's flat bytes with its language.

    The fields are taken from the output's original bytes (``original_cbor``); an
    output built in Python uses its encoding.

    Haskell: ``mkTxOut`` (Babbage/TxOut.hs:436-472), ``mkTxOutCompact``
    (Alonzo/TxOut.hs), the ``ShelleyTxOut`` pattern (Shelley/TxOut.hs:139-145).

    Raises:
        ValueError: if the output holds a field ``era``'s ``TxOut`` cannot hold.
    """
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.core_types import original_cbor
    from vibe.cardano.ledger.core.address import from_cbor_both_addr

    raw = original_cbor(out) or out.to_cbor()
    spans = tx_out_field_spans(raw)
    if compact_addr is None:
        d = VersionedDecoder(raw, Version(int(era)), offset=spans[0][0])
        compact_addr = from_cbor_both_addr(d)[1]
    datum: object = NO_DATUM
    if out.datum_hash is not None:
        datum = DatumHash(bytes(out.datum_hash))
    elif out.datum is not None:
        # datum_option = [1, #6.24(bytes .cbor plutus_data)]: keep the bytes in the tag.
        d = VersionedDecoder(raw, Version(int(era)), offset=spans[2][0])
        d.decode_list_len_or_indef()
        d.decode_word()
        d.decode_tag()
        datum = InlineDatum(d.decode_bytes())
    script: NativeScript | PlutusScript | None = None
    if out.script is not None:
        version = getattr(out.script, "version", None)
        if version is None:
            # script_ref = #6.24(bytes .cbor [0, native_script]): the native script's bytes.
            d = VersionedDecoder(raw, Version(int(era)), offset=spans[3][0])
            d.decode_tag()
            inner = d.decode_bytes()
            lo, hi = tx_out_field_spans(inner)[1]
            script = NativeScript(inner[lo:hi])
        else:
            script = PlutusScript(int(version) - 1, bytes(out.script))
    return mk_tx_out(
        compact_addr,
        int(out.amount.coin),
        _multi_asset_of(out.amount),
        datum,
        script,
        era,
    )
