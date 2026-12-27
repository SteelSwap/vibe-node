"""Phase-2 script evaluation as the ledger calls it: inputs, results and the evaluator Protocol.

Contract module (rework plan §2.2, S5 row). Mirrors two Haskell modules:

* ``Cardano.Ledger.Plutus.Evaluate``
  (``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/Evaluate.hs``,
  ``Evaluate.hs`` below): ``PlutusWithContext``, ``ScriptFailure``,
  ``ScriptResult``, ``runPlutusScript``, ``evaluatePlutusWithContext`` and the
  ``PlutusWithContext`` CBOR used in ``PlutusFailure`` debug blobs.
* The call surface of ``Cardano.Ledger.Alonzo.Plutus.Evaluate``
  (``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/Evaluate.hs:83-190``)
  and ``CollectError`` from ``Cardano.Ledger.Alonzo.Plutus.Context``
  (``.../Alonzo/Plutus/Context.hs:389-420``), gathered in the
  :class:`PlutusEvaluator` Protocol that the UTXOS rule (ledger 4.9a/4.9b)
  calls. Module 5.10 publishes the real evaluator; nothing wires it into a
  live path before checkpoint C2 (plan §4.4).

Real here: the value types and the ``ScriptResult`` monoid (module 5.0) and, from
module 5.10 (``m7.5.10-ledger-evaluate``), evaluation (``runPlutusScript``,
``evaluatePlutusWithContext``, ``explainPlutusEvaluationError``), the
``PlutusWithContext`` CBOR and the ``CollectError`` encoder. Evaluation goes only
through the uplc fork's ledger path, re-exported by :mod:`vibe.cardano.core_types`:
``evaluate_script_restricting`` with the evaluation context the cost model built
(``mk_evaluation_context`` per language; the context fixes the semantics variant per
protocol version). Nothing here builds machine parameters or reaches uplc's default
cost models (``tests/plutus/ledger/test_evaluate.py`` forbids it). The era-level
``collectPlutusScriptsWithContext`` and ``evalPlutusScripts`` that implement
:class:`PlutusEvaluator` are :mod:`vibe.cardano.ledger.eras.alonzo.plutus.collect`.

Held (text only, never a verdict): the ``pretty pwcArgs`` lines of the failure
message (:func:`script_failure_message`) and the ``CollectError`` payloads whose
encoders do not exist yet (certificates, voters, proposals, ``ContextError``);
owner M7.8.10, see docs/development/milestones.md.

Ledger types that other systems own and whose contracts have not merged yet
(``EpochInfo``, ``SystemStart``, ``PParams``, ``Tx``, ``UTxO``,
``PlutusPurpose``, ``ScriptHash``) are typed ``object`` and named in each
docstring; the owning contracts tighten them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from vibe.cardano.ledger.core.plutus.cost_models import CostModel
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
from vibe.cardano.ledger.core.plutus.language import Language, PlutusArgs, PlutusRunnable

__haskell_api__ = "Cardano.Ledger.Plutus.Evaluate"

__all__ = [
    "MAX_SAT_INT",
    "BadTranslation",
    "CollectError",
    "CollectErrors",
    "Fails",
    "NoCostModel",
    "NoRedeemer",
    "NoWitness",
    "Passes",
    "PlutusEvaluator",
    "PlutusWithContext",
    "ScriptFailure",
    "ScriptResult",
    "decode_plutus_with_context",
    "encode_collect_error",
    "encode_plutus_with_context",
    "evaluate_plutus_with_context",
    "explain_plutus_evaluation_error",
    "run_plutus_script",
    "run_plutus_script_with_logs",
    "script_failure_header_lines",
    "script_failure_message",
    "trans_ex_units",
    "script_fail",
    "script_pass",
    "script_result_append",
    "script_results_concat",
]


@dataclass(frozen=True, slots=True)
class PlutusWithContext:
    """Everything the ledger hands Plutus to run one script (Evaluate.hs:97-116).

    * ``protocol_version``: ``pwcProtocolVersion``, the major protocol version
      that drives deserialisation, builtin availability and the semantics
      variant.
    * ``script``: ``pwcScript``, the script and its decoded form.
    * ``args``: ``pwcArgs``, redeemer, optional datum and script context.
    * ``ex_units``: ``pwcExUnits``, the redeemer's budget.
    * ``cost_model``: ``pwcLanguageCostModel``, whose language matches the
      script's (``LanguageCostModel l`` carries the same values and
      evaluation context as :class:`CostModel`).

    Equality follows Haskell's hand-written ``Eq`` (Evaluate.hs:128-141):
    the cost model's evaluation context is ignored.
    """

    protocol_version: int
    script: PlutusRunnable
    args: PlutusArgs
    ex_units: ExUnits
    cost_model: CostModel

    @property
    def script_hash(self) -> bytes:
        """``pwcScriptHash`` (Evaluate.hs:143-144)."""
        return self.script.script_hash


@dataclass(frozen=True, slots=True)
class ScriptFailure:
    """``ScriptFailure { scriptFailureMessage, scriptFailurePlutus }`` (Evaluate.hs:146-150).

    ``error`` is what the message explains: the plutus ``EvaluationError`` (the
    facade's) of a real evaluation, kept as it is, or a ready text (test fakes). The
    text is rendered only when :attr:`message` is read, as Haskell's lazy ``Text`` is
    forced only by the ``ApplyTxErr`` encoder (module M7.8.10): a 10 KB script can
    explain itself in hundreds of millions of characters, and a verdict never
    needs them.
    """

    error: object
    plutus: PlutusWithContext

    @property
    def message(self) -> str:
        """``scriptFailureMessage``: see :func:`script_failure_message`."""
        if isinstance(self.error, str):
            return self.error
        return script_failure_message(self)


@dataclass(frozen=True, slots=True)
class Passes:
    """``Passes [PlutusWithContext]``: every script ran within budget (Evaluate.hs:152-153)."""

    pwcs: tuple[PlutusWithContext, ...] = ()


@dataclass(frozen=True, slots=True)
class Fails:
    """``Fails [PlutusWithContext] (NonEmpty ScriptFailure)`` (Evaluate.hs:154)."""

    pwcs: tuple[PlutusWithContext, ...]
    failures: tuple[ScriptFailure, ...]

    def __post_init__(self) -> None:
        if not self.failures:
            raise ValueError("Fails needs a non-empty list of failures (NonEmpty)")


ScriptResult = Passes | Fails


def script_pass(pwc: PlutusWithContext) -> ScriptResult:
    """``scriptPass pwc = Passes [pwc]`` (Evaluate.hs:157-158)."""
    return Passes((pwc,))


def script_fail(failure: ScriptFailure) -> ScriptResult:
    """``scriptFail sf = Fails [] (pure sf)`` (Evaluate.hs:160-161)."""
    return Fails((), (failure,))


def script_result_append(a: ScriptResult, b: ScriptResult) -> ScriptResult:
    """``(<>)`` of the ``Semigroup ScriptResult`` instance (Evaluate.hs:174-178)."""
    if isinstance(a, Passes) and isinstance(b, Passes):
        return Passes(a.pwcs + b.pwcs)
    failures = (a.failures if isinstance(a, Fails) else ()) + (
        b.failures if isinstance(b, Fails) else ()
    )
    return Fails(a.pwcs + b.pwcs, failures)


def script_results_concat(results: Sequence[ScriptResult]) -> ScriptResult:
    """``mconcat``, with ``mempty = Passes []`` (Evaluate.hs:180-181)."""
    acc: ScriptResult = Passes()
    for r in results:
        acc = script_result_append(acc, r)
    return acc


#: ``maxBound :: SatInt`` (plutus-core ``Data.SatInt``, an ``Int64``).
MAX_SAT_INT = 2**63 - 1


def _to_sat_int(n: int) -> int:
    """``fromIntegral :: Natural -> SatInt``: ``fromInteger`` saturates (SatInt.hs:94-99)."""
    return min(int(n), MAX_SAT_INT)


def trans_ex_units(ex_units: ExUnits) -> object:
    """``transExUnits (ExUnits mem steps) = ExBudget (ExCPU steps) (ExMemory mem)``.

    Haskell: cardano-ledger-core ``Cardano/Ledger/Plutus/TxInfo.hs:192-194``. Each
    component saturates at ``maxBound`` (``SatInt``'s ``fromInteger``). The result is
    the facade's ``Budget(cpu, memory)``.
    """
    from vibe.cardano.core_types import Budget

    return Budget(_to_sat_int(ex_units.steps), _to_sat_int(ex_units.mem))


def _ledger_language(lang: Language) -> object:
    """The plutus-ledger-api language whose ``evaluateScript*`` the instance calls.

    ``PlutusV1``-``PlutusV3`` use their own module; ``PlutusV4`` uses
    ``PV3.evaluateScriptRestricting`` (Language.hs:528-529, :548-549, :568-569, :589-590).
    """
    from vibe.cardano.core_types import PlutusLedgerLanguage

    return PlutusLedgerLanguage(min(int(lang), int(Language.PlutusV3)))


def evaluate_plutus_with_context(
    verbose: bool, pwc: PlutusWithContext
) -> tuple[list[str], object]:
    """Logs and either the plutus ``EvaluationError`` or the spent ``ExBudget``.

    Haskell: ``evaluatePlutusWithContext`` (Evaluate.hs:383-393) with
    ``withRunnablePlutusWithContext`` (:163-172) and ``evaluatePlutusRunnable`` of the
    language's instance (Language.hs:528-531, :548-551, :568-571, :589-592):

    * a script that did not deserialise gives ``([], CodecError err)``, without
      evaluating anything;
    * otherwise ``evaluateScriptRestricting (toMajorProtocolVersion pv) mode ectx
      (transExUnits exUnits) script args``, where ``ectx`` is
      ``languageCostModelEvaluationContext`` of the cost model: the context
      ``mkEvaluationContext`` built from the cost model's own parameters
      (:func:`~vibe.cardano.ledger.core.plutus.cost_models.get_cost_model_evaluation_context`).

    ``verbose`` is ``VerboseMode``: ``True`` is ``Verbose``, ``False`` ``Quiet``. A
    Python exception that is not a plutus evaluation failure propagates: it is a
    bug, never a failed script.
    """
    from vibe.cardano.core_types import (
        PlutusCodecError,
        ScriptDecodeError,
        VerboseMode,
        evaluate_script_restricting,
    )
    from vibe.cardano.ledger.core.plutus.cost_models import get_cost_model_evaluation_context
    from vibe.cardano.ledger.core.plutus.language import (
        legacy_plutus_args_to_data,
        to_major_protocol_version,
    )

    decoded = pwc.script.decoded
    if isinstance(decoded, ScriptDecodeError):
        return [], PlutusCodecError(decoded)
    ectx = get_cost_model_evaluation_context(pwc.cost_model)
    logs, result = evaluate_script_restricting(
        _ledger_language(pwc.script.plutus.language),
        to_major_protocol_version(pwc.protocol_version),
        VerboseMode.Verbose if verbose else VerboseMode.Quiet,
        ectx,
        trans_ex_units(pwc.ex_units),
        decoded,
        legacy_plutus_args_to_data(pwc.args),
    )
    return list(logs), result


def explain_plutus_evaluation_error(pwc: PlutusWithContext, error: object) -> ScriptResult:
    """``scriptFail (ScriptFailure line pwc)`` for an evaluation error.

    Haskell: ``explainPlutusEvaluationError`` (Evaluate.hs:402-420). The message is
    built from ``error`` only when read (:attr:`ScriptFailure.message`).
    """
    return script_fail(ScriptFailure(error, pwc))


def run_plutus_script_with_logs(pwc: PlutusWithContext) -> tuple[list[str], ScriptResult]:
    """``runPlutusScriptWithLogs`` (Evaluate.hs:374-381): ``Quiet`` mode, so no logs."""
    from vibe.cardano.core_types import EvaluationError

    logs, result = evaluate_plutus_with_context(False, pwc)
    if isinstance(result, EvaluationError):
        return logs, explain_plutus_evaluation_error(pwc, result)
    return logs, script_pass(pwc)


def run_plutus_script(pwc: PlutusWithContext) -> ScriptResult:
    """Run one script in restricting mode and explain any failure.

    Haskell: ``runPlutusScript = snd . runPlutusScriptWithLogs`` (Evaluate.hs:371-372).
    """
    return run_plutus_script_with_logs(pwc)[1]


def _show_bytestring(b: bytes) -> str:
    """Haskell's ``show`` of a ``ByteString`` (``Data.ByteString.Char8``): a quoted string.

    Only printable ASCII without quote or backslash is passed through; the inputs here
    are base64 text and hex digests, which have nothing to escape.
    """
    text = b.decode("latin-1")
    if any(c in '"\\' or not (" " <= c <= "~") for c in text):
        raise NotImplementedError("show of a ByteString with characters to escape")
    return f'"{text}"'


def script_failure_header_lines(failure: ScriptFailure) -> list[str]:
    """The lines of ``explainPlutusEvaluationError``'s message before the arguments.

    Haskell (Evaluate.hs:406-419): ``"" : firstLines ++ [show binaryScript, shLine,
    plutusError, pvLine]``, that is the empty first line, ``The <lang> script
    failed:``, ``Base64-encoded script bytes:``, the ``show`` of the base64 bytes
    (``Show PlutusBinary``, Language.hs:258-259), ``The script hash is:`` with the
    derived ``Show ScriptHash`` (``ScriptHash "<hex>"``, Hashes.hs:175-177), ``The
    plutus evaluation error is:`` with ``show e`` (the fork's ``str()``, never
    ``pretty``) and ``The protocol version is:`` with the derived ``Show Version``
    (``Version <n>``, Binary/Version.hs:55-56).
    """
    import base64

    pwc = failure.plutus
    plutus = pwc.script.plutus
    b64 = base64.b64encode(plutus.binary.binary)
    return [
        "",
        f"The {Language(plutus.language).name} script failed:",
        "Base64-encoded script bytes:",
        _show_bytestring(b64),
        "The script hash is:ScriptHash " + _show_bytestring(pwc.script_hash.hex().encode()),
        "The plutus evaluation error is: " + str(failure.error),
        f"The protocol version is: Version {int(pwc.protocol_version)}",
    ]


def script_failure_message(failure: ScriptFailure) -> str:
    """``scriptFailureMessage`` of ``explainPlutusEvaluationError`` (Evaluate.hs:406-420).

    ``pack . unlines`` of :func:`script_failure_header_lines` and ``show (pretty
    pwcArgs)``. Held: the ``Pretty`` instances of the arguments (plutus-ledger-api's
    ``Pretty ScriptContext`` and its parts, and ``Pretty (LegacyPlutusArgs l)``,
    Language.hs:423-447) are not ported. The text reaches only the ``ApplyTxErr``
    bytes (module M7.8.10, the owner), never a verdict.

    Raises:
        NotImplementedError: always, until M7.8.10 ports the arguments' printer.
    """
    raise NotImplementedError(
        "the PlutusFailure text needs show (pretty pwcArgs): held for M7.8.10 "
        "(docs/development/milestones.md, wave K, M7.5.10)"
    )


def _enc_plutus_with_context(e: object, pwc: PlutusWithContext) -> None:
    from vibe.cardano.binary.encoder import encode_foldable_as_def_len_list
    from vibe.cardano.ledger.core.plutus.cost_models import _enc_int64
    from vibe.cardano.ledger.core.plutus.language import enc_plutus_args

    plutus = pwc.script.plutus
    e.encode_list_len(5)  # type: ignore[attr-defined]
    e.encode_word32(int(pwc.protocol_version))  # type: ignore[attr-defined]
    e.encode_list_len(2)  # type: ignore[attr-defined]
    e.encode_word(int(plutus.language))  # type: ignore[attr-defined]
    e.encode_bytes(plutus.binary.binary)  # type: ignore[attr-defined]
    enc_plutus_args(e, pwc.args)
    pwc.ex_units.enc_cbor(e)  # type: ignore[arg-type]
    encode_foldable_as_def_len_list(e, _enc_int64, pwc.cost_model.params)  # type: ignore[arg-type]


def encode_plutus_with_context(pwc: PlutusWithContext) -> bytes:
    """``ToCBOR PlutusWithContext``: the base64 debug blob inside ``PlutusFailure``.

    Haskell: Evaluate.hs:186-193: ``encodeListLen 5``, ``toCBOR pwcProtocolVersion``
    (the ``Word32``), then at that version ``encCBOR`` of the script
    (``[language, bytes]``, ``EncCBOR (Plutus l)``, Language.hs:227-231), of the
    arguments (:func:`~vibe.cardano.ledger.core.plutus.language.enc_plutus_args`), of
    the ex units (``[mem, steps]``) and ``encodeLanguageCostModel`` (the parameters as
    a definite list, CostModels.hs:157-158).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import serialize_encoding

    return serialize_encoding(
        Version(int(pwc.protocol_version)),
        lambda e: _enc_plutus_with_context(e, pwc),  # type: ignore[arg-type]
    )


def decode_plutus_with_context(raw: bytes) -> PlutusWithContext:
    """``FromCBOR PlutusWithContext`` (Evaluate.hs:195-203), under ``decodeFull'``.

    The protocol version comes first and the rest is decoded at it: the script
    (``decodeWithPlutus``, re-deserialised with ``decodePlutusRunnable``), the
    arguments of its language, the ex units and ``decodeLanguageCostModel`` (the
    language's cost model, which must build an evaluation context, CostModels.hs:160-163).

    Raises:
        DecoderError: or ``ValueError``/``CostModelApplyError`` where Haskell ``fail``s.
    """
    from vibe.cardano.binary.decoder import (
        decode_enum_bounded,
        decode_full,
        decode_record_named,
        decode_version,
    )
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.core.plutus.cost_models import (
        decode_cost_model,
        get_cost_model_evaluation_context,
    )
    from vibe.cardano.ledger.core.plutus.language import (
        Plutus,
        PlutusBinary,
        dec_plutus_args,
        decode_plutus_runnable,
    )

    def plutus_rec(d: object) -> Plutus:
        lang = Language(decode_enum_bounded(d, 0, int(max(Language))))  # type: ignore[arg-type]
        return Plutus(lang, PlutusBinary(d.decode_bytes()))  # type: ignore[attr-defined]

    def at_version(pv: int, d: object) -> PlutusWithContext:
        plutus = decode_record_named(d, "Plutus", lambda _: 2, plutus_rec)  # type: ignore[arg-type]
        args = dec_plutus_args(d, plutus.language)
        ex_units = ExUnits.decode(d)  # type: ignore[arg-type]
        cm = decode_cost_model(d, plutus.language)  # type: ignore[arg-type]
        get_cost_model_evaluation_context(cm)  # decodeLanguageCostModel: toLanguageCostModel
        return PlutusWithContext(pv, decode_plutus_runnable(pv, plutus), args, ex_units, cm)

    def body(d: object) -> PlutusWithContext:
        pv = int(decode_version(d))  # type: ignore[arg-type]
        return d.enforce_decoder_version(Version(pv), lambda d: at_version(pv, d))  # type: ignore[attr-defined]

    return decode_full(
        Version(0),
        "PlutusWithContext",
        lambda d: decode_record_named(d, "PlutusWithContext", lambda _: 5, body),  # type: ignore[arg-type]
        raw,
    )


# --- CollectError (Cardano.Ledger.Alonzo.Plutus.Context:389-420) -------------


@dataclass(frozen=True, slots=True)
class NoRedeemer:
    """``NoRedeemer (PlutusPurpose AsItem era)``; CBOR sum tag 0 (Context.hs:390, :413).

    ``purpose`` is the era's ``PlutusPurpose AsItem`` (ledger 4.0a/1.10 types).
    """

    purpose: object


@dataclass(frozen=True, slots=True)
class NoWitness:
    """``NoWitness ScriptHash``; CBOR sum tag 1 (Context.hs:391, :414)."""

    script_hash: bytes


@dataclass(frozen=True, slots=True)
class NoCostModel:
    """``NoCostModel Language``; CBOR sum tag 2 (Context.hs:392, :415)."""

    language: Language


@dataclass(frozen=True, slots=True)
class BadTranslation:
    """``BadTranslation (ContextError era)``; CBOR sum tag 3 (Context.hs:393, :416).

    For Conway the payload is a
    :class:`vibe.cardano.ledger.eras.conway.tx_info.ConwayContextError`.
    """

    error: object


CollectError = NoRedeemer | NoWitness | NoCostModel | BadTranslation


@dataclass(frozen=True, slots=True)
class CollectErrors:
    """The ``Left (NonEmpty (CollectError era))`` of ``collectPlutusScriptsWithContext``."""

    errors: tuple[CollectError, ...]

    def __post_init__(self) -> None:
        if not self.errors:
            raise ValueError("CollectErrors needs at least one error (NonEmpty)")


def _enc_purpose_as_item(e: object, purpose: object) -> None:
    """``EncCBOR (ConwayPlutusPurpose AsItem era)``: ``[tag, item]`` (Conway/Scripts.hs:262-283).

    ``AsItem`` encodes its item (Alonzo/Scripts.hs:289). Spending (``TxIn`` as
    ``[txid, ix]``), minting (the policy id bytes) and withdrawing (the account
    address bytes) are written; the certificate, voter and proposal items need
    encoders that do not exist yet (held, text only, owner M7.8.10).
    """
    tag = int(purpose.tag)  # type: ignore[attr-defined]
    item = purpose.item  # type: ignore[attr-defined]
    e.encode_list_len(2)  # type: ignore[attr-defined]
    e.encode_word8(tag)  # type: ignore[attr-defined]
    if tag == 0:
        e.encode_list_len(2)  # type: ignore[attr-defined]
        e.encode_bytes(bytes(item.transaction_id))  # type: ignore[attr-defined]
        e.encode_word16(int(item.index))  # type: ignore[attr-defined]
    elif tag == 1:
        e.encode_bytes(bytes(item))  # type: ignore[attr-defined]
    elif tag == 3:
        from vibe.cardano.ledger.core.address import serialise_account_address

        e.encode_bytes(serialise_account_address(item))  # type: ignore[attr-defined]
    else:
        raise NotImplementedError(
            f"EncCBOR of a purpose with tag {tag}: held for M7.8.10 (TxCert/Voter/"
            "ProposalProcedure encoders)"
        )


def encode_collect_error(err: CollectError) -> bytes:
    """``EncCBOR (CollectError era)`` (Context.hs:412-416), for ``ApplyTxErr`` bytes on N2C.

    ``Sum`` with tags 0-3: ``[0, purpose]``, ``[1, script hash]``, ``[2, language]``
    (``encodeEnum``), ``[3, context error]``. Held (text only, owner M7.8.10): the
    ``BadTranslation`` payload (``encode_conway_context_error``) and the purposes of
    :func:`_enc_purpose_as_item` without an encoder; both raise ``NotImplementedError``.
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import serialize_encoding

    def enc(e: object) -> None:
        e.encode_list_len(2)  # type: ignore[attr-defined]
        if isinstance(err, NoRedeemer):
            e.encode_word(0)  # type: ignore[attr-defined]
            _enc_purpose_as_item(e, err.purpose)
        elif isinstance(err, NoWitness):
            e.encode_word(1)  # type: ignore[attr-defined]
            e.encode_bytes(bytes(err.script_hash))  # type: ignore[attr-defined]
        elif isinstance(err, NoCostModel):
            e.encode_word(2)  # type: ignore[attr-defined]
            e.encode_word(int(err.language))  # type: ignore[attr-defined]
        elif isinstance(err, BadTranslation):
            from vibe.cardano.ledger.eras.conway.tx_info import encode_conway_context_error

            e.encode_word(3)  # type: ignore[attr-defined]
            e.encode_pre_encoded(encode_conway_context_error(err.error))  # type: ignore[attr-defined,arg-type]
        else:
            raise TypeError(f"not a CollectError: {type(err).__name__}")

    return serialize_encoding(Version(9), enc)  # type: ignore[arg-type]


class PlutusEvaluator(Protocol):
    """What the UTXOS rule calls to run phase 2.

    Haskell has these as plain functions of ``Cardano.Ledger.Alonzo.Plutus.Evaluate``;
    the Protocol lets ledger tests substitute
    :class:`vibe.cardano.testing.fakes.plutus.FakePlutusEvaluator`. UTXOS
    calls them only on ``applyTx``/``applyBlock`` of new blocks, never on
    reapply (``when2Phase``, ``Alonzo/Rules/Utxos.hs``).
    """

    def collect_plutus_scripts_with_context(
        self,
        epoch_info: object,
        system_start: object,
        pparams: object,
        tx: object,
        utxo: object,
    ) -> tuple[PlutusWithContext, ...] | CollectErrors:
        """Pair every needed Plutus script with its redeemer, cost model and context.

        Haskell: ``collectPlutusScriptsWithContext epochInfo systemStart pp tx utxo``
        (Alonzo/Plutus/Evaluate.hs:83-119). ``epoch_info`` is HFC 3.4's
        ``EpochInfo``, ``system_start`` its ``SystemStart``, ``pparams`` ledger
        4.2's ``PParams``, ``tx`` serialization 1.11's ``ConwayTx`` and ``utxo``
        ledger 4.4's ``UTxO``.

        The result follows ``merge`` (:169-184) exactly, and its order reaches
        the ``CollectErrors`` bytes of ``ApplyTxErr``:

        * Both lists come out in **reverse** order of ``ltiScriptsUsed``
          (each step conses onto the accumulator).
        * Every ``NoRedeemer`` is collected.
        * ``NoCostModel`` and ``BadTranslation`` are only computed for a
          script whose redeemer was found while no failure has been seen
          yet; once the accumulator is a failure, later scripts with a
          redeemer are skipped without computing their errors.
        """
        ...

    def eval_plutus_scripts(self, pwcs: Sequence[PlutusWithContext]) -> ScriptResult:
        """Run the scripts in order; all must pass.

        Haskell: ``evalPlutusScripts`` (Alonzo/Plutus/Evaluate.hs:187-188).
        """
        ...
