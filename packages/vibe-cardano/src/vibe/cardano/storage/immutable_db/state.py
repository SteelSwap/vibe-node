"""The state of an open ImmutableDB: the chunk being written, its write
handles and offsets, the tip and the index.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.State``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/State.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``State.hs``).

This module holds the record and the helpers that create and dispose of it.
The environment (``ImmutableDBEnv``) and the guarded accessors
(``getOpenState``, ``modifyOpenState``, ``withOpenState``, State.hs:139-280),
which take the DB's read-write lock, arrive with the operations that use
them: open/close in M7.2.2, append and reads in M7.2.3.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.network.block import Origin
from vibe.cardano.storage.fs.api import AllowExisting, AppendMode, Handle, HasFS
from vibe.cardano.storage.immutable_db.api import SecondaryOffset, Tip
from vibe.cardano.storage.immutable_db.chunks import ChunkNo
from vibe.cardano.storage.immutable_db.index import Index
from vibe.cardano.storage.immutable_db.util import (
    fs_path_chunk_file,
    fs_path_secondary_index_file,
)

__all__ = ["OpenState", "clean_up", "close_open_handles", "mk_open_state"]


@dataclass(frozen=True, slots=True)
class OpenState[H]:
    """The ImmutableDB's state while open. Replaced as a whole on change
    (``dataclasses.replace``), as Haskell swaps the record in its ``SVar``.

    Haskell: ``OpenState{currentChunk, currentChunkOffset,
    currentSecondaryOffset, currentChunkHandle, currentPrimaryHandle,
    currentSecondaryHandle, currentTip, currentIndex}`` (State.hs:73-94).

    Attributes:
        current_chunk: The chunk being written.
        current_chunk_offset: Where the next block goes in the chunk file
            (``BlockOffset``).
        current_secondary_offset: Where the next entry goes in the secondary
            index.
        current_chunk_handle: Append handle on the chunk file.
        current_primary_handle: Append handle on the primary index.
        current_secondary_handle: Append handle on the secondary index.
        current_tip: The tip, or ``ORIGIN`` for an empty DB.
        current_index: The (possibly cached) index.
    """

    current_chunk: ChunkNo
    current_chunk_offset: int
    current_secondary_offset: SecondaryOffset
    current_chunk_handle: Handle[H]
    current_primary_handle: Handle[H]
    current_secondary_handle: Handle[H]
    current_tip: Tip | Origin
    current_index: Index[H]


def mk_open_state[H](
    has_fs: HasFS[H],
    index: Index[H],
    chunk: ChunkNo,
    tip: Tip | Origin,
    existing: AllowExisting,
) -> OpenState[H]:
    """Open the three write handles of ``chunk`` in append mode and take the
    write offsets from the chunk and secondary file sizes. On failure the
    handles opened so far are closed.

    Haskell: ``mkOpenState`` (State.hs:100-137); ``WithTempRegistry`` is the
    ``try``/``except`` here.
    """
    opened: list[Handle[H]] = []
    try:
        e_hnd = has_fs.h_open(fs_path_chunk_file(chunk), AppendMode(existing))
        opened.append(e_hnd)
        p_hnd = index.open_primary_index(chunk, existing)
        opened.append(p_hnd)
        s_hnd = has_fs.h_open(fs_path_secondary_index_file(chunk), AppendMode(existing))
        opened.append(s_hnd)
        chunk_offset = has_fs.h_get_size(e_hnd)
        secondary_offset = has_fs.h_get_size(s_hnd)
    except BaseException:
        for h in reversed(opened):
            has_fs.h_close(h)
        raise
    return OpenState(
        current_chunk=chunk,
        current_chunk_offset=chunk_offset,
        current_secondary_offset=secondary_offset,
        current_chunk_handle=e_hnd,
        current_primary_handle=p_hnd,
        current_secondary_handle=s_hnd,
        current_tip=tip,
        current_index=index,
    )


def close_open_handles[H](has_fs: HasFS[H], ost: OpenState[H]) -> None:
    """Close the three write handles; idempotent.

    Haskell: ``closeOpenHandles`` (State.hs:282-289).
    """
    has_fs.h_close(ost.current_chunk_handle)
    has_fs.h_close(ost.current_primary_handle)
    has_fs.h_close(ost.current_secondary_handle)


def clean_up[H](has_fs: HasFS[H], ost: OpenState[H]) -> None:
    """Close the index, then the handles.

    Haskell: ``cleanUp`` (State.hs:291-296).
    """
    ost.current_index.close()
    close_open_handles(has_fs, ost)
