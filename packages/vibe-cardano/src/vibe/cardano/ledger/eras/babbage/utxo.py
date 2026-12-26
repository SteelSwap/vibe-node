"""Babbage-family ``EraUTxO`` helpers that UTXOW reads: reference scripts and supplemental datums.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/UTxO.hs (``UTxO.hs``
below), which Conway uses unchanged (``getScriptsProvided = getBabbageScriptsProvided``,
``getSupplementalDataHashes = getBabbageSupplementalDataHashes``,
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/UTxO.hs:124-137):

* :func:`get_reference_scripts`: ``getReferenceScripts`` (UTxO.hs:150-155) over
  ``getReferenceScriptsNonDistinct`` (UTxO.hs:157-166);
* :func:`get_babbage_scripts_provided`: ``getBabbageScriptsProvided`` (UTxO.hs:136-148):
  the reference scripts of the spending and reference inputs, then the witness scripts
  (``Map.union`` is left-biased; a reference script and a witness script with one hash
  are the same bytes);
* :func:`get_babbage_supplemental_data_hashes`: ``getBabbageSupplementalDataHashes``
  (UTxO.hs:74-84): the datum hashes of the new outputs (collateral return included,
  ``allSizedOutputsTxBodyF``) and of the reference inputs' outputs.

A reference script in the ledger state is the compact output's (a native script's
original bytes, a Plutus script's language and flat bytes,
:meth:`vibe.cardano.ledger.core.tx_out.CompactTxOut.reference_script`); it is rebuilt as
the era's :data:`vibe.cardano.ledger.eras.alonzo.scripts.AlonzoScript` here. Nothing on
the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from vibe.cardano.binary.decoding import Version, decode_full_decoder
from vibe.cardano.ledger.core.plutus.language import Language, Plutus, PlutusBinary
from vibe.cardano.ledger.core.tx_out import CompactTxOut, NativeScript, tx_out_from_wire
from vibe.cardano.ledger.core.tx_out import PlutusScript as CompactPlutusScript
from vibe.cardano.ledger.eras.allegra.scripts import dec_timelock
from vibe.cardano.ledger.eras.alonzo.scripts import (
    AlonzoScript,
    PlutusScript,
    TimelockScript,
    hash_script,
)

if TYPE_CHECKING:
    from vibe.cardano.core_types import DataHash, ScriptHash, TxIn, TxOut
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.alonzo.utxo import ScriptsProvided

__all__ = [
    "compact_script",
    "get_babbage_scripts_provided",
    "get_babbage_supplemental_data_hashes",
    "get_reference_scripts",
]

#: Conway's ``eraProtVerLow``: the version a native script in the UTxO was decoded at
#: (``MemPack (Timelock era)`` decodes its CBOR at the era's lowest version).
_CONWAY = Version(9)


def compact_script(
    script: NativeScript | CompactPlutusScript, era: str = "Conway"
) -> AlonzoScript:
    """A compact output's reference script as the era's ``Script``.

    ``MemPack (AlonzoScript era)`` (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/
    Ledger/Alonzo/Scripts.hs:518-532): tag 0 a ``Timelock`` (its original CBOR), tag 1 a
    Plutus language and its ``PlutusBinary``.
    """
    if isinstance(script, NativeScript):
        return TimelockScript(
            decode_full_decoder(_CONWAY, "Timelock", dec_timelock, script.script_bytes)
        )
    return PlutusScript(era, Plutus(Language(script.language), PlutusBinary(script.script_bytes)))


def get_reference_scripts(utxo: UTxO, ins: Iterable[TxIn]) -> dict[ScriptHash, AlonzoScript]:
    """``getReferenceScripts utxo ins = Map.fromList (getReferenceScriptsNonDistinct utxo ins)``.

    Each output of ``Map.restrictKeys utxo ins`` with a reference script contributes
    ``(hashScript script, script)`` (UTxO.hs:150-166).
    """
    outs = utxo.un_utxo
    found: dict[ScriptHash, AlonzoScript] = {}
    for txin in set(ins):
        out = outs.get(txin)
        if out is None:
            continue
        ref = out.reference_script()
        if ref is not None:
            script = compact_script(ref)
            found[hash_script(script)] = script
    return found


def get_babbage_scripts_provided(
    utxo: UTxO,
    spend_inputs: Iterable[TxIn],
    reference_inputs: Iterable[TxIn],
    script_tx_wits: Mapping[ScriptHash, AlonzoScript],
) -> ScriptsProvided:
    """``getBabbageScriptsProvided`` (UTxO.hs:136-148).

    ``getReferenceScripts utxo (referenceInputs ∪ inputs) `Map.union` scriptTxWits``.
    """
    provided = dict(script_tx_wits)
    provided.update(get_reference_scripts(utxo, set(reference_inputs) | set(spend_inputs)))
    return provided


def _data_hash(out: CompactTxOut) -> bytes | None:
    return out.data_hash()


def get_babbage_supplemental_data_hashes(
    utxo: UTxO,
    outputs: Iterable[TxOut],
    reference_inputs: Iterable[TxIn],
) -> frozenset[DataHash]:
    """``getBabbageSupplementalDataHashes`` (UTxO.hs:74-84).

    ``outputs`` are the body's ``allSizedOutputsTxBodyF`` values (the outputs, then the
    collateral return). Only a ``DatumHash`` counts (``dataHashTxOutL``), not an inline
    datum.
    """
    hashes: set[DataHash] = set()
    for out in outputs:
        h = _data_hash(tx_out_from_wire(out))
        if h is not None:
            hashes.add(h)  # type: ignore[arg-type]
    outs = utxo.un_utxo
    for txin in set(reference_inputs):
        ref = outs.get(txin)
        if ref is not None:
            h = _data_hash(ref)
            if h is not None:
                hashes.add(h)  # type: ignore[arg-type]
    return frozenset(hashes)
