"""The VolatileDB's in-memory state, its lock and the open-time rebuild.

Mirrors ``Ouroboros.Consensus.Storage.VolatileDB.Impl.State``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/VolatileDB/Impl/State.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``State.hs``).

The state is the index of the blocks and the handle of the file being
appended to. It holds no block bytes: a block is read from its file at its
offset each time a component of it is asked for.

**Locking.** Haskell keeps the state in a ``RAWLock`` (``Control.RAWLock``
of the ``rawlock`` package, which is not vendored; it was extracted from the
in-tree ``Ouroboros.Consensus.Util.MonadSTM.RAWLock``, kept in the vendored
ouroboros-consensus history at the parent of commit ``9913ef54b`` ("Use
hackage ``rawlock``"),
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/MonadSTM/RAWLock.hs``,
cited as ``RAWLock.hs``): any number of readers, at most one appender running
alongside the readers, and a writer with exclusive access. :class:`RAWLock`
is that lock over a :class:`~vibe.core.resource_registry.MaskedCondition`,
each access a ``general_bracket`` (M7.7.12f). It is writer-biased like
Haskell's (RAWLock.hs:10): once a writer waits, new readers and appenders
wait behind it (``acquireReadAccessPure`` and ``acquireAppendAccessPure``
return ``Nothing`` in ``WaitingToWrite``, RAWLock.hs:387-430). Reads of
block bytes take read access, so garbage collection (a writer) never deletes
a file under a reader; ``put_block`` takes append access;
``garbage_collect`` and ``close_db`` take write access.

**Snapshots.** Haskell's state is a persistent value, so the
``STM (a -> b)`` getters (``getBlockInfo``, ``filterByPredecessor``,
``getMaxSlotNo``) return a function over an unchanging snapshot; they read it
with ``RAWLock.read``, which succeeds while a writer waits and retries while
one writes (RAWLock.hs:213-224), so they see the state before or after a
garbage collection, never during one. Here the two maps are ``dict``\\ s
updated in place, copy-on-write: a getter marks the current maps as shared
and returns a function over them, and the next update copies them first.
The getters, the per-block updates of ``put_block`` and the whole body of
``garbage_collect`` (its file removals included) run under
:attr:`VolatileDBEnv.mutex`, so a getter never sees half of an update or of
a collection: during a collection it waits, like Haskell's retry. The
mutex is a :class:`~vibe.core.resource_registry.MaskedLock` (``withMVar``),
so a ``throwTo`` can never leave it held (M7.7.12f, survey row 6d).

**Errors.** As in Haskell, an exception while appending or writing, and an
``UnexpectedFailure`` while reading, close the DB: the state becomes
:class:`DbClosed` carrying the exception (the ``RAWLock.poison``), every
later call raises ``ClosedDBError`` with it as the cause, and the file
handle is closed. File-system errors are re-raised as ``FileSystemError``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass

from vibe.cardano.network.block import MaxSlotNo
from vibe.cardano.storage.fs.api import (
    AllowExisting,
    AppendMode,
    FsError,
    FsPath,
    Handle,
    HasFS,
    mk_fs_path,
    with_file,
)
from vibe.cardano.storage.volatile_db import file_info as FileInfo
from vibe.cardano.storage.volatile_db import index as Index
from vibe.cardano.storage.volatile_db.api import (
    ApiMisuse,
    ClosedDBError,
    FileSystemError,
    UnexpectedFailure,
)
from vibe.cardano.storage.volatile_db.parser import ParsedBlockInfo, parse_block_file
from vibe.cardano.storage.volatile_db.types import (
    BlockOffset,
    BlocksPerFile,
    BlockValidationPolicy,
    DuplicatedBlock,
    FileId,
    InternalBlockInfo,
    InvalidFileNames,
    ParseError,
    ReverseIndex,
    SuccessorsIndex,
    TraceEvent,
    Truncate,
    VolatileDbCodec,
)
from vibe.cardano.storage.volatile_db.util import file_path, insert_map_set, parse_all_fds
from vibe.core.resource_registry import MaskedCondition, MaskedLock, general_bracket

__all__ = [
    "DbClosed",
    "InternalState",
    "OpenState",
    "RAWLock",
    "VolatileDBEnv",
    "add_to_reverse_index",
    "append_open_state",
    "close_open_handles",
    "db_is_open",
    "mk_open_state",
    "mk_open_state_helper",
    "with_open_state",
    "write_open_state",
]

type Tracer = Callable[[TraceEvent], None]


# ---------------------------------------------------------------------------
# The read-append-write lock
# ---------------------------------------------------------------------------


class RAWLock:
    """Readers, one appender alongside them, or one exclusive writer.

    Haskell: ``Control.RAWLock`` (``withReadAccess``, ``withAppendAccess``,
    ``withWriteAccess``), as used by State.hs:126-291; the transitions are
    those of RAWLock.hs:387-483 (see the module docstring). Poisoning is
    kept in the guarded value (:class:`DbClosed`), not in the lock.

    **Throw-safe (M7.7.12f S6, survey row 6a).** Each access is a
    :func:`~vibe.core.resource_registry.general_bracket`, as Haskell's are
    (``withReadAccess`` is a ``bracket``, the other two a
    ``generalBracket``, RAWLock.hs:158-198): the acquire and the release run
    masked and the action in the caller's masking state, so a ``throwTo``
    (a registry cancel at teardown, a linked failure) can no longer leave a
    reader, the appender or the writer counted, or the internal lock held.
    The internal lock and its wait are a
    :class:`~vibe.core.resource_registry.MaskedCondition` (Elder's D3 (a),
    2026-12-30): an acquire that has to wait is interruptible, as a blocking
    ``atomically ... retry`` under ``mask`` is, and the release, one
    ``atomically`` without a ``retry`` in Haskell, never is
    (:func:`_hold_uninterruptibly`). The access functions take the action
    as a function: the ``@contextmanager`` they replace was left suspended,
    and the lock counted, when a throw landed in contextlib's frames.
    """

    __slots__ = ("_appender", "_cond", "_readers", "_writer", "_writers_waiting")

    def __init__(self) -> None:
        self._cond = MaskedCondition()
        self._readers = 0
        self._appender = False
        self._writer = False
        self._writers_waiting = 0

    def with_read_access[A](self, action: Callable[[], A]) -> A:
        """Run ``action`` as a reader. Haskell: ``withReadAccess`` (RAWLock.hs:158-165)."""
        return general_bracket(self._acquire_read, self._release_read, lambda _: action())[0]

    def with_append_access[A](self, action: Callable[[], A]) -> A:
        """Run ``action`` as the appender, alongside readers.

        Haskell: ``withAppendAccess`` (RAWLock.hs:167-183).
        """
        return general_bracket(self._acquire_append, self._release_append, lambda _: action())[0]

    def with_write_access[A](self, action: Callable[[], A]) -> A:
        """Run ``action`` as the writer, alone. Haskell: ``withWriteAccess`` (RAWLock.hs:185-198)."""
        return general_bracket(self._acquire_write, self._release_write, lambda _: action())[0]

    # The acquires run masked (``general_bracket``): a throw can interrupt
    # only the waits, which raise it with the internal lock held again, and
    # the ``with`` releases it. The releases hold the lock uninterruptibly.

    def _acquire_read(self) -> None:
        # ``unsafeAcquireReadAccess`` (RAWLock.hs:254-260): retry while a
        # writer writes or waits.
        cond = self._cond
        with cond:
            while self._writer or self._writers_waiting:
                cond.wait()
            self._readers += 1

    def _release_read(self, _acquired: None, _exit_case: object) -> None:
        # ``unsafeReleaseReadAccess`` (RAWLock.hs:262-271).
        cond = self._cond
        _hold_uninterruptibly(cond)
        try:
            self._readers -= 1
            if self._readers == 0:
                cond.notify_all()
        finally:
            cond.release()

    def _acquire_append(self) -> None:
        # ``unsafeAcquireAppendAccess`` (RAWLock.hs:273-284).
        cond = self._cond
        with cond:
            while self._appender or self._writer or self._writers_waiting:
                cond.wait()
            self._appender = True

    def _release_append(self, _acquired: None, _exit_case: object) -> None:
        # ``unsafeReleaseAppendAccess`` (RAWLock.hs:286-299).
        cond = self._cond
        _hold_uninterruptibly(cond)
        try:
            self._appender = False
            cond.notify_all()
        finally:
            cond.release()

    def _acquire_write(self) -> None:
        # ``unsafeAcquireWriteAccess`` (RAWLock.hs:301-322): announce the
        # writer (``WaitingToWrite``), then retry until readers and the
        # appender are gone. An interrupted wait withdraws the announcement
        # (vibe-only: Haskell leaves it in the ``TVar``; the DB is being
        # closed or poisoned whenever that happens).
        cond = self._cond
        with cond:
            self._writers_waiting += 1
            try:
                while self._writer or self._appender or self._readers:
                    cond.wait()
            except BaseException:
                self._writers_waiting -= 1
                if not self._writers_waiting:
                    cond.notify_all()  # the readers and appenders queued behind it
                raise
            self._writers_waiting -= 1
            self._writer = True

    def _release_write(self, _acquired: None, _exit_case: object) -> None:
        # ``unsafeReleaseWriteAccess`` (RAWLock.hs:324-334).
        cond = self._cond
        _hold_uninterruptibly(cond)
        try:
            self._writer = False
            cond.notify_all()
        finally:
            cond.release()


def _hold_uninterruptibly(cond: MaskedCondition) -> None:
    """Take ``cond``'s lock in a masked release, whatever throw is deferred meanwhile.

    A release is one ``atomically`` without a ``retry`` in Haskell, which a
    ``throwTo`` cannot interrupt even under ``mask``; a :class:`MaskedLock`
    acquire that waits is interruptible, which would leave the count behind.
    The lock's holders run a few bytecodes (masked, waiting only in
    ``cond.wait``, which lets go of it), so this polls ``try_acquire``.
    """
    while not cond.try_acquire():
        time.sleep(_RELEASE_POLL_S)


_RELEASE_POLL_S = 0.0001
"""How often :func:`_hold_uninterruptibly` retries a contended lock, seconds."""


# ---------------------------------------------------------------------------
# State types (State.hs:69-113)
# ---------------------------------------------------------------------------


class OpenState:
    """The state of an open DB.

    Haskell: ``data OpenState blk h`` (State.hs:91-113).

    Attributes:
        write_handle: The only open file, appended to (``currentWriteHandle``).
        write_path: Its path (``currentWritePath``).
        write_id: Its file id (``currentWriteId``).
        write_offset: Its size, where the next block goes (``currentWriteOffset``).
        current_map: The contents of each file (``currentMap``).
        rev_map: Where each block is, by hash (``currentRevMap``).
        succ_map: The successors of each block (``currentSuccMap``).
        max_slot_no: The highest stored slot (``currentMaxSlotNo``), the cached
            ``max_slot_no_in_files`` of ``current_map``.
        shared: Whether a getter has handed out ``rev_map``/``succ_map``;
            the next update copies them first (see the module docstring).
    """

    __slots__ = (
        "current_map",
        "max_slot_no",
        "rev_map",
        "shared",
        "succ_map",
        "write_handle",
        "write_id",
        "write_offset",
        "write_path",
    )

    def __init__(
        self,
        write_handle: Handle[object],
        write_path: FsPath,
        write_id: FileId,
        write_offset: int,
        current_map: Index.Index,
        rev_map: ReverseIndex,
        succ_map: SuccessorsIndex,
        max_slot_no: MaxSlotNo,
    ) -> None:
        self.write_handle = write_handle
        self.write_path = write_path
        self.write_id = write_id
        self.write_offset = write_offset
        self.current_map = current_map
        self.rev_map = rev_map
        self.succ_map = succ_map
        self.max_slot_no = max_slot_no
        self.shared = False

    def own_maps(self) -> None:
        """Copy ``rev_map``/``succ_map`` if a getter holds them. Call under
        :attr:`VolatileDBEnv.mutex`, before changing either.
        """
        if self.shared:
            self.rev_map = dict(self.rev_map)
            self.succ_map = dict(self.succ_map)
            self.shared = False


@dataclass(frozen=True, slots=True)
class DbClosed:
    """The DB is closed. ``poison`` is the exception that closed it, ``None``
    after ``close_db``.

    Haskell: ``InternalState`` constructor ``DbClosed`` (State.hs:82-85),
    together with the poisoned ``RAWLock`` (State.hs:169-171, 262-264).
    """

    poison: BaseException | None = None


type InternalState = OpenState | DbClosed
"""Haskell: ``data InternalState blk h = DbClosed | DbOpen !(OpenState blk h)``
(State.hs:82-85)."""


def db_is_open(st: InternalState) -> bool:
    """Haskell: ``dbIsOpen`` (State.hs:87-89)."""
    return isinstance(st, OpenState)


class VolatileDBEnv[H, Blk]:
    """What every operation needs.

    Haskell: ``data VolatileDBEnv m blk`` (State.hs:73-80); ``varInternalState``
    is :attr:`state` guarded by :attr:`lock` and :attr:`mutex`.
    """

    __slots__ = (
        "check_integrity",
        "codec",
        "has_fs",
        "lock",
        "max_blocks_per_file",
        "mutex",
        "state",
        "tracer",
    )

    def __init__(
        self,
        has_fs: HasFS[H],
        state: InternalState,
        max_blocks_per_file: BlocksPerFile,
        check_integrity: Callable[[Blk], bool],
        codec: VolatileDbCodec[Blk, object],
        tracer: Tracer | None,
    ) -> None:
        self.has_fs = has_fs
        self.state: InternalState = state
        self.lock = RAWLock()
        self.mutex = MaskedLock()
        self.max_blocks_per_file = max_blocks_per_file
        self.check_integrity = check_integrity
        self.codec = codec
        self.tracer = tracer

    def trace(self, event: TraceEvent) -> None:
        if self.tracer is not None:
            self.tracer(event)

    def open_state(self) -> OpenState:
        """The open state, or ``ClosedDBError`` (with the poison as cause)."""
        st = self.state
        if isinstance(st, DbClosed):
            raise ClosedDBError(st.poison)
        return st

    def poison(self, ex: BaseException) -> OpenState | None:
        """Close the DB because of ``ex``; the state it replaced, if it was
        open. The first poison wins.

        Haskell: ``RAWLock.poison`` (State.hs:169-171, 262-264).
        """
        with self.mutex:
            st = self.state
            if isinstance(st, DbClosed):
                return None
            self.state = DbClosed(ex)
            return st


# ---------------------------------------------------------------------------
# State helpers (State.hs:115-301)
# ---------------------------------------------------------------------------


def _modify_open_state[H, Blk, A](
    append: bool,
    env: VolatileDBEnv[H, Blk],
    mod_st: Callable[[HasFS[H], OpenState], A],
) -> A:
    """Run ``mod_st`` on the open state with append or write access; on any
    exception except ``ApiMisuse``, close the DB and re-raise (a file-system
    error as ``FileSystemError``).

    Haskell: ``modifyOpenState`` (State.hs:125-197) inside ``wrapFsError``.
    """

    def body() -> A:
        ost = env.open_state()
        try:
            return mod_st(env.has_fs, ost)
        except ApiMisuse:
            raise
        except BaseException as ex:
            env.poison(ex)
            with suppress(FsError):
                close_open_handles(env.has_fs, ost)
            if isinstance(ex, FsError):
                raise FileSystemError(ex) from ex
            raise

    lock = env.lock
    return lock.with_append_access(body) if append else lock.with_write_access(body)


def append_open_state[H, Blk, A](
    env: VolatileDBEnv[H, Blk], mod_st: Callable[[HasFS[H], OpenState], A]
) -> A:
    """Append to the open state; reads run concurrently.

    Haskell: ``appendOpenState`` (State.hs:199-209).
    """
    return _modify_open_state(True, env, mod_st)


def write_open_state[H, Blk, A](
    env: VolatileDBEnv[H, Blk], mod_st: Callable[[HasFS[H], OpenState], A]
) -> A:
    """Write the open state, excluding readers and appenders.

    Haskell: ``writeOpenState`` (State.hs:211-221).
    """
    return _modify_open_state(False, env, mod_st)


def with_open_state[H, Blk, R](
    env: VolatileDBEnv[H, Blk], action: Callable[[HasFS[H], OpenState], R]
) -> R:
    """Run ``action`` with read access. An ``UnexpectedFailure`` (a
    file-system error included, re-raised as ``FileSystemError``) closes the
    DB; any other exception leaves it open.

    Haskell: ``withOpenState`` (State.hs:223-291).
    """

    def body() -> R:
        ost = env.open_state()
        try:
            try:
                return action(env.has_fs, ost)
            except FsError as e:
                raise FileSystemError(e) from e
        except UnexpectedFailure as ex:
            # "Close the last open handles we know about" (State.hs:262-277).
            cur = env.poison(ex)
            with suppress(FsError):
                close_open_handles(env.has_fs, cur if cur is not None else ost)
            raise

    return env.lock.with_read_access(body)


def close_open_handles[H](has_fs: HasFS[H], ost: OpenState) -> None:
    """Close the write handle; idempotent.

    Haskell: ``closeOpenHandles`` (State.hs:293-301).
    """
    has_fs.h_close(ost.write_handle)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Opening: rebuild the state from the files (State.hs:303-519)
# ---------------------------------------------------------------------------


def mk_open_state[H, Blk](
    codec: VolatileDbCodec[Blk, object],
    has_fs: HasFS[H],
    check_integrity: Callable[[Blk], bool],
    validation_policy: BlockValidationPolicy,
    tracer: Tracer | None,
    max_blocks_per_file: BlocksPerFile,
) -> OpenState:
    """List the DB directory, report names without a file id, and parse the
    rest in file-id order.

    Haskell: ``mkOpenState`` (State.hs:303-343).
    """
    db_dir = mk_fs_path([])
    has_fs.create_directory_if_missing(True, db_dir)
    all_files = [mk_fs_path([name]) for name in sorted(has_fs.list_directory(db_dir))]
    valid, invalid = parse_all_fds(all_files)
    if invalid and tracer is not None:
        tracer(InvalidFileNames(tuple(invalid)))
    return mk_open_state_helper(
        codec, has_fs, check_integrity, validation_policy, tracer, max_blocks_per_file, valid
    )


def mk_open_state_helper[H, Blk](
    codec: VolatileDbCodec[Blk, object],
    has_fs: HasFS[H],
    check_integrity: Callable[[Blk], bool],
    validation_policy: BlockValidationPolicy,
    tracer: Tracer | None,
    max_blocks_per_file: BlocksPerFile,
    files: list[tuple[FileId, FsPath]],
) -> OpenState:
    """Parse every file (truncating at a parse error or a duplicate), build
    the three indices, and open the file to append to: the last file if it is
    not full, else a new one after it (``blocks-0.dat`` for an empty DB).

    Haskell: ``mkOpenStateHelper`` (State.hs:352-450).
    """

    def truncate_error(file: FsPath, e: ParseError, offset: BlockOffset) -> None:
        # State.hs:438-450: the parser's read handle is closed; truncate
        # through a fresh append handle.
        if tracer is not None:
            tracer(Truncate(e, file, offset))
        with with_file(has_fs, file, AppendMode(AllowExisting.ALLOW_EXISTING)) as h:
            has_fs.h_truncate(h, offset)

    current_map = Index.empty()
    rev_map: ReverseIndex = {}
    succ_map: SuccessorsIndex = {}
    for fd, file in files:
        parsed, m_err = parse_block_file(codec, has_fs, check_integrity, validation_policy, file)
        if m_err is not None:
            truncate_error(file, *m_err)
        accepted, m_err2 = add_to_reverse_index(file, rev_map, parsed)
        if m_err2 is not None:
            truncate_error(file, *m_err2)
        current_map = Index.insert(
            fd,
            FileInfo.from_parsed_block_infos(
                (p.block_info.slot_no, p.block_info.hash) for p in accepted
            ),
            current_map,
        )
        for p in accepted:
            insert_map_set(p.block_info.prev_hash, p.block_info.hash, succ_map)

    last = Index.last_file(current_map)
    if last is None:
        write_id, current_map2 = 0, Index.insert(0, FileInfo.empty(), current_map)
    elif FileInfo.is_full(max_blocks_per_file, last[1]):
        write_id = last[0] + 1
        current_map2 = Index.insert(write_id, FileInfo.empty(), current_map)
    else:
        write_id, current_map2 = last[0], current_map

    write_path = file_path(write_id)
    write_handle = has_fs.h_open(write_path, AppendMode(AllowExisting.ALLOW_EXISTING))
    try:
        write_offset = has_fs.h_get_size(write_handle)
    except BaseException:
        has_fs.h_close(write_handle)
        raise
    return OpenState(
        write_handle=write_handle,  # type: ignore[arg-type]
        write_path=write_path,
        write_id=write_id,
        write_offset=write_offset,
        current_map=current_map2,
        rev_map=rev_map,
        succ_map=succ_map,
        max_slot_no=FileInfo.max_slot_no_in_files(Index.elems(current_map)),
    )


def add_to_reverse_index(
    file: FsPath, rev_map: ReverseIndex, parsed: list[ParsedBlockInfo]
) -> tuple[list[ParsedBlockInfo], tuple[ParseError, BlockOffset] | None]:
    """Insert each parsed block of ``file`` into ``rev_map`` (in place). Stop
    at the first hash already present (in an earlier file or earlier in this
    one) with ``DuplicatedBlock`` and that block's offset.

    Returns the accepted prefix of ``parsed`` and the error, if any.

    Haskell: ``addToReverseIndex`` (State.hs:452-519).
    """
    accepted: list[ParsedBlockInfo] = []
    for p in parsed:
        h = p.block_info.hash
        existing = rev_map.get(h)
        if existing is not None:
            return accepted, (DuplicatedBlock(h, existing.file, file), p.block_offset)
        rev_map[h] = InternalBlockInfo(
            file=file,
            block_offset=p.block_offset,
            block_size=p.block_size,
            block_info=p.block_info,
            nested_ctxt=p.nested_ctxt,
        )
        accepted.append(p)
    return accepted, None
