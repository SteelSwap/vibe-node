"""PlutusV1/V2 under Conway: the V1/V2 half of ``Cardano.Ledger.Conway.TxInfo``.

Ports cardano-ledger-conway at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9),
``vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs``
(``TxInfo.hs`` below). The contract module
:mod:`vibe.cardano.ledger.eras.conway.tx_info` holds the ``ConwayContextError``
values and delegates its V1/V2 entry points here; the V3 half (module 5.9b) is
:mod:`vibe.cardano.ledger.eras.conway.tx_info_v3`.

| Python | Haskell (TxInfo.hs) |
|---|---|
| :data:`CONWAY_ERA` | ``Inject (BabbageContextError era) (ConwayContextError era)`` and ``Inject (AlonzoContextError era) (ConwayContextError era)`` (:221-228) |
| :func:`trans_tx_out_v1` | Conway's ``transTxOutV1`` (:326-341): no reference-script check, unlike Babbage's |
| :func:`trans_tx_in_info_v1` | Conway's ``transTxInInfoV1`` (:344-357) |
| :func:`guard_conway_features_for_plutus_v1v2` | ``guardConwayFeaturesForPlutusV1V2`` (:375-404) |
| :func:`trans_tx_cert_v1v2` | ``transTxCertV1V2`` (:406-417) |
| :func:`conway_tx_info_v1` | ``toPlutusTxInfo`` of ``EraPlutusTxInfo 'PlutusV1 ConwayEra`` (:419-454): reference inputs are translated (and can fail) but not shown |
| :func:`conway_tx_info_v2` | ``toPlutusTxInfo`` of ``EraPlutusTxInfo 'PlutusV2 ConwayEra`` (:456-494) |
| :func:`trans_validity_interval` | Conway's ``transValidityInterval`` (:791-811): the upper bound is strict in every case |
| :func:`trans_plutus_purpose_v1v2`, :func:`to_plutus_args_v1v2` | ``toPlutusScriptPurpose`` (``Alonzo.transPlutusPurpose``) and ``toPlutusArgs`` (``toPlutusV1Args``, ``Babbage.toPlutusV2Args``) of the two instances |
"""

from __future__ import annotations

from collections.abc import Mapping

from vibe.cardano.core_types import PlutusData, TxIn, TxOut, ledger_api_v1, ledger_api_v2
from vibe.cardano.ledger.core.plutus.language import Language, PlutusArgs
from vibe.cardano.ledger.core.plutus.tx_info import (
    TxOutFromInput,
    TxOutFromOutput,
    TxOutSource,
    trans_coin_to_value,
    trans_cred,
    trans_tx_in,
)
from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
from vibe.cardano.ledger.eras.alonzo.plutus.context import (
    ContextFailure,
    PlutusEra,
    PlutusPurpose,
)
from vibe.cardano.ledger.eras.babbage import tx_info as babbage
from vibe.cardano.ledger.eras.conway import tx_info as conway

__all__ = [
    "CONWAY_ERA",
    "conway_tx_info_v1",
    "conway_tx_info_v2",
    "guard_conway_features_for_plutus_v1v2",
    "to_plutus_args_v1v2",
    "trans_plutus_purpose_v1v2",
    "trans_tx_cert_v1v2",
    "trans_tx_in_info_v1",
    "trans_tx_out_v1",
    "trans_validity_interval",
]

PV1 = ledger_api_v1
PV2 = ledger_api_v2


def _inject_alonzo(err: object) -> object:
    """``Inject (AlonzoContextError era) (ConwayContextError era)`` (TxInfo.hs:224-228).

    The certificate and purpose errors become Conway's own constructors; the others
    go through Babbage (``BabbageContextError (AlonzoContextError e)``).
    """
    if isinstance(err, alonzo.CertificateNotSupported):
        return conway.CertificateNotSupported(err.tx_cert)
    if isinstance(err, alonzo.PlutusPurposeNotSupported):
        return conway.PlutusPurposeNotSupported(err.purpose)
    return conway.BabbageContextError(babbage.AlonzoContextError(err))


CONWAY_ERA = PlutusEra(
    "Conway", inject_alonzo=_inject_alonzo, inject_babbage=conway.BabbageContextError
)


def trans_tx_out_v1(era: PlutusEra, source: TxOutSource, out: TxOut) -> ledger_api_v1.TxOut:
    """Conway's ``transTxOutV1`` (TxInfo.hs:326-341): an inline datum, then a Byron address, fail.

    Unlike Babbage's, a reference script is not refused.
    """
    if out.datum is not None:
        raise era.fail_babbage(babbage.InlineDatumsNotSupported(source))
    tx_out = alonzo.trans_tx_out(out, era)
    if tx_out is None:
        raise era.fail_babbage(babbage.ByronTxOutInContext(source))
    return tx_out


def trans_tx_in_info_v1(
    era: PlutusEra, utxo: Mapping[TxIn, TxOut], tx_in: TxIn
) -> ledger_api_v1.TxInInfo:
    """Conway's ``transTxInInfoV1`` (TxInfo.hs:344-357)."""
    out = alonzo.trans_lookup_tx_out(era, utxo, tx_in)
    return PV1.TxInInfo(trans_tx_in(tx_in), trans_tx_out_v1(era, TxOutFromInput(tx_in), out))


def guard_conway_features_for_plutus_v1v2(tx: object) -> None:
    """``guardConwayFeaturesForPlutusV1V2`` (TxInfo.hs:375-404).

    In order: non-empty voting procedures, non-empty proposal procedures, a non-zero
    treasury donation, a current treasury value.

    Raises:
        ContextFailure: the first one, as a ``ConwayContextError``.
    """
    body = tx.transaction_body  # type: ignore[attr-defined]
    era = CONWAY_ERA
    vp = alonzo.voting_procedures_tx_body(body, era)
    if vp is not None and vp.procedures:  # type: ignore[attr-defined]
        raise ContextFailure(conway.VotingProceduresFieldNotSupported(vp))
    proposals = alonzo.proposal_procedures_tx_body(body, era)
    if proposals:
        raise ContextFailure(conway.ProposalProceduresFieldNotSupported(tuple(proposals)))
    donation = int(body.donation or 0)
    if donation != 0:
        raise ContextFailure(conway.TreasuryDonationFieldNotSupported(donation))
    if body.current_treasury_value is not None:
        raise ContextFailure(
            conway.CurrentTreasuryFieldNotSupported(int(body.current_treasury_value))
        )


def trans_tx_cert_v1v2(cert: object) -> ledger_api_v1.DCert:
    """``transTxCertV1V2`` (TxInfo.hs:406-417): the deposit forms drop the deposit.

    ``RegDepositTxCert`` (``ConwayRegCert c (SJust d)``) is ``DCertDelegRegKey``,
    ``UnRegDepositTxCert`` ``DCertDelegDeRegKey``; the rest is ``transTxCertCommon``,
    where any Conway-only certificate is ``CertificateNotSupported``.
    """
    from vibe.cardano.ledger.eras.conway import tx_cert as tc

    if isinstance(cert, tc.ConwayRegCert) and cert.deposit is not None:
        return PV1.DCertDelegRegKey(PV1.StakingHash(trans_cred(cert.credential)))
    if isinstance(cert, tc.ConwayUnRegCert) and cert.deposit is not None:
        return PV1.DCertDelegDeRegKey(PV1.StakingHash(trans_cred(cert.credential)))
    return alonzo.trans_tx_cert_common(CONWAY_ERA, cert)


def trans_validity_interval(
    era: PlutusEra, epoch_info: object, system_start: object, vldt: tuple[int | None, int | None]
) -> ledger_api_v1.Interval:
    """Conway's ``transValidityInterval`` (TxInfo.hs:791-811).

    As Alonzo's, except an upper bound alone is strict:
    ``Interval (LowerBound NegInf True) (strictUpperBound t)``.
    """
    before, hereafter = vldt
    if before is None and hereafter is not None:
        t = alonzo._trans_slot(era, epoch_info, system_start, hereafter)
        return PV1.Interval(
            PV1.LowerBound(PV1.NegInf(), True), PV1.UpperBound(PV1.Finite(t), False)
        )
    return alonzo.trans_validity_interval(era, epoch_info, system_start, vldt)


def trans_plutus_purpose_v1v2(purpose: PlutusPurpose) -> ledger_api_v1.ScriptPurpose:
    """``toPlutusScriptPurpose proxy lti = Alonzo.transPlutusPurpose proxy (ltiProtVer lti)``."""
    return alonzo.trans_plutus_purpose(CONWAY_ERA, purpose, trans_tx_cert_v1v2)


def _time_range(lti: object, body: object) -> ledger_api_v1.Interval:
    return trans_validity_interval(
        CONWAY_ERA,
        lti.epoch_info,
        lti.system_start,
        alonzo.vldt_tx_body(body),  # type: ignore[attr-defined]
    )


def conway_tx_info_v1(lti: object) -> ledger_api_v1.TxInfo:
    """``toPlutusTxInfo`` of ``EraPlutusTxInfo 'PlutusV1 ConwayEra`` (TxInfo.hs:419-454).

    In order: the Conway-feature guard, the validity interval, the inputs, the
    reference inputs (``mapM_``: looked up and translated, so they can fail, but not
    in the ``TxInfo``), the outputs, the certificates.

    Raises:
        ContextFailure: the first ``ConwayContextError``.
    """
    era = CONWAY_ERA
    tx = lti.tx  # type: ignore[attr-defined]
    body = tx.transaction_body
    utxo = lti.utxo  # type: ignore[attr-defined]
    guard_conway_features_for_plutus_v1v2(tx)
    time_range = _time_range(lti, body)
    inputs = [trans_tx_in_info_v1(era, utxo, i) for i in alonzo.inputs_tx_body(body)]
    for i in alonzo.reference_inputs_tx_body(body):
        trans_tx_in_info_v1(era, utxo, i)
    outputs = [
        trans_tx_out_v1(era, TxOutFromOutput(ix), o)
        for ix, o in enumerate(alonzo.outputs_tx_body(body))
    ]
    certs = alonzo.trans_tx_body_certs(era, body, trans_tx_cert_v1v2)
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


def conway_tx_info_v2(lti: object) -> ledger_api_v2.TxInfo:
    """``toPlutusTxInfo`` of ``EraPlutusTxInfo 'PlutusV2 ConwayEra`` (TxInfo.hs:456-494).

    In order: the guard, the validity interval, the inputs, the reference inputs,
    the outputs (Babbage's ``transTxOutV2``), the certificates, the redeemers.

    Raises:
        ContextFailure: the first ``ConwayContextError``.
    """
    era = CONWAY_ERA
    tx = lti.tx  # type: ignore[attr-defined]
    body = tx.transaction_body
    utxo = lti.utxo  # type: ignore[attr-defined]
    guard_conway_features_for_plutus_v1v2(tx)
    time_range = _time_range(lti, body)
    inputs = [babbage.trans_tx_in_info_v2(era, utxo, i) for i in alonzo.inputs_tx_body(body)]
    refs = [
        babbage.trans_tx_in_info_v2(era, utxo, i) for i in alonzo.reference_inputs_tx_body(body)
    ]
    outputs = [
        babbage.trans_tx_out_v2(era, TxOutFromOutput(ix), o)
        for ix, o in enumerate(alonzo.outputs_tx_body(body))
    ]
    certs = alonzo.trans_tx_body_certs(era, body, trans_tx_cert_v1v2)
    redeemers = babbage.trans_tx_redeemers(era, tx, trans_plutus_purpose_v1v2)
    return babbage.build_tx_info_v2(era, tx, inputs, refs, outputs, certs, time_range, redeemers)


def to_plutus_args_v1v2(
    lang: Language, lti: object, tx_info: object, purpose: PlutusPurpose, redeemer: PlutusData
) -> PlutusArgs:
    """``toPlutusArgs`` of the V1 (``Alonzo.toPlutusV1Args``) and V2 (``Babbage.toPlutusV2Args``)
    instances: the purpose (``AsIxItem``) translated, the spending datum
    (``getSpendingDatum`` of the ``AsItem`` purpose), the redeemer.

    Raises:
        ContextFailure: the purpose's ``ConwayContextError``.
    """
    sp = trans_plutus_purpose_v1v2(purpose)
    datum = alonzo.get_spending_datum(
        lti.utxo,
        lti.tx,
        CONWAY_ERA,
        purpose.to_as_item(),  # type: ignore[attr-defined]
    )
    if lang == Language.PlutusV1:
        return alonzo.to_plutus_v1_args(tx_info, sp, datum, redeemer)  # type: ignore[arg-type]
    return babbage.to_plutus_v2_args(tx_info, sp, datum, redeemer)  # type: ignore[arg-type]
