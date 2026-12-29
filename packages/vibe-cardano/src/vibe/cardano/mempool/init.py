"""Ouroboros.Consensus.Mempool.Init -- opening a mempool (m7.8.7a).

Haskell: ``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Mempool/Init.hs``
(``Init.hs`` below; ouroboros-consensus 5.5.0.0, cardano-node 11.2.4).

:func:`open_mempool` returns a :class:`MempoolImpl`, the
:class:`vibe.cardano.mempool.api.Mempool` record over a
:class:`~vibe.cardano.mempool.internal_state.MempoolEnv`, and forks the
watcher that syncs it on every LedgerDB tip change. TxSubmission reads and
writes it through :mod:`vibe.cardano.mempool.tx_submission` (m7.8.7b). The
node opens it with the Cardano instances of
:mod:`vibe.cardano.mempool.node_ledger` over its ChainDB's ledger
(``chain_db_ledger_interface``, NodeKernel.hs:499-506; M7.8.9).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    MempoolCapacityBytesOverride,
    MempoolTimeoutConfig,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.internal_state import (
    REAL_CLOCK,
    LedgerInterface,
    MempoolClock,
    MempoolEnv,
    MempoolInstances,
    init_mempool_env,
    snapshot_from_is,
)
from vibe.cardano.mempool.query import impl_get_snapshot_for
from vibe.cardano.mempool.update import (
    PRODUCTION_ADD_TX,
    TestingAddTx,
    impl_add_tx,
    impl_remove_txs_even_if_valid,
    impl_sync_with_ledger,
)
from vibe.core.resource_registry import ResourceRegistry, Watcher, fork_linked_watcher
from vibe.core.stm import Transaction, read_tmvar

__haskell_module__ = "Ouroboros.Consensus.Mempool.Init"

__all__ = [
    "SYNC_WATCHER_LABEL",
    "MempoolImpl",
    "fork_sync_state_on_tip_point_change",
    "mk_mempool",
    "open_mempool",
    "open_mempool_without_sync_thread",
]

#: The label of the sync watcher thread (Init.hs:68).
SYNC_WATCHER_LABEL = "Mempool.syncStateOnTipPointChange"


class MempoolImpl:
    """``mkMempool``: the ``Mempool m blk`` record over an environment (Init.hs:104-125).

    Implements :class:`vibe.cardano.mempool.api.Mempool`.
    """

    __slots__ = ("mp_env",)

    def __init__(self, mp_env: MempoolEnv) -> None:
        self.mp_env = mp_env

    def add_tx(self, on_behalf_of: AddTxOnBehalfOf, tx: Any) -> Any:
        """``addTx = fmap runIdentity .: implAddTx mpEnv ProductionAddTx`` (Init.hs:114)."""
        return impl_add_tx(self.mp_env, PRODUCTION_ADD_TX, on_behalf_of, tx)

    def remove_txs_even_if_valid(self, txids: Sequence[Any]) -> None:
        """``removeTxsEvenIfValid = implRemoveTxsEvenIfValid mpEnv`` (Init.hs:115)."""
        impl_remove_txs_even_if_valid(self.mp_env, txids)

    def get_snapshot(self, stm: Transaction) -> Any:
        """``getSnapshot = snapshotFromIS <$> readTMVar istate`` (Init.hs:116)."""
        return snapshot_from_is(read_tmvar(stm, self.mp_env.mp_env_state_var))

    def get_snapshot_for(self, slot: int, ticked: Any, read_tables: Callable[[Any], Any]) -> Any:
        """``getSnapshotFor = implGetSnapshotFor mpEnv`` (Init.hs:117)."""
        return impl_get_snapshot_for(self.mp_env, slot, ticked, read_tables)

    def get_capacity(self, stm: Transaction) -> Any:
        """``getCapacity = isCapacity <$> readTMVar istate`` (Init.hs:118)."""
        return read_tmvar(stm, self.mp_env.mp_env_state_var).is_capacity

    def test_sync_with_ledger(self) -> Any:
        """``testSyncWithLedger = implSyncWithLedger snapshotFromIS mpEnv`` (Init.hs:119)."""
        return impl_sync_with_ledger(snapshot_from_is, self.mp_env)

    def test_try_add_tx(self, duration: Any, on_behalf_of: AddTxOnBehalfOf, tx: Any) -> Any:
        """``testTryAddTx = implAddTx mpEnv . TestingAddTx`` (Init.hs:120)."""
        return impl_add_tx(self.mp_env, TestingAddTx(duration), on_behalf_of, tx)


def mk_mempool(mp_env: MempoolEnv) -> MempoolImpl:
    """``mkMempool`` (Init.hs:104-125)."""
    return MempoolImpl(mp_env)


def fork_sync_state_on_tip_point_change(menv: MempoolEnv, reg: ResourceRegistry) -> None:
    """``forkSyncStateOnTipPointChange``: a linked watcher syncing on every tip change (Init.hs:52-82).

    The fingerprint is the LedgerDB tip point itself; the initial
    fingerprint is ``Nothing``, so the watcher syncs once at start.
    """

    def get_current_tip(tx: Transaction) -> Any:
        view = menv.mp_env_ledger.get_current_ledger_state(tx)
        return menv.mp_env_instances.get_tip(view.mld_view_state)

    fork_linked_watcher(
        reg,
        SYNC_WATCHER_LABEL,
        Watcher(
            w_fingerprint=lambda a: a,
            w_initial=None,
            w_notify=lambda _a: impl_sync_with_ledger(lambda _is: None, menv),
            w_reader=get_current_tip,
        ),
    )


def open_mempool(
    inst: MempoolInstances,
    top_level_registry: ResourceRegistry,
    ledger: LedgerInterface,
    cfg: Any,
    capacity_override: NoMempoolCapacityBytesOverride | MempoolCapacityBytesOverride,
    timeout_config: MempoolTimeoutConfig | None,
    tracer: Callable[[Any], None],
    clock: MempoolClock = REAL_CLOCK,
) -> MempoolImpl:
    """``openMempool``: a mempool with its sync watcher in ``top_level_registry`` (Init.hs:31-50)."""
    env = init_mempool_env(inst, ledger, cfg, capacity_override, timeout_config, tracer, clock)
    fork_sync_state_on_tip_point_change(env, top_level_registry)
    return mk_mempool(env)


def open_mempool_without_sync_thread(
    inst: MempoolInstances,
    ledger: LedgerInterface,
    cfg: Any,
    capacity_override: NoMempoolCapacityBytesOverride | MempoolCapacityBytesOverride,
    timeout_config: MempoolTimeoutConfig | None,
    tracer: Callable[[Any], None],
    clock: MempoolClock = REAL_CLOCK,
) -> MempoolImpl:
    """``openMempoolWithoutSyncThread``: no watcher; tests sync explicitly (Init.hs:84-102)."""
    return mk_mempool(
        init_mempool_env(inst, ledger, cfg, capacity_override, timeout_config, tracer, clock)
    )
