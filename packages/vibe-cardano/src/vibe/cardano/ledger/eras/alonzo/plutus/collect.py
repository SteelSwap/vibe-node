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
| :func:`get_conway_scripts_needed` | ``getConwayScriptsNeeded`` (Conway/UTxO.hs:62-105) with ``getSpendingScriptsNeeded``, ``getWithdrawingScriptsNeeded``, ``getMintingScriptsNeeded`` (Alonzo/UTxO.hs:364-411) and ``getScriptWitnessConwayTxCert`` (Conway/TxCert.hs:808-830) |
| :func:`get_babbage_scripts_provided` | ``getBabbageScriptsProvided`` / ``getReferenceScripts`` (Babbage/UTxO.hs:136-166) |
| :func:`resolve_needed_plutus_scripts_with_purpose` | ``resolveNeededPlutusScriptsWithPurpose`` (Alonzo/UTxO.hs:431-465) |
| :class:`ConwayPlutusEvaluator` | the two functions above behind the :class:`~vibe.cardano.ledger.core.plutus.evaluate.PlutusEvaluator` Protocol |

The inputs are those the translation (modules 5.9a/5.9b) reads: the facade's ``Tx`` and
a mapping from the facade's ``TxIn`` to ``TxOut``, ``pparams`` a
:class:`~vibe.cardano.ledger.eras.conway.pparams.ConwayPParams`.

Order matters for the ``ApplyTxErr`` bytes, never for the verdict: the needed scripts
are spending, withdrawing, certifying, minting, voting, proposing, each in its
collection's order; ``merge`` returns contexts and errors in **reverse** order of that
list, collects every ``NoRedeemer``, and after the first failure computes no
``NoCostModel`` or ``BadTranslation`` for later scripts. ``evalPlutusScripts`` runs
every script (``!res``) and concatenates the results.

Not ported: the ``StAnnTx`` cache of decoded scripts across the transactions of a block
(``asatPlutusRunnableCache``). It only spares a re-decode: the cache must be built at the
same protocol version and keeps the provided script's hash, so the result is the same.
This module is not wired into any live path; module M7.4.9b (UTXOS phase 2) does that.
M7.4.9a (S4a, not merged yet) ports the certifying and proposing scripts-needed helpers
over its own ``ConwayTx`` in ``ledger/eras/conway/utxo.py``; 4.9b keeps one copy and
bridges 4.9a's transaction and in-state UTxO to the facade types read here
(docs/development/milestones.md, wave K, M7.5.10).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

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
    Plutus,
    PlutusBinary,
    PlutusRunnable,
    decode_plutus_runnable,
    hash_plutus_script,
)
from vibe.cardano.ledger.eras.alonzo.plutus.context import PlutusPurpose, PurposeTag

__all__ = [
    "ConwayPlutusEvaluator",
    "TxInfoResult",
    "collect_plutus_scripts_with_context",
    "eval_plutus_scripts",
    "get_babbage_scripts_provided",
    "get_conway_scripts_needed",
    "get_script_witness_conway_tx_cert",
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


# --- getConwayScriptsNeeded (Conway/UTxO.hs:62-105) ---------------------------------


def _cred_script_hash(cred: object) -> bytes | None:
    """``credScriptHash``: the hash of a ``ScriptHashObj``, ``None`` for a key hash."""
    from vibe.cardano.ledger.core.credential import cred_script_hash

    h = cred_script_hash(cred)  # type: ignore[arg-type]
    return None if h is None else bytes(h)


def get_script_witness_conway_tx_cert(cert: object) -> bytes | None:
    """``getScriptWitnessConwayTxCert`` (Conway/TxCert.hs:808-830).

    A registration without a deposit needs no witness; pool certificates never have a
    script; the other delegation and governance certificates need their (cold)
    credential's script.
    """
    from vibe.cardano.ledger.eras.conway import tx_cert as tc

    if isinstance(cert, tc.ConwayRegCert):
        return None if cert.deposit is None else _cred_script_hash(cert.credential)
    if isinstance(cert, (tc.ConwayUnRegCert, tc.ConwayDelegCert, tc.ConwayRegDelegCert)):
        return _cred_script_hash(cert.credential)
    if isinstance(cert, (tc.RegPool, tc.RetirePool)):
        return None
    if isinstance(cert, (tc.ConwayAuthCommitteeHotKey, tc.ConwayResignCommitteeColdKey)):
        return _cred_script_hash(cert.cold_credential)
    if isinstance(cert, (tc.ConwayRegDRep, tc.ConwayUnRegDRep, tc.ConwayUpdateDRep)):
        return _cred_script_hash(cert.credential)
    raise TypeError(f"not a Conway certificate: {type(cert).__name__}")


def _voter_script_hash(voter: object) -> bytes | None:
    """``getVoterScriptHash`` (Conway/UTxO.hs:89-92)."""
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        CommitteeVoter,
        DRepVoter,
    )

    if isinstance(voter, (CommitteeVoter, DRepVoter)):
        return _cred_script_hash(voter.credential)
    return None


def _proposal_script_hash(proposal: object) -> bytes | None:
    """``getProposalScriptHash`` (Conway/UTxO.hs:101-105): the guardrails script, if any."""
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        ParameterChange,
        TreasuryWithdrawals,
    )

    ga = proposal.gov_action  # type: ignore[attr-defined]
    if isinstance(ga, (ParameterChange, TreasuryWithdrawals)):
        h = ga.guardrails_script_hash
        return None if h is None else bytes(h)
    return None


def _addr_script_hash(out: TxOut) -> bytes | None:
    """``getScriptHash (out ^. addrTxOutL)``: a Shelley address's payment script."""
    from vibe.cardano.ledger.core.address import ShelleyAddr
    from vibe.cardano.ledger.eras.alonzo.plutus.tx_info import addr_tx_out

    addr = addr_tx_out(out, _era())
    if isinstance(addr, ShelleyAddr):
        return _cred_script_hash(addr.payment)
    return None


def get_conway_scripts_needed(
    utxo: Mapping[TxIn, TxOut], tx: object
) -> list[tuple[PlutusPurpose, bytes]]:
    """``getConwayScriptsNeeded utxo txBody``: ``(PlutusPurpose AsIxItem, ScriptHash)`` pairs.

    Spending (ascending inputs whose output is at a script address), withdrawing
    (ascending account addresses with a script credential), certifying (the
    certificates in order), minting (ascending policy ids), voting (ascending voters
    with a script credential) and proposing (proposals with a guardrails script), in
    that order. The index is the item's position in its whole collection
    (``zipAsIxItem``), so it is the redeemer index.
    """
    from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
    from vibe.cardano.ledger.eras.conway.governance.procedures import voter_ord

    era = _era()
    body = tx.transaction_body  # type: ignore[attr-defined]
    out: list[tuple[PlutusPurpose, bytes]] = []

    def add(tag: PurposeTag, items: Sequence[object], f: Callable[[object], bytes | None]) -> None:
        for ix, item in enumerate(items):
            h = f(item)
            if h is not None:
                out.append((PlutusPurpose(tag, ix, item), h))

    def spending(txin: object) -> bytes | None:
        o = utxo.get(txin)  # type: ignore[call-overload]
        return None if o is None else _addr_script_hash(o)

    add(PurposeTag.SPENDING, alonzo.inputs_tx_body(body), spending)
    add(
        PurposeTag.REWARDING,
        [a for a, _ in alonzo.withdrawals_tx_body(body)],
        lambda a: _cred_script_hash(a.account_id.credential),  # type: ignore[attr-defined]
    )
    add(PurposeTag.CERTIFYING, alonzo.certs_tx_body(body, era), get_script_witness_conway_tx_cert)
    add(PurposeTag.MINTING, [pid for pid, _ in alonzo.mint_tx_body(body)], bytes)
    vp = alonzo.voting_procedures_tx_body(body, era)
    voters = sorted(vp.procedures, key=voter_ord) if vp is not None else []  # type: ignore[attr-defined]
    add(PurposeTag.VOTING, voters, _voter_script_hash)
    add(PurposeTag.PROPOSING, alonzo.proposal_procedures_tx_body(body, era), _proposal_script_hash)
    return out


# --- getBabbageScriptsProvided (Babbage/UTxO.hs:136-166) ----------------------------


def _wits_plutus_scripts(tx: object) -> dict[bytes, Plutus]:
    """The Plutus scripts of ``tx ^. witsTxL . scriptTxWitsL``, keyed by their hash."""
    from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo

    era = _era()
    raw, spans = alonzo._wits_spans(tx, era)
    out: dict[bytes, Plutus] = {}
    for key, lang in _WITS_PLUTUS_KEYS.items():
        off = spans.get(key)
        if off is None:
            continue
        for binary in alonzo._seq_at(raw, off, alonzo._version(era), lambda d: d.decode_bytes()):
            p = Plutus(lang, PlutusBinary(bytes(binary)))
            out[hash_plutus_script(p)] = p
    return out


def _reference_plutus_script(out: TxOut) -> Plutus | None:
    """``txOut ^. referenceScriptTxOutL`` when it is a Plutus script (``toPlutusScript``)."""
    if out.script is None:
        return None
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.ledger.core.tx_out import tx_out_field_spans
    from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
    from vibe.cardano.ledger.eras.alonzo.scripts import PlutusScript, dec_alonzo_script

    era = _era()
    raw = alonzo._raw(out)
    version = alonzo._version(era)
    d = VersionedDecoder(raw, version, offset=tx_out_field_spans(raw)[3][0])
    d.decode_tag()
    script = dec_alonzo_script(VersionedDecoder(d.decode_bytes(), version), era.name)
    return script.plutus if isinstance(script, PlutusScript) else None


def get_babbage_scripts_provided(utxo: Mapping[TxIn, TxOut], tx: object) -> dict[bytes, Plutus]:
    """The Plutus scripts of ``getBabbageScriptsProvided utxo tx``, keyed by hash.

    ``getReferenceScripts utxo (referenceInputs ∪ inputs) `Map.union` scriptTxWits``:
    the reference scripts of the outputs the spending and reference inputs point at,
    and the witness scripts. Native scripts are left out: ``resolveNeeded...`` keeps
    only Plutus ones (``toPlutusScript``). A script hash fixes the language and the
    bytes, so the union's bias does not matter.
    """
    from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo

    body = tx.transaction_body  # type: ignore[attr-defined]
    ins = set(alonzo.reference_inputs_tx_body(body)) | set(alonzo.inputs_tx_body(body))
    out: dict[bytes, Plutus] = {}
    for txin in ins:
        o = utxo.get(txin)
        if o is None:
            continue
        p = _reference_plutus_script(o)
        if p is not None:
            out[hash_plutus_script(p)] = p
    for h, p in _wits_plutus_scripts(tx).items():
        out.setdefault(h, p)
    return out


def resolve_needed_plutus_scripts_with_purpose(
    pv_major: int,
    provided: Mapping[bytes, Plutus],
    needed: Sequence[tuple[PlutusPurpose, bytes]],
) -> list[tuple[PlutusPurpose, PlutusRunnable]]:
    """``resolveNeededPlutusScriptsWithPurpose`` (Alonzo/UTxO.hs:431-465), without the cache.

    Each needed script that is provided as a Plutus script, in order, decoded at the
    protocol version (``mkSupportedPlutusRunnable``, Conway/TxInfo.hs:172-175: V1-V3;
    the decode never raises, a bad script keeps its ``ScriptDecodeError``). A needed
    hash that is not provided, or is a native script, is skipped (UTXOW reports it).
    """
    out: list[tuple[PlutusPurpose, PlutusRunnable]] = []
    for purpose, h in needed:
        p = provided.get(h)
        if p is not None:
            out.append((purpose, decode_plutus_runnable(pv_major, p)))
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
    tx: object,
    utxo: Mapping[TxIn, TxOut],
) -> tuple[PlutusWithContext, ...] | CollectErrors:
    """``collectPlutusScriptsWithContext epochInfo systemStart pp tx utxo`` for Conway.

    Haskell: Alonzo/Plutus/Evaluate.hs:83-119. ``ltiScriptsUsed`` is
    ``resolveNeededPlutusScriptsWithPurpose protVer (getScriptsProvided utxo tx)
    (getScriptsNeeded utxo txBody)``; the cost models and the protocol version are the
    pparams' (``ppCostModelsL``, ``ppProtocolVersionL``).
    """
    from vibe.cardano.ledger.eras.conway.tx_info import LedgerTxInfo

    prot_ver = pparams.cpp_protocol_version  # type: ignore[attr-defined]
    used = resolve_needed_plutus_scripts_with_purpose(
        int(prot_ver.major),
        get_babbage_scripts_provided(utxo, tx),
        get_conway_scripts_needed(utxo, tx),
    )
    lti = LedgerTxInfo(
        prot_ver=prot_ver,
        epoch_info=epoch_info,
        system_start=system_start,
        utxo=utxo,
        tx=tx,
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

    Module M7.4.9b installs it in the UTXOS seam; nothing here wires it.
    """

    def collect_plutus_scripts_with_context(
        self,
        epoch_info: object,
        system_start: object,
        pparams: object,
        tx: object,
        utxo: object,
    ) -> tuple[PlutusWithContext, ...] | CollectErrors:
        """See :func:`collect_plutus_scripts_with_context`."""
        return collect_plutus_scripts_with_context(
            epoch_info,
            system_start,
            pparams,
            tx,
            utxo,  # type: ignore[arg-type]
        )

    def eval_plutus_scripts(self, pwcs: Sequence[PlutusWithContext]) -> ScriptResult:
        """See :func:`eval_plutus_scripts`."""
        return eval_plutus_scripts(pwcs)
