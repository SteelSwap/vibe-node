"""Alonzo's UTXOW failures and the datum, redeemer and script-integrity checks Conway reuses.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Rules/Utxow.hs
(``Utxow.hs`` below):

* ``AlonzoUtxowPredFailure`` (Utxow.hs:94-121), one class per constructor in
  constructor order. Conway never encodes these: ``runTest`` injects them into
  ``ConwayUtxowPredFailure`` (``alonzoToConwayUtxowPredFailure``,
  vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Utxow.hs:300-312),
  so they carry no CBOR here;
* ``missingRequiredDatums`` (Utxow.hs:222-246), ``hasExactSetOfRedeemers``
  (Utxow.hs:251-274) over ``extSymmetricDifference`` (Utxow.hs:390-395), and
  ``checkScriptIntegrityHash`` (Utxow.hs:278-298), each returning Haskell's ``Test``.

A Plutus purpose is Conway's (:class:`vibe.cardano.ledger.eras.conway.scripts.ConwayPurposeAsIxItem`):
``hoistPlutusPurpose toAsIx`` is its ``(tag, index)``, ``toAsItem`` its ``(tag, item)``.
Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from vibe.cardano.ledger.core.base_types import Mismatch
from vibe.cardano.ledger.eras.alonzo.scripts import TimelockScript
from vibe.cardano.ledger.eras.alonzo.utxo import get_input_data_hashes_tx_body

if TYPE_CHECKING:
    from vibe.cardano.core_types import DataHash, ScriptHash, ScriptIntegrityHash, TxIn
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.alonzo.script_integrity import ScriptIntegrity
    from vibe.cardano.ledger.eras.alonzo.utxo import ScriptsProvided
    from vibe.cardano.ledger.eras.conway.utxo import ScriptsNeeded

__all__ = [
    "AlonzoUtxowPredFailure",
    "ExtraRedeemers",
    "MissingRedeemers",
    "MissingRequiredDatums",
    "NotAllowedSupplementalDatums",
    "PPViewHashesDontMatch",
    "ScriptIntegrityHashMismatch",
    "ShelleyInAlonzoUtxowPredFailure",
    "UnspendableUTxONoDatumHash",
    "check_script_integrity_hash",
    "ext_symmetric_difference",
    "has_exact_set_of_redeemers",
    "missing_required_datums",
]

A = TypeVar("A")
B = TypeVar("B")

#: Protocol version 11: ``ScriptIntegrityHashMismatch`` replaces ``PPViewHashesDontMatch``.
_PV_INFORMATIVE = 11

# ---------------------------------------------------------------------------
# AlonzoUtxowPredFailure (Utxow.hs:94-121)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShelleyInAlonzoUtxowPredFailure:
    """``ShelleyInAlonzoUtxowPredFailure (ShelleyUtxowPredFailure era)``."""

    failure: Any


@dataclass(frozen=True, slots=True)
class MissingRedeemers:
    """``MissingRedeemers (NonEmpty (PlutusPurpose AsItem era, ScriptHash))``.

    Each entry is ``((purpose tag, item), script hash)``: the purpose with its item,
    not its index (``hoistPlutusPurpose toAsItem``).
    """

    redeemers: tuple[tuple[tuple[int, Any], ScriptHash], ...]


@dataclass(frozen=True, slots=True)
class MissingRequiredDatums:
    """``MissingRequiredDatums (NonEmptySet DataHash) (Set DataHash)``: missing, then received."""

    missing: frozenset[DataHash]
    received: frozenset[DataHash]


@dataclass(frozen=True, slots=True)
class NotAllowedSupplementalDatums:
    """``NotAllowedSupplementalDatums (NonEmptySet DataHash) (Set DataHash)``: not allowed,
    then the acceptable supplemental hashes.
    """

    unallowed: frozenset[DataHash]
    acceptable: frozenset[DataHash]


@dataclass(frozen=True, slots=True)
class PPViewHashesDontMatch:
    """``PPViewHashesDontMatch (Mismatch RelEQ (StrictMaybe ScriptIntegrityHash))``."""

    mismatch: Mismatch[ScriptIntegrityHash | None]


@dataclass(frozen=True, slots=True)
class UnspendableUTxONoDatumHash:
    """``UnspendableUTxONoDatumHash (NonEmptySet TxIn)``: Plutus-locked inputs without a datum."""

    ins: frozenset[TxIn]


@dataclass(frozen=True, slots=True)
class ExtraRedeemers:
    """``ExtraRedeemers (NonEmpty (PlutusPurpose AsIx era))``: ``(purpose tag, index)`` pairs."""

    purposes: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class ScriptIntegrityHashMismatch:
    """``ScriptIntegrityHashMismatch (Mismatch RelEQ (StrictMaybe ScriptIntegrityHash))
    (StrictMaybe ByteString)``: from protocol version 11, with the bytes vibe hashed.
    """

    mismatch: Mismatch[ScriptIntegrityHash | None]
    expected_bytes: bytes | None


AlonzoUtxowPredFailure = (
    ShelleyInAlonzoUtxowPredFailure
    | MissingRedeemers
    | MissingRequiredDatums
    | NotAllowedSupplementalDatums
    | PPViewHashesDontMatch
    | UnspendableUTxONoDatumHash
    | ExtraRedeemers
    | ScriptIntegrityHashMismatch
)
"""``data AlonzoUtxowPredFailure era`` (Utxow.hs:94-121), in constructor order."""

# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------


def missing_required_datums(
    provided: ScriptsProvided,
    utxo: UTxO,
    spend_inputs: Iterable[TxIn],
    tx_hashes: frozenset[DataHash],
    allowed_supplemental: frozenset[DataHash],
) -> list[AlonzoUtxowPredFailure]:
    """``missingRequiredDatums`` (Utxow.hs:222-246).

    Args:
        provided: ``ScriptsProvided``.
        utxo: the UTxO.
        spend_inputs: the body's ``inputsTxBodyL``.
        tx_hashes: ``Map.keysSet (datsTxWitsL . unTxDatsL)``, the witness datums' hashes.
        allowed_supplemental: ``getSupplementalDataHashes utxo txBody``.

    Returns, in order: ``UnspendableUTxONoDatumHash``, ``MissingRequiredDatums`` (the
    input hashes without a datum, and all the received hashes), and
    ``NotAllowedSupplementalDatums`` (the supplemental hashes not allowed, and those that
    are).
    """
    input_hashes, no_hash = get_input_data_hashes_tx_body(utxo, spend_inputs, provided)
    unmatched = input_hashes - tx_hashes
    supplemental = tx_hashes - input_hashes
    ok = frozenset(h for h in supplemental if h in allowed_supplemental)
    not_ok = supplemental - ok
    out: list[AlonzoUtxowPredFailure] = []
    if no_hash:
        out.append(UnspendableUTxONoDatumHash(no_hash))
    if unmatched:
        out.append(MissingRequiredDatums(unmatched, tx_hashes))
    if not_ok:
        out.append(NotAllowedSupplementalDatums(not_ok, ok))
    return out


def ext_symmetric_difference(
    xs: Sequence[A], fa: Callable[[A], Any], ys: Sequence[B], fb: Callable[[B], Any]
) -> tuple[list[A], list[B]]:
    """``extSymmetricDifference`` (Utxow.hs:390-395): the elements of each list whose key is
    not a key of the other, each in its list's order.
    """
    both = {fa(x) for x in xs} & {fb(y) for y in ys}
    return [x for x in xs if fa(x) not in both], [y for y in ys if fb(y) not in both]


def has_exact_set_of_redeemers(
    rdmrs_keys: Sequence[tuple[int, int]], provided: ScriptsProvided, needed: ScriptsNeeded
) -> list[AlonzoUtxowPredFailure]:
    """``hasExactSetOfRedeemers`` (Utxow.hs:251-274).

    ``redeemersNeeded`` keeps the needed purposes whose script is provided and is not a
    native script, as ``(toAsIx purpose, (toAsItem purpose, hash))``, in the needed
    order. ``rdmrs_keys`` is ``Map.keys`` of the redeemers (ascending ``(tag, index)``).
    Returns ``ExtraRedeemers`` then ``MissingRedeemers``.
    """
    redeemers_needed = [
        (sp.as_ix(), ((int(sp.tag), sp.as_ix_item.as_item), sh))
        for sp, sh in needed
        if sh in provided and not isinstance(provided[sh], TimelockScript)
    ]
    extra, missing = ext_symmetric_difference(
        list(rdmrs_keys), lambda k: k, redeemers_needed, lambda r: r[0]
    )
    out: list[AlonzoUtxowPredFailure] = []
    if extra:
        out.append(ExtraRedeemers(tuple(extra)))
    if missing:
        out.append(MissingRedeemers(tuple(r[1] for r in missing)))
    return out


def check_script_integrity_hash(
    supplied: ScriptIntegrityHash | None,
    script_integrity: ScriptIntegrity | None,
    pv_major: int,
) -> list[AlonzoUtxowPredFailure]:
    """``checkScriptIntegrityHash`` (Utxow.hs:278-298).

    The body's hash must equal ``hashScriptIntegrity <$> scriptIntegrity`` (``Nothing``
    when there is nothing to bind). Below protocol version 11 the failure is
    ``PPViewHashesDontMatch``; from 11 ``ScriptIntegrityHashMismatch`` with
    ``originalBytes <$> scriptIntegrity``.
    """
    import hashlib

    from vibe.cardano.core_types import ScriptIntegrityHash

    computed = (
        None
        if script_integrity is None
        else ScriptIntegrityHash(
            hashlib.blake2b(script_integrity.original_bytes, digest_size=32).digest()
        )
    )
    if (None if supplied is None else bytes(supplied)) == (
        None if computed is None else bytes(computed)
    ):
        return []
    mismatch: Mismatch[ScriptIntegrityHash | None] = Mismatch(supplied, computed)
    if pv_major < _PV_INFORMATIVE:
        return [PPViewHashesDontMatch(mismatch)]
    expected = None if script_integrity is None else script_integrity.original_bytes
    return [ScriptIntegrityHashMismatch(mismatch, expected)]
