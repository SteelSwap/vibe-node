"""The state of an open ImmutableDB: the chunk being written, its write
handles and offsets, the tip and the index.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.State``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/State.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``State.hs``).

Besides the record and the helpers that create and dispose of it, this
module holds the environment (:class:`ImmutableDBEnv`) and the accessors
every operation goes through (:func:`get_open_state`,
:func:`modify_open_state`, :func:`with_open_state`).

Concurrency is Haskell's ``StrictSVar`` discipline (State.hs:139-280), not a
read-write lock: a writer *takes* the state (``env.lock``) for the whole
modification and *puts* the new state when done; a reader reads the last
state put, without waiting, so reads run concurrently with an append and see
the state from before it. An :class:`OpenState` is immutable and replaced as a
whole, so that read is one reference load. ``env.lock`` is a
:class:`~vibe.core.resource_registry.MaskedLock`: taking the ``SVar`` is
masked, as ``modifySVar``'s ``takeSVar`` is, so a ``throwTo`` (a teardown
cancel, a signal relayed to the main thread) can never leave it taken
(M7.7.12f, survey row 6e).
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.network.block import Origin
from vibe.cardano.storage.fs.api import AllowExisting, AppendMode, Handle, HasFS
from vibe.cardano.storage.immutable_db.api import (
    ApiMisuse,
    ClosedDBError,
    SecondaryOffset,
    Tip,
    UnexpectedFailure,
)
from vibe.cardano.storage.immutable_db.cache import CacheConfig
from vibe.cardano.storage.immutable_db.chunks import ChunkInfo, ChunkNo
from vibe.cardano.storage.immutable_db.index import Index
from vibe.cardano.storage.immutable_db.util import (
    fs_path_chunk_file,
    fs_path_secondary_index_file,
    wrap_fs_error,
)
from vibe.core.resource_registry import MaskedLock

__all__ = [
    "DB_CLOSED",
    "DbClosed",
    "DbOpen",
    "ImmutableDBEnv",
    "InternalState",
    "ModifyOpenState",
    "OpenState",
    "clean_up",
    "close_open_handles",
    "get_open_state",
    "mk_open_state",
    "modify_open_state",
    "with_open_state",
]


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


# ---------------------------------------------------------------------------
# The environment and the guarded accessors (State.hs:53-71, 139-280)
# ---------------------------------------------------------------------------


class DbClosed(enum.Enum):
    """The ``DbClosed`` constructor of ``InternalState`` (State.hs:64-67)."""

    DB_CLOSED = "DbClosed"


DB_CLOSED = DbClosed.DB_CLOSED


@dataclass(frozen=True, slots=True)
class DbOpen[H]:
    """The ``DbOpen`` constructor of ``InternalState`` (State.hs:64-67)."""

    open_state: OpenState[H]


type InternalState[H] = DbClosed | DbOpen[H]
"""Haskell: ``data InternalState m blk h = DbClosed | DbOpen !(OpenState m blk h)``
(State.hs:64-67)."""


@dataclass(eq=False, slots=True)
class ImmutableDBEnv[H, Blk]:
    """What every ImmutableDB operation needs.

    ``internal_state`` with ``lock`` is Haskell's ``varInternalState ::
    StrictSVar``: :func:`modify_open_state` holds ``lock`` while it runs (the
    ``takeSVar``), readers load ``internal_state`` without it (the
    ``readSVarSTM``). ``codec_config`` is the block codec, an
    :class:`~.impl.ImmutableDbCodec` (Haskell's ``CodecConfig blk`` together
    with the class instances it selects).

    Haskell: ``ImmutableDBEnv{hasFS, varInternalState, checkIntegrity,
    chunkInfo, tracer, cacheConfig, codecConfig}`` (State.hs:53-62).
    """

    has_fs: HasFS[H]
    internal_state: InternalState[H]
    check_integrity: Callable[[Blk], bool]
    chunk_info: ChunkInfo
    tracer: Callable[[object], None] | None
    cache_config: CacheConfig
    codec_config: Any
    lock: MaskedLock = field(default_factory=MaskedLock)


def get_open_state[H, Blk](env: ImmutableDBEnv[H, Blk]) -> tuple[HasFS[H], OpenState[H]]:
    """The file system and the last state put; raises :class:`~.api.ClosedDBError`
    if the DB is closed.

    Haskell: ``getOpenState`` (State.hs:139-159).
    """
    st = env.internal_state
    if isinstance(st, DbClosed):
        raise ClosedDBError()
    return env.has_fs, st.open_state


class ModifyOpenState[H]:
    """The state a modification works on (Haskell's ``StateT`` over
    ``OpenState``) and the states it created along the way, so that their
    handles can be released if it fails (Haskell's ``WithTempRegistry``).

    Haskell: ``type ModifyOpenState m blk h = StateT (OpenState m blk h)
    (WithTempRegistry (OpenState m blk h) m)`` (State.hs:161-163).
    """

    __slots__ = ("_created", "_state")

    def __init__(self, ost: OpenState[H]) -> None:
        self._state = ost
        self._created: list[OpenState[H]] = []

    def get(self) -> OpenState[H]:
        """``get``."""
        return self._state

    def put(self, ost: OpenState[H]) -> None:
        """``put``: ``ost``'s handles now belong to the modification."""
        self._state = ost
        self._created.append(ost)


def modify_open_state[H, Blk, R](
    env: ImmutableDBEnv[H, Blk], action: Callable[[HasFS[H], ModifyOpenState[H]], R]
) -> R:
    """Run ``action`` on the open state, holding the state exclusively, and
    put the state it leaves.

    Raises :class:`~.api.ClosedDBError` if the DB is closed. File-system
    errors become :class:`~.api.FileSystemError`. On any exception other than
    an :class:`~.api.ApiMisuse` the DB is closed (``DbClosed``, and the
    original state cleaned up), as a half-done modification may have left the
    files inconsistent; on an ``ApiMisuse`` the original state stays. Either
    way, handles of states the action created are closed.

    Haskell: ``modifyOpenState`` (State.hs:165-226), with
    ``modifyWithTempRegistry`` and ``wrapFsError``.
    """
    with env.lock:
        st = env.internal_state
        if isinstance(st, DbClosed):
            raise ClosedDBError()
        original = st.open_state
        mod = ModifyOpenState(original)
        try:
            with wrap_fs_error():
                result = action(env.has_fs, mod)
        except BaseException as e:
            for created in mod._created:
                close_open_handles(env.has_fs, created)
            if not isinstance(e, ApiMisuse):
                env.internal_state = DB_CLOSED
                clean_up(env.has_fs, original)
            raise
        env.internal_state = DbOpen(mod.get())
        return result


def with_open_state[H, Blk, R](
    env: ImmutableDBEnv[H, Blk], action: Callable[[HasFS[H], OpenState[H]], R]
) -> R:
    """Run the read ``action`` on the last state put, without taking it.

    Raises :class:`~.api.ClosedDBError` if the DB is closed. File-system
    errors become :class:`~.api.FileSystemError`. An
    :class:`~.api.UnexpectedFailure` closes the DB before it propagates; an
    :class:`~.api.ApiMisuse` or any other exception leaves it open.

    Haskell: ``withOpenState`` (State.hs:228-280), with ``tryImmutableDB``
    (Util.hs:120-133).
    """
    has_fs, ost = get_open_state(env)
    try:
        with wrap_fs_error():
            return action(has_fs, ost)
    except UnexpectedFailure:
        _shut_down(env)
        raise


def _shut_down[H, Blk](env: ImmutableDBEnv[H, Blk]) -> None:
    """``shutDown`` of ``withOpenState`` (State.hs:273-277): swap in
    ``DbClosed`` and clean up the state that was open.
    """
    with env.lock:
        st = env.internal_state
        env.internal_state = DB_CLOSED
    if isinstance(st, DbOpen):
        with wrap_fs_error():
            clean_up(env.has_fs, st.open_state)
