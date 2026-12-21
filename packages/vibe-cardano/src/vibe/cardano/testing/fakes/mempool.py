"""FakeMempool: an allow-list :class:`~vibe.cardano.mempool.api.Mempool` for consumer unit tests.

Owner: m7.8.0b (contract ``vibe.cardano.mempool.api``). A tx is added if its
id is on the allow-list and rejected otherwise; nothing is validated, there
is no ledger, no capacity limit, no blocking and no timeout. Consumers
(TxSubmission m7.7.6/m7.7.11, LocalTxSubmission m7.8.10, LocalTxMonitor
m7.8.11, the forge m7.8.15) use it to unit-test their own logic.

**A test that uses this fake never counts as verified against Haskell**
(plan §2.1); the real mempool (m7.8.7) is verified against Haskell's
mempool tests and the oracle.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.consensus.ledger.supports_mempool import ByteSize32
from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    MempoolAddTxResult,
    MempoolSize,
    MempoolTxAdded,
    MempoolTxRejected,
    TicketNo,
    zero_ticket_no,
)

__all__ = ["FakeMempool", "FakeMempoolSnapshot"]


@dataclass(frozen=True)
class FakeMempoolSnapshot:
    """An immutable view of a :class:`FakeMempool`; implements ``MempoolSnapshot``.

    ``snapshot_partition`` puts every tx in the block part (the fake has no
    capacity) and returns ``None`` for both measures.
    """

    entries: tuple[tuple[Any, TicketNo, Any], ...]
    ids: frozenset[Hashable]
    sizes: tuple[int, ...]
    snapshot_slot_no: int = 0
    snapshot_state_hash: Any = None
    snapshot_point: Any = None
    _by_ticket: dict[TicketNo, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._by_ticket.update({ticket: tx for tx, ticket, _ in self.entries})

    @property
    def snapshot_txs(self) -> list[tuple[Any, TicketNo, Any]]:
        return list(self.entries)

    def snapshot_txs_after(self, ticket: TicketNo) -> list[tuple[Any, TicketNo, Any]]:
        return [e for e in self.entries if e[1] > ticket]

    def snapshot_partition(
        self, block_capacity: Any, eb_capacity: Any
    ) -> tuple[list[Any], Any, list[Any], Any]:
        return [tx for tx, _, _ in self.entries], None, [], None

    def snapshot_lookup_tx(self, ticket: TicketNo) -> Any | None:
        return self._by_ticket.get(ticket)

    def snapshot_has_tx(self, txid: Hashable) -> bool:
        return txid in self.ids

    @property
    def snapshot_mempool_size(self) -> MempoolSize:
        return MempoolSize(len(self.entries), ByteSize32(sum(self.sizes)))


class FakeMempool:
    """Allow-list mempool implementing the ``Mempool`` record (``Mempool.API``).

    Args:
        tx_id: the ``txId`` of a tx (e.g. m7.1.13's ``gentx_id``, or a test's own).
        allow: ids of the txs to accept; every other tx is rejected.
        reject_err: the ``ApplyTxErr`` value for a rejected tx.
        tx_size: the byte size counted in ``snapshot_mempool_size``.
        measure: the ``TxMeasure`` reported per tx (default ``None``).
        capacity: what ``get_capacity`` returns.

    An accepted tx is its own "validated" tx. Ticket numbers start after
    ``zero_ticket_no`` and increase by one per accepted tx.
    """

    def __init__(
        self,
        *,
        tx_id: Callable[[Any], Hashable],
        allow: Iterable[Hashable] = (),
        reject_err: Callable[[Any], Any] = lambda tx: "FakeMempool: tx not on the allow-list",
        tx_size: Callable[[Any], int] = lambda tx: len(tx) if isinstance(tx, bytes) else 0,
        measure: Callable[[Any], Any] = lambda tx: None,
        capacity: Any = None,
    ) -> None:
        self._tx_id = tx_id
        self._allow = set(allow)
        self._reject_err = reject_err
        self._tx_size = tx_size
        self._measure = measure
        self._capacity = capacity
        self._lock = threading.Lock()
        self._entries: list[tuple[Any, TicketNo, Any]] = []
        self._last_ticket: TicketNo = zero_ticket_no
        self.added_on_behalf_of: list[AddTxOnBehalfOf] = []

    def allow(self, txid: Hashable) -> None:
        """Put ``txid`` on the allow-list (test helper; not part of the record)."""
        with self._lock:
            self._allow.add(txid)

    def add_tx(self, on_behalf_of: AddTxOnBehalfOf, tx: Any) -> MempoolAddTxResult:
        with self._lock:
            if self._tx_id(tx) not in self._allow:
                return MempoolTxRejected(tx, self._reject_err(tx))
            self._last_ticket += 1
            self._entries.append((tx, self._last_ticket, self._measure(tx)))
            self.added_on_behalf_of.append(on_behalf_of)
            return MempoolTxAdded(tx, None)

    def remove_txs_even_if_valid(self, txids: Sequence[Hashable]) -> None:
        if not txids:
            raise ValueError("removeTxsEvenIfValid takes a NonEmpty list")
        drop = set(txids)
        with self._lock:
            self._entries = [e for e in self._entries if self._tx_id(e[0]) not in drop]

    def get_snapshot(self, stm: Any = None) -> FakeMempoolSnapshot:
        with self._lock:
            entries = tuple(self._entries)
        return FakeMempoolSnapshot(
            entries=entries,
            ids=frozenset(self._tx_id(tx) for tx, _, _ in entries),
            sizes=tuple(self._tx_size(tx) for tx, _, _ in entries),
        )

    def get_snapshot_for(
        self, slot: int, ticked: Any, read_tables: Callable[[Any], Any]
    ) -> FakeMempoolSnapshot:
        snap = self.get_snapshot()
        return FakeMempoolSnapshot(snap.entries, snap.ids, snap.sizes, snapshot_slot_no=slot)

    def get_capacity(self, stm: Any = None) -> Any:
        return self._capacity

    def test_try_add_tx(
        self, duration: float, on_behalf_of: AddTxOnBehalfOf, tx: Any
    ) -> MempoolAddTxResult | None:
        return self.add_tx(on_behalf_of, tx)

    def test_sync_with_ledger(self) -> FakeMempoolSnapshot:
        return self.get_snapshot()
