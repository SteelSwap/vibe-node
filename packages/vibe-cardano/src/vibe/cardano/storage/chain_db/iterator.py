"""ChainDB iterator contract: ``Iterator``, ``IteratorResult``, ``UnknownRange``.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Iterator`` and ``UnknownRange``, the "Iterator API" section (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:815-949).
An iterator streams a fixed range of blocks across the ImmutableDB and the
VolatileDB; the block-fetch server is its user. Effect mapping as in
:mod:`vibe.cardano.storage.chain_db.api`.

Python cannot give a type and one of its constructors the same name, so the
Haskell type ``IteratorResult blk b`` is spelled
``IteratorExhausted | IteratorResult[B] | IteratorBlockGCed`` and the class
``IteratorResult`` is its middle constructor.

Contract module: imports only the standard library and other contract modules.
Implementation: plan module 6.5 (``Impl/Iterator.hs``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

__haskell_api__ = "Ouroboros.Consensus.Storage.ChainDB.API"

# --- Consumed contract types (see ledger_db/api.py for the convention) -------
type RealPoint = Any  # Ouroboros.Consensus.Block.RealPoint; owner open (m7.2.0 sketch)
type StreamFrom = Any  # Ouroboros.Consensus.Storage.Common.StreamFrom (m7.2.0)

__all__ = [
    "ForkTooOld",
    "Iterator",
    "IteratorBlockGCed",
    "IteratorExhausted",
    "IteratorResult",
    "MissingBlock",
    "UnknownRange",
    "empty_iterator",
    "traverse_iterator",
]


@dataclass(frozen=True, slots=True)
class IteratorExhausted:
    """No more blocks in the range.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.IteratorExhausted`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:849-889).
    """


@dataclass(frozen=True, slots=True)
class IteratorResult[B]:
    """The next block component.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.IteratorResult`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:849-889).
    """

    value: B


@dataclass(frozen=True, slots=True)
class IteratorBlockGCed:
    """The next block was garbage-collected from the VolatileDB before it was read.

    Only happens when streaming an old fork very slowly; the block-fetch
    server turns it into ``BlockGCed``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.IteratorBlockGCed`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:849-889).
    """

    point: RealPoint


class Iterator[B](Protocol):
    """A stream of block components over a range fixed when it was opened.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Iterator`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:819-827).
    """

    async def iterator_next(self) -> IteratorExhausted | IteratorResult[B] | IteratorBlockGCed:
        """The next result.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.iteratorNext`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:820).
        """
        ...

    async def iterator_close(self) -> None:
        """Release the iterator's resources (idempotent).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.iteratorClose`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:821).
        """
        ...


class _EmptyIterator:
    """Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.emptyIterator`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:829-835)."""

    __slots__ = ()

    async def iterator_next(self) -> IteratorExhausted:
        return IteratorExhausted()

    async def iterator_close(self) -> None:
        return None


def empty_iterator() -> Iterator[Any]:
    """An iterator that is exhausted from the start (the stream of an empty ChainDB).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.emptyIterator`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:829-835).
    """
    return _EmptyIterator()


class _TraversedIterator[A, B]:
    """Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.traverseIterator`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:839-847)."""

    __slots__ = ("_f", "_it")

    def __init__(self, f: Callable[[A], Awaitable[B]], it: Iterator[A]) -> None:
        self._f = f
        self._it = it

    async def iterator_next(self) -> IteratorExhausted | IteratorResult[B] | IteratorBlockGCed:
        res = await self._it.iterator_next()
        if isinstance(res, IteratorResult):
            return IteratorResult(await self._f(res.value))
        return res

    async def iterator_close(self) -> None:
        await self._it.iterator_close()


def traverse_iterator[A, B](f: Callable[[A], Awaitable[B]], it: Iterator[A]) -> Iterator[B]:
    """Run ``f`` on each component as ``iterator_next`` yields it; closing either closes both.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.traverseIterator`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:839-847).
    """
    return _TraversedIterator(f, it)


@dataclass(frozen=True, slots=True)
class MissingBlock:
    """The block at ``point`` is not in the ChainDB.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.MissingBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:898-904).
    """

    point: RealPoint


@dataclass(frozen=True, slots=True)
class ForkTooOld:
    """The range forks off before the ImmutableDB tip.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.ForkTooOld`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:898-904).
    """

    stream_from: StreamFrom


type UnknownRange = MissingBlock | ForkTooOld
"""Why ``stream`` could not open an iterator. Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.UnknownRange`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:898-904)."""
