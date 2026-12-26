"""Babbage collateral: the collateral return output and its ``TxIn``.

Haskell: vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Collateral.hs
(``collOuts`` :43-50, ``mkCollateralTxIn`` :52-60). ``collAdaBalance`` (:30-41) is
:func:`vibe.cardano.ledger.eras.conway.rules.utxo.coll_ada_balance` (module 4.6), over the
collateral outputs' coins.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from typing import Any

from vibe.cardano.ledger.core.state.utxo import UTxO

__all__ = ["coll_outs", "mk_collateral_tx_in"]

_WORD16_MAX = 2**16 - 1


def mk_collateral_tx_in(body: Any) -> Any:
    """``TxIn (txIdTxBody txBody) (length outputs)``, or index ``maxBound :: Word16`` when
    the output count does not fit a ``TxIx`` (Collateral.hs:52-60).
    """
    from vibe.cardano.core_types import TxIn

    n = len(body.raw.outputs)
    return TxIn(body.tx_id(), n if n <= _WORD16_MAX else _WORD16_MAX)


def coll_outs(body: Any) -> UTxO:
    """The collateral return as a one-output UTxO at :func:`mk_collateral_tx_in`, or empty.

    The output becomes its in-state compact form (``tx_out_from_wire``), as for
    ``txouts``. Haskell: ``collOuts`` (Collateral.hs:43-50).
    """
    ret = body.raw.collateral_return
    if ret is None:
        return UTxO({})
    from vibe.cardano.ledger.core.tx_out import tx_out_from_wire

    return UTxO({mk_collateral_tx_in(body): tx_out_from_wire(ret.value)})
