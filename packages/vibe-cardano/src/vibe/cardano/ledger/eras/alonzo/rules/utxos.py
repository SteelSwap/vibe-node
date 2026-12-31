"""The Alonzo UTXOS pieces Conway's UTXOS reuses: failure descriptions, events, ``when2Phase``.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Rules/Utxos.hs
(``Utxos.hs`` below):

* ``FailureDescription`` (``PlutusFailure Text ByteString``, :259-290) and
  ``TagMismatchDescription`` (``PassedUnexpectedly | FailedUnexpectedly``, :292-308),
  with their ``EncCBOR``; ``scriptFailureToFailureDescription`` (:288-290);
* ``AlonzoUtxosPredFailure`` (:323-371): ``ValidationTagMismatch``, ``CollectErrors``,
  ``UpdateFailure``, constructor order and CBOR tags 0-2. Conway injects the first two
  (``alonzoToConwayUtxosPredFailure``, Conway/Rules/Utxos.hs:90-98) and has no PPUP;
* ``AlonzoUtxosEvent`` (:125-129);
* ``lbl2Phase`` and ``when2Phase`` (:411-418), and the trace labels
  ``validBegin`` … ``invalidEnd`` (:250-254), which ``Debug.traceEvent`` writes to the
  GHC event log only (no ledger-visible effect).

The Alonzo and Babbage era UTXOS transitions themselves (``alonzoEvalScriptsTxValid``,
``babbageEvalScriptsTxValid``, both with the PPUP sub-rule) serve pre-Conway eras and
are not ported here; Conway's rule is :mod:`vibe.cardano.ledger.eras.conway.rules.utxos`.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar

from vibe.cardano.binary.encoder import Encoder, enc_cbor, encode_list

__all__ = [
    "INVALID_BEGIN",
    "INVALID_END",
    "LBL_2PHASE",
    "LBL_STATIC",
    "VALID_BEGIN",
    "VALID_END",
    "AlonzoPpupToUtxosEvent",
    "AlonzoUtxosEvent",
    "AlonzoUtxosPredFailure",
    "CollectErrors",
    "FailedPlutusScriptsEvent",
    "FailedUnexpectedly",
    "FailureDescription",
    "PassedUnexpectedly",
    "PlutusFailure",
    "SuccessfulPlutusScriptsEvent",
    "TagMismatchDescription",
    "UpdateFailure",
    "ValidationTagMismatch",
    "enc_collect_errors",
    "failure_description_to_json",
    "script_failure_to_failure_description",
    "tag_mismatch_description_to_json",
    "when_2phase",
]

#: ``lblStatic = "static"``: a check that depends only on the signal
#: (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Rules/ValidationMode.hs:71-72).
LBL_STATIC = "static"

#: ``lbl2Phase = "2phase"`` (Utxos.hs:411-412).
LBL_2PHASE = "2phase"

#: ``validBegin, validEnd, invalidBegin, invalidEnd`` (Utxos.hs:250-254): ``Debug.traceEvent``
#: labels around script evaluation. They reach the GHC event log only.
VALID_BEGIN = "[LEDGER][SCRIPTS_VALIDATION],BEGIN"
VALID_END = "[LEDGER][SCRIPTS_VALIDATION],END"
INVALID_BEGIN = "[LEDGER][SCRIPTS_NOT_VALIDATE_TRANSITION],BEGIN"
INVALID_END = "[LEDGER][SCRIPTS_NOT_VALIDATE_TRANSITION],END"


def when_2phase(r: Any, subrule: Callable[[], None]) -> None:
    """``when2Phase = labeled (lblStatic :| [lbl2Phase])`` (Utxos.hs:414-418).

    Skipped by ``ValidateNone`` and by the mempool's revalidation policy
    ``ValidateSuchThat (notElem lblStatic)`` (``internalReapplyValidatedTx``).
    """
    r.labeled((LBL_STATIC, LBL_2PHASE), subrule)


# ---------------------------------------------------------------------------
# FailureDescription, TagMismatchDescription (Utxos.hs:259-321)
# ---------------------------------------------------------------------------


class PlutusFailure:
    """``PlutusFailure Text ByteString``: a script failure's message and its debug blob.

    ``reconstruction`` is ``B64.encode (Plain.serialize' pwc)``: the base64 *text* of the
    ``PlutusWithContext`` CBOR, carried as bytes. CBOR ``Sum PlutusFailure 1 !> To s !> To b``
    (tag 1: tag 0 belonged to a removed constructor, Utxos.hs:265-270).

    Both fields are lazy, as Haskell's (``data FailureDescription = PlutusFailure Text
    BS.ByteString``, no bangs, Utxos.hs:259-261): each may be given as a value or as a
    zero-argument function, run once, on first read. A rejection is decided without
    them; only the ``ApplyTxErr`` encoder, equality and ``repr`` read them. The message
    needs the arguments' ``Pretty`` printer, held for M7.8.10.
    """

    TAG: ClassVar[int] = 1
    __slots__ = ("_message", "_reconstruction")

    def __init__(
        self, message: str | Callable[[], str], reconstruction: bytes | Callable[[], bytes]
    ) -> None:
        self._message = message
        self._reconstruction = reconstruction

    @property
    def message(self) -> str:
        if callable(self._message):
            self._message = self._message()
        return self._message

    @property
    def reconstruction(self) -> bytes:
        if callable(self._reconstruction):
            self._reconstruction = self._reconstruction()
        return self._reconstruction

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, PlutusFailure):
            return NotImplemented
        return (self.message, self.reconstruction) == (other.message, other.reconstruction)

    def __hash__(self) -> int:
        return hash((self.message, self.reconstruction))

    def __repr__(self) -> str:
        # ``repr`` must not force the held message: the block path formats the whole
        # BlockTransitionError (HardForkLedgerErrorFromEra's message), and a forced
        # NotImplementedError there replaced the block's rejection (Haskell rejects a
        # block whose tx is flagged valid but fails its script with
        # ValidationTagMismatch, eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/
        # Utxos.hs:139-155; m7.0.11g's flag_valid_script_fails case).
        try:
            message = repr(self.message)
        except NotImplementedError:
            message = "<held: show (pretty pwcArgs), M7.8.10>"
        return f"PlutusFailure({message}, {self.reconstruction!r})"

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        e.encode_string(self.message)
        e.encode_bytes(self.reconstruction)


FailureDescription = PlutusFailure
"""``data FailureDescription = PlutusFailure Text BS.ByteString`` (Utxos.hs:259-261)."""


def script_failure_to_failure_description(failure: Any) -> PlutusFailure:
    """``scriptFailureToFailureDescription (ScriptFailure msg pwc) =
    PlutusFailure msg (B64.encode $ Plain.serialize' pwc)`` (Utxos.hs:288-290).

    ``Plain.serialize' pwc`` is the ``ToCBOR PlutusWithContext`` encoding, module 5.10's
    (:func:`vibe.cardano.ledger.core.plutus.evaluate.encode_plutus_with_context`). Both
    fields stay unevaluated until read (see :class:`PlutusFailure`).
    """
    import base64

    from vibe.cardano.ledger.core.plutus.evaluate import encode_plutus_with_context

    return PlutusFailure(
        lambda: failure.message,
        lambda: base64.b64encode(encode_plutus_with_context(failure.plutus)),
    )


@dataclass(frozen=True, slots=True)
class PassedUnexpectedly:
    """``PassedUnexpectedly``: the scripts passed on an ``IsValid False`` transaction; ``[0]``."""

    TAG: ClassVar[int] = 0

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(1)
        e.encode_word(self.TAG)


@dataclass(frozen=True, slots=True)
class FailedUnexpectedly:
    """``FailedUnexpectedly (NonEmpty FailureDescription)``: ``[1, [descriptions…]]``.

    ``EncCBOR (NonEmpty a) = encCBOR . toList``: ``encodeList`` (definite up to 23 items).
    """

    TAG: ClassVar[int] = 1
    failures: tuple[PlutusFailure, ...]

    def __post_init__(self) -> None:
        if not self.failures:
            raise ValueError("FailedUnexpectedly holds a NonEmpty list")

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        encode_list(e, enc_cbor, self.failures)


TagMismatchDescription = PassedUnexpectedly | FailedUnexpectedly
"""``data TagMismatchDescription`` (Utxos.hs:292-308)."""


def _kind_object_value(name: str, pairs: dict[str, Any]) -> dict[str, Any]:
    """``kindObjectValue name obj``: ``"kind" .= name`` and the pairs, one object
    (cardano-ledger-core BaseTypes.hs:1057-1062).
    """
    return {"kind": name, **pairs}


def failure_description_to_json(f: PlutusFailure) -> dict[str, Any]:
    """``ToJSON FailureDescription``: the message only; the reconstruction is left out
    ("Plutus context can be pretty big", Utxos.hs:278-286).
    """
    return _kind_object_value(
        "FailureDescription", {"error": "PlutusFailure", "description": f.message}
    )


def tag_mismatch_description_to_json(t: TagMismatchDescription) -> dict[str, Any]:
    """``ToJSON TagMismatchDescription`` (Utxos.hs:310-321)."""
    if isinstance(t, PassedUnexpectedly):
        return _kind_object_value("TagMismatchDescription", {"error": "PassedUnexpectedly"})
    return _kind_object_value(
        "TagMismatchDescription",
        {
            "error": "FailedUnexpectedly",
            "reconstruction": [failure_description_to_json(f) for f in t.failures],
        },
    )


# ---------------------------------------------------------------------------
# AlonzoUtxosPredFailure (Utxos.hs:323-371)
# ---------------------------------------------------------------------------


def enc_collect_errors(e: Encoder, errors: tuple[Any, ...]) -> None:
    """``To cs`` of ``CollectErrors``: ``encodeList`` of ``EncCBOR (CollectError era)``.

    Each error is written by module 5.10's ``encode_collect_error``
    (Alonzo/Plutus/Context.hs:412-416).
    """
    from vibe.cardano.ledger.core.plutus.evaluate import encode_collect_error

    encode_list(e, lambda e, c: e.encode_pre_encoded(encode_collect_error(c)), errors)


@dataclass(frozen=True, slots=True)
class ValidationTagMismatch:
    """``ValidationTagMismatch IsPhase2Valid TagMismatchDescription``: tag 0.

    ``is_valid`` is the flag the transaction carries (evaluation gave the opposite).
    ``EncCBOR IsPhase2Valid = encCBOR . isPhase2Valid``: a CBOR bool (Alonzo/Tx.hs:180-181).
    """

    TAG: ClassVar[int] = 0
    is_valid: bool
    description: TagMismatchDescription

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        e.encode_bool(self.is_valid)
        self.description.enc_cbor(e)


@dataclass(frozen=True, slots=True)
class CollectErrors:
    """``CollectErrors (NonEmpty (CollectError era))``: tag 1.

    ``errors`` keep ``collectPlutusScriptsWithContext``'s order (the ``merge`` of
    Alonzo/Plutus/Evaluate.hs:169-184).
    """

    TAG: ClassVar[int] = 1
    errors: tuple[Any, ...]

    def __post_init__(self) -> None:
        if not self.errors:
            raise ValueError("CollectErrors holds a NonEmpty list")

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        enc_collect_errors(e, self.errors)


@dataclass(frozen=True, slots=True)
class UpdateFailure:
    """``UpdateFailure (EraRuleFailure "PPUP" era)``: tag 2, a PPUP failure (Alonzo, Babbage).

    Conway's PPUP rule is ``VoidEraRule``: this constructor never occurs there.
    """

    TAG: ClassVar[int] = 2
    failure: Any

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        enc_cbor(e, self.failure)


AlonzoUtxosPredFailure = ValidationTagMismatch | CollectErrors | UpdateFailure
"""``data AlonzoUtxosPredFailure era`` (Utxos.hs:323-336), ``TAG`` 0-2."""


# ---------------------------------------------------------------------------
# AlonzoUtxosEvent (Utxos.hs:125-129)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AlonzoPpupToUtxosEvent:
    """``AlonzoPpupToUtxosEvent (EraRuleEvent "PPUP" era)`` (absent in Conway)."""

    event: Any


@dataclass(frozen=True, slots=True)
class SuccessfulPlutusScriptsEvent:
    """``SuccessfulPlutusScriptsEvent (NonEmpty PlutusWithContext)``."""

    pwcs: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class FailedPlutusScriptsEvent:
    """``FailedPlutusScriptsEvent (NonEmpty PlutusWithContext)``."""

    pwcs: tuple[Any, ...]


AlonzoUtxosEvent = AlonzoPpupToUtxosEvent | SuccessfulPlutusScriptsEvent | FailedPlutusScriptsEvent
"""``data AlonzoUtxosEvent era`` (Utxos.hs:125-129)."""
