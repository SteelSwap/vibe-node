"""Blocks chain selection already holds in memory, by hash.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.BlockCache``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/BlockCache.hs:24-33),
ouroboros-consensus 5.5.0.0 (88ae3dbc). Plan module 6.6 (m7.6.6a).

``chainSelSync`` passes the block it is adding as a one-block cache
(``BlockCache.singleton b``), so ``LedgerDB.validateFork`` applies it by
value instead of reading it back from the VolatileDB it was just written to.

The cache is a read-only :class:`~collections.abc.Mapping` from header hash
to block, which is what ``V2LedgerDB.validate_fork`` takes as its
``block_cache`` (``BlockCache.lookup`` there is ``Mapping.get``).
"""

# Haskell counterpart: Ouroboros.Consensus.Storage.ChainDB.Impl.BlockCache. An
# implementation module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

__all__ = ["BlockCache", "cache_block", "empty", "lookup", "singleton"]


class BlockCache[Blk](Mapping[bytes, Blk]):
    """An immutable map from header hash to block.

    Haskell: ``newtype BlockCache blk = BlockCache (Map (HeaderHash blk) blk)`` (BlockCache.hs:22).
    """

    __slots__ = ("_blocks",)

    def __init__(self, blocks: Mapping[bytes, Blk] | None = None) -> None:
        self._blocks: dict[bytes, Blk] = dict(blocks or {})

    def __getitem__(self, h: bytes) -> Blk:
        return self._blocks[h]

    def __iter__(self) -> Iterator[bytes]:
        return iter(self._blocks)

    def __len__(self) -> int:
        return len(self._blocks)

    def __repr__(self) -> str:
        return f"BlockCache({len(self._blocks)} blocks)"


def _block_hash(blk: Any) -> bytes:
    """``blockHash`` of a block: its header's hash."""
    return blk.get_header_fields().hash  # type: ignore[no-any-return]


def empty() -> BlockCache[Any]:
    """Haskell: ``empty`` (BlockCache.hs:24-25)."""
    return BlockCache()


def singleton[Blk](blk: Blk) -> BlockCache[Blk]:
    """Haskell: ``singleton blk = cacheBlock blk empty`` (BlockCache.hs:27-28)."""
    return cache_block(blk, BlockCache())


def cache_block[Blk](blk: Blk, cache: BlockCache[Blk]) -> BlockCache[Blk]:
    """A new cache that also holds ``blk`` (an older entry with its hash is replaced).

    Haskell: ``cacheBlock`` (BlockCache.hs:30-31), ``Map.insert (blockHash blk)``.
    """
    blocks = dict(cache)
    blocks[_block_hash(blk)] = blk
    return BlockCache(blocks)


def lookup[Blk](h: bytes, cache: BlockCache[Blk]) -> Blk | None:
    """Haskell: ``lookup`` (BlockCache.hs:33-34)."""
    return cache.get(h)
