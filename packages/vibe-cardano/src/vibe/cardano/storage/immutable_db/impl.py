"""The ImmutableDB implementation: opening the DB and its operations.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Impl.hs``).

On disk the DB is a directory of chunk triples (Impl.hs:56-85)::

    00000.chunk  00000.primary  00000.secondary
    00001.chunk  00001.primary  00001.secondary
    ...

The arguments and their defaults are final here; the operations are filled
in by the modules named in each ``NotImplementedError``: opening, the tip and
closing in M7.2.2 (validation), appending and reads in M7.2.3 (append and
index cache), streaming in M7.2.4 (iterators). Every operation is
synchronous and blocking.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import Origin
from vibe.cardano.storage.fs.api import HasFS
from vibe.cardano.storage.immutable_db.api import (
    BlockComponentSpec,
    ImmutableDB,
    Iterator,
    MissingBlock,
    SeekBlockError,
    StreamFrom,
    StreamTo,
    Tip,
)
from vibe.cardano.storage.immutable_db.chunks import ChunkInfo
from vibe.cardano.storage.immutable_db.index import CacheConfig
from vibe.cardano.storage.immutable_db.types import ValidationPolicy

__all__ = [
    "DEFAULT_CACHE_CONFIG",
    "ImmutableDBImpl",
    "ImmutableDbArgs",
    "open_db",
]

DEFAULT_CACHE_CONFIG = CacheConfig(past_chunks_to_cache=250, expire_unused_after=5 * 60)
"""250 past chunks (roughly 250 MB) for 5 minutes.

Haskell: the ``cacheConfig`` of ``defaultArgs`` (Impl.hs:167-193).
"""


@dataclass(frozen=True, slots=True)
class ImmutableDbArgs[H, Blk]:
    """Everything :func:`open_db` needs.

    The fields Haskell's ``defaultArgs`` leaves as ``noDefault`` come first and
    are required; the rest carry Haskell's defaults. ``immRegistry`` has no
    Python counterpart (iterators are closed by their caller).

    Haskell: ``ImmutableDbArgs`` (Impl.hs:145-162) and ``defaultArgs``
    (Impl.hs:167-193).

    Attributes:
        has_fs: The file system rooted at the ImmutableDB directory
            (``immHasFS``).
        chunk_info: The chunk geometry (``immChunkInfo``);
            :func:`~.chunks.cardano_chunk_info` for Cardano.
        check_integrity: The integrity check of ``GET_VERIFIED_BLOCK`` and of
            validation (``immCheckIntegrity``).
        codec_config: The block codec configuration (``immCodecConfig``).
        cache_config: The index cache (``immCacheConfig``).
        tracer: Receives the DB's trace events (``immTracer``,
            ``nullTracer`` by default).
        validation_policy: Which chunks to validate on open
            (``immValidationPolicy``).
    """

    has_fs: HasFS[H]
    chunk_info: ChunkInfo
    check_integrity: Callable[[Blk], bool]
    codec_config: object
    cache_config: CacheConfig = DEFAULT_CACHE_CONFIG
    tracer: Callable[[object], None] | None = None
    validation_policy: ValidationPolicy = field(
        default=ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK
    )


class ImmutableDBImpl[Blk]:
    """The :class:`~.api.ImmutableDB` returned by :func:`open_db`.

    Haskell: the ``ImmutableDB`` record built by ``openDBInternal``
    (Impl.hs:253-302) from ``closeDBImpl``, ``getTipImpl``,
    ``getBlockComponentImpl``, ``appendBlockImpl``, ``streamImpl`` and
    ``getBlockAtOrAfterPointImpl``.
    """

    def close_db(self) -> None:
        """Haskell: ``closeDBImpl`` (Impl.hs:305-322)."""
        raise NotImplementedError("M7.2.2 implements close_db (closeDBImpl)")

    def get_tip(self) -> Tip | Origin:
        """Haskell: ``getTipImpl`` (Impl.hs:438-445)."""
        raise NotImplementedError("M7.2.2 implements get_tip (getTipImpl)")

    def get_block_component(
        self, component: BlockComponentSpec, point: RealPoint
    ) -> Any | MissingBlock:
        """Haskell: ``getBlockComponentImpl`` (Impl.hs:447-496)."""
        raise NotImplementedError("M7.2.3 implements get_block_component (getBlockComponentImpl)")

    def append_block(self, block: Blk) -> None:
        """Haskell: ``appendBlockImpl`` (Impl.hs:498-623)."""
        raise NotImplementedError("M7.2.3 implements append_block (appendBlockImpl)")

    def stream(
        self, component: BlockComponentSpec, start: StreamFrom, end: StreamTo
    ) -> Iterator[Any] | MissingBlock:
        """``iterator.stream_impl`` over the DB's environment.

        Haskell: ``streamImpl`` (Impl/Iterator.hs:119-267).
        """
        raise NotImplementedError(
            "M7.2.4 provides iterator.stream_impl (streamImpl); it is wired here "
            "with the DB environment that open_db (M7.2.2) builds"
        )

    def get_block_at_or_after_point(self, point: RealPoint) -> RealPoint | SeekBlockError:
        """Haskell: ``getBlockAtOrAfterPointImpl`` (Impl/Iterator.hs:805-818)."""
        raise NotImplementedError(
            "M7.2.3 implements get_block_at_or_after_point (getBlockAtOrAfterPointImpl)"
        )


def open_db[H, Blk](args: ImmutableDbArgs[H, Blk]) -> ImmutableDB[Blk]:
    """Open (creating if missing) and validate the ImmutableDB.

    Haskell: ``openDB`` (Impl.hs:239-251) via ``openDBInternal``
    (Impl.hs:253-302).
    """
    raise NotImplementedError("M7.2.2 implements open_db (openDB)")
