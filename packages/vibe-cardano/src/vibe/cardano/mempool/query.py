"""Ouroboros.Consensus.Mempool.Query -- ``getSnapshotFor`` (m7.8.7a).

Haskell: ``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Mempool/Query.hs``
(ouroboros-consensus 5.5.0.0, cardano-node 11.2.4).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.mempool.internal_state import (
    MempoolEnv,
    compute_snapshot,
    snapshot_from_is,
)
from vibe.cardano.mempool.txseq import TxTicket, to_list
from vibe.cardano.network.block import point_hash
from vibe.core.stm import BLOCKING, atomically, read_tmvar

__haskell_module__ = "Ouroboros.Consensus.Mempool.Query"

__all__ = ["impl_get_snapshot_for"]


def impl_get_snapshot_for(
    mp_env: MempoolEnv, slot: int, ticked: Any, read_unticked_tables: Callable[[Any], Any]
) -> Any:
    """``implGetSnapshotFor``: the mempool revalidated against ``ticked`` in ``slot`` (Query.hs:16-55).

    If ``ticked``'s tip hash and ``slot`` are the mempool's own, the
    mempool's snapshot. Otherwise its txs are reapplied on ``ticked``: with
    the cached input values if the tip hash is the same (another slot), else
    with values read by ``read_unticked_tables`` (keys at the unticked
    state). The mempool is not changed.
    """
    inst = mp_env.mp_env_instances
    is_ = atomically(lambda tx: read_tmvar(tx, mp_env.mp_env_state_var), max_retries=BLOCKING)
    same_tip = point_hash(is_.is_tip) == point_hash(inst.get_tip(ticked))
    if same_tip and is_.is_slot_no == slot:
        return snapshot_from_is(is_)
    txs = [
        TxTicket(t.tx_ticket_tx.validated_tx, t.tx_ticket_no, t.tx_ticket_size)
        for t in to_list(is_.is_txs)
    ]
    values = is_.is_tx_values if same_tip else read_unticked_tables(is_.is_tx_keys)
    return compute_snapshot(inst, mp_env.mp_env_ledger_cfg, slot, ticked, values, txs)
