"""The shared PlutusV1/V2 translation of Alonzo and later: ``Cardano.Ledger.Alonzo.Plutus.TxInfo``.

Ports cardano-ledger-alonzo at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9),
``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/TxInfo.hs``
(``TxInfo.hs`` below), lines 104-478: the helpers the Babbage and Conway V1/V2
instances call (Babbage/TxInfo.hs, Conway/TxInfo.hs:520-559). The Alonzo era's own
``EraPlutusTxInfo 'PlutusV1 AlonzoEra`` instance (TxInfo.hs:139-170) is module 5.11
(DEFER-LOW: genesis sync only).

| Python | Haskell (TxInfo.hs) |
|---|---|
| :class:`TranslationLogicMissingInput` ... :class:`ImpossibleContextError` | ``data AlonzoContextError era`` (:213-221), CBOR tags 1, 7, 9, 10, 11 (:254-264) |
| :func:`trans_lookup_tx_out` | ``transLookupTxOut`` (:291-299) |
| :func:`trans_validity_interval` | ``transValidityInterval`` (:302-324): ``to`` has a *closed* upper bound |
| :func:`trans_tx_out` | ``transTxOut`` (:327-336): ``None`` for a Byron address |
| :func:`trans_tx_body_id` | ``transTxBodyId`` (:338-339) |
| :func:`trans_tx_body_certs` | ``transTxBodyCerts`` (:342-350) |
| :func:`trans_withdrawals`, :func:`trans_tx_body_withdrawals` | ``transWithdrawals``, ``transTxBodyWithdrawals`` (:352-360) |
| :func:`trans_tx_body_req_signer_hashes` | ``transTxBodyReqSignerHashes`` (:364-365) |
| :func:`trans_tx_wits_datums` | ``transTxWitsDatums``, ``transDatums`` (:368-372) |
| :func:`trans_policy_id`, :func:`trans_asset_name`, :func:`trans_multi_asset` | (:377-391) |
| :func:`trans_mint_value` | ``transMintValue`` (:399-400): **always** has the zero-ADA entry |
| :func:`trans_value` | ``transValue`` (:402-403) |
| :func:`trans_tx_cert`, :func:`trans_tx_cert_common` | ``transTxCert`` (:429-438), ``transTxCertCommon`` (:441-460) |
| :class:`GenesisDelegTxCert`, :class:`MirTxCert` | the ``GenesisDelegTxCert`` and ``MirTxCert`` patterns ``transTxCert`` matches (Shelley ``TxCert.hs:524-535``) |
| :func:`trans_plutus_purpose` | ``transPlutusPurpose`` (:443-462) |
| :func:`to_plutus_v1_args`, :func:`to_legacy_plutus_args` | ``toPlutusV1Args`` (:172-192), ``toLegacyPlutusArgs`` (:194-209) |

The inputs are the facade's types (decision 1): ``Tx``, ``TxBody``, ``TxOut``,
``TxIn`` and the witness set of the pycardano fork. The fields Haskell reads through
lenses (``inputsTxBodyL``, ``certsTxBodyL``, ``datsTxWitsL`` ...) are read by the
``*_tx_body``/``*_tx_wits``/``tx_out_*`` accessors below. Certificates are decoded
from the body's original bytes with vibe's own decoder (M7.1.9's
``decode_conway_tx_cert``), and datums and redeemers from the witness set's original
bytes, with the ``Data`` decoder of uplc: the fork's classes for those are not part
of the facade.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoder import VersionedDecoder, allow_tag
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, TokenType, Version
from vibe.cardano.core_types import (
    PlutusData,
    TxBody,
    TxIn,
    TxOut,
    decode_data,
    decode_data_at,
    ledger_api_v1,
    original_cbor,
)
from vibe.cardano.ledger.core.address import (
    AccountAddress,
    Addr,
    AddrBootstrap,
    decode_account_address,
    from_cbor_both_addr,
)
from vibe.cardano.ledger.core.credential import cred_ord
from vibe.cardano.ledger.core.plutus.language import (
    LegacyPlutusArgs,
    LegacyPlutusArgs2,
    LegacyPlutusArgs3,
    PlutusV1Args,
)
from vibe.cardano.ledger.core.plutus.tx_info import (
    PastHorizon,
    slot_to_posix_time,
    trans_account_address,
    trans_addr,
    trans_coin_to_value,
    trans_cred,
    trans_data_hash,
    trans_epoch_no,
    trans_key_hash,
    trans_tx_id,
    trans_tx_in,
)
from vibe.cardano.ledger.core.tx_out import tx_out_field_spans
from vibe.cardano.ledger.eras.alonzo.plutus.context import (
    ContextFailure,
    PlutusEra,
    PlutusPurpose,
    PurposeTag,
)

__all__ = [
    "ALONZO_CONTEXT_ERROR_TAGS",
    "EncodeInto",
    "encode_alonzo_context_error",
    "AlonzoContextError",
    "CertificateNotSupported",
    "ImpossibleContextError",
    "PlutusPurposeNotSupported",
    "TimeTranslationPastHorizon",
    "TranslationLogicMissingInput",
    "addr_tx_out",
    "certs_tx_body",
    "data_hash_tx_out",
    "data_tx_out",
    "dats_tx_wits",
    "datum_tx_out",
    "fee_tx_body",
    "get_spending_datum",
    "guard_context",
    "inputs_tx_body",
    "mint_tx_body",
    "outputs_tx_body",
    "proposal_procedures_tx_body",
    "rdmrs_tx_wits",
    "redeemer_pointer_inverse",
    "reference_inputs_tx_body",
    "reference_script_hash_tx_out",
    "req_signer_hashes_tx_body",
    "to_legacy_plutus_args",
    "to_plutus_v1_args",
    "GenesisDelegTxCert",
    "MirTxCert",
    "trans_asset_name",
    "trans_lookup_tx_out",
    "trans_mint_value",
    "trans_multi_asset",
    "trans_plutus_purpose",
    "trans_policy_id",
    "trans_tx_body_certs",
    "trans_tx_body_id",
    "trans_tx_body_req_signer_hashes",
    "trans_tx_body_withdrawals",
    "trans_tx_cert",
    "trans_tx_cert_common",
    "trans_tx_out",
    "trans_tx_wits_datums",
    "trans_validity_interval",
    "trans_value",
    "trans_withdrawals",
    "value_tx_out",
    "vldt_tx_body",
    "voting_procedures_tx_body",
    "withdrawals_tx_body",
]

PV1 = ledger_api_v1


# --- AlonzoContextError (TxInfo.hs:213-289) ------------------------------------------


@dataclass(frozen=True, slots=True)
class TranslationLogicMissingInput:
    """``TranslationLogicMissingInput TxIn``; tag 1. An input is not in the UTxO."""

    tx_in: TxIn


@dataclass(frozen=True, slots=True)
class TimeTranslationPastHorizon:
    """``TimeTranslationPastHorizon Text``; tag 7. A validity bound past the horizon."""

    text: str


@dataclass(frozen=True, slots=True)
class CertificateNotSupported:
    """``CertificateNotSupported (TxCert era)``; tag 9."""

    tx_cert: object


@dataclass(frozen=True, slots=True)
class PlutusPurposeNotSupported:
    """``PlutusPurposeNotSupported (PlutusPurpose AsItem era)``; tag 10."""

    purpose: PlutusPurpose


@dataclass(frozen=True, slots=True)
class ImpossibleContextError:
    """``ImpossibleContextError Text``; tag 11 (a freeform impossible-case message)."""

    text: str


AlonzoContextError = (
    TranslationLogicMissingInput
    | TimeTranslationPastHorizon
    | CertificateNotSupported
    | PlutusPurposeNotSupported
    | ImpossibleContextError
)

#: ``EncCBOR (AlonzoContextError era)`` sum tags (TxInfo.hs:254-264).
ALONZO_CONTEXT_ERROR_TAGS: dict[type, int] = {
    TranslationLogicMissingInput: 1,
    TimeTranslationPastHorizon: 7,
    CertificateNotSupported: 9,
    PlutusPurposeNotSupported: 10,
    ImpossibleContextError: 11,
}

#: ``encCBOR`` of an era's ``TxCert`` and ``PlutusPurpose AsItem`` onto an encoder: the
#: payload encoders a context-error sum needs (the era's own, e.g. Conway's).
EncodeInto = Callable[[Any, Any], None]


def encode_alonzo_context_error(
    e: Any,
    err: AlonzoContextError,
    *,
    enc_tx_cert: EncodeInto,
    enc_purpose_item: EncodeInto,
) -> None:
    """``EncCBOR (AlonzoContextError era)`` (Plutus/TxInfo.hs:266-281): ``[tag, payload]``.

    ``Sum`` with :data:`ALONZO_CONTEXT_ERROR_TAGS`: a ``TxIn``, a ``Text`` (``encodeString``),
    the era's ``TxCert``, the era's ``PlutusPurpose AsItem``, a ``Text``.
    """
    from vibe.cardano.ledger.core.tx_in import encode_tx_in

    e.encode_list_len(2)
    e.encode_word(ALONZO_CONTEXT_ERROR_TAGS[type(err)])
    if isinstance(err, TranslationLogicMissingInput):
        encode_tx_in(e, err.tx_in)
    elif isinstance(err, (TimeTranslationPastHorizon, ImpossibleContextError)):
        e.encode_string(err.text)
    elif isinstance(err, CertificateNotSupported):
        enc_tx_cert(e, err.tx_cert)
    else:
        enc_purpose_item(e, err.purpose)


# --- the lenses, over the facade's types ---------------------------------------------


def _version(era: PlutusEra) -> Version:
    """The version the era's ledger types are decoded at (``eraProtVerLow``)."""
    return ERA_PROT_VER_LOW[era.name]


def _raw(x: object) -> bytes:
    raw = original_cbor(x)
    return raw if raw is not None else x.to_cbor()  # type: ignore[attr-defined]


def _map_spans(raw: bytes, version: Version) -> dict[int, int]:
    """Offsets of the values of a CBOR map with ``Word`` keys, by key.

    The map is a witness set or a transaction body the transaction decoder (the
    pycardano fork's) has already accepted; the values are only stepped over, as
    well-formed items (:meth:`CborReader.skip_well_formed`). Haskell reads these
    fields with their typed decoders (``DecCBOR (Annotator (AlonzoTxWitsRaw era))``,
    Alonzo/TxWits.hs:620-721, and the era's body decoder), never ``decodeTerm``:
    a ``Data`` value there may hold a bignum over an indefinite chunked byte string
    (plutus-core's ``encodeInteger`` above 64 bytes), which ``decodeData`` accepts
    and ``decodeTerm`` refuses.
    """
    d = VersionedDecoder(raw, version)
    n = d.decode_map_len_or_indef()
    out: dict[int, int] = {}
    i = 0
    while (i < n) if n is not None else not d.decode_break_or():
        key = d.decode_word()
        out[key] = d.offset()
        d.skip_well_formed()
        i += 1
    return out


def _seq_at(raw: bytes, offset: int, version: Version, element: Callable) -> list:
    """A list, optionally under the set tag 258, of ``element`` values."""
    d = VersionedDecoder(raw, version, offset=offset)
    if d.peek_token_type() in (TokenType.TAG, TokenType.TAG64):
        allow_tag(d, 258)
    n = d.decode_list_len_or_indef()
    out = []
    i = 0
    while (i < n) if n is not None else not d.decode_break_or():
        out.append(element(d))
        i += 1
    return out


def inputs_tx_body(body: TxBody) -> list[TxIn]:
    """``Set.toList (txBody ^. inputsTxBodyL)``: ascending ``TxIn`` order."""
    return sorted(set(body.inputs or ()))


def reference_inputs_tx_body(body: TxBody) -> list[TxIn]:
    """``Set.toList (txBody ^. referenceInputsTxBodyL)``: ascending ``TxIn`` order."""
    return sorted(set(body.reference_inputs or ()))


def outputs_tx_body(body: TxBody) -> list[TxOut]:
    """``F.toList (txBody ^. outputsTxBodyL)``, in body order."""
    return list(body.outputs or ())


def fee_tx_body(body: TxBody) -> int:
    """``txBody ^. feeTxBodyL``."""
    return int(body.fee)


def vldt_tx_body(body: TxBody) -> tuple[int | None, int | None]:
    """``txBody ^. vldtTxBodyL``: ``ValidityInterval invalidBefore invalidHereafter`` (keys 8, 3)."""
    return body.validity_start, body.ttl


def mint_tx_body(body: TxBody) -> list[tuple[bytes, list[tuple[bytes, int]]]]:
    """``txBody ^. mintTxBodyL`` as ascending ``(PolicyID, [(AssetName, quantity)])``.

    A decoded ``MultiAsset`` holds no zero quantity and no empty policy
    (``decodeMultiAsset`` prunes them below version 9 and refuses them from 9).
    """
    return _multi_asset(body.mint)


def _multi_asset(ma: object) -> list[tuple[bytes, list[tuple[bytes, int]]]]:
    out = []
    for pid, assets in (ma or {}).items():  # type: ignore[attr-defined]
        kept = sorted((bytes(name), int(q)) for name, q in assets.items() if q != 0)
        if kept:
            out.append((bytes(pid), kept))
    out.sort(key=lambda e: e[0])
    return out


def certs_tx_body(body: TxBody, era: PlutusEra) -> list[object]:
    """``F.toList (txBody ^. certsTxBodyL)``: the body's certificates (key 4), in order.

    Decoded from the body's original bytes with vibe's ``decode_conway_tx_cert``
    (M7.1.9). From version 9 the field is an ``OSet`` (``decodeOSet``: a repeated
    certificate keeps its first position); before 9 a ``StrictSeq``. Shelley's
    certificate tags 0-4 have Conway's wire shape (Conway tags 0 and 1 are the
    deposit-less registration forms). Genesis delegation (5) and MIR (6), before
    version 9 only, are :class:`GenesisDelegTxCert` and :class:`MirTxCert` over the
    certificate's original bytes: the transaction decoder (the pycardano fork's, since
    the M7.1.4e repin) has already judged them, and ``transTxCert`` reads only which
    one it is.
    """
    from vibe.cardano.ledger.eras.conway.tx_cert import decode_conway_tx_cert

    version = _version(era)
    raw = _raw(body)
    off = _map_spans(raw, version).get(4)
    if off is None:
        return []

    def element(d: VersionedDecoder) -> object:
        if version < 9:
            peek = VersionedDecoder(raw, version, offset=d.offset())
            peek.decode_list_len_or_indef()
            tag = peek.decode_word()
            if tag in (5, 6):
                start = d.offset()
                d.skip_well_formed()
                cert = raw[start : d.offset()]
                return GenesisDelegTxCert(cert) if tag == 5 else MirTxCert(cert)
        return decode_conway_tx_cert(d)

    certs = _seq_at(raw, off, version, element)
    if version < 9:
        return certs
    out: list[object] = []
    for c in certs:
        if c not in out:
            out.append(c)
    return out


def withdrawals_tx_body(body: TxBody) -> list[tuple[AccountAddress, int]]:
    """``Map.toList (unWithdrawals (txBody ^. withdrawalsTxBodyL))``: ascending ``AccountAddress``.

    ``AccountAddress``'s derived ``Ord``: the network (``Testnet`` first), then the
    credential (``ScriptHashObj`` first, then the hash bytes).
    """
    out = [(decode_account_address(bytes(k)), int(v)) for k, v in (body.withdraws or {}).items()]
    out.sort(key=lambda e: (int(e[0].network_id), cred_ord(e[0].account_id.credential)))
    return out


def req_signer_hashes_tx_body(body: TxBody) -> list[bytes]:
    """``Set.toList (txBody ^. reqSignerHashesTxBodyG)``: ascending key hashes."""
    return sorted({bytes(h) for h in (body.required_signers or ())})


def _wits_spans(tx: object, era: PlutusEra) -> tuple[bytes, dict[int, int]]:
    raw = _raw(tx.transaction_witness_set)  # type: ignore[attr-defined]
    return raw, _map_spans(raw, _version(era))


def dats_tx_wits(tx: object, era: PlutusEra) -> list[tuple[bytes, PlutusData]]:
    """``Map.toList (unTxDats (tx ^. witsTxL . datsTxWitsL))``: ``(DataHash, Data)`` ascending.

    ``TxDats`` is ``Map.fromElems hashData``: each datum keyed by the Blake2b-256 of
    the bytes it was decoded from (Alonzo/TxWits.hs:344-364).

    Each datum's extent is the one ``decodeData`` read (``decode_data_at``'s end),
    as the ``Annotator`` slice of ``TxDats`` keeps it (TxWits.hs:344-379), and the
    next element is read from there.
    """
    raw, spans = _wits_spans(tx, era)
    off = spans.get(4)
    if off is None:
        return []
    version = _version(era)
    d = VersionedDecoder(raw, version, offset=off)
    if d.peek_token_type() in (TokenType.TAG, TokenType.TAG64):
        allow_tag(d, 258)
    n = d.decode_list_len_or_indef()
    out: dict[bytes, PlutusData] = {}
    i = 0
    while (i < n) if n is not None else not d.decode_break_or():
        start = d.offset()
        value, end = decode_data_at(raw, start)
        out[hashlib.blake2b(raw[start:end], digest_size=32).digest()] = value
        d = VersionedDecoder(raw, version, offset=end)
        i += 1
    return sorted(out.items(), key=lambda e: e[0])


def rdmrs_tx_wits(
    tx: object, era: PlutusEra
) -> list[tuple[PlutusPurpose, tuple[PlutusData, tuple[int, int]]]]:
    """``Map.toList (tx ^. witsTxL . rdmrsTxWitsL . unRedeemersL)``, ascending ``PlutusPurpose AsIx``.

    The list form ``[tag, index, data, [mem, steps]]`` and, from version 9, the map
    form ``{[tag, index]: [data, [mem, steps]]}``; both are ``Map.fromList`` of the
    entries, so a repeated key keeps its last entry (Alonzo/TxWits.hs:566-615).

    The witness set is one the transaction decoder accepted, so only its framing is
    read. Each array may be indefinite where Haskell's decoder takes one, and its break
    is read: the map key (``CBORGroup``'s ``decodeRecordNamed``, Binary/Group.hs:33-35),
    the list entry (``decodeRecordNamed "Redeemer"``, TxWits.hs:604-612), and from
    version 12 the map value (``decodeTuple``, Binary/Decoding/DecCBOR.hs:297-303) and
    the ex units (ExUnits.hs:208-216).
    """
    raw, spans = _wits_spans(tx, era)
    off = spans.get(5)
    if off is None:
        return []
    version = _version(era)
    d = VersionedDecoder(raw, version, offset=off)
    out: dict[tuple[int, int], tuple[PlutusData, tuple[int, int]]] = {}

    def data_and_units() -> tuple[PlutusData, tuple[int, int]]:
        # The redeemer's ``Data`` ends where ``decodeData`` stopped (``RedeemersRaw``,
        # TxWits.hs:566-615); the ex units are read from there.
        nonlocal d
        value, end = decode_data_at(raw, d.offset())
        d = VersionedDecoder(raw, version, offset=end)
        units = d.decode_list_len_or_indef()
        mem, steps = d.decode_word64(), d.decode_word64()
        if units is None:
            d.decode_break_or()
        return value, (mem, steps)

    if d.peek_token_type() in (TokenType.MAP_LEN, TokenType.MAP_LEN64, TokenType.MAP_LEN_INDEF):
        n = d.decode_map_len_or_indef()
        i = 0
        while (i < n) if n is not None else not d.decode_break_or():
            k = d.decode_list_len_or_indef()
            key = (d.decode_word(), d.decode_word32())
            if k is None:
                d.decode_break_or()
            v = d.decode_list_len_or_indef()
            out[key] = data_and_units()
            if v is None:
                d.decode_break_or()
            i += 1
    else:
        n = d.decode_list_len_or_indef()
        i = 0
        while (i < n) if n is not None else not d.decode_break_or():
            m = d.decode_list_len_or_indef()
            key = (d.decode_word(), d.decode_word32())
            out[key] = data_and_units()
            if m is None:
                d.decode_break_or()
            i += 1
    return [(PlutusPurpose(PurposeTag(tag), ix), v) for (tag, ix), v in sorted(out.items())]


def _tx_out_spans(out: TxOut) -> tuple[bytes, dict[int, tuple[int, int]]]:
    raw = _raw(out)
    return raw, tx_out_field_spans(raw)


def addr_tx_out(out: TxOut, era: PlutusEra) -> Addr:
    """``txOut ^. addrTxOutL``: the output's address, as decoded."""
    raw, spans = _tx_out_spans(out)
    return from_cbor_both_addr(VersionedDecoder(raw, _version(era), offset=spans[0][0]))[0]


def value_tx_out(out: TxOut) -> tuple[int, list[tuple[bytes, list[tuple[bytes, int]]]]]:
    """``txOut ^. valueTxOutL``: ``MaryValue coin multiAsset`` (multi-asset ascending)."""
    amount = out.amount
    coin = getattr(amount, "coin", amount)
    return int(coin), _multi_asset(getattr(amount, "multi_asset", None))


def data_hash_tx_out(out: TxOut) -> bytes | None:
    """``txOut ^. dataHashTxOutL``: the datum hash, ``SNothing`` for an inline datum."""
    return bytes(out.datum_hash) if out.datum_hash is not None else None


def data_tx_out(out: TxOut) -> PlutusData | None:
    """``txOut ^. dataTxOutL``: the inline datum's value, ``None`` without one.

    The ``BinaryData`` bytes inside the ``#6.24`` tag of ``[1, #6.24(bytes)]``,
    decoded (``binaryDataToData``).
    """
    if out.datum is None:
        return None
    raw, spans = _tx_out_spans(out)
    d = VersionedDecoder(raw, Version(9), offset=spans[2][0])
    d.decode_list_len_or_indef()
    d.decode_word()
    d.decode_tag()
    return decode_data(d.decode_bytes())


def datum_tx_out(out: TxOut) -> tuple[str, object]:
    """``txOut ^. datumTxOutF``: ``("none", None)``, ``("hash", bytes)`` or ``("inline", Data)``."""
    if out.datum_hash is not None:
        return "hash", bytes(out.datum_hash)
    inline = data_tx_out(out)
    if inline is not None:
        return "inline", inline
    return "none", None


def reference_script_hash_tx_out(out: TxOut, era: PlutusEra) -> bytes | None:
    """``hashScript <$> txOut ^. referenceScriptTxOutL``: the reference script's hash.

    The script is read from ``#6.24(bytes .cbor script)`` (key 3) and hashed over
    its original bytes (``hashScript``, Core.hs:615-620).
    """
    if out.script is None:
        return None
    from vibe.cardano.ledger.eras.alonzo.scripts import dec_alonzo_script, hash_script

    raw, spans = _tx_out_spans(out)
    version = _version(era)
    d = VersionedDecoder(raw, version, offset=spans[3][0])
    d.decode_tag()
    inner = d.decode_bytes()
    script = dec_alonzo_script(VersionedDecoder(inner, version), era.name)
    return bytes(hash_script(script))


# --- the translation helpers (TxInfo.hs:291-462) -------------------------------------


def trans_lookup_tx_out(era: PlutusEra, utxo: Mapping[TxIn, TxOut], tx_in: TxIn) -> TxOut:
    """``transLookupTxOut`` (TxInfo.hs:291-299): the output ``tx_in`` spends.

    Raises:
        ContextFailure: ``TranslationLogicMissingInput``, injected into the era.
    """
    out = utxo.get(tx_in)
    if out is None:
        raise era.fail_alonzo(TranslationLogicMissingInput(tx_in))
    return out


def _trans_slot(era: PlutusEra, epoch_info: object, system_start: object, slot: int):
    try:
        return slot_to_posix_time(epoch_info, system_start, slot)
    except PastHorizon as e:
        raise era.fail_alonzo(TimeTranslationPastHorizon(e.text)) from e


def trans_validity_interval(
    era: PlutusEra,
    epoch_info: object,
    system_start: object,
    vldt: tuple[int | None, int | None],
) -> ledger_api_v1.Interval:
    """``transValidityInterval`` (TxInfo.hs:302-324): the validity interval in POSIX time.

    Alonzo and Babbage: an upper bound alone is ``PV1.to t``, *inclusive*
    (``Interval (LowerBound NegInf True) (upperBound t)``); both bounds give
    ``[lowerBound t1, strictUpperBound t2)``. Conway has its own version with a
    strict upper bound in every case (Conway/TxInfo.hs:791-811).

    Raises:
        ContextFailure: ``TimeTranslationPastHorizon``, for the first bound past the
            horizon.
    """
    before, hereafter = vldt
    neg = PV1.LowerBound(PV1.NegInf(), True)
    pos = PV1.UpperBound(PV1.PosInf(), True)
    if before is None and hereafter is None:
        return PV1.Interval(neg, pos)
    if hereafter is None:
        t = _trans_slot(era, epoch_info, system_start, before)  # type: ignore[arg-type]
        return PV1.Interval(PV1.LowerBound(PV1.Finite(t), True), pos)
    if before is None:
        t = _trans_slot(era, epoch_info, system_start, hereafter)
        return PV1.Interval(neg, PV1.UpperBound(PV1.Finite(t), True))
    t1 = _trans_slot(era, epoch_info, system_start, before)
    t2 = _trans_slot(era, epoch_info, system_start, hereafter)
    return PV1.Interval(
        PV1.LowerBound(PV1.Finite(t1), True), PV1.UpperBound(PV1.Finite(t2), False)
    )


def trans_tx_out(out: TxOut, era: PlutusEra) -> ledger_api_v1.TxOut | None:
    """``transTxOut`` (TxInfo.hs:327-336): the V1 ``TxOut``; ``None`` for a Byron address.

    The datum is the datum hash only (``dataHashTxOutL``, ``SNothing`` for an inline
    datum, which the Babbage and Conway callers refuse first).
    """
    addr = addr_tx_out(out, era)
    if isinstance(addr, AddrBootstrap):
        return None
    address = trans_addr(addr)
    assert address is not None
    dh = data_hash_tx_out(out)
    return PV1.TxOut(
        address, trans_value(*value_tx_out(out)), None if dh is None else trans_data_hash(dh)
    )


def trans_tx_body_id(body: TxBody) -> ledger_api_v1.TxId:
    """``transTxBodyId``: ``PV1.TxId`` of the Blake2b-256 of the body's original bytes."""
    return trans_tx_id(hashlib.blake2b(_raw(body), digest_size=32).digest())


def trans_tx_body_certs(
    era: PlutusEra, body: TxBody, to_plutus_tx_cert: Callable[[object], object]
) -> list[object]:
    """``transTxBodyCerts`` (TxInfo.hs:342-350): ``mapM (toPlutusTxCert proxy pv)`` of the certs."""
    return [to_plutus_tx_cert(c) for c in certs_tx_body(body, era)]


def _staking_credential_ord(sc: ledger_api_v1.StakingCredential) -> tuple:
    """The derived ``Ord`` of ``PV1.StakingCredential`` (``StakingHash`` first)."""
    if isinstance(sc, PV1.StakingHash):
        c = sc.credential
        if isinstance(c, PV1.PubKeyCredential):
            return (0, 0, c.pub_key_hash.get_pub_key_hash)
        return (0, 1, c.script_hash.get_script_hash)
    return (1, sc.slot, sc.tx_ix, sc.cert_ix)


def trans_withdrawals(
    withdrawals: Sequence[tuple[AccountAddress, int]],
) -> list[tuple[ledger_api_v1.StakingCredential, int]]:
    """``transWithdrawals`` (TxInfo.hs:352-356) then ``Map.toList``.

    ``Map.foldlWithKey'`` over the ascending account addresses inserts
    ``StakingHash (transAccountAddress a) -> n``: two addresses with one credential
    (different networks) keep the later one's amount. The result is ascending in
    ``PV1.StakingCredential``'s ``Ord``.
    """
    acc: dict[tuple, tuple[ledger_api_v1.StakingCredential, int]] = {}
    for acct, coin in withdrawals:
        sc = PV1.StakingHash(trans_account_address(acct))
        acc[_staking_credential_ord(sc)] = (sc, int(coin))
    return [acc[k] for k in sorted(acc)]


def trans_tx_body_withdrawals(body: TxBody) -> list[tuple[ledger_api_v1.StakingCredential, int]]:
    """``transTxBodyWithdrawals`` (TxInfo.hs:358-360)."""
    return trans_withdrawals(withdrawals_tx_body(body))


def trans_tx_body_req_signer_hashes(body: TxBody) -> list[ledger_api_v1.PubKeyHash]:
    """``transTxBodyReqSignerHashes`` (TxInfo.hs:364-365): ascending."""
    return [trans_key_hash(h) for h in req_signer_hashes_tx_body(body)]


def trans_tx_wits_datums(
    tx: object, era: PlutusEra
) -> list[tuple[ledger_api_v1.DatumHash, ledger_api_v1.Datum]]:
    """``transTxWitsDatums`` = ``transDatums`` (TxInfo.hs:368-372): ascending by hash."""
    return [(PV1.DatumHash(h), PV1.Datum(d)) for h, d in dats_tx_wits(tx, era)]


def trans_policy_id(pid: bytes) -> ledger_api_v1.CurrencySymbol:
    """``transPolicyID (PolicyID (ScriptHash x)) = PV1.CurrencySymbol (toBuiltin (hashToBytes x))``."""
    return PV1.CurrencySymbol(bytes(pid))


def trans_asset_name(name: bytes) -> ledger_api_v1.TokenName:
    """``transAssetName (AssetName bs) = PV1.TokenName (toBuiltin (fromShort bs))``."""
    return PV1.TokenName(bytes(name))


def _multi_asset_entries(ma: Sequence[tuple[bytes, Sequence[tuple[bytes, int]]]]) -> list:
    return [
        (trans_policy_id(pid), PV1.Map((trans_asset_name(n), q) for n, q in assets))
        for pid, assets in ma
    ]


def trans_multi_asset(
    ma: Sequence[tuple[bytes, Sequence[tuple[bytes, int]]]],
) -> ledger_api_v1.Value:
    """``transMultiAsset`` (TxInfo.hs:380-389): the ascending maps as association lists."""
    return PV1.Value(PV1.Map(_multi_asset_entries(ma)))


def trans_value(
    coin: int, ma: Sequence[tuple[bytes, Sequence[tuple[bytes, int]]]]
) -> ledger_api_v1.Value:
    """``transValue (MaryValue c m) = transCoinToValue c <> transMultiAsset m`` (:402-403).

    ``Value``'s ``<>`` is ``unionWith (+)``, whose ``AssocMap.union`` keeps the left
    map's entries first and appends the right map's new keys
    (plutus-tx AssocMap.hs:287-305; PlutusLedgerApi/V1/Value.hs:420-444). No policy
    id is the empty ADA symbol, so the result is the ADA entry (kept even when zero)
    followed by the policies, ascending.
    """
    ada = trans_coin_to_value(coin).get_value.un_map
    return PV1.Value(PV1.Map(ada + tuple(_multi_asset_entries(ma))))


def trans_mint_value(
    ma: Sequence[tuple[bytes, Sequence[tuple[bytes, int]]]],
) -> ledger_api_v1.Value:
    """``transMintValue m = transCoinToValue zero <> transMultiAsset m`` (TxInfo.hs:399-400).

    The V1/V2 quirk: the mint ``Value`` always starts with a zero-ADA entry, as when
    the field was a ``MaryValue`` ("Hysterical raisins", :392-398).
    """
    return trans_value(0, ma)


def trans_tx_cert_common(era: PlutusEra, cert: object) -> ledger_api_v1.DCert:
    """``transTxCertCommon`` (TxInfo.hs:420-441), over vibe's ``ConwayTxCert`` values.

    The Shelley patterns as Conway defines them (Conway/TxCert.hs:130-172):
    ``RegTxCert``/``UnRegTxCert`` are the deposit-less ``ConwayRegCert``/
    ``ConwayUnRegCert``, ``DelegStakeTxCert`` is ``ConwayDelegCert c (DelegStake kh)``.
    Anything else is ``CertificateNotSupported``.

    Raises:
        ContextFailure: ``CertificateNotSupported``, injected into the era.
    """
    from vibe.cardano.ledger.eras.conway import tx_cert as tc

    if isinstance(cert, tc.ConwayRegCert) and cert.deposit is None:
        return PV1.DCertDelegRegKey(PV1.StakingHash(trans_cred(cert.credential)))
    if isinstance(cert, tc.ConwayUnRegCert) and cert.deposit is None:
        return PV1.DCertDelegDeRegKey(PV1.StakingHash(trans_cred(cert.credential)))
    if isinstance(cert, tc.ConwayDelegCert) and isinstance(cert.delegatee, tc.DelegStake):
        return PV1.DCertDelegDelegate(
            PV1.StakingHash(trans_cred(cert.credential)), trans_key_hash(cert.delegatee.pool_id)
        )
    if isinstance(cert, tc.RegPool):
        p = cert.params
        return PV1.DCertPoolRegister(trans_key_hash(p.spp_id), PV1.PubKeyHash(bytes(p.spp_vrf)))
    if isinstance(cert, tc.RetirePool):
        return PV1.DCertPoolRetire(trans_key_hash(cert.pool_id), trans_epoch_no(cert.epoch))
    raise era.fail_alonzo(CertificateNotSupported(cert))


@dataclass(frozen=True, slots=True)
class GenesisDelegTxCert:
    """A genesis delegation certificate (``ShelleyTxCertGenesisDeleg``, tag 5), as its
    original bytes: ``transTxCert`` maps it to ``DCertGenesis`` without its fields.
    """

    raw: bytes


@dataclass(frozen=True, slots=True)
class MirTxCert:
    """A MIR certificate (``ShelleyTxCertMir``, tag 6), as its original bytes:
    ``transTxCert`` maps it to ``DCertMir`` without its fields.
    """

    raw: bytes


def trans_tx_cert(era: PlutusEra, cert: object) -> ledger_api_v1.DCert:
    """``transTxCert`` (TxInfo.hs:429-438): genesis delegation and MIR, then the common ones.

    Up to Babbage only (``AtMostEra "Babbage"``): ``GenesisDelegTxCert {}`` is
    ``PV1.DCertGenesis`` and ``MirTxCert {}`` is ``PV1.DCertMir``, whatever their fields.
    """
    if isinstance(cert, GenesisDelegTxCert):
        return PV1.DCertGenesis()
    if isinstance(cert, MirTxCert):
        return PV1.DCertMir()
    return trans_tx_cert_common(era, cert)


def redeemer_pointer_inverse(
    body: TxBody, era: PlutusEra, ptr: PlutusPurpose
) -> PlutusPurpose | None:
    """``redeemerPointerInverse`` (``alonzoRedeemerPointerInverse``, Alonzo/TxBody.hs:591-604;
    ``conwayRedeemerPointerInverse``, Conway/TxBody.hs:734-751): the item at the index.

    Spending: the ascending inputs; minting: the ascending policy ids; certifying: the
    certificates in order; rewarding: the ascending account addresses; voting: the
    ascending voters; proposing: the proposals in order. ``None`` (``SNothing``) when
    the index is out of range.
    """
    ix = int(ptr.index)  # type: ignore[arg-type]
    items: Sequence[object]
    if ptr.tag == PurposeTag.SPENDING:
        items = inputs_tx_body(body)
    elif ptr.tag == PurposeTag.MINTING:
        items = [pid for pid, _ in mint_tx_body(body)]
    elif ptr.tag == PurposeTag.CERTIFYING:
        items = certs_tx_body(body, era)
    elif ptr.tag == PurposeTag.REWARDING:
        items = [a for a, _ in withdrawals_tx_body(body)]
    elif ptr.tag == PurposeTag.VOTING:
        from vibe.cardano.ledger.eras.conway.governance.procedures import voter_ord

        vp = voting_procedures_tx_body(body, era)
        items = sorted(vp.procedures, key=voter_ord) if vp is not None else []
    else:
        items = proposal_procedures_tx_body(body, era)
    if ix < len(items):
        return PlutusPurpose(ptr.tag, ix, items[ix])
    return None


def voting_procedures_tx_body(body: TxBody, era: PlutusEra) -> object | None:
    """``txBody ^. votingProceduresTxBodyL`` (key 19), decoded by M7.1.9's decoder; ``None`` if absent."""
    from vibe.cardano.ledger.eras.conway.governance.procedures import decode_voting_procedures

    raw = _raw(body)
    off = _map_spans(raw, _version(era)).get(19)
    if off is None:
        return None
    return decode_voting_procedures(VersionedDecoder(raw, _version(era), offset=off))


def proposal_procedures_tx_body(body: TxBody, era: PlutusEra) -> list[object]:
    """``toList (txBody ^. proposalProceduresTxBodyL)`` (key 20): an ``OSet``, first copy kept."""
    from vibe.cardano.ledger.eras.conway.governance.procedures import decode_proposal_procedure

    raw = _raw(body)
    off = _map_spans(raw, _version(era)).get(20)
    if off is None:
        return []
    out: list[object] = []
    for p in _seq_at(raw, off, _version(era), decode_proposal_procedure):
        if p not in out:
            out.append(p)
    return out


def trans_plutus_purpose(
    era: PlutusEra, purpose: PlutusPurpose, to_plutus_tx_cert: Callable[[object], object]
) -> ledger_api_v1.ScriptPurpose:
    """``transPlutusPurpose`` (TxInfo.hs:443-462): a ``PlutusPurpose AsIxItem`` as ``PV1.ScriptPurpose``.

    Voting and proposing are ``PlutusPurposeNotSupported`` (with the ``AsItem``
    purpose); certifying translates the certificate with the era's
    ``toPlutusTxCert``.

    Raises:
        ContextFailure: ``PlutusPurposeNotSupported`` or the certificate's error.
    """
    item = purpose.item
    if purpose.tag == PurposeTag.SPENDING:
        return PV1.Spending(trans_tx_in(item))  # type: ignore[arg-type]
    if purpose.tag == PurposeTag.MINTING:
        return PV1.Minting(trans_policy_id(item))  # type: ignore[arg-type]
    if purpose.tag == PurposeTag.CERTIFYING:
        return PV1.Certifying(to_plutus_tx_cert(item))
    if purpose.tag == PurposeTag.REWARDING:
        return PV1.Rewarding(PV1.StakingHash(trans_account_address(item)))  # type: ignore[arg-type]
    raise era.fail_alonzo(PlutusPurposeNotSupported(purpose.to_as_item()))


def get_spending_datum(
    utxo: Mapping[TxIn, TxOut], tx: object, era: PlutusEra, purpose: PlutusPurpose
) -> PlutusData | None:
    """``getSpendingDatum`` (Alonzo/UTxO.hs): the datum a spending script receives.

    For a spending purpose whose input is in the UTxO: the inline datum, or the
    witness datum with the output's datum hash; ``None`` otherwise (and for every
    other purpose).
    """
    if purpose.tag != PurposeTag.SPENDING:
        return None
    out = utxo.get(purpose.item)  # type: ignore[arg-type]
    if out is None:
        return None
    kind, value = datum_tx_out(out)
    if kind == "inline":
        return value  # type: ignore[return-value]
    if kind == "hash":
        return dict(dats_tx_wits(tx, era)).get(value)  # type: ignore[arg-type]
    return None


def to_legacy_plutus_args(
    script_purpose: object,
    make_script_context: Callable[[object], object],
    spending_datum: PlutusData | None,
    redeemer: PlutusData,
) -> LegacyPlutusArgs:
    """``toLegacyPlutusArgs`` (TxInfo.hs:194-209): two or three arguments.

    ``script_purpose`` is the already translated ``PlutusScriptPurpose l``.
    """
    ctx = make_script_context(script_purpose)
    if spending_datum is None:
        return LegacyPlutusArgs2(redeemer, ctx)
    return LegacyPlutusArgs3(spending_datum, redeemer, ctx)


def to_plutus_v1_args(
    tx_info: ledger_api_v1.TxInfo,
    script_purpose: ledger_api_v1.ScriptPurpose,
    spending_datum: PlutusData | None,
    redeemer: PlutusData,
) -> PlutusV1Args:
    """``toPlutusV1Args`` (TxInfo.hs:172-192): ``PlutusV1Args`` of ``PV1.ScriptContext txInfo``."""
    return PlutusV1Args(
        to_legacy_plutus_args(
            script_purpose, lambda sp: PV1.ScriptContext(tx_info, sp), spending_datum, redeemer
        )
    )


def guard_context(f: Callable[[], object]) -> object:
    """Run a translation: its value, or the ``ContextError`` it stopped with (``Left``)."""
    try:
        return f()
    except ContextFailure as e:
        return e.error
