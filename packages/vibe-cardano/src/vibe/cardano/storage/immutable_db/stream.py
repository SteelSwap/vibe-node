"""Streaming the ImmutableDB for LedgerDB replay.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Stream``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Stream.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Stream.hs``).

When the LedgerDB opens, it finds the newest usable ledger snapshot and
replays the ImmutableDB's blocks after the snapshot's point up to the
ImmutableDB tip. :class:`StreamAPI` is the narrow interface it does that
through, and :func:`stream_all` folds over it.

Python shape: Haskell's ``StreamAPI`` is in continuation-passing style so
that the iterator lives inside ``withRegistry``; :meth:`StreamAPI.stream_after`
keeps that shape and closes the iterator when the continuation returns or
raises. ``Either e a`` is ``e | a``, as everywhere in the storage contracts.
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import PointOrOrigin
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    BlockComponentSpec,
    EmptySlot,
    ImmutableDB,
    Iterator,
    IteratorExhausted,
    NewerThanTip,
    WrongHash,
    missing_block_point,
    stream_after_point,
)

__all__ = [
    "NextItem",
    "NoMoreItems",
    "StreamAPI",
    "stream_all",
    "stream_api",
    "stream_api_with",
]


class NoMoreItems(enum.Enum):
    """The stream is over: the ``NoMoreItems`` constructor of ``NextItem``
    (Stream.hs:27-28).
    """

    NO_MORE_ITEMS = "NoMoreItems"


@dataclass(frozen=True, slots=True)
class NextItem[A]:
    """The next streamed item: the ``NextItem`` constructor (Stream.hs:27-28)."""

    value: A


type GetNext[A] = Callable[[], NextItem[A] | NoMoreItems]
"""``m (NextItem a)``: each call returns the next item."""


class StreamAPI[A](Protocol):
    """Stream items after a point.

    Haskell: ``newtype StreamAPI m blk a = StreamAPI{streamAfter}``
    (Stream.hs:30-56).
    """

    def stream_after[B](self, tip: PointOrOrigin, k: Callable[[RealPoint | GetNext[A]], B]) -> B:
        """Call ``k`` with a function that returns the items after ``tip`` one
        by one, or with the :class:`RealPoint` of ``tip`` when the DB does not
        hold it (the snapshot is newer than the ImmutableDB tip, so the DB was
        truncated). Resources are released when ``k`` returns or raises.

        Haskell: field ``streamAfter`` (Stream.hs:37-56).
        """
        ...


class _ImmutableDBStreamAPI[A]:
    """:class:`StreamAPI` over an ImmutableDB.

    Haskell: the ``StreamAPI`` built by ``streamAPI'`` (Stream.hs:89-122).
    """

    __slots__ = ("_component", "_db", "_should_stop")

    def __init__(
        self,
        should_stop: Callable[[A], NextItem[A] | NoMoreItems],
        component: BlockComponentSpec,
        db: ImmutableDB[Any],
    ) -> None:
        self._should_stop = should_stop
        self._component = component
        self._db = db

    def stream_after[B](self, tip: PointOrOrigin, k: Callable[[RealPoint | GetNext[A]], B]) -> B:
        """Haskell: ``streamAfter`` in ``streamAPI'`` (Stream.hs:99-113)."""
        result = stream_after_point(self._db, self._component, tip)
        if isinstance(result, EmptySlot | WrongHash | NewerThanTip):
            # The snapshot is newer than the ImmutableDB tip.
            return k(missing_block_point(result))
        itr: Iterator[A] = result
        try:
            return k(lambda: self._stream_using(itr))
        finally:
            itr.close()

    def _stream_using(self, itr: Iterator[A]) -> NextItem[A] | NoMoreItems:
        """Haskell: ``streamUsing`` (Stream.hs:115-122)."""
        step = itr.next()
        if isinstance(step, IteratorExhausted):
            return NoMoreItems.NO_MORE_ITEMS
        return self._should_stop(step.value)


def stream_api_with[A](
    should_stop: Callable[[A], NextItem[A] | NoMoreItems],
    component: BlockComponentSpec,
    db: ImmutableDB[Any],
) -> StreamAPI[A]:
    """A :class:`StreamAPI` streaming ``component`` of each block after the
    point (exclusive) to the tip the DB has when streaming starts;
    ``should_stop`` sees each item and may end the stream early.

    Haskell: ``streamAPI'`` (Stream.hs:89-122).
    """
    return _ImmutableDBStreamAPI(should_stop, component, db)


def stream_api(db: ImmutableDB[Any]) -> StreamAPI[Any]:
    """Stream whole blocks (``GET_BLOCK``) and never stop early.

    Haskell: ``streamAPI = streamAPI' (return . NextItem) GetBlock``
    (Stream.hs:84-87).
    """
    return stream_api_with(NextItem, BlockComponent.GET_BLOCK, db)


def stream_all[A, E, S](
    api: StreamAPI[A],
    tip: PointOrOrigin,
    not_found: Callable[[RealPoint], E],
    init: S,
    f: Callable[[A, S], S],
) -> E | S:
    """Fold ``f`` over every item after ``tip``, starting from ``init``; or
    ``not_found`` of the missing point when the DB does not hold ``tip``.

    Haskell: ``streamAll`` (Stream.hs:58-82), an ``ExceptT e m a``.
    """

    def k(next_or_missing: RealPoint | GetNext[A]) -> E | S:
        if isinstance(next_or_missing, RealPoint):
            return not_found(next_or_missing)
        acc = init
        while True:
            item = next_or_missing()
            if isinstance(item, NoMoreItems):
                return acc
            acc = f(item.value, acc)

    return api.stream_after(tip, k)
