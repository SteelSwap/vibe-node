"""Conway transaction witnesses: the wire contract for ``TxWits ConwayEra``.

Conway reuses Alonzo's witness set: ``type TxWits ConwayEra = AlonzoTxWits
ConwayEra`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxWits.hs:24-25).
The witness set, the redeemers and the datums are each memoized: their hashes
(the script integrity hash) are over the bytes they were decoded from.

Design D-I3 (wave I): the witness set a Conway transaction carries is decoded by the
pycardano fork (``TransactionWitnessSet``, with the fixed 32-byte vkey and 64-byte
signature of ``WitVKey``, the 4-field ``BootstrapWitness`` and the version 9 non-empty
gates); ``decode_conway_tx`` gives the 11.2.4 oracle's verdict on the witness-set
differential (``conway_tx.oracle.jsonl``, group ``witness``). The one field the fork
gets wrong are keys 0 to 2: its ``NativeScript`` takes a ``RequireMOf`` count outside
``Int`` and a slot outside ``Word64``, and the pinned fork takes the fixed-size fields
of a ``WitVKey`` or ``BootstrapWitness`` as indefinite-length bytes. So
:func:`check_tx_wits` decodes those keys with vibe's decoders over the original bytes
(``dec_timelock`` of M7.1.6 for the scripts; M7.1.10b).
The types below are the witness set's Haskell shape; :func:`decode_alonzo_tx_wits`
stays a stub until a caller needs vibe's own witness-set value.

Haskell counterpart (11.2.4 pins, ``W`` =
vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs).

Placeholders until the owning modules land a contract (each switches in the
PR that lands the type):

* Plutus ``Data`` and ``ExUnits``: m7.1.6 (``Cardano.Ledger.Plutus.Data``,
  ``Cardano.Ledger.Plutus.ExUnits``). ``ExUnits`` is ``(mem, steps)`` here.
* ``Script ConwayEra`` (``AlonzoScript``): m7.1.6. Typed ``object``.
* ``PlutusPurpose AsIx ConwayEra`` (``ConwayPlutusPurpose AsIx``,
  vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Scripts.hs:202-209):
  ``(tag, index)`` here, tag 0-5 in constructor order.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder, Version
from vibe.cardano.binary.memo_bytes import MemoBytes
from vibe.cardano.core_types import BootstrapWitness, DataHash, ScriptHash, WitVKey

__haskell_api__ = "Cardano.Ledger.Alonzo.TxWits"

_VKEY_KEY = 0
_NATIVE_SCRIPTS_KEY = 1
_BOOTSTRAP_KEY = 2
_SET_TAG = 258
_VKEY_SIZE = 32  # sizeVerKeyDSIGN Ed25519DSIGN
_SIG_SIZE = 64  # sizeSigDSIGN Ed25519DSIGN
_CHAIN_CODE_SIZE = 32
_V9 = Version(9)
_V12 = Version(12)


@dataclass(frozen=True, slots=True)
class RedeemersRaw:
    """Haskell: ``newtype RedeemersRaw era = RedeemersRaw (Map (PlutusPurpose AsIx era)
    (Data era, ExUnits))`` (W:149-152); decoder (list and map forms) W:566-615.

    Attributes:
        redeemers: ``(tag, index)`` to ``(data, (mem, steps))``.
    """

    redeemers: Mapping[tuple[int, int], tuple[object, tuple[int, int]]]


@dataclass(frozen=True, slots=True)
class Redeemers:
    """Haskell: ``newtype Redeemers era = MkRedeemers (MemoBytes (RedeemersRaw era))``
    (W:183-189).
    """

    memo: MemoBytes[RedeemersRaw]


@dataclass(frozen=True, slots=True)
class TxDatsRaw:
    """Haskell: ``newtype TxDatsRaw era = TxDatsRaw (Map DataHash (Data era))`` (W:307);
    decoder W:344-364; each datum keeps its own original bytes (``hashData``).
    """

    datums: Mapping[DataHash, object]


@dataclass(frozen=True, slots=True)
class TxDats:
    """Haskell: ``newtype TxDats era = MkTxDats (MemoBytes (TxDatsRaw era))`` (W:369-382)."""

    memo: MemoBytes[TxDatsRaw]


@dataclass(frozen=True, slots=True)
class AlonzoTxWitsRaw:
    """The witness set's fields.

    Haskell: ``data AlonzoTxWitsRaw era = AlonzoTxWitsRaw {atwrAddrTxWits,
    atwrBootAddrTxWits, atwrScriptTxWits, atwrDatsTxWits, atwrRdmrsTxWits}``
    (W:254-261). Keys 0 (vkey), 1 (native scripts), 2 (bootstrap), 3/6/7
    (PlutusV1/V2/V3 scripts), 4 (datums), 5 (redeemers); the script map merges
    keys 1, 3, 6 and 7.

    Attributes:
        addr_wits: ``atwrAddrTxWits``.
        boot_wits: ``atwrBootAddrTxWits``.
        scripts: ``atwrScriptTxWits`` (values are ``Script ConwayEra``, placeholder).
        dats: ``atwrDatsTxWits``.
        rdmrs: ``atwrRdmrsTxWits``.
    """

    addr_wits: frozenset[WitVKey]
    boot_wits: frozenset[BootstrapWitness]
    scripts: Mapping[ScriptHash, object]
    dats: TxDats
    rdmrs: Redeemers


@dataclass(frozen=True, slots=True)
class AlonzoTxWits:
    """Haskell: ``newtype AlonzoTxWits era = MkAlonzoTxWits (MemoBytes (AlonzoTxWitsRaw
    era))`` (W:271-273); ``pattern AlonzoTxWits`` (W:410-425).
    """

    memo: MemoBytes[AlonzoTxWitsRaw]


ConwayTxWits = AlonzoTxWits
"""Haskell: ``type TxWits ConwayEra = AlonzoTxWits ConwayEra``."""


def decode_alonzo_tx_wits(d: Decoder) -> AlonzoTxWits:
    """Decode a witness set, memoizing its bytes.

    Version-gated: from 12 ``decodeSparseKeyed``, below 12 the ``SparseKeyed``
    coder; both reject a repeated map key (``duplicateKey``,
    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:562-570)
    and unknown keys. From 9 the vkey and bootstrap sets are non-empty lists with
    an optional tag 258 whose duplicate elements are silently collapsed
    (``Set.fromList``); from 12 duplicate elements are rejected; below 9 plain
    lists (W:630-649).

    Haskell: ``DecCBOR (Annotator (AlonzoTxWitsRaw era))`` (W:619-721) and the
    ``Mem`` deriving for ``AlonzoTxWits`` (W:723-729).
    """
    raise NotImplementedError("m7.1.10 txwits-script-integrity")


def _dec_wit_vkey(d: Decoder) -> None:
    """``DecCBOR (WitVKey kr)``: ``decodeRecordNamed "WitVKey" (const 2)`` of a ``VKey``
    and a ``SignedDSIGN`` (libs/cardano-ledger-core/src/Cardano/Ledger/Keys/WitVKey.hs:106-110),
    both ``decodeFixedSized`` (cardano-crypto-class Cardano/Crypto/DSIGN/Ed25519.hs:356-375).
    """
    from vibe.cardano.binary.decoder import decode_record_named

    def fields(d: Decoder) -> None:
        d.decode_fixed_sized(_VKEY_SIZE)
        d.decode_fixed_sized(_SIG_SIZE)

    decode_record_named(d, "WitVKey", lambda _: 2, fields)


def _dec_bootstrap_witness(d: Decoder) -> None:
    """``DecCBOR BootstrapWitness``: ``decodeRecordNamed "BootstrapWitness" (const 4)``
    (libs/cardano-ledger-core/src/Cardano/Ledger/Keys/Bootstrap.hs:109-113): the key and
    the signature (``decodeFixedSized``), the ``ChainCode`` (a ``ByteArray``; its 32-byte
    check starts at version 12, Bootstrap.hs:79-85) and the attributes (a ``ByteArray``,
    ``decodeByteArray``: definite below version 12).
    """
    from vibe.cardano.binary.decoder import decode_record_named

    def fields(d: Decoder) -> None:
        d.decode_fixed_sized(_VKEY_SIZE)
        d.decode_fixed_sized(_SIG_SIZE)
        cc = d.decode_byte_array()
        if d.version >= _V12 and len(cc) != _CHAIN_CODE_SIZE:
            d.fail("ChainCode is expected to be 32 bytes in size")
        d.decode_byte_array()

    decode_record_named(d, "BootstrapWitness", lambda _: 4, fields)


def check_tx_wits(d: Decoder) -> None:
    """Consume one witness-set map at ``d``, decoding keys 0, 1 and 2 with vibe's decoders.

    The fork has already judged the witness set; this adds the verdicts it gets wrong
    (M7.1.10b):

    * key 1, ``nativeScriptsDecoder`` (W:701-716): below version 12 and from 9,
      ``allowTag setTag`` and ``decodeNonEmptyList`` of ``DecCBOR (Annotator (Timelock
      era))`` (eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs:246-287), the
      list definite or indefinite. The fork's ``NativeScript`` takes a ``RequireMOf``
      count outside ``Int`` and a slot outside ``Word64``;
    * keys 0 and 2, ``addrWitsSetDecoder`` (W:633-649) of :func:`_dec_wit_vkey` and
      :func:`_dec_bootstrap_witness`. The pinned fork takes a key, signature, chain code
      or attributes as indefinite-length bytes (fixed on fork main by PR #19; the
      repin is VNODE-686's). Below version 9 they are plain lists.

    Every other key is skipped (the fork's verdict). Version 12 (``decodeSparseKeyed``,
    the no-duplicates sets) is out of the fork's range and not handled here.

    Raises:
        DecoderError: a field Haskell refuses, where vibe's decoder stopped.
    """
    from vibe.cardano.binary.decoder import allow_tag, decode_list

    n = d.decode_map_len_or_indef()
    i = 0
    while (i < n) if n is not None else not d.decode_break_or():
        key = d.decode_word()
        field = _WIT_FIELDS.get(key)
        if field is None:
            d.skip_well_formed()  # type: ignore[attr-defined]
        else:
            if d.version >= _V9:
                allow_tag(d, _SET_TAG)
            decode_list(d, field)
        i += 1


def _dec_native_script(d: Decoder) -> None:
    """``DecCBOR (Annotator (Timelock era))``: vibe's ``dec_timelock`` (M7.1.6)."""
    from vibe.cardano.ledger.eras.allegra.scripts import dec_timelock

    dec_timelock(d)


_WIT_FIELDS: Mapping[int, Callable[[Decoder], None]] = {
    _VKEY_KEY: _dec_wit_vkey,
    _NATIVE_SCRIPTS_KEY: _dec_native_script,
    _BOOTSTRAP_KEY: _dec_bootstrap_witness,
}
