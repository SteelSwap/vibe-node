"""``FakePlutusEvaluator``: a golden verdict table behind the ``PlutusEvaluator`` Protocol.

Owner: m7.5.0-contracts-oracle-sidecar (rework plan §2.2). For consumer unit
tests only (ledger UTXOS 4.9a/4.9b, mempool, N2C): it lets them exercise the
phase-2 call path before the real evaluator (5.10) exists. **A test that uses
this fake never counts as verified against Haskell.**

The table is keyed by transaction id. Each entry is what the Haskell node
reported for that transaction, recorded from the 11.2.4 oracle or a golden:
either the ``CollectError`` list of ``collectPlutusScriptsWithContext``, or
one verdict per script. The fake never invents a verdict: a transaction or a
script missing from the table raises :class:`KeyError`.

Imports only contract modules.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from vibe.cardano.core_types import PlutusConstr
from vibe.cardano.ledger.core.plutus.cost_models import mk_cost_model_lazy
from vibe.cardano.ledger.core.plutus.evaluate import (
    CollectError,
    CollectErrors,
    PlutusWithContext,
    ScriptFailure,
    ScriptResult,
    script_fail,
    script_pass,
    script_results_concat,
)
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
from vibe.cardano.ledger.core.plutus.language import (
    Language,
    LegacyPlutusArgs2,
    Plutus,
    PlutusArgs,
    PlutusBinary,
    PlutusRunnable,
    PlutusV1Args,
    PlutusV2Args,
    PlutusV3Args,
)

__all__ = ["FakePlutusEvaluator", "GoldenScriptVerdict", "GoldenTxVerdict"]


@dataclass(frozen=True, slots=True)
class GoldenScriptVerdict:
    """One script's recorded outcome inside a transaction.

    ``failure_message`` is the ``scriptFailureMessage`` text Haskell produced
    when ``passes`` is ``False``.
    """

    script_hash: bytes
    language: Language
    ex_units: ExUnits
    passes: bool
    failure_message: str = ""


@dataclass(frozen=True, slots=True)
class GoldenTxVerdict:
    """A transaction's recorded phase-2 outcome: collect errors, or per-script verdicts."""

    scripts: tuple[GoldenScriptVerdict, ...] = ()
    collect_errors: tuple[CollectError, ...] = ()

    def __post_init__(self) -> None:
        if self.scripts and self.collect_errors:
            raise ValueError("a recorded tx has either collect errors or script verdicts")


_UNIT = PlutusConstr(0, [])


def _placeholder_args(lang: Language) -> PlutusArgs:
    if lang is Language.PlutusV1:
        return PlutusV1Args(LegacyPlutusArgs2(_UNIT, _UNIT))
    if lang is Language.PlutusV2:
        return PlutusV2Args(LegacyPlutusArgs2(_UNIT, _UNIT))
    return PlutusV3Args(_UNIT)


class FakePlutusEvaluator:
    """``PlutusEvaluator`` answering from a golden verdict table.

    ``tx_id`` extracts the table key from whatever transaction value the
    consumer passes (for example ``lambda tx: tx.tx_id`` once serialization
    1.11's ``ConwayTx`` exists). The ``PlutusWithContext`` values it returns
    carry the recorded script hash, language and budget; their arguments,
    script bytes and cost model are placeholders, so they are only good for
    feeding back into :meth:`eval_plutus_scripts`.
    """

    def __init__(
        self,
        table: Mapping[bytes, GoldenTxVerdict],
        *,
        tx_id: Callable[[object], bytes],
        protocol_version: int = 10,
    ) -> None:
        self._table = dict(table)
        self._tx_id = tx_id
        self._protocol_version = protocol_version
        self._by_script: dict[bytes, GoldenScriptVerdict] = {}
        for verdict in self._table.values():
            for s in verdict.scripts:
                known = self._by_script.setdefault(s.script_hash, s)
                if known != s:
                    raise ValueError(f"conflicting verdicts for script {s.script_hash.hex()}")

    def collect_plutus_scripts_with_context(
        self,
        epoch_info: object,
        system_start: object,
        pparams: object,
        tx: object,
        utxo: object,
    ) -> tuple[PlutusWithContext, ...] | CollectErrors:
        """Return the recorded collect errors, or one placeholder context per recorded script."""
        verdict = self._table[self._tx_id(tx)]
        if verdict.collect_errors:
            return CollectErrors(verdict.collect_errors)
        return tuple(self._pwc(s) for s in verdict.scripts)

    def eval_plutus_scripts(self, pwcs: Sequence[PlutusWithContext]) -> ScriptResult:
        """Replay the recorded verdict of each script, combined as ``evalPlutusScripts`` does.

        Each script gives ``scriptPass pwc`` or ``scriptFail (ScriptFailure msg pwc)``
        and the results are joined with ``(<>)``, so a ``Fails`` lists only the
        passing scripts in its first field (Evaluate.hs:157-178).
        """
        results = []
        for pwc in pwcs:
            v = self._by_script[pwc.script_hash]
            results.append(
                script_pass(pwc)
                if v.passes
                else script_fail(ScriptFailure(v.failure_message, pwc))
            )
        return script_results_concat(results)

    def _pwc(self, s: GoldenScriptVerdict) -> PlutusWithContext:
        plutus = Plutus(s.language, PlutusBinary(b""))
        return PlutusWithContext(
            protocol_version=self._protocol_version,
            script=PlutusRunnable(plutus, s.script_hash, decoded=None),
            args=_placeholder_args(s.language),
            ex_units=s.ex_units,
            cost_model=mk_cost_model_lazy(s.language, ()),
        )
