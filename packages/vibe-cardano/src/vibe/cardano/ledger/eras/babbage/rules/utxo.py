"""Babbage's ``updateUTxOState``: the UTXO rule's state update after UTXOS, for both branches.

Haskell: ``updateUTxOState``
(vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxo.hs:464-500),
which Conway's ``conwayUtxoTransition`` calls after the UTXOS sub-rule
(Conway/Rules/Utxo.hs:236-256):

* ``Phase2Valid``: Shelley's ``updateUTxOState``
  (:func:`vibe.cardano.ledger.eras.shelley.rules.utxo.update_utxo_state`): deposits
  (event ``TotalDeposits (hashAnnotated txBody) change``), the inputs spent and the
  outputs added with the instant stake (event ``TxUTxODiff``), and the fee;
* ``Phase2Invalid``: the collateral inputs are spent, the collateral return
  (``collOuts``) is added at ``TxIn txId (length outputs)``, the fee pot gets
  ``collAdaBalance txBody utxoDel`` (the collateral minus the return), and the instant
  stake follows. Deposits, refunds and the body's inputs and outputs are untouched, and
  no event is emitted.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.small_steps import Rule

__all__ = ["update_utxo_state"]


def update_utxo_state(r: Rule, pp: Any, cert_state: Any, tx: Any, utxo_state: Any) -> Any:
    """``updateUTxOState pp certState tx utxoState`` (Utxo.hs:464-500), in the UTXO rule ``r``.

    ``tx`` is a :class:`~vibe.cardano.ledger.eras.conway.tx.ConwayTx`; ``utxo_state`` a
    :class:`~vibe.cardano.ledger.eras.shelley.ledger_state.UTxOState` whose UTxO holds at
    least the transaction's inputs (the restricted UTxO). Returns the new ``UTxOState``.
    """
    from vibe.cardano.ledger.eras.alonzo.rules.utxo import TotalDeposits, TxUTxODiff
    from vibe.cardano.ledger.eras.babbage.collateral import coll_outs
    from vibe.cardano.ledger.eras.conway.rules.utxo import coll_ada_balance
    from vibe.cardano.ledger.eras.shelley.rules import utxo as shelley

    body = tx.body
    if tx.is_valid:
        body_hash = body.safe_hash()
        return shelley.update_utxo_state(
            pp,
            body,
            cert_state,
            lambda change: r.tell_event(TotalDeposits(body_hash, change)),
            lambda deleted, created: r.tell_event(TxUTxODiff(deleted, created)),
            utxo_state,
        )
    # utxoKeep = collateralInputs ⋪ utxo; utxoDel = collateralInputs ◁ utxo
    keep, deleted = shelley.extract_keys(utxo_state.utxos_utxo.un_utxo, body.raw.collateral_inputs)
    collouts = coll_outs(body)
    ret_coin = next((Coin(out.coin()) for out in collouts.un_utxo.values()), None)
    collateral_fees = coll_ada_balance(
        (Coin(out.coin()) for out in deleted.values()), ret_coin
    ).delta
    stake = utxo_state.utxos_instant_stake.add_instant_stake(collouts).delete_instant_stake(
        UTxO(deleted)
    )
    return dataclasses.replace(
        utxo_state,
        utxos_utxo=UTxO({**collouts.un_utxo, **keep}),  # Map.union utxoKeep collouts
        utxos_fees=utxo_state.utxos_fees + Coin(collateral_fees),
        utxos_instant_stake=stake,
    )
