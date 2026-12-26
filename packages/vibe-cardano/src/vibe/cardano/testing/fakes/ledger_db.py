"""``FakeLedgerDB``: an in-memory stand-in for the LedgerDB contract.

For consumer unit tests only (plan §2.1): a test that uses this fake never
counts as verified against Haskell. It serves a fixed sequence of ledger
states, oldest (the immutable tip) first, each with its UTxO table, and is
meant to be loaded from golden ``ExtLedgerState`` bytes with
:meth:`FakeLedgerDB.from_golden` and the disk codec of plan module 3.14.

What it does not model: ``validate_fork`` (chain selection, plan 6.6 tests
against Haskell model traces instead), garbage collection and snapshots
(no-ops), and the ``PointTooOld`` / ``PointNotOnChain`` distinction (unknown
points give ``PointNotOnChain``). Like the contract, it is synchronous; a
forker commits inside :meth:`FakeLedgerDB.publish_txn`.

Imports only contract modules (``CONVENTIONS.md`` §2).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Hashable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.ledger_db.api import (
    Delete,
    Diff,
    GetForkerError,
    ImmutableTip,
    Insert,
    PointNotOnChain,
    PreviousQueryWasFinal,
    PreviousQueryWasUpTo,
    RangeQueryPrevious,
    SpecificPoint,
    Statistics,
    Target,
    TraceValidateEvent,
    ValidateResult,
    VolatileTip,
)

__all__ = ["FakeForker", "FakeLedgerDB", "FakeLedgerEntry", "FakePublishTxn"]

RANGE_QUERY_BATCH = 100_000
"""Values per range read: Haskell's ``DefaultQueryBatchSize`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Args.hs:115)."""


@dataclass(frozen=True, slots=True)
class FakeLedgerEntry[L]:
    """One ledger state of the fake: its point, the state and its UTxO table."""

    point: Hashable
    state: L
    tables: Mapping[Any, Any] = field(default_factory=dict)


def _apply_diff(tables: Mapping[Any, Any], diffs: Diff) -> dict[Any, Any]:
    out = dict(tables)
    for key, delta in diffs.items():
        if isinstance(delta, Insert):
            out[key] = delta.value
        elif isinstance(delta, Delete):
            out.pop(key, None)
    return out


class FakeForker[L]:
    """A forker over a copy of the fake's states; implements ``Forker`` and ``ReadOnlyForker``."""

    def __init__(self, db: FakeLedgerDB[L], base_index: int) -> None:
        self._db = db
        self._base_index = base_index
        self._pushed: list[FakeLedgerEntry[L]] = []
        self.closed = False

    def _tip(self) -> FakeLedgerEntry[L]:
        return self._pushed[-1] if self._pushed else self._db.entries[self._base_index]

    def forker_close(self) -> None:
        self.closed = True

    def forker_read_tables(self, keys: Collection[Any]) -> Mapping[Any, Any]:
        tables = self._tip().tables
        return {k: tables[k] for k in keys if k in tables}

    def forker_range_read_tables(
        self, prev: RangeQueryPrevious
    ) -> tuple[Mapping[Any, Any], Any | None]:
        if isinstance(prev, PreviousQueryWasFinal):
            return {}, None
        keys = sorted(self._tip().tables)
        if isinstance(prev, PreviousQueryWasUpTo):
            keys = [k for k in keys if k > prev.tx_in]
        batch = keys[:RANGE_QUERY_BATCH]
        tables = self._tip().tables
        return {k: tables[k] for k in batch}, (batch[-1] if batch else None)

    def forker_get_ledger_state(self) -> L:
        return self._tip().state

    def forker_read_statistics(self) -> Statistics:
        return Statistics(len(self._tip().tables))

    def forker_push(self, state: L, diffs: Diff) -> None:
        tables = _apply_diff(self._tip().tables, diffs)
        point = self._db.point_of(state) if self._db.point_of else len(self._pushed)
        self._pushed.append(FakeLedgerEntry(point, state, tables))

    def forker_commit(self, txn: FakePublishTxn) -> Callable[[], None]:
        new = [*txn.ledger_seq[: self._base_index + 1], *self._pushed]
        txn.set_ledger_seq(new)
        return lambda: None

    # ReadOnlyForker view of the same handle.
    roforker_close = forker_close
    roforker_read_tables = forker_read_tables
    roforker_range_read_tables = forker_range_read_tables
    roforker_get_ledger_state = forker_get_ledger_state
    roforker_read_statistics = forker_read_statistics


class FakePublishTxn:
    """The fake's publish transaction: staged entries, swapped in at the end."""

    def __init__(self, entries: list[Any]) -> None:
        self._staged = entries
        self._actions: list[Callable[[], None]] = []

    @property
    def ledger_seq(self) -> list[Any]:
        return self._staged

    def set_ledger_seq(self, new: list[Any]) -> None:
        self._staged = new

    def on_commit(self, action: Callable[[], None]) -> None:
        self._actions.append(action)


class FakeLedgerDB[L]:
    """Implements ``LedgerDB`` over a fixed list of states (oldest first)."""

    def __init__(
        self,
        entries: Sequence[FakeLedgerEntry[L]],
        *,
        point_of: Callable[[L], Hashable] | None = None,
        header_state_history: Any = None,
    ) -> None:
        if not entries:
            raise ValueError("FakeLedgerDB needs at least the immutable-tip state")
        self.entries: list[FakeLedgerEntry[L]] = list(entries)
        self.point_of = point_of
        self._header_state_history = header_state_history
        self.closed = False

    @classmethod
    def from_golden(
        cls,
        golden: Sequence[tuple[Hashable, bytes]],
        decode: Callable[[bytes], L],
        **kwargs: Any,
    ) -> FakeLedgerDB[L]:
        """Build the fake from ``(point, ExtLedgerState CBOR)`` pairs and a decoder."""
        return cls([FakeLedgerEntry(p, decode(b)) for p, b in golden], **kwargs)

    def _index(self, target: Target) -> int | None:
        if isinstance(target, VolatileTip):
            return len(self.entries) - 1
        if isinstance(target, ImmutableTip):
            return 0
        if isinstance(target, SpecificPoint):
            for i, e in enumerate(self.entries):
                if e.point == target.point:
                    return i
        return None

    def get_volatile_tip(self) -> L:
        return self.entries[-1].state

    def get_immutable_tip(self) -> L:
        return self.entries[0].state

    def get_past_ledger_state(self, point: Any) -> L | None:
        i = self._index(SpecificPoint(point))
        return None if i is None else self.entries[i].state

    def get_header_state_history(self) -> Any:
        if self._header_state_history is None:
            raise NotImplementedError("pass header_state_history= to FakeLedgerDB")
        return self._header_state_history

    @contextmanager
    def publish_txn(self) -> Iterator[FakePublishTxn]:
        """Stage changes; they replace ``entries`` only if the block completes."""
        txn = FakePublishTxn(list(self.entries))
        yield txn
        self.entries = txn.ledger_seq
        for action in txn._actions:
            action()

    def open_forker_at_target(self, target: Target) -> FakeForker[L] | GetForkerError:
        i = self._index(target)
        return PointNotOnChain() if i is None else FakeForker(self, i)

    def validate_fork(
        self,
        trace: Callable[[TraceValidateEvent], None],
        block_cache: Mapping[bytes, Any],
        num_rollbacks: int,
        hdrs: Sequence[Any],
        on_success: Callable[[Any], None],
    ) -> ValidateResult:
        raise NotImplementedError("FakeLedgerDB does not validate blocks (plan 6.3/6.6)")

    def get_prev_applied(self) -> AbstractSet[RealPoint]:
        return frozenset()

    def garbage_collect(self, slot: int) -> None:
        return None

    def try_take_snapshot(self) -> None:
        return None

    @property
    def snapshot_request_queue(self) -> Any:
        return None

    def close_db(self) -> None:
        self.closed = True
