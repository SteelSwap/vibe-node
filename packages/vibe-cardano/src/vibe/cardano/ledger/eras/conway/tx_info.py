"""Conway transaction translation for Plutus: TxInfo, ScriptContext and context errors.

Contract module (rework plan §2.2, S5 row). Mirrors ``Cardano.Ledger.Conway.TxInfo``
from cardano-ledger-conway 1.24.0.2:
``vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs``
(``TxInfo.hs`` below), plus ``LedgerTxInfo`` from
``Cardano.Ledger.Alonzo.Plutus.Context``
(``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/Context.hs:116-128``).

Real here: the ``ConwayContextError`` value types and their CBOR sum tags, and
(module 5.9a, ``m7.5.9a-txinfo-common-v1v2``) the PlutusV1/V2 translations,
which run in :mod:`vibe.cardano.ledger.eras.conway.tx_info_v1v2` (imported inside
the functions, so this contract imports no implementation). Stubs: the PlutusV3
translation, ``scriptPurposeToScriptInfo``, the PV 11 disjointness check and the
CBOR encoder (module 5.9b ``m7.5.9b-txinfo-conway-v3``). Verified on the Conway
``translations.cbor`` goldens and the live 11.2.4 oracle.

Translation results are the plutus-ledger-api values of the language version
(``PlutusLedgerApi.V<n>.TxInfo`` etc.: the facade's ``ledger_api_v1`` and
``ledger_api_v2`` namespaces, the uplc fork's ``uplc.ledger_api``); they are typed
``object`` here. The ledger inputs are the facade's types (decision 1): ``tx`` a
``Tx``, ``utxo`` a mapping from ``TxIn`` to ``TxOut``; a purpose is
:class:`vibe.cardano.ledger.eras.alonzo.plutus.context.PlutusPurpose`. The
certificate, vote and proposal payloads of the errors are M7.1.9's values
(:mod:`vibe.cardano.ledger.eras.conway.tx_cert`,
:mod:`vibe.cardano.ledger.eras.conway.governance.procedures`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibe.cardano.core_types import PlutusData
    from vibe.cardano.ledger.core.plutus.language import Language, PlutusArgs

__haskell_api__ = "Cardano.Ledger.Conway.TxInfo"

__all__ = [
    "CONWAY_CONTEXT_ERROR_TAGS",
    "BabbageContextError",
    "CertificateNotSupported",
    "ConwayContextError",
    "CurrentTreasuryFieldNotSupported",
    "LedgerTxInfo",
    "PlutusPurposeNotSupported",
    "ProposalProceduresFieldNotSupported",
    "ReferenceInputsNotDisjointFromInputs",
    "TreasuryDonationFieldNotSupported",
    "VotingProceduresFieldNotSupported",
    "check_reference_inputs_not_disjoint_from_inputs",
    "encode_conway_context_error",
    "guard_conway_features_for_plutus_v1v2",
    "script_purpose_to_script_info",
    "to_plutus_args",
    "to_plutus_script_purpose",
    "to_plutus_tx_info",
]


@dataclass(frozen=True, slots=True)
class LedgerTxInfo:
    """The ledger-side inputs to a translation (Alonzo/Plutus/Context.hs:116-128).

    ``prot_ver`` is ledger 4.1's ``ProtVer``; ``epoch_info``/``system_start``
    come from HFC 3.4; ``utxo`` is ledger 4.4's ``UTxO``; ``tx`` is
    serialization 1.11's ``ConwayTx``; ``scripts_used`` is
    ``ltiScriptsUsed``, the ``(PlutusPurpose AsIxItem, PlutusRunnable)`` pairs
    of the scripts the tx needs. ``ltiScriptHashesUsed`` and
    ``ltiLevelTxInfo`` are unused before Dijkstra and are omitted.
    """

    prot_ver: object
    epoch_info: object
    system_start: object
    utxo: object
    tx: object
    scripts_used: tuple[tuple[object, object], ...]


# --- ConwayContextError (TxInfo.hs:189-197) ----------------------------------


@dataclass(frozen=True, slots=True)
class BabbageContextError:
    """``BabbageContextError (Babbage.BabbageContextError era)``; tag 8.

    The payload is the Babbage error (which itself wraps Alonzo's), defined by
    5.9a in :mod:`vibe.cardano.ledger.eras.babbage.tx_info`.
    """

    error: object


@dataclass(frozen=True, slots=True)
class CertificateNotSupported:
    """``CertificateNotSupported (TxCert era)``; tag 9. A Conway-only cert in a V1/V2 context."""

    tx_cert: object


@dataclass(frozen=True, slots=True)
class PlutusPurposeNotSupported:
    """``PlutusPurposeNotSupported (PlutusPurpose AsItem era)``; tag 10. Voting/proposing in V1/V2."""

    purpose: object


@dataclass(frozen=True, slots=True)
class CurrentTreasuryFieldNotSupported:
    """``CurrentTreasuryFieldNotSupported Coin``; tag 11. ``coin`` in lovelace."""

    coin: int


@dataclass(frozen=True, slots=True)
class VotingProceduresFieldNotSupported:
    """``VotingProceduresFieldNotSupported (VotingProcedures era)``; tag 12."""

    voting_procedures: object


@dataclass(frozen=True, slots=True)
class ProposalProceduresFieldNotSupported:
    """``ProposalProceduresFieldNotSupported (OSet (ProposalProcedure era))``; tag 13."""

    proposal_procedures: tuple[object, ...]


@dataclass(frozen=True, slots=True)
class TreasuryDonationFieldNotSupported:
    """``TreasuryDonationFieldNotSupported Coin``; tag 14. ``coin`` in lovelace."""

    coin: int


@dataclass(frozen=True, slots=True)
class ReferenceInputsNotDisjointFromInputs:
    """``ReferenceInputsNotDisjointFromInputs (NonEmpty TxIn)``; tag 15 (PV 11 rule)."""

    common: tuple[object, ...]

    def __post_init__(self) -> None:
        if not self.common:
            raise ValueError("ReferenceInputsNotDisjointFromInputs needs a NonEmpty TxIn list")


ConwayContextError = (
    BabbageContextError
    | CertificateNotSupported
    | PlutusPurposeNotSupported
    | CurrentTreasuryFieldNotSupported
    | VotingProceduresFieldNotSupported
    | ProposalProceduresFieldNotSupported
    | TreasuryDonationFieldNotSupported
    | ReferenceInputsNotDisjointFromInputs
)

#: CBOR ``Sum`` tags of ``EncCBOR (ConwayContextError era)`` (TxInfo.hs:250-268).
#: Haskell starts at 8 "to disambiguate with previous eras".
CONWAY_CONTEXT_ERROR_TAGS: dict[type, int] = {
    BabbageContextError: 8,
    CertificateNotSupported: 9,
    PlutusPurposeNotSupported: 10,
    CurrentTreasuryFieldNotSupported: 11,
    VotingProceduresFieldNotSupported: 12,
    ProposalProceduresFieldNotSupported: 13,
    TreasuryDonationFieldNotSupported: 14,
    ReferenceInputsNotDisjointFromInputs: 15,
}


def encode_conway_context_error(err: ConwayContextError) -> bytes:
    """``EncCBOR (ConwayContextError era)`` (TxInfo.hs:244-268): ``[tag, payload]``.

    Implemented by m7.5.9b-txinfo-conway-v3 (payload encoders come from the
    owning contracts).
    """
    raise NotImplementedError("m7.5.9b-txinfo-conway-v3 implements encode_conway_context_error")


# --- Translation (EraPlutusTxInfo l ConwayEra, TxInfo.hs:420-547) ------------


def _v1v2(lang: Language) -> bool:
    return int(lang) in (0, 1)


def _run(f):  # noqa: ANN001, ANN202
    from vibe.cardano.ledger.eras.alonzo.plutus.tx_info import guard_context

    return guard_context(f)


def to_plutus_tx_info(lang: Language, lti: LedgerTxInfo) -> object | ConwayContextError:
    """The ``TxInfo`` of language ``lang`` for the transaction, or the error that stops it.

    Haskell: ``toPlutusTxInfo`` of the ``EraPlutusTxInfo 'PlutusV<n> ConwayEra``
    instances (V1 TxInfo.hs:419-454, V2 :456-494, V3 :496-547), including
    ``guardConwayFeaturesForPlutusV1V2`` for V1/V2 and, from PV 11,
    ``checkReferenceInputsNotDisjointFromInputs`` for V3. V1/V2 are module 5.9a's
    (:func:`~vibe.cardano.ledger.eras.conway.tx_info_v1v2.conway_tx_info_v1`,
    ``conway_tx_info_v2``); V3 is m7.5.9b-txinfo-conway-v3's.
    """
    if not _v1v2(lang):
        raise NotImplementedError("m7.5.9b-txinfo-conway-v3 implements the PlutusV3 TxInfo")
    from vibe.cardano.ledger.eras.conway import tx_info_v1v2 as impl

    f = impl.conway_tx_info_v1 if int(lang) == 0 else impl.conway_tx_info_v2
    return _run(lambda: f(lti))


def to_plutus_script_purpose(
    lang: Language, lti: LedgerTxInfo, purpose: object
) -> object | ConwayContextError:
    """The ``ScriptPurpose`` of ``purpose`` (a ``PlutusPurpose AsIxItem``) for ``lang``.

    Haskell: ``toPlutusScriptPurpose`` (Alonzo ``transPlutusPurpose`` with
    ``transTxCertV1V2`` for V1/V2; ``transPlutusPurposeV3``, TxInfo.hs:640-659, 5.9b).
    """
    if not _v1v2(lang):
        raise NotImplementedError("m7.5.9b-txinfo-conway-v3 implements transPlutusPurposeV3")
    from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import trans_plutus_purpose_v1v2

    return _run(lambda: trans_plutus_purpose_v1v2(purpose))


def to_plutus_args(
    lang: Language,
    lti: LedgerTxInfo,
    tx_info: object,
    purpose: object,
    redeemer: PlutusData,
) -> PlutusArgs | ConwayContextError:
    """The script's arguments: datum (V1/V2 spending), redeemer and ``ScriptContext``.

    Haskell: ``toPlutusArgs`` (Alonzo ``toPlutusV1Args``, Babbage
    ``toPlutusV2Args``, ``toPlutusV3Args`` TxInfo.hs:742-767). ``purpose`` is a
    ``PlutusPurpose AsIxItem``.
    """
    if not _v1v2(lang):
        raise NotImplementedError("m7.5.9b-txinfo-conway-v3 implements toPlutusV3Args")
    from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import to_plutus_args_v1v2

    return _run(lambda: to_plutus_args_v1v2(lang, lti, tx_info, purpose, redeemer))


def script_purpose_to_script_info(script_purpose: object, spending_datum: object | None) -> object:
    """V3: ``ScriptPurpose`` plus the optional spending datum gives ``ScriptInfo``.

    Haskell: ``scriptPurposeToScriptInfo`` (TxInfo.hs:769-777).
    """
    raise NotImplementedError("m7.5.9b-txinfo-conway-v3 implements script_purpose_to_script_info")


def guard_conway_features_for_plutus_v1v2(lti: LedgerTxInfo) -> ConwayContextError | None:
    """Reject Conway-only tx fields in a V1/V2 context; the first one found wins.

    Haskell: ``guardConwayFeaturesForPlutusV1V2`` (TxInfo.hs:375-404). The
    checks run in this order: non-empty voting procedures, non-empty
    proposal procedures, a non-zero treasury donation, a present current
    treasury value.
    """
    from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import (
        guard_conway_features_for_plutus_v1v2 as guard,
    )

    return _run(lambda: guard(lti.tx))  # type: ignore[return-value]


def check_reference_inputs_not_disjoint_from_inputs(
    tx_body: object,
) -> ReferenceInputsNotDisjointFromInputs | None:
    """PV 11: a reference input that is also a spending input is an error.

    Haskell: ``checkReferenceInputsNotDisjointFromInputs`` (TxInfo.hs:825-836).
    """
    raise NotImplementedError("m7.5.9b-txinfo-conway-v3 implements this check")
