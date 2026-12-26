"""A published value with one-swap transactions: the LedgerDB's ``ldbSeq`` TVar.

Readers read :attr:`PublishCell.value` without a lock: it is one reference
to an immutable value, swapped whole. Writers open a transaction
(:meth:`PublishCell.transaction`), stage a new value and callbacks, and on a
normal exit the cell swaps the reference and runs the callbacks, still under
the cell's lock (L2). An exception inside the block discards everything
staged, as an aborted STM transaction does.

The ChainDB (6.6) publishes the chain and the LedgerDB's sequence together
through its own cell; until then the LedgerDB uses this one, and
``forker_commit`` takes either through the
:class:`~vibe.cardano.storage.ledger_db.api.PublishTxn` contract.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.ldbSeq`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2.hs:466-468), the TVar it ports.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from vibe.cardano.storage.ledger_db.v2.locks import LockLevel, ordered

__all__ = ["CellTxn", "PublishCell"]


class CellTxn[S]:
    """One open transaction on a :class:`PublishCell`; implements ``PublishTxn``."""

    __slots__ = ("_actions", "_staged")

    def __init__(self, current: S) -> None:
        self._staged = current
        self._actions: list[Callable[[], None]] = []

    @property
    def ledger_seq(self) -> S:
        return self._staged

    def set_ledger_seq(self, new: S) -> None:
        self._staged = new

    def on_commit(self, action: Callable[[], None]) -> None:
        self._actions.append(action)


class PublishCell[S]:
    """An immutable value published by reference swap."""

    __slots__ = ("_lock", "_value")

    def __init__(self, value: S) -> None:
        self._value = value
        self._lock = threading.Lock()

    @property
    def value(self) -> S:
        """The current value; no lock, never torn."""
        return self._value

    @contextmanager
    def transaction(self) -> Iterator[CellTxn[S]]:
        """Stage a new value; it is published only if the block exits normally."""
        with ordered(LockLevel.L2_PUBLISH, self._lock):
            txn = CellTxn(self._value)
            yield txn
            self._value = txn._staged
            for action in txn._actions:
                action()

    def modify[R](self, f: Callable[[S], tuple[R, S]]) -> R:
        """``stateTVar``: replace the value by ``f``'s second result, return its first."""
        with self.transaction() as txn:
            out, new = f(txn.ledger_seq)
            txn.set_ledger_seq(new)
        return out
