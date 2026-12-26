"""The phase-2 seam: ``collectPlutusScriptsWithContext`` and ``evalPlutusScripts`` as UTXOS calls them.

Haskell: vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/Evaluate.hs
(``Evaluate.hs`` below): ``collectPlutusScriptsWithContext`` (:83-119, built by
``mkAlonzoStAnnTx`` into ``asatPlutusScriptsWithContext``, Alonzo.hs:127-170) and
``evalPlutusScripts`` (:187-188).

This is the one place where the ledger reaches the Plutus evaluator. :data:`PHASE2` is a
:class:`~vibe.cardano.ledger.core.plutus.evaluate.PlutusEvaluator`; module 4.9a installs
:class:`PendingPlutusEvaluator`, and module 4.9b (``m7.4.9b-utxos-phase2``) replaces it
with module 5.10's evaluator. Until then:

* a transaction that provides no Plutus script resolves no Plutus script, whatever it
  needs (``resolveNeededPlutusScriptsWithPurpose`` keeps only needed scripts that are
  provided *and* Plutus, Alonzo/UTxO.hs:431-460), so ``scriptsWithContextFromLedgerTxInfo``
  ``merge``s an empty list into ``Right []`` (:142-147) and ``evalPlutusScripts [] =
  mempty = Passes []`` (:190-191). The pending evaluator returns exactly these;
* a transaction that provides one raises ``NotImplementedError("m7.4.9b")``.

"Provides" is ``getScriptsProvided utxo tx`` (``getBabbageScriptsProvided``,
Babbage/UTxO.hs:136-147: the witness scripts and the reference scripts of the spending
and reference inputs' outputs). The witness set's
Plutus V1, V2 and V3 scripts are read directly; an input whose output carries a
reference script (in-state MemPack tag 5) provides a Plutus script exactly when that
script is a ``PlutusScript`` (``CompactTxOut.reference_script``, ``MemPack
(AlonzoScript era)`` tag 1, Alonzo/Scripts.hs:518-532). A native reference script is a
``TimelockScript`` and never enters ``plutusScriptsProvided``
(``resolveNeededPlutusScriptsWithPurpose``, Alonzo/UTxO.hs:431-460), so it neither
raises nor changes the cache (m7.4.21's corpus: ``ref_script_small``,
``ref_scripts_under_limit``, ``ref_fee_exact``, ``ref_fee_minus_one``).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from vibe.cardano.ledger.core.plutus.evaluate import (
    CollectErrors,
    Passes,
    PlutusEvaluator,
    PlutusWithContext,
    ScriptResult,
)
from vibe.cardano.ledger.core.tx_out import PlutusScript

__all__ = [
    "PHASE2",
    "PendingPlutusEvaluator",
    "collect_plutus_scripts_with_context",
    "eval_plutus_scripts",
    "provides_plutus_scripts",
]

_OWNER = "m7.4.9b"
_REF_SCRIPT_TAG = 5  # TxOutCompactRefScript (Babbage/TxOut.hs:163-218)


def provides_plutus_scripts(tx: Any, utxo: Any) -> bool:
    """Whether ``getScriptsProvided utxo tx`` may hold a Plutus script (see the module doc).

    ``tx`` is a :class:`~vibe.cardano.ledger.eras.conway.tx.ConwayTx`; ``utxo`` the
    restricted :class:`~vibe.cardano.ledger.core.state.utxo.UTxO`. Reference scripts come
    from ``inputs ∪ referenceInputs`` only, never collateral (``getBabbageScriptsProvided``).
    """
    wits = tx.wits
    if wits.plutus_v1_script or wits.plutus_v2_script or wits.plutus_v3_script:
        return True
    raw = tx.body.raw
    outs = utxo.un_utxo
    for txin in (*raw.spend_inputs, *raw.reference_inputs):
        out = outs.get(txin)
        if out is not None and out.tag == _REF_SCRIPT_TAG:
            if isinstance(out.reference_script(), PlutusScript):
                return True
    return False


class PendingPlutusEvaluator:
    """The evaluator before module 4.9b: exact for transactions without Plutus scripts.

    Implements :class:`~vibe.cardano.ledger.core.plutus.evaluate.PlutusEvaluator`.
    """

    def collect_plutus_scripts_with_context(
        self,
        epoch_info: object,
        system_start: object,
        pparams: object,
        tx: object,
        utxo: object,
    ) -> tuple[PlutusWithContext, ...] | CollectErrors:
        """``Right []`` when no Plutus script is provided, else ``NotImplementedError``."""
        if provides_plutus_scripts(tx, utxo):
            raise NotImplementedError(_OWNER)
        return ()

    def eval_plutus_scripts(self, pwcs: Sequence[PlutusWithContext]) -> ScriptResult:
        """``evalPlutusScripts [] = Passes []``; any script raises ``NotImplementedError``."""
        if pwcs:
            raise NotImplementedError(_OWNER)
        return Passes()


PHASE2: PlutusEvaluator = PendingPlutusEvaluator()
"""The seam module 4.9b fills (``m7.4.9b-utxos-phase2``). Tests substitute
:class:`vibe.cardano.testing.fakes.plutus.FakePlutusEvaluator` here; such a test never
counts as verified against Haskell for script evaluation."""


def collect_plutus_scripts_with_context(
    epoch_info: object, system_start: object, pp: object, tx: object, utxo: object
) -> tuple[PlutusWithContext, ...] | CollectErrors:
    """``collectPlutusScriptsWithContext epochInfo systemStart pp tx utxo`` through :data:`PHASE2`."""
    return PHASE2.collect_plutus_scripts_with_context(epoch_info, system_start, pp, tx, utxo)


def eval_plutus_scripts(pwcs: Sequence[PlutusWithContext]) -> ScriptResult:
    """``evalPlutusScripts`` (Evaluate.hs:187-188) through :data:`PHASE2`."""
    return PHASE2.eval_plutus_scripts(pwcs)
