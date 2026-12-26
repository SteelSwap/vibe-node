"""Alonzo-family ``EraUTxO`` helpers that UTXOW reads: datum hashes and the script lookup.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9):

* ``getScriptHash`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/
  State/UTxO.hs:222-224): the payment script of an address;
* ``ScriptsProvided`` (State/UTxO.hs:229-231), here a ``Mapping`` from script hash to
  :data:`vibe.cardano.ledger.eras.alonzo.scripts.AlonzoScript`;
* ``getInputDataHashesTxBody`` (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/
  Alonzo/UTxO.hs:250-283, ``UTxO.hs`` below): the datum hashes the spent Plutus-locked
  outputs require, and the spent Plutus-locked outputs that lack one.

The UTxO is the ledger state's (``UTxO``, ``TxIn`` to
:class:`vibe.cardano.ledger.core.tx_out.CompactTxOut`). Nothing on the live path calls
this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from vibe.cardano.ledger.core.address import payment_credential_of_bytes
from vibe.cardano.ledger.core.credential import cred_script_hash
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.tx_out import NO_DATUM, DatumHash
from vibe.cardano.ledger.eras.alonzo.scripts import AlonzoScript, PlutusScript

if TYPE_CHECKING:
    from vibe.cardano.core_types import DataHash, ScriptHash, TxIn
    from vibe.cardano.ledger.core.state.utxo import UTxO

__all__ = ["ScriptsProvided", "get_input_data_hashes_tx_body", "get_script_hash"]

ScriptsProvided = Mapping["ScriptHash", AlonzoScript]
"""``newtype ScriptsProvided era = ScriptsProvided (Map ScriptHash (Script era))``."""


def get_script_hash(addr: bytes) -> ScriptHash | None:
    """``getScriptHash (Addr _ (ScriptHashObj hs) _) = Just hs``; else ``Nothing``.

    Haskell: State/UTxO.hs:222-224. ``addr`` is the output's address bytes
    (``compact_addr()``).
    """
    cred = payment_credential_of_bytes(addr)
    return None if cred is None else cred_script_hash(cred)


def _lookup_plutus_script(sh: ScriptHash | None, provided: ScriptsProvided) -> PlutusScript | None:
    """``lookupPlutusScript`` (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/
    Scripts.hs:782-787): the provided script with that hash, if it is a Plutus script.
    """
    if sh is None:
        return None
    script = provided.get(sh)
    return script if isinstance(script, PlutusScript) else None


def get_input_data_hashes_tx_body(
    utxo: UTxO, spend_inputs: Iterable[TxIn], provided: ScriptsProvided
) -> tuple[frozenset[DataHash], frozenset[TxIn]]:
    """``getInputDataHashesTxBody`` (UTxO.hs:250-283).

    Over the spent inputs found in the UTxO (``Map.restrictKeys utxo inputs``, only the
    spending inputs, not collateral or reference inputs):

    * an output with no datum locked by a provided Plutus script of a language below
      PlutusV3 is unspendable (CIP-0069 dropped the requirement from V3);
    * an output with a datum hash locked by a provided Plutus script requires that hash;
    * anything else (an inline datum, a native script, a key address, a script that is
      not provided) adds nothing.

    Returns:
        ``(input hashes, inputs without a datum hash)``.
    """
    hashes: set[DataHash] = set()
    no_hash: set[TxIn] = set()
    outs = utxo.un_utxo
    for txin in spend_inputs:
        out = outs.get(txin)
        if out is None:
            continue
        script = _lookup_plutus_script(get_script_hash(out.compact_addr()), provided)
        if script is None:
            continue
        datum = out.datum()
        if datum == NO_DATUM:
            if script.language < Language.PlutusV3:
                no_hash.add(txin)
        elif isinstance(datum, DatumHash):
            hashes.add(datum.data_hash)  # type: ignore[arg-type]
    return frozenset(hashes), frozenset(no_hash)
