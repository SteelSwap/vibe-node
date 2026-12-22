"""VolatileDB API: the store of recent blocks, on every fork, by hash.

Mirrors ``Ouroboros.Consensus.Storage.VolatileDB.API``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/VolatileDB/API.hs, cited below as ``API.hs``).
The implementation (``blocks-N.dat`` files, synchronous writes, garbage
collection) is :mod:`vibe.cardano.storage.volatile_db.impl`.

Python shape, as for the ImmutableDB (``docs/specs/gaps/storage.md``): the
``m`` actions are synchronous, thread-safe methods; an ``STM m (a -> b)``
getter returns a function over a consistent snapshot; ``Maybe b`` is
``b | None``.

``ChainHash`` and ``MaxSlotNo`` come from the network contract
(``vibe.cardano.network.block``, plan §2.3 #6) and ``RealPoint`` from
:mod:`vibe.cardano.consensus.block.real_point`. ``BlockComponent`` comes from
the ImmutableDB contract, as both DBs share
``Ouroboros.Consensus.Storage.Common``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields
from typing import Any, Protocol

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import ChainHash, MaxSlotNo
from vibe.cardano.storage.immutable_db.api import BlockComponentSpec

__haskell_api__ = "Ouroboros.Consensus.Storage.VolatileDB.API"

__all__ = [
    "ApiMisuse",
    "BlockInfo",
    "ClosedDBError",
    "CorruptBlockError",
    "FileSystemError",
    "MissingBlockError",
    "ParseError",
    "TrailingDataError",
    "UnexpectedFailure",
    "VolatileDB",
    "VolatileDBError",
    "get_is_member",
    "get_known_block_component",
    "get_predecessor",
    "with_db",
]


@dataclass(frozen=True, slots=True)
class BlockInfo:
    """What the VolatileDB records for each block.

    Exactly the seven Haskell fields: no VRF output or other extras. The
    predecessor of the first block is ``GENESIS_HASH``, never 32 zero bytes.

    Haskell: ``BlockInfo`` (API.hs:152-161): ``biHash``, ``biSlotNo``,
    ``biBlockNo``, ``biPrevHash``, ``biIsEBB``, ``biHeaderOffset`` (Word16),
    ``biHeaderSize`` (Word16).
    """

    hash: bytes
    slot_no: int
    block_no: int
    prev_hash: ChainHash
    is_ebb: bool
    header_offset: int
    header_size: int


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class VolatileDBError(Exception):
    """Haskell: ``VolatileDBError`` (API.hs:168-184)."""

    def __post_init__(self) -> None:
        Exception.__init__(self, *(getattr(self, f.name) for f in fields(self)))  # type: ignore[arg-type]


class ApiMisuse(VolatileDBError):
    """Haskell: ``ApiMisuse`` (API.hs:186-192)."""


@dataclass(eq=False)
class ClosedDBError(ApiMisuse):
    """The DB is closed; ``cause`` is the failure that closed it, if any
    (API.hs:187-191).
    """

    cause: BaseException | None


class UnexpectedFailure(VolatileDBError):
    """Haskell: ``UnexpectedFailure`` (API.hs:194-216)."""


@dataclass(eq=False)
class FileSystemError(UnexpectedFailure):
    """An ``FsError`` from the file system (API.hs:195)."""

    fs_error: Exception


@dataclass(eq=False)
class ParseError(UnexpectedFailure):
    """A block failed to decode (API.hs:197)."""

    path: object
    point: RealPoint
    error: Exception


@dataclass(eq=False)
class TrailingDataError(UnexpectedFailure):
    """Bytes left over after decoding a block (API.hs:199)."""

    path: object
    point: RealPoint
    trailing: bytes


@dataclass(eq=False)
class MissingBlockError(UnexpectedFailure):
    """A block known to be present was not found (API.hs:206)."""

    hash: bytes


@dataclass(eq=False)
class CorruptBlockError(UnexpectedFailure):
    """A block failed the integrity check for ``GET_VERIFIED_BLOCK`` (API.hs:216)."""

    hash: bytes


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------


class VolatileDB[Blk](Protocol):
    """The VolatileDB record.

    Haskell: ``VolatileDB`` record (API.hs:50-145): ``closeDB``,
    ``getBlockComponent``, ``putBlock``, ``filterByPredecessor``,
    ``getBlockInfo``, ``garbageCollect``, ``getMaxSlotNo``.
    """

    def close_db(self) -> None:
        """Close the DB. Idempotent after a manual close."""
        ...

    def get_block_component(self, component: BlockComponentSpec, hash: bytes) -> Any | None:
        """Read ``component`` of the block with ``hash``; ``None`` if absent."""
        ...

    def put_block(self, block: Blk) -> None:
        """Store ``block``; returns after it has been written to disk."""
        ...

    def filter_by_predecessor(self) -> Callable[[ChainHash], frozenset[bytes]]:
        """A function from a predecessor ``ChainHash`` to the hashes of its
        stored successors (empty if none). The predecessor need not be stored.
        """
        ...

    def get_block_info(self) -> Callable[[bytes], BlockInfo | None]:
        """A function from a hash to its :class:`BlockInfo`, ``None`` if absent."""
        ...

    def garbage_collect(self, slot_no: int) -> None:
        """Try to remove blocks with a slot **less than** ``slot_no`` (never
        equal: EBBs share the slot of the next block).
        """
        ...

    def get_max_slot_no(self) -> MaxSlotNo:
        """The highest slot stored, ``NO_MAX_SLOT_NO`` if none. A garbage
        collection recomputes it from the remaining files (VolatileDB/Impl.hs:481-489).
        """
        ...


# ---------------------------------------------------------------------------
# Derived functionality (API.hs:220-270)
# ---------------------------------------------------------------------------


@contextmanager
def with_db[Blk](open_db: Callable[[], VolatileDB[Blk]]) -> Iterator[VolatileDB[Blk]]:
    """Open with ``open_db``, yield the DB, close it on exit (also on error).

    Haskell: ``withDB`` (API.hs:227-234).
    """
    db = open_db()
    try:
        yield db
    finally:
        db.close_db()


def get_is_member[Blk](db: VolatileDB[Blk]) -> Callable[[bytes], bool]:
    """Haskell: ``getIsMember`` (API.hs:236-240)."""
    info = db.get_block_info()
    return lambda h: info(h) is not None


def get_predecessor[Blk](db: VolatileDB[Blk]) -> Callable[[bytes], ChainHash | None]:
    """Haskell: ``getPredecessor`` (API.hs:242-246)."""
    info = db.get_block_info()

    def predecessor(h: bytes) -> ChainHash | None:
        bi = info(h)
        return None if bi is None else bi.prev_hash

    return predecessor


def get_known_block_component[Blk](
    db: VolatileDB[Blk], component: BlockComponentSpec, hash: bytes
) -> Any:
    """Like ``get_block_component`` but raises :class:`MissingBlockError`.

    Haskell: ``getKnownBlockComponent`` and ``mustExist`` (API.hs:248-270).
    """
    found = db.get_block_component(component, hash)
    if found is None:
        raise MissingBlockError(hash)
    return found
