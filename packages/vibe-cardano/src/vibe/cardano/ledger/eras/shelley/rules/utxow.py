"""Shelley's UTXOW failures and the witness checks every later UTXOW reuses.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Utxow.hs
(``Utxow.hs`` below):

* ``ShelleyUtxowPredFailure`` (Utxow.hs:116-137), one class per constructor in
  constructor order. Conway never encodes these: ``runTest`` injects them into
  ``ConwayUtxowPredFailure`` (``shelleyToConwayUtxowPredFailure``,
  vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Utxow.hs:314-327),
  so they carry no CBOR here;
* the validators Babbage's ``babbageUtxowTransition`` calls, each returning Haskell's
  ``Test`` (:mod:`vibe.cardano.ledger.core.rules.validation_mode`):
  ``validateVerifiedWits`` (Utxow.hs:402-418), ``validateNeededWitnesses``
  (Utxow.hs:423-434) and ``validateMetadata`` (Utxow.hs:438-454); and the two Shelley
  UTXOW itself uses, ``validateFailedNativeScripts`` (Utxow.hs:377-384) and
  ``validateMissingScripts`` (Utxow.hs:389-397).

The witnesses are the witness set's fields with Haskell's ``Set`` semantics
(:func:`vibe.cardano.ledger.eras.alonzo.tx_wits.alonzo_tx_wits_fields`): ``Set.toList``
is the ascending order of ``Ord (WitVKey kr)``, and only one bootstrap witness per
Byron root is checked. Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.crypto.dsign import SigDSIGN, VerKeyDSIGN, ed25519_verify
from vibe.cardano.ledger.core.keys import verify_bootstrap_wit
from vibe.cardano.ledger.eras.allegra.scripts import ValidityInterval, eval_timelock
from vibe.cardano.ledger.eras.alonzo.scripts import TimelockScript
from vibe.cardano.ledger.eras.alonzo.tx_wits import wit_vkey_hash

if TYPE_CHECKING:
    from vibe.cardano.core_types import KeyHash, ScriptHash, TxAuxDataHash, WitVKey
    from vibe.cardano.ledger.core.base_types import Mismatch
    from vibe.cardano.ledger.eras.alonzo.tx_wits import AlonzoTxWitsFields
    from vibe.cardano.ledger.eras.alonzo.utxo import ScriptsProvided

__all__ = [
    "ConflictingMetadataHash",
    "ExtraneousScriptWitnessesUTXOW",
    "InvalidMetadata",
    "InvalidWitnessesUTXOW",
    "MIRInsufficientGenesisSigsUTXOW",
    "MissingScriptWitnessesUTXOW",
    "MissingTxBodyMetadataHash",
    "MissingTxMetadata",
    "MissingVKeyWitnessesUTXOW",
    "ScriptWitnessNotValidatingUTXOW",
    "ShelleyUtxowPredFailure",
    "UtxoFailure",
    "validate_failed_native_scripts",
    "validate_metadata",
    "validate_missing_scripts",
    "validate_native_script",
    "validate_needed_witnesses",
    "validate_verified_wits",
    "verify_wit_vkey",
]

# ---------------------------------------------------------------------------
# ShelleyUtxowPredFailure (Utxow.hs:116-137)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InvalidWitnessesUTXOW:
    """``InvalidWitnessesUTXOW (NonEmpty (VKey Witness))``: the keys whose signature failed."""

    vkeys: tuple[bytes, ...]


@dataclass(frozen=True, slots=True)
class MissingVKeyWitnessesUTXOW:
    """``MissingVKeyWitnessesUTXOW (NonEmptySet (KeyHash Witness))``: needed, not supplied."""

    key_hashes: frozenset[KeyHash]


@dataclass(frozen=True, slots=True)
class MissingScriptWitnessesUTXOW:
    """``MissingScriptWitnessesUTXOW (NonEmptySet ScriptHash)``."""

    script_hashes: frozenset[ScriptHash]


@dataclass(frozen=True, slots=True)
class ScriptWitnessNotValidatingUTXOW:
    """``ScriptWitnessNotValidatingUTXOW (NonEmptySet ScriptHash)``: native scripts that fail."""

    script_hashes: frozenset[ScriptHash]


@dataclass(frozen=True, slots=True)
class UtxoFailure:
    """``UtxoFailure (PredicateFailure (EraRule "UTXO" era))``."""

    failure: Any


@dataclass(frozen=True, slots=True)
class MIRInsufficientGenesisSigsUTXOW:
    """``MIRInsufficientGenesisSigsUTXOW (Set (KeyHash Witness))``: gone in Conway."""

    key_hashes: frozenset[KeyHash]


@dataclass(frozen=True, slots=True)
class MissingTxBodyMetadataHash:
    """``MissingTxBodyMetadataHash TxAuxDataHash``: auxiliary data but no hash in the body."""

    aux_data_hash: TxAuxDataHash


@dataclass(frozen=True, slots=True)
class MissingTxMetadata:
    """``MissingTxMetadata TxAuxDataHash``: a hash in the body but no auxiliary data."""

    aux_data_hash: TxAuxDataHash


@dataclass(frozen=True, slots=True)
class ConflictingMetadataHash:
    """``ConflictingMetadataHash (Mismatch RelEQ TxAuxDataHash)``: supplied is the body's."""

    mismatch: Mismatch[TxAuxDataHash]


@dataclass(frozen=True, slots=True)
class InvalidMetadata:
    """``InvalidMetadata``: the auxiliary data does not validate (``validateTxAuxData``)."""


@dataclass(frozen=True, slots=True)
class ExtraneousScriptWitnessesUTXOW:
    """``ExtraneousScriptWitnessesUTXOW (NonEmptySet ScriptHash)``."""

    script_hashes: frozenset[ScriptHash]


ShelleyUtxowPredFailure = (
    InvalidWitnessesUTXOW
    | MissingVKeyWitnessesUTXOW
    | MissingScriptWitnessesUTXOW
    | ScriptWitnessNotValidatingUTXOW
    | UtxoFailure
    | MIRInsufficientGenesisSigsUTXOW
    | MissingTxBodyMetadataHash
    | MissingTxMetadata
    | ConflictingMetadataHash
    | InvalidMetadata
    | ExtraneousScriptWitnessesUTXOW
)
"""``data ShelleyUtxowPredFailure era`` (Utxow.hs:116-137), in constructor order."""

# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------


def validate_native_script(
    addr_tx_wits: Iterable[WitVKey], vi: ValidityInterval, script: TimelockScript
) -> bool:
    """``validateNativeScript = validateTimelock`` (Conway/Tx.hs:91; Allegra/Tx.hs:108-114).

    ``evalTimelock (Set.map witVKeyHash addrTxWits) (vldtTxBodyL) timelock``: only the
    vkey witnesses count, and the interval is the body's, not the slot.
    """
    vhks = frozenset(wit_vkey_hash(w) for w in addr_tx_wits)
    return eval_timelock(vhks, vi, script.timelock)


def validate_failed_native_scripts(
    provided: ScriptsProvided, addr_tx_wits: Iterable[WitVKey], vi: ValidityInterval
) -> list[ShelleyUtxowPredFailure]:
    """``validateFailedNativeScripts`` (Utxow.hs:377-384): every provided native script that
    does not validate, needed or not.
    """
    wits = tuple(addr_tx_wits)
    failed = frozenset(
        h
        for h, s in provided.items()
        if isinstance(s, TimelockScript) and not validate_native_script(wits, vi, s)
    )
    return [ScriptWitnessNotValidatingUTXOW(failed)] if failed else []


def validate_missing_scripts(
    needed: frozenset[ScriptHash], provided: Mapping[ScriptHash, Any]
) -> list[ShelleyUtxowPredFailure]:
    """``validateMissingScripts`` (Utxow.hs:389-397): missing first, then extraneous."""
    got = frozenset(provided)
    out: list[ShelleyUtxowPredFailure] = []
    if needed - got:
        out.append(MissingScriptWitnessesUTXOW(needed - got))
    if got - needed:
        out.append(ExtraneousScriptWitnessesUTXOW(got - needed))
    return out


def verify_wit_vkey(tx_body_hash: bytes, w: WitVKey) -> bool:
    """``verifyWitVKey`` (cardano-ledger-core State/UTxO.hs:177-181): the Ed25519 signature of the
    32 body-hash bytes (``extractHash (hashAnnotated txBody)``).
    """
    return ed25519_verify(VerKeyDSIGN(w.vkey.payload), bytes(tx_body_hash), SigDSIGN(w.signature))


def validate_verified_wits(
    tx_body_hash: bytes, wits: AlonzoTxWitsFields
) -> list[ShelleyUtxowPredFailure]:
    """``validateVerifiedWits`` (Utxow.hs:402-418).

    The keys of the vkey witnesses that fail, in ``Set.toList`` order, then the keys
    of the bootstrap witnesses that fail; one ``InvalidWitnessesUTXOW`` with all of them.
    """
    failed = [
        bytes(w.vkey.payload) for w in wits.addr_tx_wits if not verify_wit_vkey(tx_body_hash, w)
    ]
    failed += [
        bytes(w.vkey.payload)
        for w in wits.boot_addr_tx_wits
        if not verify_bootstrap_wit(tx_body_hash, w)
    ]
    return [InvalidWitnessesUTXOW(tuple(failed))] if failed else []


def validate_needed_witnesses(
    wits_key_hashes: frozenset[bytes], needed: frozenset[bytes]
) -> list[ShelleyUtxowPredFailure]:
    """``validateNeededWitnesses`` (Utxow.hs:423-434): ``getWitsVKeyNeeded`` minus the
    witnesses' key hashes. ``needed`` is the era's ``getWitsVKeyNeeded certState utxo body``.
    """
    missing = needed - wits_key_hashes
    return [MissingVKeyWitnessesUTXOW(missing)] if missing else []  # type: ignore[arg-type]


def validate_metadata(
    body_aux_data_hash: TxAuxDataHash | None,
    aux_data_hash: TxAuxDataHash | None,
    aux_data_valid: bool,
) -> list[ShelleyUtxowPredFailure]:
    """``validateMetadata`` (Utxow.hs:438-454).

    Args:
        body_aux_data_hash: the body's ``auxDataHashTxBodyL``.
        aux_data_hash: ``hashTxAuxData`` of the transaction's auxiliary data, ``None``
            without one.
        aux_data_valid: ``validateTxAuxData cache pv auxData`` (read only when both are
            present).
    """
    from vibe.cardano.ledger.core.base_types import Mismatch

    if body_aux_data_hash is None:
        return [] if aux_data_hash is None else [MissingTxBodyMetadataHash(aux_data_hash)]
    if aux_data_hash is None:
        return [MissingTxMetadata(body_aux_data_hash)]
    out: list[ShelleyUtxowPredFailure] = []
    if bytes(aux_data_hash) != bytes(body_aux_data_hash):
        out.append(ConflictingMetadataHash(Mismatch(body_aux_data_hash, aux_data_hash)))
    if not aux_data_valid:
        out.append(InvalidMetadata())
    return out
