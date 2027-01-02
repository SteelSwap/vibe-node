"""Conway transaction translation for Plutus: TxInfo, ScriptContext and context errors.

Contract module (rework plan §2.2, S5 row). Mirrors ``Cardano.Ledger.Conway.TxInfo``
from cardano-ledger-conway 1.24.0.2:
``vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs``
(``TxInfo.hs`` below), plus ``LedgerTxInfo`` from
``Cardano.Ledger.Alonzo.Plutus.Context``
(``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/Context.hs:116-128``).

Real here: the ``ConwayContextError`` value types and their CBOR sum tags, the
PlutusV1/V2 translations (module 5.9a, ``m7.5.9a-txinfo-common-v1v2``), which run in
:mod:`vibe.cardano.ledger.eras.conway.tx_info_v1v2`, and the PlutusV3 translation,
``scriptPurposeToScriptInfo`` and the PV 11 disjointness check (module 5.9b,
``m7.5.9b-txinfo-conway-v3``), which run in
:mod:`vibe.cardano.ledger.eras.conway.tx_info_v3` (both imported inside the functions,
so this contract imports no implementation). Verified on all 100 Conway
``translations.cbor`` goldens (V1, V2 and V3) against the pinned 11.2.4 oracle.
The CBOR encoder (``encode_conway_context_error``, M7.8.10c) writes Conway's,
Babbage's and Alonzo's sums as Haskell does, so a ``BadTranslation`` rejection
reaches an N2C client as ``MsgRejectTx`` with Haskell's bytes.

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


def encode_conway_context_error(err: ConwayContextError, version: int = 9) -> bytes:
    """``EncCBOR (ConwayContextError era)`` (TxInfo.hs:244-268): ``[tag, payload]``.

    ``Sum`` with :data:`CONWAY_CONTEXT_ERROR_TAGS` (8 to 15). The payloads are Conway's:
    the Babbage error (``EncCBOR (BabbageContextError era)``, which writes Alonzo's
    below it), a ``TxCert`` (:func:`governance._wire.encode_conway_tx_cert`), a
    ``ConwayPlutusPurpose AsItem`` (UTXOW's ``_enc_purpose_item``), a ``Coin``, the
    ``VotingProcedures`` map, the ``OSet (ProposalProcedure era)`` (``encodeTag
    setTag <> encodeStrictSeq``, Data/OSet/Strict.hs:112-113, in the body's order), a
    ``Coin``, and the ``NonEmpty TxIn`` (``encodeList``). ``version`` is the encoding
    version: an ``ApplyTxErr`` of Conway is written at ``eraProtVerLow`` (9), where
    Babbage's sum still writes Alonzo's tags 1 and 7 flat.
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import encode_list, serialize_encoding
    from vibe.cardano.ledger.core.tx_in import encode_tx_in
    from vibe.cardano.ledger.eras.babbage.tx_info import encode_babbage_context_error
    from vibe.cardano.ledger.eras.conway.governance._wire import (
        SET_TAG,
        enc_coin,
        enc_proposal_procedure,
        enc_seq,
        enc_voting_procedures,
        encode_conway_tx_cert,
    )
    from vibe.cardano.ledger.eras.conway.rules.utxow import _enc_purpose_item

    def purpose_item(e: object, purpose: object) -> None:
        _enc_purpose_item(e, int(purpose.tag), purpose.item)  # type: ignore[arg-type,attr-defined]

    def write(e: object) -> None:
        e.encode_list_len(2)  # type: ignore[attr-defined]
        e.encode_word(CONWAY_CONTEXT_ERROR_TAGS[type(err)])  # type: ignore[attr-defined]
        if isinstance(err, BabbageContextError):
            encode_babbage_context_error(
                e,
                err.error,  # type: ignore[arg-type]
                enc_tx_cert=encode_conway_tx_cert,  # type: ignore[arg-type]
                enc_purpose_item=purpose_item,
            )
        elif isinstance(err, CertificateNotSupported):
            encode_conway_tx_cert(e, err.tx_cert)  # type: ignore[arg-type]
        elif isinstance(err, PlutusPurposeNotSupported):
            purpose_item(e, err.purpose)
        elif isinstance(
            err, (CurrentTreasuryFieldNotSupported, TreasuryDonationFieldNotSupported)
        ):
            e.encode_pre_encoded(enc_coin(err.coin))  # type: ignore[attr-defined]
        elif isinstance(err, VotingProceduresFieldNotSupported):
            e.encode_pre_encoded(enc_voting_procedures(err.voting_procedures))  # type: ignore[attr-defined]
        elif isinstance(err, ProposalProceduresFieldNotSupported):
            e.encode_tag(SET_TAG)  # type: ignore[attr-defined]
            e.encode_pre_encoded(enc_seq(err.proposal_procedures, enc_proposal_procedure))  # type: ignore[attr-defined]
        else:
            encode_list(e, encode_tx_in, err.common)  # type: ignore[arg-type]

    return serialize_encoding(Version(version), write)  # type: ignore[arg-type]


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
    ``conway_tx_info_v2``); V3 is module 5.9b's
    (:func:`~vibe.cardano.ledger.eras.conway.tx_info_v3.conway_tx_info_v3`). PlutusV4
    has no Conway instance (``SupportedLanguage`` stops at V3 before PV 12).
    """
    if int(lang) == 2:
        from vibe.cardano.ledger.eras.conway.tx_info_v3 import conway_tx_info_v3

        return _run(lambda: conway_tx_info_v3(lti))
    if not _v1v2(lang):
        raise ValueError(f"no EraPlutusTxInfo instance for language {int(lang)} in Conway")
    from vibe.cardano.ledger.eras.conway import tx_info_v1v2 as impl

    f = impl.conway_tx_info_v1 if int(lang) == 0 else impl.conway_tx_info_v2
    return _run(lambda: f(lti))


def to_plutus_script_purpose(
    lang: Language, lti: LedgerTxInfo, purpose: object
) -> object | ConwayContextError:
    """The ``ScriptPurpose`` of ``purpose`` (a ``PlutusPurpose AsIxItem``) for ``lang``.

    Haskell: ``toPlutusScriptPurpose`` (Alonzo ``transPlutusPurpose`` with
    ``transTxCertV1V2`` for V1/V2; ``transPlutusPurposeV3 proxy (ltiProtVer lti)``,
    TxInfo.hs:640-659, for V3).
    """
    if int(lang) == 2:
        from vibe.cardano.ledger.eras.conway.tx_info_v3 import trans_plutus_purpose_v3

        return _run(lambda: trans_plutus_purpose_v3(lti.prot_ver, purpose))  # type: ignore[attr-defined]
    if not _v1v2(lang):
        raise ValueError(f"no EraPlutusTxInfo instance for language {int(lang)} in Conway")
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
    if int(lang) == 2:
        from vibe.cardano.ledger.eras.conway.tx_info_v3 import to_plutus_v3_args

        return _run(lambda: to_plutus_v3_args(lti, tx_info, purpose, redeemer))  # type: ignore[arg-type]
    if not _v1v2(lang):
        raise ValueError(f"no EraPlutusTxInfo instance for language {int(lang)} in Conway")
    from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import to_plutus_args_v1v2

    return _run(lambda: to_plutus_args_v1v2(lang, lti, tx_info, purpose, redeemer))


def script_purpose_to_script_info(script_purpose: object, spending_datum: object | None) -> object:
    """V3: ``ScriptPurpose`` plus the optional spending datum gives ``ScriptInfo``.

    Haskell: ``scriptPurposeToScriptInfo`` (TxInfo.hs:769-777). ``spending_datum`` is
    the ``Maybe PV1.Datum``; only ``SpendingScript`` carries it.
    """
    from vibe.cardano.ledger.eras.conway.tx_info_v3 import script_purpose_to_script_info as f

    return f(script_purpose, spending_datum)  # type: ignore[arg-type]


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

    Haskell: ``checkReferenceInputsNotDisjointFromInputs`` (TxInfo.hs:825-836): the
    shared inputs in ascending order. ``toPlutusTxInfo`` runs it for V3 only, from
    protocol version 11, after the inputs and reference inputs are translated.
    """
    from vibe.cardano.ledger.eras.conway.tx_info_v3 import (
        check_reference_inputs_not_disjoint_from_inputs as check,
    )

    return _run(lambda: check(tx_body))  # type: ignore[return-value]
