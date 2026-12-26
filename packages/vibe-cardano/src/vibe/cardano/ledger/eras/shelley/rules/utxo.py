"""The Shelley UTXO rule's environment and its body application, which Conway reuses.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Utxo.hs
(``Utxo.hs`` below):

* :class:`UtxoEnv` (:107-112), the environment of every era's UTXO rule;
* the body application of a phase-2-valid transaction: :func:`update_utxo_state`
  (:591-608), :func:`update_utxo_state_deposits` (:639-656) and
  :func:`update_utxo_and_instant_stake` (:610-637). Babbage's ``updateUTxOState``
  (:func:`vibe.cardano.ledger.eras.babbage.rules.utxo.update_utxo_state`) calls them for
  ``IsValid True``.

Haskell's versions are monadic with two continuations, one for the deposit change and one
for the UTxO diff (UTXO passes ``tellEvent`` of ``TotalDeposits`` and ``TxUTxODiff``); the
continuations here are plain callables, called in the same order.

The restricted UTxO (the inputs a transaction needs, as the LedgerDB tables give a rule)
is a :class:`~vibe.cardano.ledger.core.state.utxo.UTxO` of in-state ``CompactTxOut``.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.utxo import UTxO, txouts

__all__ = [
    "UtxoEnv",
    "extract_keys",
    "update_utxo_and_instant_stake",
    "update_utxo_state",
    "update_utxo_state_deposits",
]


@dataclass(frozen=True, slots=True)
class UtxoEnv:
    """``data UtxoEnv era = UtxoEnv {ueSlot, uePParams, ueCertState}`` (Utxo.hs:107-112).

    Attributes:
        ue_slot: ``ueSlot``, the slot the transaction is judged at.
        ue_pparams: ``uePParams``, the era's protocol parameters.
        ue_cert_state: ``ueCertState``, the certificate state (Conway: ``ConwayCertState``).
    """

    ue_slot: int
    ue_pparams: Any
    ue_cert_state: Any


def extract_keys(m: Any, keys: Any) -> tuple[dict[Any, Any], dict[Any, Any]]:
    """``extractKeys m s = (withoutKeys m s, restrictKeys m s)``.

    Haskell: Data.MapExtras.extractKeys
    (vendor/cardano-ledger/libs/cardano-data/src/Data/MapExtras.hs:203-210).
    """
    ks = set(keys)
    kept = {k: v for k, v in m.items() if k not in ks}
    taken = {k: m[k] for k in ks if k in m}
    return kept, taken


def update_utxo_state_deposits(
    pp: Any,
    cert_state: Any,
    body: Any,
    deposit_change_event: Callable[[Coin], None],
    utxo_state: Any,
) -> Any:
    """``utxosDeposited <>~ (totalDeposits <-> totalRefunds)``, after the deposit-change event.

    ``totalDeposits = certsTotalDepositsTxBody pp certState txBody`` and ``totalRefunds =
    certsTotalRefundsTxBody pp (certState ^. certDStateL . accountsL) txBody`` (Conway:
    :func:`~vibe.cardano.ledger.eras.conway.state.cert_state.certs_total_deposits_tx_body`,
    :func:`~vibe.cardano.ledger.eras.conway.state.cert_state.certs_total_refunds_tx_body`).
    ``Coin``'s ``Integer`` subtraction: the change may be negative.

    Haskell: ``updateUTxOStateDeposits`` (Utxo.hs:639-656).
    """
    from vibe.cardano.ledger.eras.conway.state.cert_state import (
        certs_total_deposits_tx_body,
        certs_total_refunds_tx_body,
    )

    total_deposits = certs_total_deposits_tx_body(pp, cert_state, body)
    total_refunds = certs_total_refunds_tx_body(pp, cert_state.dstate.ds_accounts, body)
    change = total_deposits - total_refunds
    deposit_change_event(change)
    return dataclasses.replace(utxo_state, utxos_deposited=utxo_state.utxos_deposited + change)


def update_utxo_and_instant_stake(
    body: Any, utxo_diff_event: Callable[[UTxO, UTxO], None], utxo_state: Any
) -> Any:
    """Spend the body's inputs and add its outputs, in the UTxO and in the instant stake.

    ``utxoAdd = txouts txBody``; ``(utxoWithout, utxoDel) = extractKeys utxo inputs``;
    ``newUtxo = utxoWithout `Map.union` utxoAdd`` (left-biased); the instant stake is
    ``deleteInstantStake utxoDel (addInstantStake utxoAdd stake)``; the diff event gets
    ``(UTxO utxoDel, utxoAdd)``.

    Haskell: ``updateUTxOAndInstantStake`` (Utxo.hs:610-637).
    """
    utxo_add = txouts(body)
    without, deleted = extract_keys(utxo_state.utxos_utxo.un_utxo, body.raw.spend_inputs)
    new_utxo = {**utxo_add.un_utxo, **without}  # Map.union: the left map wins
    deleted_utxo = UTxO(deleted)
    stake = utxo_state.utxos_instant_stake.add_instant_stake(utxo_add).delete_instant_stake(
        deleted_utxo
    )
    utxo_diff_event(deleted_utxo, utxo_add)
    return dataclasses.replace(utxo_state, utxos_utxo=UTxO(new_utxo), utxos_instant_stake=stake)


def update_utxo_state(
    pp: Any,
    body: Any,
    cert_state: Any,
    deposit_change_event: Callable[[Coin], None],
    utxo_diff_event: Callable[[UTxO, UTxO], None],
    utxo_state: Any,
) -> Any:
    """The final stage of a phase-2-valid UTXO(S): deposits, UTxO and instant stake, fees.

    ``withDeposits <- updateUTxOStateDeposits …``, ``withUtxo <- updateUTxOAndInstantStake
    …``, then ``utxosFeesL <>~ (txBody ^. feeTxBodyL)``.

    Haskell: ``updateUTxOState`` (Utxo.hs:591-608).
    """
    with_deposits = update_utxo_state_deposits(
        pp, cert_state, body, deposit_change_event, utxo_state
    )
    with_utxo = update_utxo_and_instant_stake(body, utxo_diff_event, with_deposits)
    return dataclasses.replace(with_utxo, utxos_fees=with_utxo.utxos_fees + Coin(body.raw.fee))
