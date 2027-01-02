"""Babbage's PlutusV1/V2 translation: ``Cardano.Ledger.Babbage.TxInfo``.

Ports cardano-ledger-babbage at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9),
``vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxInfo.hs``
(``TxInfo.hs`` below):

| Python | Haskell (TxInfo.hs) |
|---|---|
| :class:`AlonzoContextError` ... :class:`ReferenceInputsNotSupported` | ``data BabbageContextError era`` (:233-240), CBOR tags 0-8 (:272-302) |
| :func:`trans_reference_script` | ``transReferenceScript`` (:102-108) |
| :func:`trans_tx_out_v1` | ``transTxOutV1`` (:112-128): a reference script, an inline datum or a Byron address is an error |
| :func:`trans_tx_out_v2` | ``transTxOutV2`` (:132-158) |
| :func:`trans_tx_in_info_v1`, :func:`trans_tx_in_info_v2` | ``transTxInInfoV1``/``V2`` (:161-190) |
| :func:`trans_redeemer`, :func:`trans_redeemer_pointer_v2v3`, :func:`trans_tx_redeemers` | (:192-230) |
| :func:`babbage_tx_info_v1` | ``toPlutusTxInfo`` of ``EraPlutusTxInfo 'PlutusV1 BabbageEra`` (:353-384): reference inputs are refused first |
| :func:`babbage_tx_info_v2` | ``toPlutusTxInfo`` of ``EraPlutusTxInfo 'PlutusV2 BabbageEra`` (:392-427) |
| :func:`to_plutus_v2_args` | ``toPlutusV2Args`` (:431-458) |

The shared pieces (``transTxOutV2``, ``transTxInInfoV2``, ``transTxRedeemers``,
``toPlutusV2Args``) are what Conway's V1/V2 instances call too; they are
polymorphic over the era's ``Inject`` instances (:class:`PlutusEra`).

Not here (module 5.11, DEFER-LOW): Babbage's ``EraPlutusContext`` instance
(``mkSupportedLanguage``, ``mkTxInfoResult``, ``lookupTxInfoResult``, :197-218). The
two translations above are complete otherwise, genesis delegation and MIR certificates
included since the M7.1.4e repin (``transTxCert``'s ``DCertGenesis`` and ``DCertMir``,
in :mod:`vibe.cardano.ledger.eras.alonzo.plutus.tx_info`): they are what the
V1-restriction paths run through.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from vibe.cardano.core_types import (
    PlutusData,
    TxIn,
    TxOut,
    ledger_api_v1,
    ledger_api_v2,
)
from vibe.cardano.ledger.core.address import AddrBootstrap
from vibe.cardano.ledger.core.plutus.language import PlutusV2Args
from vibe.cardano.ledger.core.plutus.tx_info import (
    TxOutFromInput,
    TxOutFromOutput,
    TxOutSource,
    trans_addr,
    trans_coin_to_value,
    trans_data_hash,
    trans_script_hash,
    trans_tx_in,
)
from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
from vibe.cardano.ledger.eras.alonzo.plutus.context import (
    ContextFailure,
    PlutusEra,
    PlutusPurpose,
)

__all__ = [
    "BABBAGE_CONTEXT_ERROR_TAGS",
    "BABBAGE_ERA",
    "encode_babbage_context_error",
    "AlonzoContextError",
    "BabbageContextError",
    "ByronTxOutInContext",
    "InlineDatumsNotSupported",
    "RedeemerPointerPointsToNothing",
    "ReferenceInputsNotSupported",
    "ReferenceScriptsNotSupported",
    "babbage_purpose",
    "babbage_tx_info_v1",
    "babbage_tx_info_v2",
    "build_tx_info_v2",
    "to_plutus_v2_args",
    "trans_redeemer",
    "trans_redeemer_pointer_v2v3",
    "trans_reference_script",
    "trans_tx_in_info_v1",
    "trans_tx_in_info_v2",
    "trans_tx_out_v1",
    "trans_tx_out_v2",
    "trans_tx_redeemers",
]

PV1 = ledger_api_v1
PV2 = ledger_api_v2


# --- BabbageContextError (TxInfo.hs:233-347) -----------------------------------------


@dataclass(frozen=True, slots=True)
class AlonzoContextError:
    """``AlonzoContextError (AlonzoContextError era)``: an Alonzo error in Babbage.

    Tag 8, except ``TranslationLogicMissingInput`` (1) and
    ``TimeTranslationPastHorizon`` (7), which encode flat before version 12
    (:282-297).
    """

    error: object


@dataclass(frozen=True, slots=True)
class ByronTxOutInContext:
    """``ByronTxOutInContext TxOutSource``; tag 0. A Byron address in an input or output."""

    source: TxOutSource


@dataclass(frozen=True, slots=True)
class RedeemerPointerPointsToNothing:
    """``RedeemerPointerPointsToNothing (PlutusPurpose AsIx era)``; tag 2."""

    ptr: PlutusPurpose


@dataclass(frozen=True, slots=True)
class InlineDatumsNotSupported:
    """``InlineDatumsNotSupported TxOutSource``; tag 4 (PlutusV1)."""

    source: TxOutSource


@dataclass(frozen=True, slots=True)
class ReferenceScriptsNotSupported:
    """``ReferenceScriptsNotSupported TxOutSource``; tag 5 (PlutusV1, Babbage only)."""

    source: TxOutSource


@dataclass(frozen=True, slots=True)
class ReferenceInputsNotSupported:
    """``ReferenceInputsNotSupported (Set TxIn)``; tag 6 (PlutusV1, Babbage only).

    ``tx_ins`` is the set as its ascending list.
    """

    tx_ins: tuple[TxIn, ...]


BabbageContextError = (
    AlonzoContextError
    | ByronTxOutInContext
    | RedeemerPointerPointsToNothing
    | InlineDatumsNotSupported
    | ReferenceScriptsNotSupported
    | ReferenceInputsNotSupported
)

#: ``EncCBOR (BabbageContextError era)`` sum tags before version 12 (TxInfo.hs:280-302);
#: an ``AlonzoContextError`` wrapping ``TranslationLogicMissingInput`` or
#: ``TimeTranslationPastHorizon`` takes the inner tag (1 or 7), any other 8.
BABBAGE_CONTEXT_ERROR_TAGS: dict[type, int] = {
    ByronTxOutInContext: 0,
    RedeemerPointerPointsToNothing: 2,
    InlineDatumsNotSupported: 4,
    ReferenceScriptsNotSupported: 5,
    ReferenceInputsNotSupported: 6,
    AlonzoContextError: 8,
}


def encode_babbage_context_error(
    e: Any,
    err: BabbageContextError,
    *,
    enc_tx_cert: alonzo.EncodeInto,
    enc_purpose_item: alonzo.EncodeInto,
) -> None:
    """``EncCBOR (BabbageContextError era)`` (TxInfo.hs:288-317): ``[tag, payload]``.

    ``withCurrentEncodingVersion`` (the encoder's version, ``e.version``): before
    version 12 an Alonzo
    ``TranslationLogicMissingInput`` (tag 1, a ``TxIn``) and
    ``TimeTranslationPastHorizon`` (tag 7, a ``Text``) are written at Babbage's level;
    any other Alonzo error, and from version 12 those two as well, is tag 8 around
    ``EncCBOR (AlonzoContextError era)``. The ``AsIx`` purpose is ``[tag, Word32]``;
    the reference inputs are a ``Set TxIn`` (``encodeSet``: tag 258 from version 9).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import encode_set
    from vibe.cardano.ledger.core.plutus.tx_info import encode_tx_out_source
    from vibe.cardano.ledger.core.tx_in import encode_tx_in

    pre_dijkstra = e.version < Version(12)
    if isinstance(err, AlonzoContextError):
        inner = err.error
        if pre_dijkstra and isinstance(inner, alonzo.TranslationLogicMissingInput):
            e.encode_list_len(2)
            e.encode_word(1)
            encode_tx_in(e, inner.tx_in)
        elif pre_dijkstra and isinstance(inner, alonzo.TimeTranslationPastHorizon):
            e.encode_list_len(2)
            e.encode_word(7)
            e.encode_string(inner.text)
        else:
            e.encode_list_len(2)
            e.encode_word(8)
            alonzo.encode_alonzo_context_error(
                e, inner, enc_tx_cert=enc_tx_cert, enc_purpose_item=enc_purpose_item
            )
        return
    e.encode_list_len(2)
    e.encode_word(BABBAGE_CONTEXT_ERROR_TAGS[type(err)])
    if isinstance(
        err, (ByronTxOutInContext, InlineDatumsNotSupported, ReferenceScriptsNotSupported)
    ):
        encode_tx_out_source(e, err.source)
    elif isinstance(err, RedeemerPointerPointsToNothing):
        e.encode_list_len(2)
        e.encode_word8(int(err.ptr.tag))
        assert err.ptr.index is not None, "an AsIx purpose carries its index"
        e.encode_word32(err.ptr.index)
    else:
        encode_set(e, encode_tx_in, err.tx_ins)


#: Babbage's instances: ``Inject (AlonzoContextError era) (BabbageContextError era) =
#: AlonzoContextError`` (:257-258); a Babbage error is the era's own.
BABBAGE_ERA = PlutusEra("Babbage", inject_alonzo=AlonzoContextError, inject_babbage=lambda e: e)


# --- outputs and inputs (TxInfo.hs:102-190) ------------------------------------------


def trans_reference_script(out: TxOut, era: PlutusEra) -> ledger_api_v2.ScriptHash | None:
    """``transReferenceScript`` (TxInfo.hs:102-108): the reference script's hash, if any."""
    h = alonzo.reference_script_hash_tx_out(out, era)
    return None if h is None else trans_script_hash(h)


def trans_tx_out_v1(era: PlutusEra, source: TxOutSource, out: TxOut) -> ledger_api_v1.TxOut:
    """``transTxOutV1`` (TxInfo.hs:112-128), Babbage's: reference script, then inline datum,
    then the Byron address, each an error.

    Raises:
        ContextFailure: ``ReferenceScriptsNotSupported``, ``InlineDatumsNotSupported`` or
            ``ByronTxOutInContext``, injected into the era.
    """
    if out.script is not None:
        raise era.fail_babbage(ReferenceScriptsNotSupported(source))
    if out.datum is not None:
        raise era.fail_babbage(InlineDatumsNotSupported(source))
    tx_out = alonzo.trans_tx_out(out, era)
    if tx_out is None:
        raise era.fail_babbage(ByronTxOutInContext(source))
    return tx_out


def trans_tx_out_v2(era: PlutusEra, source: TxOutSource, out: TxOut) -> ledger_api_v2.TxOut:
    """``transTxOutV2`` (TxInfo.hs:132-158): address, value, ``OutputDatum``, reference script.

    The value and reference script are computed lazily in Haskell; only the address
    can fail (``ByronTxOutInContext``).
    """
    addr = alonzo.addr_tx_out(out, era)
    if isinstance(addr, AddrBootstrap):
        raise era.fail_babbage(ByronTxOutInContext(source))
    address = trans_addr(addr)
    kind, value = alonzo.datum_tx_out(out)
    if kind == "hash":
        datum: ledger_api_v2.OutputDatum = PV2.OutputDatumHash(trans_data_hash(value))  # type: ignore[arg-type]
    elif kind == "inline":
        datum = PV2.OutputDatumInline(PV2.Datum(value))
    else:
        datum = PV2.NoOutputDatum()
    return PV2.TxOut(
        address,
        alonzo.trans_value(*alonzo.value_tx_out(out)),
        datum,
        trans_reference_script(out, era),
    )


def trans_tx_in_info_v1(
    era: PlutusEra, utxo: Mapping[TxIn, TxOut], tx_in: TxIn
) -> ledger_api_v1.TxInInfo:
    """``transTxInInfoV1`` (TxInfo.hs:161-175), Babbage's (with the reference-script check)."""
    out = alonzo.trans_lookup_tx_out(era, utxo, tx_in)
    return PV1.TxInInfo(trans_tx_in(tx_in), trans_tx_out_v1(era, TxOutFromInput(tx_in), out))


def trans_tx_in_info_v2(
    era: PlutusEra, utxo: Mapping[TxIn, TxOut], tx_in: TxIn
) -> ledger_api_v2.TxInInfo:
    """``transTxInInfoV2`` (TxInfo.hs:178-190)."""
    out = alonzo.trans_lookup_tx_out(era, utxo, tx_in)
    return PV2.TxInInfo(trans_tx_in(tx_in), trans_tx_out_v2(era, TxOutFromInput(tx_in), out))


# --- redeemers (TxInfo.hs:192-230) ---------------------------------------------------


def trans_redeemer(d: PlutusData) -> ledger_api_v2.Redeemer:
    """``transRedeemer = PV2.Redeemer . PV2.dataToBuiltinData . getPlutusData`` (:192-193)."""
    return PV2.Redeemer(d)


def trans_redeemer_pointer_v2v3(
    era: PlutusEra,
    body: object,
    ptr: PlutusPurpose,
    data: PlutusData,
    to_plutus_script_purpose: Callable[[PlutusPurpose], object],
) -> tuple[object, ledger_api_v2.Redeemer]:
    """``transRedeemerPointerV2V3`` (TxInfo.hs:195-212): resolve the pointer, translate it.

    Raises:
        ContextFailure: ``RedeemerPointerPointsToNothing`` (injected), or the purpose's error.
    """
    sp = alonzo.redeemer_pointer_inverse(body, era, ptr)  # type: ignore[arg-type]
    if sp is None:
        raise era.fail_babbage(RedeemerPointerPointsToNothing(ptr))
    return to_plutus_script_purpose(sp), trans_redeemer(data)


def trans_tx_redeemers(
    era: PlutusEra, tx: object, to_plutus_script_purpose: Callable[[PlutusPurpose], object]
) -> ledger_api_v2.Map:
    """``transTxRedeemers`` (TxInfo.hs:214-230): ``unsafeFromList <$> mapM`` over ``Map.toList``.

    The redeemers in ascending ``PlutusPurpose AsIx`` order; the first failing
    pointer stops the translation.
    """
    body = tx.transaction_body  # type: ignore[attr-defined]
    return PV2.Map(
        trans_redeemer_pointer_v2v3(era, body, ptr, data, to_plutus_script_purpose)
        for ptr, (data, _units) in alonzo.rdmrs_tx_wits(tx, era)
    )


# --- the V1 and V2 instances (TxInfo.hs:349-458) -------------------------------------


def _babbage_cert(cert: object) -> ledger_api_v1.DCert:
    """``toPlutusTxCert _ _ = Alonzo.transTxCert`` (TxInfo.hs:350, 388)."""
    return alonzo.trans_tx_cert(BABBAGE_ERA, cert)


def babbage_purpose(purpose: PlutusPurpose) -> ledger_api_v1.ScriptPurpose:
    """``toPlutusScriptPurpose proxy lti = Alonzo.transPlutusPurpose proxy (ltiProtVer lti)``."""
    return alonzo.trans_plutus_purpose(BABBAGE_ERA, purpose, _babbage_cert)


def babbage_tx_info_v1(lti: object) -> ledger_api_v1.TxInfo | BabbageContextError:
    """``toPlutusTxInfo`` of ``EraPlutusTxInfo 'PlutusV1 BabbageEra`` (TxInfo.hs:353-384).

    In order: reference inputs refused (``ReferenceInputsNotSupported`` with the whole
    set), the validity interval, the inputs (each looked up, then
    ``transTxOutV1``), the outputs (``TxOutFromOutput`` with their index), the
    certificates. The result is the ``TxInfo``, or the first error.
    """
    era = BABBAGE_ERA

    def run() -> ledger_api_v1.TxInfo:
        tx = lti.tx  # type: ignore[attr-defined]
        body = tx.transaction_body
        ref_inputs = alonzo.reference_inputs_tx_body(body)
        if ref_inputs:
            raise ContextFailure(ReferenceInputsNotSupported(tuple(ref_inputs)))
        time_range = alonzo.trans_validity_interval(
            era,
            lti.epoch_info,
            lti.system_start,
            alonzo.vldt_tx_body(body),  # type: ignore[attr-defined]
        )
        utxo = lti.utxo  # type: ignore[attr-defined]
        inputs = [trans_tx_in_info_v1(era, utxo, i) for i in alonzo.inputs_tx_body(body)]
        outputs = [
            trans_tx_out_v1(era, TxOutFromOutput(ix), o)
            for ix, o in enumerate(alonzo.outputs_tx_body(body))
        ]
        certs = alonzo.trans_tx_body_certs(era, body, _babbage_cert)
        return PV1.TxInfo(
            tuple(inputs),
            tuple(outputs),
            trans_coin_to_value(alonzo.fee_tx_body(body)),
            alonzo.trans_mint_value(alonzo.mint_tx_body(body)),
            tuple(certs),
            tuple(alonzo.trans_tx_body_withdrawals(body)),
            time_range,
            tuple(alonzo.trans_tx_body_req_signer_hashes(body)),
            tuple(alonzo.trans_tx_wits_datums(tx, era)),
            alonzo.trans_tx_body_id(body),
        )

    return alonzo.guard_context(run)  # type: ignore[return-value]


def babbage_tx_info_v2(lti: object) -> ledger_api_v2.TxInfo | BabbageContextError:
    """``toPlutusTxInfo`` of ``EraPlutusTxInfo 'PlutusV2 BabbageEra`` (TxInfo.hs:392-427).

    In order: the validity interval, the inputs, the reference inputs, the outputs,
    the certificates, the redeemers.
    """
    era = BABBAGE_ERA

    def run() -> ledger_api_v2.TxInfo:
        tx = lti.tx  # type: ignore[attr-defined]
        body = tx.transaction_body
        time_range = alonzo.trans_validity_interval(
            era,
            lti.epoch_info,
            lti.system_start,
            alonzo.vldt_tx_body(body),  # type: ignore[attr-defined]
        )
        utxo = lti.utxo  # type: ignore[attr-defined]
        inputs = [trans_tx_in_info_v2(era, utxo, i) for i in alonzo.inputs_tx_body(body)]
        refs = [trans_tx_in_info_v2(era, utxo, i) for i in alonzo.reference_inputs_tx_body(body)]
        outputs = [
            trans_tx_out_v2(era, TxOutFromOutput(ix), o)
            for ix, o in enumerate(alonzo.outputs_tx_body(body))
        ]
        certs = alonzo.trans_tx_body_certs(era, body, _babbage_cert)
        redeemers = trans_tx_redeemers(era, tx, babbage_purpose)
        return build_tx_info_v2(era, tx, inputs, refs, outputs, certs, time_range, redeemers)

    return alonzo.guard_context(run)  # type: ignore[return-value]


def build_tx_info_v2(
    era: PlutusEra,
    tx: object,
    inputs: list,
    refs: list,
    outputs: list,
    certs: list,
    time_range: ledger_api_v1.Interval,
    redeemers: ledger_api_v2.Map,
) -> ledger_api_v2.TxInfo:
    """The ``PV2.TxInfo`` record of Babbage's and Conway's V2 instances (:411-424; Conway :476-489)."""
    body = tx.transaction_body  # type: ignore[attr-defined]
    return PV2.TxInfo(
        tuple(inputs),
        tuple(refs),
        tuple(outputs),
        trans_coin_to_value(alonzo.fee_tx_body(body)),
        alonzo.trans_mint_value(alonzo.mint_tx_body(body)),
        tuple(certs),
        PV2.Map(alonzo.trans_tx_body_withdrawals(body)),
        time_range,
        tuple(alonzo.trans_tx_body_req_signer_hashes(body)),
        redeemers,
        PV2.Map(alonzo.trans_tx_wits_datums(tx, era)),
        alonzo.trans_tx_body_id(body),
    )


def to_plutus_v2_args(
    tx_info: ledger_api_v2.TxInfo,
    script_purpose: ledger_api_v1.ScriptPurpose,
    spending_datum: PlutusData | None,
    redeemer: PlutusData,
) -> PlutusV2Args:
    """``toPlutusV2Args`` (TxInfo.hs:431-458): ``PlutusV2Args`` of ``PV2.ScriptContext txInfo``."""
    return PlutusV2Args(
        alonzo.to_legacy_plutus_args(
            script_purpose, lambda sp: PV2.ScriptContext(tx_info, sp), spending_datum, redeemer
        )
    )
