"""The V2 forker: a private ``LedgerSeq`` that is pushed to and committed.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Forker``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Forker.hs,
pin ``release-ouroboros-consensus-5.5.0.0``; line numbers below refer to that file),
plus ``implForkerClose`` and ``newForker`` from ``V2.hs``.

A forker starts as an empty sequence anchored at a duplicate of the state it
was opened at. ``forker_push`` duplicates the tip handle with the block's
diffs. ``forker_commit(txn)`` stages, in the caller's publish transaction, the
LedgerDB sequence with the forker's states joined at the intersection, and
returns the cleanup that closes the orphaned handles under the L1 write lock.
A forker is owned by one thread at a time, as in Haskell.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Any

from vibe.cardano.core_types import TxIn
from vibe.cardano.storage.ledger_db.api import (
    Diff,
    NoPreviousQuery,
    PreviousQueryWasFinal,
    PublishTxn,
    RangeQueryPrevious,
    StateRef,
    Statistics,
    TxOut,
)
from vibe.cardano.storage.ledger_db.forker import (
    ForkerClose,
    ForkerKey,
    ForkerOpen,
    ForkerPush,
    ForkerRangeReadTables,
    ForkerReadStatistics,
    ForkerReadTables,
    ForkerWasCommitted,
    TraceForkerEvent,
    TraceForkerEventWithKey,
)
from vibe.cardano.storage.ledger_db.v2.ledger_seq import GetTip, LedgerSeq, close_ledger_seq, empty
from vibe.cardano.storage.ledger_db.v2.locks import LockLevel, ordered
from vibe.core.rwlock import RWLock

__all__ = ["CriticalInvariantViolation", "V2Forker"]


class CriticalInvariantViolation(Exception):
    """An invariant of the LedgerDB broke; the node must stop.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Forker.CriticalInvariantViolation`` (Forker.hs:174-176).
    """


class V2Forker[L]:
    """A forker of the V2 LedgerDB (``ForkerEnv`` and its operations).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Forker.ForkerEnv`` (Forker.hs:43-53).
    """

    __test__ = False

    def __init__(
        self,
        get_tip: GetTip[L],
        st: StateRef[L],
        key: ForkerKey,
        open_handles_lock: RWLock,
        query_batch_size: int,
        tracer: Callable[[TraceForkerEventWithKey], None],
    ) -> None:
        self._seq: LedgerSeq[L] = empty(get_tip, st)
        self._key = key
        self._lock = open_handles_lock
        self._qbs = query_batch_size
        self._tracer = tracer
        self._was_committed = False
        self._trace(ForkerOpen())

    def _trace(self, ev: TraceForkerEvent) -> None:
        self._tracer(TraceForkerEventWithKey(self._key, ev))

    @property
    def key(self) -> ForkerKey:
        """The forker's key in the trace."""
        return self._key

    @property
    def ledger_seq(self) -> LedgerSeq[L]:
        """vibe-only: the forker's private sequence (``foeLedgerSeq``)."""
        return self._seq

    def forker_read_tables(self, keys: Collection[TxIn]) -> Mapping[TxIn, TxOut]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Forker.implForkerReadTables`` (Forker.hs:68-76)."""
        self._trace(ForkerReadTables())
        ref = self._seq.current_handle()
        return ref.tables.read(ref.state, keys)

    def forker_range_read_tables(
        self, prev: RangeQueryPrevious
    ) -> tuple[Mapping[TxIn, TxOut], TxIn | None]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Forker.implForkerRangeReadTables`` (Forker.hs:78-92)."""
        self._trace(ForkerRangeReadTables())
        ref = self._seq.current_handle()
        if isinstance(prev, NoPreviousQuery):
            return ref.tables.read_range(ref.state, None, self._qbs)
        if isinstance(prev, PreviousQueryWasFinal):
            return {}, None
        return ref.tables.read_range(ref.state, prev.tx_in, self._qbs)

    def forker_get_ledger_state(self) -> L:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Forker.implForkerGetLedgerState`` (Forker.hs:94-98)."""
        return self._seq.current()

    def forker_read_statistics(self) -> Statistics:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Forker.implForkerReadStatistics`` (Forker.hs:100-106)."""
        self._trace(ForkerReadStatistics())
        return Statistics(ledger_table_size=self._seq.current_handle().tables.tables_size)

    def forker_push(self, state: L, diffs: Diff) -> None:
        """Duplicate the tip handle with ``diffs`` and extend the private sequence.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Forker.implForkerPush`` (Forker.hs:108-125).
        """
        self._trace(ForkerPush())
        lseq = self._seq
        cur = lseq.current_handle()
        tbs = cur.tables.duplicate_with_diffs(cur.state, state, diffs)
        self._seq = lseq.extend(StateRef(state, tbs))

    def forker_commit(self, txn: PublishTxn[Any]) -> Callable[[], None]:
        """Stage the fork as the LedgerDB's sequence in ``txn``; return the cleanup.

        The LedgerDB sequence is split after the forker's anchor (same slot,
        same tip hash), the prefix is joined with the forker's states, and the
        orphaned suffix (without its anchor, which stays) is closed by the
        cleanup under the L1 write lock. Raises
        :class:`CriticalInvariantViolation` on a second commit or when the
        forker's anchor is no longer on the LedgerDB's sequence.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Forker.implForkerCommit`` (Forker.hs:127-172).
        """
        if self._was_committed:
            raise CriticalInvariantViolation(
                "Critical invariant violation: forker has been committed twice"
            )
        lseq = self._seq
        olddb: LedgerSeq[L] = txn.ledger_seq
        split = olddb.split_after_measure(
            lseq.immutable_tip_slot(), lseq.tip_hash_equals(lseq.anchor_handle())
        )
        if split is None:
            raise CriticalInvariantViolation(
                "Critical invariant violation: "
                "Forker chain does no longer intersect with selected chain."
            )
        to_keep_base, to_close_ldb = split
        txn.set_ledger_seq(to_keep_base.join(lseq))
        ldb_to_close = to_close_ldb.view_left_rest()
        forker_anchor = lseq.anchor_handle()

        def mark_committed() -> None:
            self._was_committed = True
            self._seq = empty(lseq.get_tip, forker_anchor)

        txn.on_commit(mark_committed)

        def cleanup() -> None:
            if ldb_to_close is not None:
                with ordered(LockLevel.L1_OPEN_HANDLES, self._lock.write()):
                    close_ledger_seq(ldb_to_close)

        return cleanup

    def forker_close(self) -> None:
        """Close every handle the forker holds (after a commit, only its anchor).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implForkerClose`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2.hs:701-712).
        """
        self._trace(
            ForkerClose(
                ForkerWasCommitted.COMMITTED
                if self._was_committed
                else ForkerWasCommitted.UNCOMMITTED
            )
        )
        close_ledger_seq(self._seq)
