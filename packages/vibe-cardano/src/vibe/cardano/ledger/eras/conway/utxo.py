"""Conway's ``EraUTxO`` functions that need the ``UTxO``: the reference-script size and fee.

Ports, at the cardano-node 11.2.4 pins, ``txNonDistinctRefScriptsSize`` and
``getConwayMinFeeTxUtxo`` from
``vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/UTxO.hs``
(``UTxO.hs`` below) and ``getReferenceScriptsNonDistinct`` from
``vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/UTxO.hs``
(``Babbage/UTxO.hs``).

The in-state output (:class:`vibe.cardano.ledger.core.tx_out.CompactTxOut`, m7.4.4)
does not yet expose its reference script, and the transaction body's input sets
come from m7.1.11's typed transaction. So the caller passes the two input sets and a
function from an output to the original-bytes size of its reference script.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.eras.conway.tx_fee import get_conway_min_fee_tx

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.core.tx_in import TxIn
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

__all__ = ["get_conway_min_fee_tx_utxo", "tx_non_distinct_ref_scripts_size"]

#: ``txOut ^. referenceScriptTxOutL`` as the ``originalBytesSize`` of the script, or
#: ``None`` for ``SNothing``.
RefScriptSize = Callable[[Any], int | None]


def tx_non_distinct_ref_scripts_size(
    utxo: UTxO,
    inputs: Iterable[TxIn],
    reference_inputs: Iterable[TxIn],
    ref_script_size: RefScriptSize,
) -> int:
    """Total size of the reference scripts the transaction's inputs point at.

    The inputs are ``referenceInputs ∪ inputs``: a ``TxIn`` in both counts once. A
    script reached through several distinct inputs counts once per input (the
    ``NonDistinct``): there is never a reason to include such an input, so it pays.
    Inputs missing from ``utxo`` contribute nothing (``Map.restrictKeys``). The size
    is ``originalBytesSize``: the script's original bytes, for a Plutus script its
    ``PlutusBinary`` (Alonzo/Scripts.hs:552-555), never a re-encoding.

    Haskell: ``txNonDistinctRefScriptsSize`` (UTxO.hs:160-170) over
    ``getReferenceScriptsNonDistinct`` (Babbage/UTxO.hs:157-166).
    """
    outs = utxo.un_utxo
    total = 0
    for txin in set(reference_inputs).union(inputs):
        out = outs.get(txin)
        if out is None:
            continue
        size = ref_script_size(out)
        if size is not None:
            total += size
    return total


def get_conway_min_fee_tx_utxo(
    pp: ConwayPParams,
    size: int,
    total_ex_units: ExUnits,
    utxo: UTxO,
    inputs: Iterable[TxIn],
    reference_inputs: Iterable[TxIn],
    ref_script_size: RefScriptSize,
) -> Coin:
    """``getMinFeeTx pparams tx (txNonDistinctRefScriptsSize utxo tx)``.

    Haskell: ``getConwayMinFeeTxUtxo`` (UTxO.hs:149-158), Conway's
    ``getMinFeeTxUtxo`` (UTxO.hs:134). The transaction is passed as its parts until
    m7.1.11 lands the typed one.
    """
    ref_size = tx_non_distinct_ref_scripts_size(utxo, inputs, reference_inputs, ref_script_size)
    return get_conway_min_fee_tx(pp, size, total_ex_units, ref_size)
