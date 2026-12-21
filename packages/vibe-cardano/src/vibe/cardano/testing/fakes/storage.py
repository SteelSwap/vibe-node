"""In-memory ImmutableDB and VolatileDB fakes for consumer unit tests.

They implement the M7.2.0 contracts (:mod:`vibe.cardano.storage.immutable_db.api`,
:mod:`vibe.cardano.storage.volatile_db.api`) with lists and dicts, and follow
the record's documented behaviour: append must be newer than the tip by
``CompareTip``; missing blocks are returned, not raised; VolatileDB GC removes
slots strictly below the given one and recomputes the max slot from what is
left (VolatileDB/Impl.hs:481-489).

What they do not model: chunk geometry (``EmptySlot`` carries chunk 0 and no
offsets), header components (``GET_HEADER``, ``GET_RAW_HEADER``,
``GET_HEADER_SIZE``, ``GET_NESTED_CTXT`` raise ``NotImplementedError``),
files, and crashes. A test that uses them never counts as verified against
Haskell.

``Point``/``RealPoint`` are not defined yet (m7.7.0), so the ImmutableDB fake
takes two adapters: ``mk_real_point(slot, hash)`` and ``point_key(point)``,
which returns ``(slot, hash)`` or ``None`` for the genesis point.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from vibe.cardano.storage.immutable_db.api import (
    AppendBlockNotNewerThanTipError,
    BlockComponent,
    BlockComponentSpec,
    ClosedDBError,
    CompareTip,
    EmptySlot,
    GetApply,
    GetPure,
    InvalidIteratorRangeError,
    IteratorExhausted,
    IteratorResult,
    MissingBlock,
    NewerThanTip,
    SeekBlockError,
    StreamFrom,
    StreamFromExclusive,
    StreamFromInclusive,
    StreamTo,
    Tip,
    WrongHash,
)
from vibe.cardano.storage.volatile_db import api as vol

__all__ = ["FakeImmutableDB", "FakeVolatileDB"]

type _Key = tuple[int, bytes]


def _resolve(
    component: BlockComponentSpec,
    block: Any,
    slot_no: int,
    is_ebb: bool,
    hash: bytes,
    encode: Callable[[Any], bytes] | None,
) -> Any:
    if isinstance(component, GetPure):
        return component.value
    if isinstance(component, GetApply):
        fn = _resolve(component.fn, block, slot_no, is_ebb, hash, encode)
        return fn(_resolve(component.arg, block, slot_no, is_ebb, hash, encode))
    match component:
        case BlockComponent.GET_BLOCK | BlockComponent.GET_VERIFIED_BLOCK:
            return block
        case BlockComponent.GET_HASH:
            return hash
        case BlockComponent.GET_SLOT:
            return slot_no
        case BlockComponent.GET_IS_EBB:
            return is_ebb
        case BlockComponent.GET_RAW_BLOCK | BlockComponent.GET_BLOCK_SIZE if encode is not None:
            raw = encode(block)
            return raw if component is BlockComponent.GET_RAW_BLOCK else len(raw)
    raise NotImplementedError(f"the storage fakes do not model {component}")


class _FakeIterator:
    def __init__(
        self,
        db: FakeImmutableDB[Any],
        component: BlockComponentSpec,
        entries: list[tuple[Tip, Any]],
    ) -> None:
        self._db = db
        self._component = component
        self._entries = entries
        self._pos = 0

    def next(self) -> IteratorResult[Any] | IteratorExhausted:
        self._db._check_open()
        if self._pos >= len(self._entries):
            self.close()
            return IteratorExhausted.ITERATOR_EXHAUSTED
        tip, block = self._entries[self._pos]
        self._pos += 1
        return IteratorResult(self._db._component(self._component, tip, block))

    def has_next(self) -> object | None:
        if self._pos >= len(self._entries):
            return None
        tip = self._entries[self._pos][0]
        return self._db._mk_real_point(tip.slot_no, tip.hash)

    def close(self) -> None:
        self._pos = len(self._entries)


class FakeImmutableDB[Blk]:
    """An :class:`~vibe.cardano.storage.immutable_db.api.ImmutableDB` over a list."""

    def __init__(
        self,
        *,
        block_to_tip: Callable[[Blk], Tip],
        mk_real_point: Callable[[int, bytes], object],
        point_key: Callable[[object], _Key | None],
        encode: Callable[[Blk], bytes] | None = None,
        blocks: Iterable[Blk] = (),
    ) -> None:
        self._block_to_tip = block_to_tip
        self._mk_real_point = mk_real_point
        self._point_key = point_key
        self._encode = encode
        self._entries: list[tuple[Tip, Blk]] = []
        self._closed = False
        for block in blocks:
            self.append_block(block)

    def _check_open(self) -> None:
        if self._closed:
            raise ClosedDBError()

    def _component(self, component: BlockComponentSpec, tip: Tip, block: Blk) -> Any:
        return _resolve(component, block, tip.slot_no, tip.is_ebb, tip.hash, self._encode)

    def _tip_point(self) -> object | None:
        tip = self.get_tip()
        return None if tip is None else self._mk_real_point(tip.slot_no, tip.hash)

    def _lookup(self, point: object) -> int | MissingBlock:
        key = self._point_key(point)
        assert key is not None, "a RealPoint is never the genesis point"
        slot_no, hash = key
        tip = self.get_tip()
        if tip is None or slot_no > tip.slot_no:
            return NewerThanTip(point, self._tip_point())
        in_slot = [i for i, (t, _) in enumerate(self._entries) if t.slot_no == slot_no]
        for i in in_slot:
            if self._entries[i][0].hash == hash:
                return i
        if not in_slot:
            return EmptySlot(point, 0, (), None)
        return WrongHash(point, tuple(self._entries[i][0].hash for i in in_slot))

    # -- the record ---------------------------------------------------------

    def close_db(self) -> None:
        self._closed = True

    def get_tip(self) -> Tip | None:
        self._check_open()
        return self._entries[-1][0] if self._entries else None

    def get_block_component(self, component: BlockComponentSpec, point: object) -> Any:
        self._check_open()
        found = self._lookup(point)
        if not isinstance(found, int):
            return found
        tip, block = self._entries[found]
        return self._component(component, tip, block)

    def append_block(self, block: Blk) -> None:
        self._check_open()
        new = self._block_to_tip(block)
        current = self.get_tip()
        if current is not None and not CompareTip(new) > CompareTip(current):
            raise AppendBlockNotNewerThanTipError(
                self._mk_real_point(new.slot_no, new.hash), self._tip_point()
            )
        self._entries.append((new, block))

    def stream(
        self, component: BlockComponentSpec, start: StreamFrom, end: StreamTo
    ) -> _FakeIterator | MissingBlock:
        self._check_open()
        last = self._lookup(end.point)
        if not isinstance(last, int):
            return last
        if isinstance(start, StreamFromInclusive):
            first = self._lookup(start.point)
            if not isinstance(first, int):
                return first
        else:
            assert isinstance(start, StreamFromExclusive)
            if self._point_key(start.point) is None:
                first = 0
            else:
                found = self._lookup(start.point)
                if not isinstance(found, int):
                    return found
                first = found + 1
        if first > last:
            raise InvalidIteratorRangeError(start, end)
        return _FakeIterator(self, component, self._entries[first : last + 1])

    def get_block_at_or_after_point(self, point: object) -> object | SeekBlockError:
        self._check_open()
        tip = self.get_tip()
        if tip is None:
            return SeekBlockError.TIP_IS_ORIGIN
        key = self._point_key(point)
        slot_no = 0 if key is None else key[0]
        if slot_no > tip.slot_no:
            return SeekBlockError.TARGET_NEWER_THAN_TIP
        for t, _ in self._entries:
            if t.slot_no >= slot_no:
                return self._mk_real_point(t.slot_no, t.hash)
        raise AssertionError("unreachable: the tip is at or after the slot")


class FakeVolatileDB[Blk]:
    """A :class:`~vibe.cardano.storage.volatile_db.api.VolatileDB` over a dict,
    as if every block were in its own file.
    """

    def __init__(
        self,
        *,
        block_info_of: Callable[[Blk], vol.BlockInfo],
        encode: Callable[[Blk], bytes] | None = None,
    ) -> None:
        self._block_info_of = block_info_of
        self._encode = encode
        self._blocks: dict[bytes, tuple[vol.BlockInfo, Blk]] = {}
        self._closed = False

    def _check_open(self) -> None:
        if self._closed:
            raise vol.ClosedDBError(None)

    def close_db(self) -> None:
        self._closed = True

    def get_block_component(self, component: BlockComponentSpec, hash: bytes) -> Any | None:
        self._check_open()
        entry = self._blocks.get(hash)
        if entry is None:
            return None
        info, block = entry
        return _resolve(component, block, info.slot_no, info.is_ebb, info.hash, self._encode)

    def put_block(self, block: Blk) -> None:
        self._check_open()
        info = self._block_info_of(block)
        self._blocks.setdefault(info.hash, (info, block))

    def filter_by_predecessor(self) -> Callable[[object], frozenset[bytes]]:
        self._check_open()
        successors: dict[object, set[bytes]] = {}
        for info, _ in self._blocks.values():
            successors.setdefault(info.prev_hash, set()).add(info.hash)
        snapshot = {k: frozenset(v) for k, v in successors.items()}
        return lambda prev: snapshot.get(prev, frozenset())

    def get_block_info(self) -> Callable[[bytes], vol.BlockInfo | None]:
        self._check_open()
        snapshot = {h: info for h, (info, _) in self._blocks.items()}
        return snapshot.get

    def garbage_collect(self, slot_no: int) -> None:
        self._check_open()
        self._blocks = {h: e for h, e in self._blocks.items() if e[0].slot_no >= slot_no}

    def get_max_slot_no(self) -> int | None:
        self._check_open()
        return max((info.slot_no for info, _ in self._blocks.values()), default=None)
