"""Conway transaction translation for Plutus: TxInfo, ScriptContext and context errors.

Contract module (rework plan §2.2, S5 row). Mirrors ``Cardano.Ledger.Conway.TxInfo``
from cardano-ledger-conway 1.24.0.2:
``vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs``
(``TxInfo.hs`` below), plus ``LedgerTxInfo`` from
``Cardano.Ledger.Alonzo.Plutus.Context``
(``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/Context.hs:116-128``).

Real here: the ``ConwayContextError`` value types and their CBOR sum tags.
Stubs: the translations (modules 5.9a ``m7.5.9a-txinfo-common-v1v2`` for
PlutusV1/V2 and 5.9b ``m7.5.9b-txinfo-conway-v3`` for PlutusV3), verified on
the Conway ``translations.cbor`` goldens and the live 11.2.4 oracle.

Translation results are the plutus-ledger-api values of the language version
(``PlutusLedgerApi.V<n>.TxInfo`` etc., defined by 5.9a/5.9b under
the uplc fork's ``uplc.ledger_api``); they are typed ``object`` here because
contracts import no implementation module. Ledger inputs owned by other
systems (``Tx``, ``TxBody``, ``UTxO``, ``TxCert``, ``PlutusPurpose``,
``VotingProcedures``, ``ProposalProcedure``, ``TxIn``) are typed ``object``
until their contracts merge.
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
    5.9a in ``vibe.cardano.plutus.ledger.babbage_tx_info``.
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


def to_plutus_tx_info(lang: Language, lti: LedgerTxInfo) -> object | ConwayContextError:
    """The ``TxInfo`` of language ``lang`` for the transaction, or the error that stops it.

    Haskell: ``toPlutusTxInfo`` of the ``EraPlutusTxInfo 'PlutusV<n> ConwayEra``
    instances (V1 TxInfo.hs:425-452, V2 :462-492, V3 :502-544), including
    ``guardConwayFeaturesForPlutusV1V2`` for V1/V2 and, from PV 11,
    ``checkReferenceInputsNotDisjointFromInputs`` for V3.
    Implemented by m7.5.9a-txinfo-common-v1v2 (V1/V2) and
    m7.5.9b-txinfo-conway-v3 (V3).
    """
    raise NotImplementedError("m7.5.9a/m7.5.9b implement to_plutus_tx_info")


def to_plutus_script_purpose(
    lang: Language, lti: LedgerTxInfo, purpose: object
) -> object | ConwayContextError:
    """The ``ScriptPurpose`` of ``purpose`` (a ``PlutusPurpose AsIxItem``) for ``lang``.

    Haskell: ``toPlutusScriptPurpose`` (Alonzo ``transPlutusPurpose`` for V1/V2,
    ``transPlutusPurposeV3``, TxInfo.hs:640-659).
    """
    raise NotImplementedError("m7.5.9a/m7.5.9b implement to_plutus_script_purpose")


def to_plutus_args(
    lang: Language,
    lti: LedgerTxInfo,
    tx_info: object,
    purpose: object,
    redeemer: PlutusData,
) -> PlutusArgs | ConwayContextError:
    """The script's arguments: datum (V1/V2 spending), redeemer and ``ScriptContext``.

    Haskell: ``toPlutusArgs`` (Alonzo ``toPlutusV1Args``, Babbage
    ``toPlutusV2Args``, ``toPlutusV3Args`` TxInfo.hs:742-767).
    """
    raise NotImplementedError("m7.5.9a/m7.5.9b implement to_plutus_args")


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
    raise NotImplementedError("m7.5.9a-txinfo-common-v1v2 implements this guard")


def check_reference_inputs_not_disjoint_from_inputs(
    tx_body: object,
) -> ReferenceInputsNotDisjointFromInputs | None:
    """PV 11: a reference input that is also a spending input is an error.

    Haskell: ``checkReferenceInputsNotDisjointFromInputs`` (TxInfo.hs:825-836).
    """
    raise NotImplementedError("m7.5.9b-txinfo-conway-v3 implements this check")
