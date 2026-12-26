"""Conway's UTXOW rule: ``ConwayUtxowPredFailure``, its CBOR, the injections and the STS.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Utxow.hs
(``Utxow.hs`` below):

* ``ConwayUtxowPredFailure`` (Utxow.hs:63-117), one class per constructor in
  constructor order, with its ``EncCBOR`` (Utxow.hs:230-256): ``Sum C tag`` is
  ``[tag, fields…]``, ``ToGroup mismatch`` inlines supplied and expected, ``To mismatch``
  is the record ``[supplied, expected]``, a ``StrictMaybe`` is ``[]`` or ``[x]``, a
  ``NonEmpty`` a list and a ``Set`` tag 258 (from version 9) over ascending elements;
* ``babbageToConwayUtxowPredFailure``, ``alonzoToConwayUtxowPredFailure`` and
  ``shelleyToConwayUtxowPredFailure`` (Utxow.hs:289-327), the ``InjectRuleFailure
  "UTXOW"`` instances ``runTest`` uses (:func:`inject_failure`);
* ``instance STS (UTXOW era)`` (Utxow.hs:181-210): :class:`UTXOW`, whose one transition
  is Babbage's (:func:`vibe.cardano.ledger.eras.babbage.rules.utxow.babbage_utxow_transition`),
  and ``Embed (UTXO era) (UTXOW era)`` (Utxow.hs:212-224): ``wrapFailed = UtxoFailure``.

The UTXO sub-rule is m7.4.6's :mod:`vibe.cardano.ledger.eras.conway.rules.utxo`; its STS
(``conwayUtxoTransition``, which calls UTXOS) is built by m7.4.9a, and
:func:`utxo_rule` finds it there when it lands. Until then UTXOW's own checks run and the
call to UTXO raises ``NotImplementedError``; the tests stand a stub in for it.

Not here yet (docs/development/subsystems/ledger.md, "Conway UTXOW"): the CBOR of
``MissingRedeemers`` for a certifying purpose, which needs the ``ConwayTxCert`` encoder
(m7.1.9). Nothing on the live path calls this module before checkpoint C2; the live
mempool fails closed until M7.8.9.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import (
    Encoder,
    enc_cbor,
    encode_list,
    encode_set,
    encode_strict_maybe,
)
from vibe.cardano.ledger.core.base_types import Mismatch
from vibe.cardano.ledger.eras.alonzo.tx_wits import (
    AlonzoTxWitsFields,
    alonzo_tx_wits_fields,
    key_hash_witnesses_tx_wits,
)
from vibe.cardano.ledger.eras.babbage.rules.utxow import babbage_utxow_transition
from vibe.cardano.ledger.small_steps import STS, Rule

if TYPE_CHECKING:
    from vibe.cardano.core_types import (
        DataHash,
        KeyHash,
        ScriptHash,
        ScriptIntegrityHash,
        TxAuxDataHash,
        TxIn,
        TxOut,
    )
    from vibe.cardano.ledger.core.plutus.language import Language
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.alonzo.script_integrity import ScriptIntegrity
    from vibe.cardano.ledger.eras.alonzo.utxo import ScriptsProvided
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.ledger.eras.conway.tx import ConwayTx
    from vibe.cardano.ledger.eras.conway.tx_body import ConwayTxBodyRaw
    from vibe.cardano.ledger.eras.conway.utxo import ScriptsNeeded

__all__ = [
    "UTXOW",
    "ConflictingMetadataHash",
    "ConwayUtxowPredFailure",
    "ExtraRedeemers",
    "ExtraneousScriptWitnessesUTXOW",
    "InvalidMetadata",
    "InvalidWitnessesUTXOW",
    "MalformedReferenceScripts",
    "MalformedScriptWitnesses",
    "MissingRedeemers",
    "MissingRequiredDatums",
    "MissingScriptWitnessesUTXOW",
    "MissingTxBodyMetadataHash",
    "MissingTxMetadata",
    "MissingVKeyWitnessesUTXOW",
    "NotAllowedSupplementalDatums",
    "PPViewHashesDontMatch",
    "ScriptIntegrityHashMismatch",
    "ScriptWitnessNotValidatingUTXOW",
    "UnspendableUTxONoDatumHash",
    "UtxoEvent",
    "UtxoFailure",
    "all_sized_outputs",
    "inject_failure",
    "key_hash_witnesses_tx_wits",
    "mk_script_integrity_tx",
    "plutus_languages_used",
    "plutus_runnable_cache",
    "st_ann_tx_fields",
    "tx_wits_fields",
    "utxo_rule",
    "validate_tx_aux_data",
]

#: Conway's ``eraProtVerLow``: the version a mempool transaction is decoded at
#: (consensus Shelley/Ledger/Mempool.hs:285-290) and the witness set's ``Set``
#: semantics hold for (they change at 12).
_CONWAY = Version(9)


def _enc_tx_in(e: Encoder, txin: TxIn) -> None:
    """``encCBOR (TxIn txId index)`` = ``[id, index]`` (cardano-ledger-core TxIn.hs:124-128)."""
    from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes

    e.encode_list_len(2)
    e.encode_bytes(tx_in_id_bytes(txin))
    e.encode_word16(txin.index)


def _enc_bytes(e: Encoder, h: bytes) -> None:
    """A hash (``KeyHash``, ``ScriptHash``, ``DataHash``, ``VKey``): its raw bytes."""
    e.encode_bytes(bytes(h))


def _enc_sm_bytes(e: Encoder, h: bytes | None) -> None:
    encode_strict_maybe(e, _enc_bytes, h)


def _enc_purpose_item(e: Encoder, tag: int, item: Any) -> None:
    """``encCBOR (ConwayPlutusPurpose AsItem era)``: ``[tag, item]`` (``CBORGroup``,
    vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Scripts.hs:268-282;
    ``AsItem`` is newtype-derived, vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/
    Alonzo/Scripts.hs:287-289).
    """
    from vibe.cardano.ledger.eras.conway.governance._wire import (
        enc_account_address,
        enc_proposal_procedure,
        enc_voter,
    )
    from vibe.cardano.ledger.eras.conway.scripts import ConwayPurposeTag

    e.encode_list_len(2)
    e.encode_word8(tag)
    if tag == ConwayPurposeTag.SPENDING:
        _enc_tx_in(e, item)
    elif tag == ConwayPurposeTag.MINTING:
        _enc_bytes(e, item)
    elif tag == ConwayPurposeTag.CERTIFYING:
        raise NotImplementedError(
            "MissingRedeemers CBOR of a certifying purpose waits on the ConwayTxCert encoder (m7.1.9)"
        )
    elif tag == ConwayPurposeTag.WITHDRAWING:
        e.encode_pre_encoded(enc_account_address(item))
    elif tag == ConwayPurposeTag.VOTING:
        e.encode_pre_encoded(enc_voter(item))
    else:
        e.encode_pre_encoded(enc_proposal_procedure(item))


# ---------------------------------------------------------------------------
# ConwayUtxowPredFailure (Utxow.hs:63-117), CBOR (Utxow.hs:230-256)
# ---------------------------------------------------------------------------


def _head(e: Encoder, n: int, tag: int) -> None:
    e.encode_list_len(n)
    e.encode_word(tag)


@dataclass(frozen=True, slots=True)
class UtxoFailure:
    """``UtxoFailure (PredicateFailure (EraRule "UTXO" era))``: tag 0, a
    ``ConwayUtxoPredFailure`` (m7.4.6), which writes itself.
    """

    TAG: ClassVar[int] = 0
    failure: Any

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 2, self.TAG)
        enc_cbor(e, self.failure)


@dataclass(frozen=True, slots=True)
class InvalidWitnessesUTXOW:
    """``InvalidWitnessesUTXOW (NonEmpty (VKey Witness))``: tag 1, the keys whose signature
    failed, in the order ``validateVerifiedWits`` found them; a list of 32-byte keys.
    """

    TAG: ClassVar[int] = 1
    vkeys: tuple[bytes, ...]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 2, self.TAG)
        encode_list(e, _enc_bytes, self.vkeys)


@dataclass(frozen=True, slots=True)
class MissingVKeyWitnessesUTXOW:
    """``MissingVKeyWitnessesUTXOW (NonEmptySet (KeyHash Witness))``: tag 2."""

    TAG: ClassVar[int] = 2
    key_hashes: frozenset[KeyHash]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 2, self.TAG)
        encode_set(e, _enc_bytes, self.key_hashes, key=bytes)


@dataclass(frozen=True, slots=True)
class MissingScriptWitnessesUTXOW:
    """``MissingScriptWitnessesUTXOW (NonEmptySet ScriptHash)``: tag 3."""

    TAG: ClassVar[int] = 3
    script_hashes: frozenset[ScriptHash]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 2, self.TAG)
        encode_set(e, _enc_bytes, self.script_hashes, key=bytes)


@dataclass(frozen=True, slots=True)
class ScriptWitnessNotValidatingUTXOW:
    """``ScriptWitnessNotValidatingUTXOW (NonEmptySet ScriptHash)``: tag 4."""

    TAG: ClassVar[int] = 4
    script_hashes: frozenset[ScriptHash]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 2, self.TAG)
        encode_set(e, _enc_bytes, self.script_hashes, key=bytes)


@dataclass(frozen=True, slots=True)
class MissingTxBodyMetadataHash:
    """``MissingTxBodyMetadataHash TxAuxDataHash``: tag 5, the auxiliary data's hash."""

    TAG: ClassVar[int] = 5
    aux_data_hash: TxAuxDataHash

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 2, self.TAG)
        _enc_bytes(e, self.aux_data_hash)


@dataclass(frozen=True, slots=True)
class MissingTxMetadata:
    """``MissingTxMetadata TxAuxDataHash``: tag 6, the body's hash."""

    TAG: ClassVar[int] = 6
    aux_data_hash: TxAuxDataHash

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 2, self.TAG)
        _enc_bytes(e, self.aux_data_hash)


@dataclass(frozen=True, slots=True)
class ConflictingMetadataHash:
    """``ConflictingMetadataHash (Mismatch RelEQ TxAuxDataHash)``: tag 7, ``ToGroup``:
    ``[7, supplied (the body's), expected (the data's)]``.
    """

    TAG: ClassVar[int] = 7
    mismatch: Mismatch[TxAuxDataHash]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 3, self.TAG)
        _enc_bytes(e, self.mismatch.supplied)
        _enc_bytes(e, self.mismatch.expected)


@dataclass(frozen=True, slots=True)
class InvalidMetadata:
    """``InvalidMetadata``: tag 8, ``[8]``."""

    TAG: ClassVar[int] = 8

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 1, self.TAG)


@dataclass(frozen=True, slots=True)
class ExtraneousScriptWitnessesUTXOW:
    """``ExtraneousScriptWitnessesUTXOW (NonEmptySet ScriptHash)``: tag 9."""

    TAG: ClassVar[int] = 9
    script_hashes: frozenset[ScriptHash]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 2, self.TAG)
        encode_set(e, _enc_bytes, self.script_hashes, key=bytes)


@dataclass(frozen=True, slots=True)
class MissingRedeemers:
    """``MissingRedeemers (NonEmpty (PlutusPurpose AsItem era, ScriptHash))``: tag 10.

    Each entry ``((purpose tag, item), script hash)`` encodes as ``[[tag, item], hash]``.
    """

    TAG: ClassVar[int] = 10
    redeemers: tuple[tuple[tuple[int, Any], ScriptHash], ...]

    def enc_cbor(self, e: Encoder) -> None:
        def entry(e: Encoder, r: tuple[tuple[int, Any], ScriptHash]) -> None:
            (tag, item), sh = r
            e.encode_list_len(2)
            _enc_purpose_item(e, tag, item)
            _enc_bytes(e, sh)

        _head(e, 2, self.TAG)
        encode_list(e, entry, self.redeemers)


@dataclass(frozen=True, slots=True)
class MissingRequiredDatums:
    """``MissingRequiredDatums (NonEmptySet DataHash) (Set DataHash)``: tag 11, missing then
    received.
    """

    TAG: ClassVar[int] = 11
    missing: frozenset[DataHash]
    received: frozenset[DataHash]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 3, self.TAG)
        encode_set(e, _enc_bytes, self.missing, key=bytes)
        encode_set(e, _enc_bytes, self.received, key=bytes)


@dataclass(frozen=True, slots=True)
class NotAllowedSupplementalDatums:
    """``NotAllowedSupplementalDatums (NonEmptySet DataHash) (Set DataHash)``: tag 12."""

    TAG: ClassVar[int] = 12
    unallowed: frozenset[DataHash]
    acceptable: frozenset[DataHash]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 3, self.TAG)
        encode_set(e, _enc_bytes, self.unallowed, key=bytes)
        encode_set(e, _enc_bytes, self.acceptable, key=bytes)


@dataclass(frozen=True, slots=True)
class PPViewHashesDontMatch:
    """``PPViewHashesDontMatch (Mismatch RelEQ (StrictMaybe ScriptIntegrityHash))``: tag 13,
    ``ToGroup``: ``[13, supplied, expected]``, each ``[]`` or ``[hash]``.
    """

    TAG: ClassVar[int] = 13
    mismatch: Mismatch[ScriptIntegrityHash | None]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 3, self.TAG)
        _enc_sm_bytes(e, self.mismatch.supplied)
        _enc_sm_bytes(e, self.mismatch.expected)


@dataclass(frozen=True, slots=True)
class UnspendableUTxONoDatumHash:
    """``UnspendableUTxONoDatumHash (NonEmptySet TxIn)``: tag 14."""

    TAG: ClassVar[int] = 14
    ins: frozenset[TxIn]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 2, self.TAG)
        encode_set(e, _enc_tx_in, self.ins)


@dataclass(frozen=True, slots=True)
class ExtraRedeemers:
    """``ExtraRedeemers (NonEmpty (PlutusPurpose AsIx era))``: tag 15, a list of
    ``[tag, index]`` (the index a ``Word32``).
    """

    TAG: ClassVar[int] = 15
    purposes: tuple[tuple[int, int], ...]

    def enc_cbor(self, e: Encoder) -> None:
        def purpose(e: Encoder, p: tuple[int, int]) -> None:
            e.encode_list_len(2)
            e.encode_word8(p[0])
            e.encode_word32(p[1])

        _head(e, 2, self.TAG)
        encode_list(e, purpose, self.purposes)


@dataclass(frozen=True, slots=True)
class MalformedScriptWitnesses:
    """``MalformedScriptWitnesses (NonEmptySet ScriptHash)``: tag 16."""

    TAG: ClassVar[int] = 16
    script_hashes: frozenset[ScriptHash]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 2, self.TAG)
        encode_set(e, _enc_bytes, self.script_hashes, key=bytes)


@dataclass(frozen=True, slots=True)
class MalformedReferenceScripts:
    """``MalformedReferenceScripts (NonEmptySet ScriptHash)``: tag 17."""

    TAG: ClassVar[int] = 17
    script_hashes: frozenset[ScriptHash]

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 2, self.TAG)
        encode_set(e, _enc_bytes, self.script_hashes, key=bytes)


@dataclass(frozen=True, slots=True)
class ScriptIntegrityHashMismatch:
    """``ScriptIntegrityHashMismatch (Mismatch RelEQ (StrictMaybe ScriptIntegrityHash))
    (StrictMaybe ByteString)``: tag 18, ``[18, [supplied, expected], bytes]`` (``To``: the
    mismatch as its record), each ``StrictMaybe`` ``[]`` or ``[x]``.
    """

    TAG: ClassVar[int] = 18
    mismatch: Mismatch[ScriptIntegrityHash | None]
    expected_bytes: bytes | None

    def enc_cbor(self, e: Encoder) -> None:
        _head(e, 3, self.TAG)
        e.encode_list_len(2)
        _enc_sm_bytes(e, self.mismatch.supplied)
        _enc_sm_bytes(e, self.mismatch.expected)
        _enc_sm_bytes(e, self.expected_bytes)


ConwayUtxowPredFailure = (
    UtxoFailure
    | InvalidWitnessesUTXOW
    | MissingVKeyWitnessesUTXOW
    | MissingScriptWitnessesUTXOW
    | ScriptWitnessNotValidatingUTXOW
    | MissingTxBodyMetadataHash
    | MissingTxMetadata
    | ConflictingMetadataHash
    | InvalidMetadata
    | ExtraneousScriptWitnessesUTXOW
    | MissingRedeemers
    | MissingRequiredDatums
    | NotAllowedSupplementalDatums
    | PPViewHashesDontMatch
    | UnspendableUTxONoDatumHash
    | ExtraRedeemers
    | MalformedScriptWitnesses
    | MalformedReferenceScripts
    | ScriptIntegrityHashMismatch
)
"""``data ConwayUtxowPredFailure era`` (Utxow.hs:63-117), tags 0-18 in constructor order."""

_CONWAY_FAILURES: tuple[type, ...] = ConwayUtxowPredFailure.__args__  # type: ignore[attr-defined]

# ---------------------------------------------------------------------------
# InjectRuleFailure "UTXOW" (Utxow.hs:289-327)
# ---------------------------------------------------------------------------


def _shelley_to_conway(f: Any) -> ConwayUtxowPredFailure:
    """``shelleyToConwayUtxowPredFailure`` (Utxow.hs:314-327)."""
    from vibe.cardano.ledger.eras.shelley.rules import utxow as s

    match f:
        case s.InvalidWitnessesUTXOW(vkeys):
            return InvalidWitnessesUTXOW(vkeys)
        case s.MissingVKeyWitnessesUTXOW(khs):
            return MissingVKeyWitnessesUTXOW(khs)
        case s.MissingScriptWitnessesUTXOW(shs):
            return MissingScriptWitnessesUTXOW(shs)
        case s.ScriptWitnessNotValidatingUTXOW(shs):
            return ScriptWitnessNotValidatingUTXOW(shs)
        case s.UtxoFailure(x):
            return UtxoFailure(x)
        case s.MIRInsufficientGenesisSigsUTXOW():
            raise AssertionError("Impossible: MIR has been removed in Conway")
        case s.MissingTxBodyMetadataHash(h):
            return MissingTxBodyMetadataHash(h)
        case s.MissingTxMetadata(h):
            return MissingTxMetadata(h)
        case s.ConflictingMetadataHash(mm):
            return ConflictingMetadataHash(mm)
        case s.InvalidMetadata():
            return InvalidMetadata()
        case s.ExtraneousScriptWitnessesUTXOW(shs):
            return ExtraneousScriptWitnessesUTXOW(shs)
    raise TypeError(f"not a ShelleyUtxowPredFailure: {type(f).__name__}")


def _alonzo_to_conway(f: Any) -> ConwayUtxowPredFailure:
    """``alonzoToConwayUtxowPredFailure`` (Utxow.hs:300-312)."""
    from vibe.cardano.ledger.eras.alonzo.rules import utxow as a

    match f:
        case a.ShelleyInAlonzoUtxowPredFailure(x):
            return _shelley_to_conway(x)
        case a.MissingRedeemers(rs):
            return MissingRedeemers(rs)
        case a.MissingRequiredDatums(mds, rds):
            return MissingRequiredDatums(mds, rds)
        case a.NotAllowedSupplementalDatums(uds, ads):
            return NotAllowedSupplementalDatums(uds, ads)
        case a.PPViewHashesDontMatch(m):
            return PPViewHashesDontMatch(m)
        case a.UnspendableUTxONoDatumHash(ins):
            return UnspendableUTxONoDatumHash(ins)
        case a.ExtraRedeemers(xs):
            return ExtraRedeemers(xs)
        case a.ScriptIntegrityHashMismatch(x, y):
            return ScriptIntegrityHashMismatch(x, y)
    raise TypeError(f"not an AlonzoUtxowPredFailure: {type(f).__name__}")


def _babbage_to_conway(f: Any) -> ConwayUtxowPredFailure:
    """``babbageToConwayUtxowPredFailure`` (Utxow.hs:289-298)."""
    from vibe.cardano.ledger.eras.babbage.rules import utxow as b

    match f:
        case b.AlonzoInBabbageUtxowPredFailure(x):
            return _alonzo_to_conway(x)
        case b.UtxoFailure(x):
            return UtxoFailure(x)
        case b.MalformedScriptWitnesses(xs):
            return MalformedScriptWitnesses(xs)
        case b.MalformedReferenceScripts(xs):
            return MalformedReferenceScripts(xs)
        case b.ScriptIntegrityHashMismatch(x, y):
            return ScriptIntegrityHashMismatch(x, y)
    raise TypeError(f"not a BabbageUtxowPredFailure: {type(f).__name__}")


def inject_failure(f: Any) -> ConwayUtxowPredFailure:
    """``injectFailure`` into ``ConwayUtxowPredFailure`` from the failure's own era type.

    Shelley's, Alonzo's and Babbage's ``UTXOW`` failures go through their ``…ToConway``
    function (Utxow.hs:289-327); a Conway failure is itself (``InjectRuleFailure rule f
    era`` for ``f`` the rule's own failure, cardano-ledger-core Rules/ValidationMode.hs).
    """
    if isinstance(f, _CONWAY_FAILURES):
        return f
    module = type(f).__module__
    if module.endswith(".shelley.rules.utxow"):
        return _shelley_to_conway(f)
    if module.endswith(".alonzo.rules.utxow"):
        return _alonzo_to_conway(f)
    if module.endswith(".babbage.rules.utxow"):
        return _babbage_to_conway(f)
    raise TypeError(f"no InjectRuleFailure UTXOW instance for {type(f).__name__}")


def enc_conway_utxow_pred_failure(e: Encoder, f: ConwayUtxowPredFailure) -> None:
    """``encCBOR`` of a ``ConwayUtxowPredFailure`` (Utxow.hs:230-256)."""
    f.enc_cbor(e)


# ---------------------------------------------------------------------------
# The transaction's parts, as the transition reads them
# ---------------------------------------------------------------------------


def tx_wits_fields(tx: ConwayTx, version: Version = _CONWAY) -> AlonzoTxWitsFields:
    """The witness set's ``Set``/``Map`` fields (:func:`alonzo_tx_wits_fields`), from its
    original bytes.
    """
    from vibe.cardano.core_types import original_cbor

    raw = original_cbor(tx.wits)
    if raw is None:
        raise ValueError("a decoded TxWits keeps its original bytes; this one has none")
    return alonzo_tx_wits_fields(raw, version)


def all_sized_outputs(body: ConwayTxBodyRaw) -> list[TxOut]:
    """``allSizedOutputsTxBodyF`` (vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/
    Babbage/TxBody.hs): the outputs, then the collateral return, as their values.
    """
    outs = [o.value for o in body.outputs]
    if body.collateral_return is not None:
        outs.append(body.collateral_return.value)
    return outs


def plutus_runnable_cache(st: Any) -> Any:
    """``cacheStAnnTxG``: the ``StAnnTx``'s ``SupportedPlutusRunnable`` cache, or empty."""
    return getattr(st, "plutus_runnable_cache", None) or {}


def validate_tx_aux_data(st: Any, pv_major: int, tx: ConwayTx) -> bool:
    """``validateTxAuxData (cacheStAnnTxG) pv auxData`` at Conway: ``validateAlonzoTxAuxData``
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxAuxData.hs:30).
    """
    from vibe.cardano.core_types import original_cbor
    from vibe.cardano.ledger.eras.alonzo.tx_aux_data import validate_alonzo_tx_aux_data

    raw = original_cbor(tx.aux_data)
    if raw is None:
        raise ValueError("a decoded TxAuxData keeps its original bytes; this one has none")
    return validate_alonzo_tx_aux_data(plutus_runnable_cache(st), pv_major, raw, _CONWAY)


def mk_script_integrity_tx(
    pp: ConwayPParams, tx: ConwayTx, langs: Iterable[Language]
) -> ScriptIntegrity | None:
    """``mkScriptIntegrity pp tx langs`` (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/
    Ledger/Alonzo/Tx.hs:457-476) over the witness set's redeemer and datum bytes
    (m7.1.10a's :func:`vibe.cardano.ledger.eras.alonzo.script_integrity.mk_script_integrity`).
    """
    from vibe.cardano.core_types import original_cbor
    from vibe.cardano.ledger.eras.alonzo.script_integrity import (
        mk_script_integrity,
        witness_script_data,
    )

    raw = original_cbor(tx.wits)
    if raw is None:
        raise ValueError("a decoded TxWits keeps its original bytes; this one has none")
    data = witness_script_data(raw, _CONWAY)
    return mk_script_integrity(
        pp.cpp_protocol_version.major,
        pp.cpp_cost_models,
        langs,
        data.redeemers,
        data.datums,
        era_version=_CONWAY,
    )


def plutus_languages_used(needed: ScriptsNeeded, provided: ScriptsProvided) -> frozenset[Language]:
    """``asatPlutusLanguagesUsed`` of ``mkAlonzoStAnnTx`` (vendor/cardano-ledger/eras/alonzo/
    impl/src/Cardano/Ledger/Alonzo.hs:127-170): the languages of the needed scripts that are
    provided Plutus scripts (``resolveNeededPlutusScriptsWithPurpose``,
    Alonzo/UTxO.hs:431-470).
    """
    from vibe.cardano.ledger.eras.alonzo.scripts import PlutusScript

    langs = set()
    for _, sh in needed:
        script = provided.get(sh)
        if isinstance(script, PlutusScript):
            langs.add(script.language)
    return frozenset(langs)


def st_ann_tx_fields(
    utxo: UTxO, tx: ConwayTx
) -> tuple[ScriptsNeeded, ScriptsProvided, frozenset[Language]]:
    """The UTXOW fields of ``mkAlonzoStAnnTx`` (Alonzo.hs:127-170): ``getScriptsNeeded``
    (``getConwayScriptsNeeded``), ``getScriptsProvided`` (``getBabbageScriptsProvided``) and
    the Plutus languages used. m7.4.9a's ``AlonzoStAnnTx`` carries them with the cache and
    the Plutus scripts with context.
    """
    from vibe.cardano.ledger.eras.babbage.utxo import get_babbage_scripts_provided
    from vibe.cardano.ledger.eras.conway.utxo import get_conway_scripts_needed

    body = tx.body.raw
    needed = get_conway_scripts_needed(utxo, body)
    provided = get_babbage_scripts_provided(
        utxo, body.spend_inputs, body.reference_inputs, tx_wits_fields(tx).script_tx_wits
    )
    return needed, provided, plutus_languages_used(needed, provided)


# ---------------------------------------------------------------------------
# STS (UTXOW era) (Utxow.hs:181-210) and Embed UTXO UTXOW (Utxow.hs:212-224)
# ---------------------------------------------------------------------------


def utxo_rule() -> type[STS]:
    """``EraRule "UTXO" ConwayEra``: :attr:`UTXOW.sub_rule` when set, else m7.4.6's module's
    ``UTXO`` STS, once m7.4.9a adds it.

    Raises:
        NotImplementedError: the UTXO transition (``conwayUtxoTransition``,
            vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/
            Utxo.hs:226-256) is not on this branch yet.
    """
    from vibe.cardano.ledger.eras.conway.rules import utxo

    rule = UTXOW.sub_rule or getattr(utxo, "UTXO", None)
    if rule is None:
        raise NotImplementedError("UTXOW's sub-rule UTXO (conwayUtxoTransition) waits on m7.4.9a")
    return rule  # type: ignore[no-any-return]


@dataclass(frozen=True, slots=True)
class UtxoEvent:
    """``WrappedShelleyEraEvent (UtxoEvent e)``: a UTXO event, lifted (Utxow.hs:224)."""

    event: Any


class UTXOW(STS):
    """``instance STS (UTXOW era)`` at ``ConwayEra`` (Utxow.hs:181-210).

    Environment ``Shelley.UtxoEnv`` (slot, ``PParams``, ``CertState``); state
    ``UTxOState``; signal ``StAnnTx TopTx``; ``PredicateFailure``
    :data:`ConwayUtxowPredFailure`; ``transitionRules = [babbageUtxowTransition]``; no
    initial rules. :attr:`sub_rule` is ``EraRule "UTXO"`` (``None``: :func:`utxo_rule`).
    """

    name = "UTXOW"
    sub_rule: ClassVar[type[STS] | None] = None

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [Babbage.babbageUtxowTransition @era]`` (Utxow.hs:209)."""
        return (babbage_utxow_transition,)

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        """``wrapFailed = UtxoFailure`` (Utxow.hs:223)."""
        if sub is cls:
            return failure
        return UtxoFailure(failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        """``wrapEvent = Alonzo.WrappedShelleyEraEvent . Shelley.UtxoEvent`` (Utxow.hs:224)."""
        if sub is cls:
            return event
        return UtxoEvent(event)
