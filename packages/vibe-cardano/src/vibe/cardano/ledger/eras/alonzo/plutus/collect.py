"""Phase 2 for Conway: collect the scripts with their contexts, then evaluate them.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), the era-level half of
phase-2 validation, instantiated for Conway (Alonzo and Babbage are module 5.11):

| Python | Haskell |
|---|---|
| :func:`collect_plutus_scripts_with_context` | ``collectPlutusScriptsWithContext`` (Alonzo/Plutus/Evaluate.hs:83-119), as ``mkAlonzoStAnnTx`` builds ``asatPlutusScriptsWithContext`` for Conway (Alonzo.hs:127-170, ``mkStAnnTx = mkAlonzoStAnnTx``, Conway.hs:53) and ``plutusScriptsWithContextAlonzoStAnnTx`` returns it (Alonzo/UTxO.hs:195-204) |
| :func:`scripts_with_context_from_ledger_tx_info` | ``scriptsWithContextFromLedgerTxInfo`` / ``...WithResult`` and its ``merge`` (Evaluate.hs:121-184) |
| :func:`mk_plutus_with_context` | ``mkPlutusWithContext`` (Alonzo/Plutus/TxInfo.hs:104-136) |
| :class:`TxInfoResult` | ``ConwayTxInfoResult`` with ``mkTxInfoResult`` / ``lookupTxInfoResult`` (Conway/TxInfo.hs:160-186): one lazily built ``TxInfo`` per language |
| :func:`eval_plutus_scripts` | ``evalPlutusScripts`` / ``evalPlutusScriptsWithLogs`` (Evaluate.hs:187-206) |
| :func:`get_scripts_needed` | ``getScriptsNeeded`` = ``getConwayScriptsNeeded`` (Conway/UTxO.hs:62-105), over :func:`vibe.cardano.ledger.eras.conway.utxo.get_conway_scripts_needed` |
| :func:`get_scripts_provided` | ``getScriptsProvided`` = ``getBabbageScriptsProvided`` (Babbage/UTxO.hs:136-148), over :func:`vibe.cardano.ledger.eras.babbage.utxo.get_babbage_scripts_provided` |
| :func:`resolve_needed_plutus_scripts_with_purpose` | ``resolveNeededPlutusScriptsWithPurpose`` (Alonzo/UTxO.hs:431-465) |
| :class:`ConwayPlutusEvaluator` | the two functions above behind the :class:`~vibe.cardano.ledger.core.plutus.evaluate.PlutusEvaluator` Protocol |

The inputs are the ledger's own, as UTXOS holds them (M7.4.9b): the
:class:`~vibe.cardano.ledger.eras.conway.tx.ConwayTx` and the restricted in-state
:class:`~vibe.cardano.ledger.core.state.utxo.UTxO` (compact outputs), ``pparams`` a
:class:`~vibe.cardano.ledger.eras.conway.pparams.ConwayPParams`. The scripts needed and
provided have one copy, the UTXOW one (``conway/utxo.py``, ``babbage/utxo.py``). The
translation (modules 5.9a/5.9b) reads the facade's types, so ``LedgerTxInfo`` holds the
transaction's facade ``Tx`` (``ConwayTx.tx``) and a :class:`FacadeUTxO`, which writes each
compact output with Haskell's ``EncCBOR (BabbageTxOut era)`` and decodes it on first use.

Order matters for the ``ApplyTxErr`` bytes, never for the verdict: the needed scripts
are spending, withdrawing, certifying, minting, voting, proposing, each in its
collection's order; ``merge`` returns contexts and errors in **reverse** order of that
list, collects every ``NoRedeemer``, and after the first failure computes no
``NoCostModel`` or ``BadTranslation`` for later scripts. ``evalPlutusScripts`` runs
every script (``!res``) and concatenates the results.

Not ported: the ``StAnnTx`` cache of decoded scripts across the transactions of a block
(``asatPlutusRunnableCache``). It only spares a re-decode: the cache must be built at the
same protocol version and keeps the provided script's hash, so the result is the same.
Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from vibe.cardano.core_types import PlutusData, TxIn, TxOut
from vibe.cardano.ledger.core.plutus.cost_models import (
    CostModel,
    get_cost_model_evaluation_context,
)
from vibe.cardano.ledger.core.plutus.evaluate import (
    BadTranslation,
    CollectError,
    CollectErrors,
    NoCostModel,
    NoRedeemer,
    PlutusWithContext,
    ScriptResult,
    run_plutus_script,
    script_results_concat,
)
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
from vibe.cardano.ledger.core.plutus.language import (
    Language,
    PlutusRunnable,
    decode_plutus_runnable,
)
from vibe.cardano.ledger.eras.alonzo.plutus.context import PlutusPurpose, PurposeTag

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.conway.scripts import ConwayPurposeAsIxItem
    from vibe.cardano.ledger.eras.conway.tx import ConwayTx

__all__ = [
    "ConwayPlutusEvaluator",
    "TxInfoResult",
    "collect_plutus_scripts_with_context",
    "FacadeUTxO",
    "eval_plutus_scripts",
    "get_scripts_needed",
    "get_scripts_provided",
    "mk_plutus_with_context",
    "resolve_needed_plutus_scripts_with_purpose",
    "scripts_with_context_from_ledger_tx_info",
]

#: The witness-set keys of the Plutus scripts (``atwrScriptTxWits``: 3 V1, 6 V2, 7 V3;
#: Alonzo/TxWits.hs:619-721).
_WITS_PLUTUS_KEYS = {3: Language.PlutusV1, 6: Language.PlutusV2, 7: Language.PlutusV3}


def _era():  # noqa: ANN202
    from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import CONWAY_ERA

    return CONWAY_ERA


# --- the bridge: the ledger's own types to the translation's ------------------------


class FacadeUTxO(Mapping[TxIn, TxOut]):
    """The restricted UTxO as the translation reads it: each in-state output as a decoded ``TxOut``.

    Haskell's ``ltiUTxO`` is the ledger's ``UTxO era`` itself, whose outputs are the
    compact ``BabbageTxOut`` constructors; the translation views them through the
    ``TxOut`` lenses (``viewCompactTxOut``, ``fromCompact``). The translation here reads
    the facade's ``TxOut`` (the pycardano fork's), so each compact output is written as
    Haskell writes it (:func:`~vibe.cardano.ledger.core.tx_out.enc_compact_tx_out`,
    ``EncCBOR (BabbageTxOut era)``) and decoded at Conway's ``eraProtVerLow``, when the
    translation first asks for it. Every field the translation reads (address, value,
    datum, reference script) survives the trip unchanged; nothing hashes the output's
    bytes.
    """

    __slots__ = ("_memo", "_outs")

    def __init__(self, utxo: UTxO) -> None:
        self._outs = utxo.un_utxo
        self._memo: dict[TxIn, TxOut] = {}

    def __getitem__(self, txin: TxIn) -> TxOut:
        out = self._memo.get(txin)
        if out is None:
            from vibe.cardano.ledger.core.tx_out import enc_compact_tx_out
            from vibe.cardano.ledger.eras.conway.tx_out import decode_tx_out_bytes

            out = decode_tx_out_bytes(enc_compact_tx_out(self._outs[txin]), 9)
            self._memo[txin] = out
        return out

    def __iter__(self) -> Iterator[TxIn]:
        return iter(self._outs)

    def __len__(self) -> int:
        return len(self._outs)


def _plutus_purpose(purpose: ConwayPurposeAsIxItem) -> PlutusPurpose:
    """``ConwayPlutusPurpose AsIxItem`` as the translation's :class:`PlutusPurpose` (same tags)."""
    return PlutusPurpose(
        PurposeTag(int(purpose.tag)), purpose.as_ix_item.as_index, purpose.as_ix_item.as_item
    )


def get_scripts_needed(utxo: UTxO, tx: ConwayTx) -> list[tuple[PlutusPurpose, bytes]]:
    """``getScriptsNeeded utxo (tx ^. bodyTxL)``: Conway's ``getConwayScriptsNeeded`` (Conway/UTxO.hs:62-105).

    The one copy is :func:`vibe.cardano.ledger.eras.conway.utxo.get_conway_scripts_needed`
    (M7.4.7/M7.4.8, over the body and the in-state UTxO): spending, withdrawing,
    certifying, minting, voting, then proposing, each item indexed by its position in
    its whole collection (``zipAsIxItem``). Here its purposes are relabelled for the
    translation.
    """
    from vibe.cardano.ledger.eras.conway.utxo import get_conway_scripts_needed

    return [
        (_plutus_purpose(p), bytes(h)) for p, h in get_conway_scripts_needed(utxo, tx.body.raw)
    ]


def get_scripts_provided(utxo: UTxO, tx: ConwayTx) -> dict[bytes, object]:
    """``getScriptsProvided utxo tx``: ``getBabbageScriptsProvided`` (Babbage/UTxO.hs:136-148).

    The one copy is :func:`vibe.cardano.ledger.eras.babbage.utxo.get_babbage_scripts_provided`
    (M7.4.8): the reference scripts of the spending and reference inputs' outputs, then the
    witness scripts, keyed by hash.
    """
    from vibe.cardano.ledger.eras.babbage.utxo import get_babbage_scripts_provided
    from vibe.cardano.ledger.eras.conway.rules.utxow import tx_wits_fields

    body = tx.body.raw
    provided = get_babbage_scripts_provided(
        utxo, body.spend_inputs, body.reference_inputs, tx_wits_fields(tx).script_tx_wits
    )
    return {bytes(h): s for h, s in provided.items()}


def resolve_needed_plutus_scripts_with_purpose(
    pv_major: int,
    provided: Mapping[bytes, object],
    needed: Sequence[tuple[PlutusPurpose, bytes]],
) -> list[tuple[PlutusPurpose, PlutusRunnable]]:
    """``resolveNeededPlutusScriptsWithPurpose`` (Alonzo/UTxO.hs:431-465), without the cache.

    Each needed script that is provided as a Plutus script (``toPlutusScript``), in
    order, decoded at the protocol version (``mkSupportedPlutusRunnable``,
    Conway/TxInfo.hs:172-175: V1-V3; the decode never raises, a bad script keeps its
    ``ScriptDecodeError``). A needed hash that is not provided, or is a native script,
    is skipped (UTXOW reports it). ``provided`` maps a hash to the era's
    :data:`~vibe.cardano.ledger.eras.alonzo.scripts.AlonzoScript`.
    """
    from vibe.cardano.ledger.eras.alonzo.scripts import PlutusScript

    out: list[tuple[PlutusPurpose, PlutusRunnable]] = []
    for purpose, h in needed:
        script = provided.get(h)
        if isinstance(script, PlutusScript):
            out.append((purpose, decode_plutus_runnable(pv_major, script.plutus)))
    return out


# --- TxInfoResult (Conway/TxInfo.hs:160-186) ----------------------------------------


@dataclass
class TxInfoResult:
    """``ConwayTxInfoResult``: the ``TxInfo`` of each language, built once, when first asked.

    The fields "must be kept lazy" in Haskell: a language no script uses is never
    translated, so its ``ContextError`` cannot fail the transaction.
    """

    lti: object
    _memo: dict[int, object] = field(default_factory=dict)

    def lookup(self, lang: Language) -> object:
        """``unPlutusTxInfoResult (lookupTxInfoResult slang r)``: a ``TxInfo`` or a ``ContextError``."""
        from vibe.cardano.ledger.eras.conway.tx_info import to_plutus_tx_info

        key = int(lang)
        if key not in self._memo:
            self._memo[key] = to_plutus_tx_info(lang, self.lti)  # type: ignore[arg-type]
        return self._memo[key]


def _is_context_error(x: object) -> bool:
    from vibe.cardano.ledger.eras.conway.tx_info import CONWAY_CONTEXT_ERROR_TAGS

    return type(x) in CONWAY_CONTEXT_ERROR_TAGS


def _show_language_cost_model_error(err: Exception) -> str:
    """``show (LanguageCostModelContextError err)`` (CostModels.hs:134-137); text only."""
    shown = err.show(11) if hasattr(err, "show") else f"({err})"  # type: ignore[attr-defined]
    return f"LanguageCostModelContextError {shown}"


def mk_plutus_with_context(
    script: PlutusRunnable,
    purpose: PlutusPurpose,
    lti: object,
    tx_info_result: TxInfoResult,
    redeemer: PlutusData,
    ex_units: ExUnits,
    cost_model: CostModel,
) -> PlutusWithContext | object:
    """``mkPlutusWithContext`` (Alonzo/Plutus/TxInfo.hs:104-136): the context, or a ``ContextError``.

    In order: the language's ``TxInfo`` (memoized), ``toPlutusArgs`` (the purpose, the
    spending datum, the ``ScriptContext``), then ``toLanguageCostModel`` (a cost model
    whose evaluation context did not build is ``ImpossibleContextError (show err)``,
    injected into the era's error).
    """
    from vibe.cardano.core_types import CostModelApplyError
    from vibe.cardano.ledger.eras.alonzo.plutus.tx_info import ImpossibleContextError
    from vibe.cardano.ledger.eras.conway.tx_info import to_plutus_args

    lang = script.plutus.language
    tx_info = tx_info_result.lookup(lang)
    if _is_context_error(tx_info):
        return tx_info
    args = to_plutus_args(lang, lti, tx_info, purpose, redeemer)  # type: ignore[arg-type]
    if _is_context_error(args):
        return args
    try:
        get_cost_model_evaluation_context(cost_model)
    except CostModelApplyError as e:
        return _era().inject_alonzo(ImpossibleContextError(_show_language_cost_model_error(e)))
    return PlutusWithContext(
        protocol_version=int(lti.prot_ver.major),  # type: ignore[attr-defined]
        script=script,
        args=args,  # type: ignore[arg-type]
        ex_units=ex_units,
        cost_model=cost_model,
    )


def scripts_with_context_from_ledger_tx_info(
    lti: object, cost_models: object
) -> tuple[PlutusWithContext, ...] | CollectErrors:
    """``scriptsWithContextFromLedgerTxInfo lti costModels`` (Evaluate.hs:121-184).

    ``merge apply (map getScriptWithRedeemer ltiScriptsUsed) (Right [])``, step by step:

    * a script without a redeemer (keyed by the purpose's ``AsIx``) is
      ``Left (NoRedeemer (AsItem purpose))``, always collected: it starts the error
      list or is consed onto it;
    * a script with a redeemer, while no error has been seen, is ``apply``'d:
      ``NoCostModel lang`` without a valid cost model for its language, else
      ``mkPlutusWithContext`` (``BadTranslation`` on a ``ContextError``); a failure
      replaces the contexts collected so far;
    * a script with a redeemer after an error is skipped, nothing computed.

    Every step conses onto the accumulator, so both lists come out in reverse order.
    """
    from vibe.cardano.ledger.eras.alonzo.plutus.tx_info import rdmrs_tx_wits

    redeemers = {
        (int(p.tag), int(p.index)): v  # type: ignore[arg-type]
        for p, v in rdmrs_tx_wits(lti.tx, _era())  # type: ignore[attr-defined]
    }
    valid = cost_models.valid  # type: ignore[attr-defined]
    tx_info_result = TxInfoResult(lti)
    acc_ok: list[PlutusWithContext] = []
    acc_err: list[CollectError] | None = None
    for purpose, runnable in lti.scripts_used:  # type: ignore[attr-defined]
        found = redeemers.get((int(purpose.tag), int(purpose.index)))
        if found is None:
            err: CollectError = NoRedeemer(purpose.to_as_item())
            acc_err = [err] if acc_err is None else [err, *acc_err]
            continue
        if acc_err is not None:
            continue
        data, (mem, steps) = found
        lang = runnable.plutus.language
        cm = valid.get(lang)
        if cm is None:
            acc_err = [NoCostModel(lang)]
            continue
        pwc = mk_plutus_with_context(
            runnable, purpose, lti, tx_info_result, data, ExUnits(mem, steps), cm
        )
        if not isinstance(pwc, PlutusWithContext):
            acc_err = [BadTranslation(pwc)]
            continue
        acc_ok.insert(0, pwc)
    if acc_err is not None:
        return CollectErrors(tuple(acc_err))
    return tuple(acc_ok)


def collect_plutus_scripts_with_context(
    epoch_info: object,
    system_start: object,
    pparams: object,
    tx: ConwayTx,
    utxo: UTxO,
) -> tuple[PlutusWithContext, ...] | CollectErrors:
    """``collectPlutusScriptsWithContext epochInfo systemStart pp tx utxo`` for Conway.

    Haskell: Alonzo/Plutus/Evaluate.hs:83-119. ``ltiScriptsUsed`` is
    ``resolveNeededPlutusScriptsWithPurpose protVer (getScriptsProvided utxo tx)
    (getScriptsNeeded utxo txBody)``; the cost models and the protocol version are the
    pparams' (``ppCostModelsL``, ``ppProtocolVersionL``). ``tx`` is the ledger's
    :class:`~vibe.cardano.ledger.eras.conway.tx.ConwayTx` and ``utxo`` the restricted
    in-state :class:`~vibe.cardano.ledger.core.state.utxo.UTxO`, as UTXOS has them;
    ``LedgerTxInfo`` holds the facade's views of both (``tx.tx`` and a
    :class:`FacadeUTxO`).
    """
    from vibe.cardano.ledger.eras.conway.tx_info import LedgerTxInfo

    prot_ver = pparams.cpp_protocol_version  # type: ignore[attr-defined]
    used = resolve_needed_plutus_scripts_with_purpose(
        int(prot_ver.major),
        get_scripts_provided(utxo, tx),
        get_scripts_needed(utxo, tx),
    )
    lti = LedgerTxInfo(
        prot_ver=prot_ver,
        epoch_info=epoch_info,
        system_start=system_start,
        utxo=FacadeUTxO(utxo),
        tx=tx.tx,
        scripts_used=tuple(used),
    )
    return scripts_with_context_from_ledger_tx_info(lti, pparams.cpp_cost_models)  # type: ignore[attr-defined]


def eval_plutus_scripts(pwcs: Sequence[PlutusWithContext]) -> ScriptResult:
    """``evalPlutusScripts`` (Evaluate.hs:187-206): run every script, in order, and ``mconcat``.

    No script is skipped after a failure (each ``runPlutusScriptWithLogs`` is forced),
    so the result lists every failure, in order.
    """
    return script_results_concat([run_plutus_script(p) for p in pwcs])


class ConwayPlutusEvaluator:
    """The real :class:`~vibe.cardano.ledger.core.plutus.evaluate.PlutusEvaluator` for Conway.

    The UTXOS seam's :data:`~vibe.cardano.ledger.eras.alonzo.plutus.evaluate.PHASE2`
    (M7.4.9b). Its ``tx`` is a :class:`~vibe.cardano.ledger.eras.conway.tx.ConwayTx` and
    its ``utxo`` the in-state :class:`~vibe.cardano.ledger.core.state.utxo.UTxO`.
    """

    def collect_plutus_scripts_with_context(
        self,
        epoch_info: object,
        system_start: object,
        pparams: object,
        tx: object,
        utxo: object,
    ) -> tuple[PlutusWithContext, ...] | CollectErrors:
        """See :func:`collect_plutus_scripts_with_context`.

        ``system_start`` is what LEDGERS (``sysStart <- liftSTS $ asks systemStart``,
        Shelley/Rules/Ledgers.hs:211) and the mempool read from ``Globals``: a
        ``SystemStart`` in Haskell (``systemStart :: !SystemStart``, BaseTypes.hs:793,
        ``newtype SystemStart = SystemStart {getSystemStart :: UTCTime}``,
        cardano-slotting Time.hs:61), the bare aware ``datetime`` in vibe's
        :class:`~vibe.cardano.ledger.core.base_types.Globals`. It is wrapped here as
        the TxInfo's slot-to-POSIX translation takes it
        (:func:`~vibe.cardano.ledger.core.plutus.tx_info.system_start_posix_seconds`);
        without it every Plutus transaction with a validity interval raised
        ``AttributeError`` (found by the m7.4.25 transaction chain).
        """
        from datetime import datetime

        from vibe.cardano.consensus.blockchain_time import SystemStart

        if isinstance(system_start, datetime):
            system_start = SystemStart(system_start)
        return collect_plutus_scripts_with_context(
            epoch_info,
            system_start,
            pparams,
            tx,  # type: ignore[arg-type]
            utxo,  # type: ignore[arg-type]
        )

    def eval_plutus_scripts(self, pwcs: Sequence[PlutusWithContext]) -> ScriptResult:
        """See :func:`eval_plutus_scripts`."""
        return eval_plutus_scripts(pwcs)
