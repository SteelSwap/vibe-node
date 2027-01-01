"""``FakeChainDB``: an in-memory stand-in for the ChainDB contract.

For consumer unit tests only (plan §2.1): a test that uses this fake never
counts as verified against Haskell. It holds one selected chain (oldest block
first) and no forks: an added block that ``accept`` admits extends the chain,
any other is kept as an invalid block and its sender is punished. As for a
block Haskell writes to the VolatileDB and then finds invalid, an invalid
block is fetched (``get_is_fetched``), known invalid (``get_is_valid`` gives
``False``, ``get_is_invalid_block`` names it) and counts for
``get_max_slot_no``. Ledger queries and read-only forkers go to an optional
:class:`~vibe.cardano.testing.fakes.ledger_db.FakeLedgerDB`.

The network value types (``Point``, ``AnchoredFragment``, ``ChainUpdate``)
are not merged yet (m7.7.0), so the consumer passes their constructors in a
:class:`FakeChainCodec`. Members whose Haskell argument is a ``RealPoint``
(``get_block_component``, ``get_is_valid``) take a
:class:`~vibe.cardano.consensus.block.real_point.RealPoint` and match it
against each block's ``blockRealPoint``, built from the codec's ``slot_of``
and ``hash_of``. A ``BlockComponent`` is any callable applied to the
block. Members the fake does not model raise ``NotImplementedError``:
``get_current_chain_with_time``, ``stream``, ``get_chain_sel_starvation`` and
``wait_for_immutable_block``.

Imports only contract modules (``CONVENTIONS.md`` §2).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Hashable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.chain_db.api import (
    AddBlockResult,
    ChainType,
    InvalidBlockPunishment,
    Invalidity,
    SuccesfullyAddedBlock,
)
from vibe.cardano.storage.ledger_db.api import (
    GetForkerError,
    PointNotOnChain,
    PointTooOld,
    ReadOnlyForker,
    Statistics,
    Target,
    get_tip_statistics,
    open_read_only_forker,
)

__all__ = ["FakeChainCodec", "FakeChainDB", "FakeFollower"]


@dataclass(frozen=True, slots=True)
class FakeChainCodec[Blk, Hdr]:
    """Constructors for the consumed network types, supplied by the test."""

    point_of: Callable[[Blk], Hashable]
    header_of: Callable[[Blk], Hdr]
    hash_of: Callable[[Blk], bytes]
    slot_of: Callable[[Blk], int]
    genesis_point: Hashable
    fragment: Callable[[Hashable, Sequence[Hdr]], Any]
    add_block: Callable[[Any], Any]
    roll_back: Callable[[Hashable], Any]


class _Promise:
    def __init__(self, written: bool, result: AddBlockResult) -> None:
        self._written = written
        self._result = result

    async def block_written_to_disk(self) -> bool:
        return self._written

    async def block_processed(self) -> AddBlockResult:
        return self._result


class _ChainSelPromise:
    async def wait_chain_selection_promise(self) -> None:
        return None


class FakeFollower:
    """A follower of the fake's chain; implements ``Follower``."""

    def __init__(self, db: FakeChainDB[Any, Any], component: Callable[[Any], Any]) -> None:
        self._db = db
        self._component = component
        self._next = 0  # index of the next block to send
        self._rollback: Hashable | None = None
        self.closed = False

    async def follower_instruction(self) -> Any | None:
        codec = self._db.codec
        if self._rollback is not None:
            point, self._rollback = self._rollback, None
            return codec.roll_back(point)
        if self._next < len(self._db.blocks):
            blk = self._db.blocks[self._next]
            self._next += 1
            return codec.add_block(self._component(blk))
        return None

    async def follower_instruction_blocking(self) -> Any:
        while (update := await self.follower_instruction()) is None:
            await self._db._wait_for_change()
        return update

    async def follower_forward(self, points: Sequence[Hashable]) -> Hashable | None:
        codec = self._db.codec
        on_chain = {codec.point_of(b): i for i, b in enumerate(self._db.blocks)}
        for p in points:
            if p == codec.genesis_point:
                self._next, self._rollback = 0, p
                return p
            if p in on_chain:
                self._next, self._rollback = on_chain[p] + 1, p
                return p
        return None

    async def follower_close(self) -> None:
        self.closed = True


class FakeChainDB[Blk, Hdr]:
    """Implements ``ChainDB`` over one selected chain held in memory."""

    def __init__(
        self,
        blocks: Sequence[Blk],
        codec: FakeChainCodec[Blk, Hdr],
        *,
        k: int = 2160,
        ledger_db: Any = None,
        accept: Callable[[Blk], bool] = lambda _blk: True,
    ) -> None:
        self.blocks: list[Blk] = list(blocks)
        self.codec = codec
        self.k = k
        self.ledger_db = ledger_db
        self.accept = accept
        self.invalid: dict[bytes, str] = {}
        self._invalid_points: set[Hashable] = set()
        self._invalid_real_points: set[RealPoint] = set()
        self._invalid_slots: list[int] = []
        self._fingerprint = 0
        self._open = True
        self._changed = asyncio.Event()

    async def _wait_for_change(self) -> None:
        self._changed.clear()
        await self._changed.wait()

    def _real_point(self, blk: Blk) -> RealPoint:
        """``blockRealPoint`` (Ouroboros/Consensus/Block/RealPoint.hs:105-108) via the codec."""
        return RealPoint(self.codec.slot_of(blk), self.codec.hash_of(blk))

    def _ledger(self) -> Any:
        if self.ledger_db is None:
            raise NotImplementedError("pass ledger_db= (a FakeLedgerDB) to FakeChainDB")
        return self.ledger_db

    async def add_block_async(self, punish: InvalidBlockPunishment, blk: Blk) -> _Promise:
        if self.accept(blk):
            self.blocks.append(blk)
            self._changed.set()
        else:
            self.invalid[self.codec.hash_of(blk)] = "rejected by FakeChainDB.accept"
            self._invalid_points.add(self.codec.point_of(blk))
            self._invalid_real_points.add(self._real_point(blk))
            self._invalid_slots.append(self.codec.slot_of(blk))
            self._fingerprint += 1
            await punish.enact(Invalidity.BlockItself)
        return _Promise(True, SuccesfullyAddedBlock(self.get_tip_point()))

    async def chain_sel_async(self) -> _ChainSelPromise:
        return _ChainSelPromise()

    # The contract's ``cdbChain`` readers take an optional ``vibe.core.stm``
    # transaction (m7.6.9c). The fake holds no ``TVar``: it accepts ``tx`` and
    # reads its plain state.
    def get_current_chain(self, tx: Any = None) -> Any:
        suffix = self.blocks[-self.k :] if self.k else []
        before = len(self.blocks) - len(suffix)
        anchor = (
            self.codec.point_of(self.blocks[before - 1]) if before else self.codec.genesis_point
        )
        return self.codec.fragment(anchor, [self.codec.header_of(b) for b in suffix])

    def get_current_chain_with_time(self, tx: Any = None) -> Any:
        raise NotImplementedError("FakeChainDB has no HeaderWithTime (m7.3.0a)")

    def get_current_ledger(self) -> Any:
        return self._ledger().get_volatile_tip()

    def get_immutable_ledger(self) -> Any:
        return self._ledger().get_immutable_tip()

    def get_past_ledger(self, point: Hashable) -> Any | None:
        return self._ledger().get_past_ledger_state(point)

    def get_header_state_history(self) -> Any:
        return self._ledger().get_header_state_history()

    def get_current_chain_and_header_state_history(self) -> tuple[Any, Any]:
        # One thread's two reads: the fake has no concurrent selection.
        return self.get_current_chain(), self.get_header_state_history()

    def alloc_in_registry_read_only_forker_at_point(
        self, target: Target, registry: Any
    ) -> GetForkerError | tuple[Any, ReadOnlyForker[Any]]:
        # ChainDB.Impl.Query.getReadOnlyForkerAtPoint's registry use
        # (Query.hs:337-345): allocate, and release the key at once on an error.
        def free(r: Any) -> None:
            if not isinstance(r, (PointNotOnChain, PointTooOld)):
                r.roforker_close()

        key, frk = registry.allocate(
            lambda _rid: self.open_read_only_forker_at_point(target), free
        )
        if isinstance(frk, (PointNotOnChain, PointTooOld)):
            registry.release(key)
            return frk
        return key, frk

    def open_read_only_forker_at_point(
        self, target: Target
    ) -> GetForkerError | ReadOnlyForker[Any]:
        return open_read_only_forker(self._ledger(), target)

    @contextmanager
    def with_read_only_forker_at_point(
        self, target: Target
    ) -> Iterator[GetForkerError | ReadOnlyForker[Any]]:
        frk = self.open_read_only_forker_at_point(target)
        try:
            yield frk
        finally:
            if not isinstance(frk, (PointNotOnChain, PointTooOld)):
                frk.roforker_close()

    async def get_tip_block(self) -> Blk | None:
        return self.blocks[-1] if self.blocks else None

    async def get_tip_header(self) -> Hdr | None:
        return self.codec.header_of(self.blocks[-1]) if self.blocks else None

    def get_tip_point(self, tx: Any = None) -> Hashable:
        return self.codec.point_of(self.blocks[-1]) if self.blocks else self.codec.genesis_point

    async def get_block_component(self, component: Callable[[Blk], Any], point: RealPoint) -> Any:
        for b in self.blocks:
            if self._real_point(b) == point:
                return component(b)
        return None

    def get_is_fetched(self) -> Callable[[Hashable], bool]:
        fetched = {self.codec.point_of(b) for b in self.blocks} | self._invalid_points
        return fetched.__contains__

    def get_is_valid(self) -> Callable[[RealPoint], bool | None]:
        valid = {self._real_point(b) for b in self.blocks[-self.k :]} if self.k else set()
        invalid = set(self._invalid_real_points)
        return lambda p: True if p in valid else (False if p in invalid else None)

    def get_max_slot_no(self, tx: Any = None) -> int | None:
        slots = [self.codec.slot_of(b) for b in self.blocks] + self._invalid_slots
        return max(slots, default=None)

    async def stream(self, registry: Any, component: Any, stream_from: Any, stream_to: Any) -> Any:
        raise NotImplementedError("FakeChainDB.stream needs StreamFrom/StreamTo (m7.2.0)")

    async def new_follower(
        self, registry: Any, chain_type: ChainType, component: Callable[[Blk], Any]
    ) -> FakeFollower:
        return FakeFollower(self, component)

    def get_is_invalid_block(self) -> tuple[Callable[[bytes], str | None], int]:
        invalid = dict(self.invalid)
        return invalid.get, self._fingerprint

    def get_chain_sel_starvation(self) -> Any:
        raise NotImplementedError("FakeChainDB does not model ChainSel starvation")

    def get_statistics(self) -> Statistics:
        return get_tip_statistics(self._ledger())

    async def wait_for_immutable_block(self, point: RealPoint) -> Any:
        raise NotImplementedError("FakeChainDB has no ImmutableDB")

    async def close_db(self) -> None:
        self._open = False

    def is_open(self) -> bool:
        return self._open
