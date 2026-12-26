"""The phase-2 seam: ``collectPlutusScriptsWithContext`` and ``evalPlutusScripts`` as UTXOS calls them.

Haskell: vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/Evaluate.hs
(``Evaluate.hs`` below): ``collectPlutusScriptsWithContext`` (:83-119, built by
``mkAlonzoStAnnTx`` into ``asatPlutusScriptsWithContext``, Alonzo.hs:127-170) and
``evalPlutusScripts`` (:187-188).

This is the one place where the ledger reaches the Plutus evaluator. :data:`PHASE2` is a
:class:`~vibe.cardano.ledger.core.plutus.evaluate.PlutusEvaluator`: Conway's
:class:`~vibe.cardano.ledger.eras.alonzo.plutus.collect.ConwayPlutusEvaluator` (module
M7.4.9b, over module M7.5.10's evaluator and the M7.5.9 translation). It takes the
ledger's :class:`~vibe.cardano.ledger.eras.conway.tx.ConwayTx` and the restricted
in-state :class:`~vibe.cardano.ledger.core.state.utxo.UTxO`.

A test may substitute :class:`vibe.cardano.testing.fakes.plutus.FakePlutusEvaluator` here;
such a test never counts as verified against Haskell for script evaluation. Nothing on the
live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Sequence

from vibe.cardano.ledger.core.plutus.evaluate import (
    CollectErrors,
    PlutusEvaluator,
    PlutusWithContext,
    ScriptResult,
)
from vibe.cardano.ledger.eras.alonzo.plutus.collect import ConwayPlutusEvaluator

__all__ = [
    "PHASE2",
    "collect_plutus_scripts_with_context",
    "eval_plutus_scripts",
]


PHASE2: PlutusEvaluator = ConwayPlutusEvaluator()
"""Conway's phase 2 (M7.4.9b). Tests may substitute a fake here (see the module doc)."""


def collect_plutus_scripts_with_context(
    epoch_info: object, system_start: object, pp: object, tx: object, utxo: object
) -> tuple[PlutusWithContext, ...] | CollectErrors:
    """``collectPlutusScriptsWithContext epochInfo systemStart pp tx utxo`` through :data:`PHASE2`."""
    return PHASE2.collect_plutus_scripts_with_context(epoch_info, system_start, pp, tx, utxo)


def eval_plutus_scripts(pwcs: Sequence[PlutusWithContext]) -> ScriptResult:
    """``evalPlutusScripts`` (Evaluate.hs:187-188) through :data:`PHASE2`."""
    return PHASE2.eval_plutus_scripts(pwcs)
