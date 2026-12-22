"""``StateStore``: one SQLite file holding the anchor of the large ledger-state maps.

Decision A3 (VNODE-18, Elder 2026-12-22): the account maps (accounts, instant stake,
the DReps, the Shelley-era pointer maps) and the pools' and DReps' delegator sets live
in stdlib ``sqlite3``. The records of ``NewEpochState`` keep their Haskell shape and
CBOR; only the containers behind their ``StateMap``/``StateSet`` fields change.

* **Anchor and diffs.** SQLite holds one version, the anchor (the last flushed one).
  Every newer version is an in-memory diff (``changelog``). ``flush`` writes the
  cumulative diff up to a chosen version in ONE transaction and makes it the anchor;
  versions older than that become unreadable (``StaleVersionError``). That is the
  removed LedgerDB V1's behaviour, not V2's (a V2 forker keeps its duplicated handle
  readable). Decision 1 (2026-12-22) pins versions per forker the V2 way; M7.6.3's
  pinned read views remove ``StaleVersionError``, building on this load/anchor/flush.
  The LedgerDB decides what to flush (the immutable tip: a version k blocks back).
* **Crash safety (criterion 8).** WAL journal, ``synchronous=FULL``: a flush commits
  atomically and is durable once ``flush`` returns, so the store is always exactly one
  flushed version, tagged with the caller's ``label`` (the LedgerDB's point). A crash
  mid-flush leaves the previous version and label. Flushes are batched (how often
  is S6's choice; the removed V1 flushed every 100 immutable blocks, ``V1/Args.hs:26-30``
  at ouroboros-consensus@48e3c4c0d4^; V2 has no flush, it prunes whole states), so the fsync per commit costs nothing measurable; ``NORMAL`` would make a committed
  flush undone by power loss, and the store would then disagree with a LedgerDB
  snapshot written after it.
* **Loading.** A ``NewEpochState`` decoded with a store streams the big maps into it
  (``load_map``/``load_set``); no full map is built in memory. A *fresh* load (the
  whole state, ``loading(fresh=True)``) is written to a staging file next to the store
  (``<store>.loading``: no journal, no fsync, a commit every ``LOAD_CHUNK_ROWS`` rows,
  so neither a WAL nor SQLite's dirty pages grow with the state). Only after the whole
  input decoded is the staging file fsynced, renamed over the store and the directory
  fsynced. A crash at any point leaves either the old store (and a staging file that
  ``StateStore`` deletes when it opens) or the new one; a decode error deletes the
  staging file and leaves the old store untouched. A failure after the rename (the
  directory fsync) raises ``FsError``, as an fs-api operation would; every failure
  before it keeps the old store and goes up as it was raised (``OSError``,
  ``sqlite3.Error``, or ``RuntimeError`` when the old WAL cannot be folded back).
* **Reads.** A point read looks up the diffs and reads the writer connection under one
  hold of the store lock, so a flush on another thread cannot move the anchor between
  the two. Scans (``scan``) run on their own read connection in a read transaction, so
  a scan sees one snapshot even if a flush commits meanwhile (WAL readers do not block
  the writer). A scan of the DReps checks, row by row, that the delegator rows its
  ``DRepState`` views will read were not rewritten since the scan began; if they were,
  it raises ``StaleVersionError`` instead of yielding a newer version's set.

One file per state directory (``FILE_NAME``); the store is a value passed around, not a
global. Haskell has no counterpart file: its maps are in-memory ``Data.Map``s
(docs/specs/gaps/ledger.md, "sqlite under the account maps").

* **Where it lives, and who opens it.** The state directory is the LedgerDB's
  directory, ``<db>/ledger/`` (Haskell mounts the LedgerDB there,
  ``ChainDB/Impl/Args.hs:225``, ``RelativeMountPoint "ledger"``). The store takes no
  lock of its own: the DB root's ``lock`` file (``withLockDB``, ``DbLock.hs:28-38``,
  taken around the whole node run at ``Node.hs:845``; ``with_lock_db`` in vibe, #205)
  covers the tree, so one process owns the store. Inside that process only the
  LedgerDB opens it (once S6 wires it). A tool or test that opens a real DB directory
  must hold ``with_lock_db`` too (stricter than Haskell, where db-analyser takes no
  lock).
* **Names.** Haskell lists snapshots as the ``<number>[_suffix]`` entries of that
  directory (``snapshotFromPath``/``defaultListSnapshots``, ``Snapshots.hs:305-323``).
  ``FILE_NAME``, the staging name and SQLite's ``-wal``/``-shm``/``-journal`` siblings
  start with a letter, so none of them can be taken for a snapshot.
* **Label mismatch on reopen.** If ``label`` is not the point of the snapshot being
  restored (for example the new store survived a failed directory fsync), the store
  is repaired, never refused: rebuilt from the snapshot, or that snapshot is treated
  as invalid and the next older one (in the end genesis) is tried, as
  ``tryNewestFirst`` does (``LedgerDB/API.hs:586-653``). That logic belongs to the
  LedgerDB's open path (M7.6.3/M7.6.9), not to this module.
"""

from __future__ import annotations

import errno
import itertools
import os
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path
from typing import Any

from vibe.cardano.ledger.state_store.changelog import DELETED, Lineage, Node, StaleVersionError
from vibe.cardano.ledger.state_store.rows import MAP_TABLES, SET_TABLES, MapTable, SetTable
from vibe.cardano.ledger.state_store.views import SqliteStateMap, SqliteStateSet
from vibe.cardano.storage.fs.api import FsError, FsErrorPath, FsErrorType, FsPath, MountPoint

__all__ = ["FILE_NAME", "LOAD_CHUNK_ROWS", "SCHEMA_VERSION", "ReaderLease", "StateStore"]

FILE_NAME = "ledger-state-maps.sqlite"
SCHEMA_VERSION = 1
STAGING_SUFFIX = ".loading"  # a fresh load's file, renamed over the store when complete
LOAD_CHUNK_ROWS = 100_000  # rows per commit of a fresh load (bounds SQLite's dirty pages)
_LOAD_BATCH = 8192  # rows per executemany of a fresh load
_SIDE_FILES = ("-wal", "-shm", "-journal")
_PAGE_CACHE_KIB = 16 * 1024  # writer page cache (A8: 16 MiB)
_READER_CACHE_KIB = 2 * 1024
_FETCH = 4096
_IN_CHUNK = 500  # bound parameters per IN (...) query

# (lineage, flushed version, table name, owner, rows changed, keys written)
_Done = tuple[Lineage | None, Node | None, str, bytes, bool, Iterable[bytes]]


def _connect(path: Path, cache_kib: int) -> sqlite3.Connection:
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute(f"PRAGMA cache_size=-{cache_kib}")
    return db


def _connect_staging(path: Path) -> sqlite3.Connection:
    """A fresh load's file: no journal and no fsync until it is complete.

    Nothing reads it before the rename, and a crash or a failed decode discards it, so
    it needs neither a rollback journal nor a WAL (``journal_mode=OFF``: pages go
    straight to the file, written once).
    """
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    db.execute("PRAGMA journal_mode=OFF")
    db.execute("PRAGMA synchronous=OFF")
    db.execute(f"PRAGMA cache_size=-{_PAGE_CACHE_KIB}")
    return db


def _init_schema(db: sqlite3.Connection, path: Path) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value BLOB) WITHOUT ROWID")
    for t in (*MAP_TABLES, *SET_TABLES):
        db.execute(t.ddl())
    r = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
    if r is None:
        db.execute("INSERT INTO meta VALUES ('schema', ?)", (SCHEMA_VERSION,))
    elif r[0] != SCHEMA_VERSION:
        raise RuntimeError(f"{path}: schema {r[0]}, expected {SCHEMA_VERSION}")


def _remove_db_files(path: Path) -> None:
    for suffix in ("", *_SIDE_FILES):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _fsync_path(path: Path, *, directory: bool = False) -> None:
    fd = os.open(path, os.O_RDONLY | (getattr(os, "O_DIRECTORY", 0) if directory else 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


_ERRNO_FS_ERROR_TYPE: dict[int, FsErrorType] = {
    errno.EACCES: FsErrorType.FS_INSUFFICIENT_PERMISSIONS,
    errno.EPERM: FsErrorType.FS_INSUFFICIENT_PERMISSIONS,
    errno.EROFS: FsErrorType.FS_INSUFFICIENT_PERMISSIONS,
    errno.ENOSPC: FsErrorType.FS_DEVICE_FULL,
    errno.EMFILE: FsErrorType.FS_TOO_MANY_OPEN_FILES,
    errno.ENFILE: FsErrorType.FS_TOO_MANY_OPEN_FILES,
    errno.ENOENT: FsErrorType.FS_RESOURCE_DOES_NOT_EXIST,
    errno.ENXIO: FsErrorType.FS_RESOURCE_DOES_NOT_EXIST,
    errno.EEXIST: FsErrorType.FS_RESOURCE_ALREADY_EXIST,
    errno.EBUSY: FsErrorType.FS_RESOURCE_ALREADY_IN_USE,
    errno.EISDIR: FsErrorType.FS_RESOURCE_INAPPROPRIATE_TYPE,
    errno.ENOTDIR: FsErrorType.FS_RESOURCE_INAPPROPRIATE_TYPE,
    errno.EINVAL: FsErrorType.FS_INVALID_ARGUMENT,
    errno.EBADF: FsErrorType.FS_INVALID_ARGUMENT,
    errno.ENAMETOOLONG: FsErrorType.FS_INVALID_ARGUMENT,
    errno.ELOOP: FsErrorType.FS_INVALID_ARGUMENT,
}
"""fs-api's ``ioToFsErrorType`` (``System.FS.API.Types``, Types.hs:421-463, fs-api 0.4.0.0)
for the errnos an ``open``/``fsync``/``rename`` can raise: its errno guards first, then
its guards on the ``IOErrorType`` GHC's ``errnoToIOError`` gives the errno (``EIO`` is
``HardwareFault``, so ``FsOther``). Any other errno is ``FsOther``. M7.2.1's real-disk
``HasFS`` carries the full table (``storage.fs.io.io_to_fs_error_type``); this subset
goes when that lands."""


def _fs_error(e: OSError, path: Path) -> FsError:
    """``e`` as fs-api's ``ioToFsError`` would raise it for ``path`` (Types.hs:395-408).

    The mount point is the store's directory (the LedgerDB's ``<db>/ledger``,
    ``ChainDB/Impl/Args.hs:225``) and the path the store file's name in it.
    """
    kind = FsErrorType.FS_OTHER if e.errno is None else _ERRNO_FS_ERROR_TYPE.get(e.errno)
    return FsError(
        kind or FsErrorType.FS_OTHER,
        FsErrorPath(MountPoint(str(path.parent)), FsPath((path.name,))),
        e.strerror or str(e),
        e.errno,
        False,
    )


def _drop_cached(path: Path) -> None:
    """Drop ``path``'s clean pages from the page cache (Linux; a no-op elsewhere).

    A fresh load writes each page once and never reads it back (keys arrive in key
    order), so the pages it wrote need not stay cached. Dirty pages are not dropped:
    the call starts their writeback and a later call drops them.
    """
    if hasattr(os, "posix_fadvise"):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(fd)


class StateStore:
    """The SQLite anchor of the large ledger-state maps, plus the bookkeeping of their versions."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._staging_path = Path(f"{self._path}{STAGING_SUFFIX}")
        _remove_db_files(self._staging_path)  # a fresh load a crash interrupted
        self._db = _connect(self._path, _PAGE_CACHE_KIB)
        self._lock = threading.RLock()
        self._readers: list[sqlite3.Connection] = []  # idle scan connections
        # every scan connection, idle or leased, with the cursor of its current scan
        self._open_readers: dict[sqlite3.Connection, sqlite3.Cursor | None] = {}
        # per scan connection: held while its scan thread steps or ends it, so a swap
        # on another thread never closes a cursor in the middle of a step
        self._scan_locks: dict[sqlite3.Connection, threading.RLock] = {}
        self._staging = False  # a fresh load is writing the staging file
        self._staged_rows = 0  # rows since the staging file's last commit
        # a fresh load's input progress: where the decoder is (set by the streaming
        # decoders, ``load``) and who is told after each staged batch (``loading``)
        self._position: Callable[[], int] | None = None
        self._consumed: Callable[[int], None] | None = None
        self._serial = 0
        self._epoch = 0
        self._gens: dict[tuple[str, bytes], int] = {}
        self._owners: dict[str, set[bytes]] = {}
        self._in_load = 0
        self._closed = False
        with self._lock:
            _init_schema(self._db, self._path)

    @classmethod
    def open(cls, state_dir: Path | str) -> StateStore:
        """The store of a state directory (created if missing)."""
        d = Path(state_dir)
        d.mkdir(parents=True, exist_ok=True)
        return cls(d / FILE_NAME)

    @property
    def path(self) -> Path:
        return self._path

    # -- bookkeeping used by the changelog -----------------------------------------------

    def next_serial(self) -> int:
        with self._lock:
            self._serial += 1
            return self._serial

    def stamp(self, name: str, owner: bytes) -> tuple[int, int]:
        """(reload epoch, flush generation) of a table or of one owner's rows."""
        return (self._epoch, self._gens.get((name, owner), 0))

    # -- meta ----------------------------------------------------------------------------

    def _meta(self, key: str) -> Any:
        r = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if r is None else r[0]

    @property
    def label(self) -> bytes | None:
        """The caller's tag of the flushed version (the LedgerDB point), or ``None``."""
        with self._lock:
            v = self._meta("label")
        return None if v is None else bytes(v)

    def set_label(self, label: bytes | None) -> None:
        with self._lock:
            self._set_label(label)

    def _set_label(self, label: bytes | None) -> None:
        if label is None:
            self._db.execute("DELETE FROM meta WHERE key = 'label'")
        else:
            self._db.execute("INSERT OR REPLACE INTO meta VALUES ('label', ?)", (label,))

    # -- views ---------------------------------------------------------------------------

    def anchor_map(self, table: MapTable) -> SqliteStateMap[Any, Any]:
        """The flushed version of a whole-table map (a new lineage)."""
        lin = Lineage(self, table, b"", fresh=False)
        return SqliteStateMap(lin.anchor, table)

    def empty_map(self, table: MapTable) -> SqliteStateMap[Any, Any]:
        """An empty map whose first flush replaces the whole table."""
        lin = Lineage(self, table, b"", fresh=True)
        return SqliteStateMap(lin.anchor, table)

    def anchor_set(self, table: SetTable, owner: bytes) -> SqliteStateSet[Any]:
        """The flushed version of one owner's set (a new lineage)."""
        lin = Lineage(self, table, owner, fresh=False)
        return SqliteStateSet(lin.anchor, table)

    def empty_set(self, table: SetTable, owner: bytes) -> SqliteStateSet[Any]:
        """An empty set for ``owner`` whose first flush replaces that owner's rows."""
        lin = Lineage(self, table, owner, fresh=True)
        return SqliteStateSet(lin.anchor, table)

    # -- point reads (anchor) ------------------------------------------------------------

    def read_value(self, table: MapTable, kb: bytes) -> Any:
        cols = ", ".join(c.split()[0] for c in table.columns)
        with self._lock:
            r = self._db.execute(
                f"SELECT {cols} FROM {table.name} WHERE key = ?", (kb,)
            ).fetchone()
        return DELETED if r is None else table.from_row(self, kb, r)

    def has_key(self, table: MapTable, kb: bytes) -> bool:
        with self._lock:
            r = self._db.execute(f"SELECT 1 FROM {table.name} WHERE key = ?", (kb,)).fetchone()
        return r is not None

    def has_member(self, table: SetTable, owner: bytes, mb: bytes) -> bool:
        with self._lock:
            r = self._db.execute(
                f"SELECT 1 FROM {table.name} WHERE owner = ? AND member = ?", (owner, mb)
            ).fetchone()
        return r is not None

    def existing_keys(self, table: MapTable, kbs: Sequence[bytes]) -> set[bytes]:
        """The keys of ``kbs`` present in the anchor (batched point reads)."""
        out: set[bytes] = set()
        with self._lock:
            for i in range(0, len(kbs), _IN_CHUNK):
                chunk = kbs[i : i + _IN_CHUNK]
                q = f"SELECT key FROM {table.name} WHERE key IN ({','.join('?' * len(chunk))})"
                out.update(r[0] for r in self._db.execute(q, chunk))
        return out

    def existing_members(self, table: SetTable, owner: bytes, mbs: Sequence[bytes]) -> set[bytes]:
        """The members of ``mbs`` in ``owner``'s anchor rows (batched)."""
        out: set[bytes] = set()
        with self._lock:
            for i in range(0, len(mbs), _IN_CHUNK):
                chunk = mbs[i : i + _IN_CHUNK]
                q = (
                    f"SELECT member FROM {table.name} WHERE owner = ?"
                    f" AND member IN ({','.join('?' * len(chunk))})"
                )
                out.update(r[0] for r in self._db.execute(q, (owner, *chunk)))
        return out

    def count_rows(self, table: MapTable | SetTable, owner: bytes) -> int:
        with self._lock:
            if isinstance(table, SetTable):
                r = self._db.execute(
                    f"SELECT count(*) FROM {table.name} WHERE owner = ?", (owner,)
                ).fetchone()
            else:
                r = self._db.execute(f"SELECT count(*) FROM {table.name}").fetchone()
        return int(r[0])

    # -- scans ---------------------------------------------------------------------------

    def _reader(self) -> sqlite3.Connection:
        if self._staging:
            # the rows being loaded are in the staging file, not where a reader looks
            raise RuntimeError("scan during a snapshot load")
        if self._readers:
            return self._readers.pop()
        db = _connect(self._path, _READER_CACHE_KIB)
        db.execute("PRAGMA query_only=1")
        self._open_readers[db] = None
        self._scan_locks[db] = threading.RLock()
        return db

    def _track(self, db: sqlite3.Connection, cur: sqlite3.Cursor) -> None:
        """Record a leased reader's scan cursor (``_close_readers`` must reset it)."""
        if db in self._open_readers:
            self._open_readers[db] = cur

    def _fetch(self, db: sqlite3.Connection, cur: sqlite3.Cursor, n: int) -> list[Any]:
        """The next ``n`` rows of a leased scan, stepped under its connection's lock.

        ``_close_readers`` (a fresh load's swap, on the loading thread) takes the same
        lock before it closes the cursor, so the close never lands while this thread is
        inside ``sqlite3_step``: CPython's cursor is not safe against that (a close from
        another thread during the step that returns ``SQLITE_DONE`` crashes the process;
        one during a row step is refused with "Recursive use of cursors", which left the
        connection open and pinning the WAL). Once closed, the next fetch raises
        ``sqlite3.ProgrammingError``: the scan fails instead of mixing in the new file.
        """
        lock = self._scan_locks.get(db)
        if lock is None:
            raise sqlite3.ProgrammingError("scan closed: a fresh load replaced the store")
        with lock:
            return cur.fetchmany(n)

    def scan(self, n: Node) -> Iterator[tuple[bytes, Any]]:
        """Every entry of version ``n`` in key order: the anchor's rows merged with its diffs.

        The diffs and the read snapshot are taken together under the lock, so a flush
        committed while the scan runs does not change what it yields.
        """
        lin = n.lineage
        table = lin.table
        with self._lock:
            self._check_open()
            over = sorted(lin.cumulative(n).items())
            if lin.fresh:
                return _merge(iter(()), over, None, self, None)
            pin = self._pin(table)
            db = self._reader()
            try:
                db.execute("BEGIN")
                if isinstance(table, SetTable):
                    cur = db.execute(
                        f"SELECT member FROM {table.name} WHERE owner = ? ORDER BY member",
                        (lin.owner,),
                    )
                    convert = None
                else:
                    cols = ", ".join(c.split()[0] for c in table.columns)
                    cur = db.execute(f"SELECT key, {cols} FROM {table.name} ORDER BY key")
                    convert = table
                self._track(db, cur)
                first = cur.fetchmany(_FETCH)  # pins the read snapshot now
            except BaseException:
                self._release(db)
                raise
        rows = _rows(first, lambda: self._fetch(db, cur, _FETCH))
        return _merge(rows, over, convert, self, ReaderLease(self, db), pin)

    def _pin(self, table: MapTable | SetTable) -> tuple[int, str, dict[bytes, int]] | None:
        """For a table whose rows hold views of a nested set: the generations they had."""
        nested = getattr(table, "nested", None)
        if nested is None:
            return None
        name = nested.name
        return (self._epoch, name, {o: g for (t, o), g in self._gens.items() if t == name})

    def _release(self, db: sqlite3.Connection) -> None:
        try:
            with self._scan_locks.get(db) or nullcontext():
                if db.in_transaction:
                    db.execute("COMMIT")
        except sqlite3.Error:  # closed under the scan (a fresh load swapped the file)
            with self._lock:
                self._open_readers.pop(db, None)
                self._scan_locks.pop(db, None)
            db.close()
            return
        with self._lock:
            if self._closed or db not in self._open_readers:
                self._open_readers.pop(db, None)
                self._scan_locks.pop(db, None)
                db.close()
            else:
                self._open_readers[db] = None
                self._readers.append(db)

    def _close_readers(self) -> None:
        """Close every scan connection, idle or leased (a leased scan then fails).

        A connection whose scan cursor is still alive only closes when that cursor is
        finalized (``sqlite3_close_v2``), and a pending read keeps its snapshot even
        after ``ROLLBACK``, so it would still pin the WAL: the cursor is closed first
        (which resets its statement), then the transaction ended, then the connection.
        Each under that connection's scan lock (``_fetch``): a scan on another thread
        finishes its current step first. The items are copied first: a lease collected
        during the loop releases its connection, which changes the dict.
        """
        for db, cur in list(self._open_readers.items()):
            with self._scan_locks.get(db) or nullcontext():
                if cur is not None:
                    with suppress(sqlite3.Error):
                        cur.close()
                with suppress(sqlite3.Error):
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                db.close()
        self._open_readers.clear()
        self._scan_locks.clear()
        self._readers.clear()

    # -- loading (snapshot decode) -------------------------------------------------------

    @contextmanager
    def loading(
        self,
        *,
        fresh: bool,
        position: Callable[[], int] | None = None,
        consumed: Callable[[int], None] | None = None,
    ) -> Iterator[None]:
        """A snapshot load, atomic: it replaces the store only if the block completes.

        ``fresh``: the whole state is loaded into an empty store, written to the staging
        file and swapped in at the end (see the module docstring); the label is cleared.
        Otherwise (one table or one owner's set replaced in place) it is one transaction
        on the store. Nested ``loading`` blocks join the outer load. Any failure leaves
        the store as it was; every view made before the load is invalidated either way.

        Input progress (a fresh load only): ``position`` (the decoder's ``offset``, given
        by the streaming decoders for their block) is read after every batch written to
        the staging file and passed to ``consumed`` (given by whoever owns the input,
        ``load.release_behind``: it drops the snapshot's pages the decoder has passed).
        Both hold for their block only.
        """
        with self._lock:
            self._check_open()
            joined = self._in_load > 0
            saved = self._position, self._consumed
            if position is not None:
                self._position = position
            if consumed is not None:
                self._consumed = consumed
            try:
                if joined:
                    self._in_load += 1
                    try:
                        yield
                    finally:
                        self._in_load -= 1
                elif fresh:
                    with self._staged_load():
                        yield
                else:
                    with self._in_place_load():
                        yield
            finally:
                self._position, self._consumed = saved
        if not joined and not fresh:
            self.checkpoint()

    @contextmanager
    def _in_place_load(self) -> Iterator[None]:
        """One table or one owner's set replaced in one transaction on the store."""
        self._db.execute("BEGIN IMMEDIATE")
        self._in_load = 1
        self._invalidate()
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            self._invalidate()
            raise
        else:
            self._db.execute("COMMIT")
        finally:
            self._in_load = 0

    @contextmanager
    def _staged_load(self) -> Iterator[None]:
        """A fresh load into the staging file, swapped in only if the block completes."""
        stage = self._staging_path
        _remove_db_files(stage)
        sdb = _connect_staging(stage)
        live = self._db
        try:
            _init_schema(sdb, stage)
            sdb.execute("BEGIN")
            self._db, self._staging, self._staged_rows = sdb, True, 0
            self._in_load = 1
            self._invalidate()
            yield
            sdb.execute("COMMIT")
        except BaseException:
            self._db = live
            sdb.close()
            _remove_db_files(stage)
            self._invalidate()
            raise
        finally:
            self._in_load = 0
            self._staging = False
        self._db = live
        self._swap_in(sdb, stage)

    def _swap_in(self, sdb: sqlite3.Connection, stage: Path) -> None:
        """Make the complete staging file the store: fsync, rename, fsync the directory.

        Before the rename the old store's WAL is folded back and every connection to it
        closed, so no WAL or shared-memory file of the old database is left beside the
        new one (SQLite would replay a leftover WAL into the new file).

        An ``OSError`` before the rename deletes the staging file and keeps the old
        store; one after it (the directory fsync) leaves the new store open and raises
        ``FsError`` (``_fs_error``), chained from the ``OSError``.
        """
        try:
            sdb.execute("PRAGMA journal_mode=WAL")  # the store's mode, kept in the header
            sdb.close()
            for suffix in _SIDE_FILES:
                Path(f"{stage}{suffix}").unlink(missing_ok=True)
            _fsync_path(stage)
            _drop_cached(stage)
        except BaseException:
            sdb.close()
            _remove_db_files(stage)
            raise
        self._close_readers()
        live, closed, renamed = self._db, False, False
        try:
            busy = live.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            if busy:  # a reader outside this store pins the WAL: keep the old store
                raise RuntimeError(f"{self._path}: WAL busy, the load was not swapped in")
            live.close()
            closed = True
            for suffix in _SIDE_FILES:  # empty after the checkpoint and the last close
                Path(f"{self._path}{suffix}").unlink(missing_ok=True)
            # the removals are durable before the rename can be: after a power loss the
            # new file must never come back beside the old WAL (SQLite would replay it)
            _fsync_path(self._path.parent, directory=True)
            os.replace(stage, self._path)
            renamed = True
            _fsync_path(self._path.parent, directory=True)
        except OSError as e:
            if not renamed:  # the old store is intact: the error goes up as it is
                _remove_db_files(stage)
                raise
            # The new store is in place but the rename may not be durable, so after a
            # power loss the old file can come back. An ``FsError``, as any fs-api
            # operation would raise: the node maps it to DatabaseCorruption (or DiskFull
            # / InsufficientPermissions, ``Exit.hs:141-145``). The clean marker is only
            # withheld for DatabaseCorruption (``Recovery.hs:66-74``), so the label is
            # checked against the snapshot on every open, not only an unclean one.
            raise _fs_error(e, self._path) from e
        except BaseException:
            if not renamed:
                _remove_db_files(stage)
            raise
        finally:  # the new store, or the old one if the rename did not happen
            if closed:
                self._db = _connect(self._path, _PAGE_CACHE_KIB)

    def _invalidate(self) -> None:
        self._epoch += 1
        self._gens.clear()
        self._owners.clear()

    def load_map(self, table: MapTable, entries: Iterable[tuple[bytes, Any]]) -> int:
        """Replace ``table`` with ``entries`` (key blob, value); return the number of keys.

        Equal keys: the last one wins (``INSERT OR REPLACE``), as in ``Map.fromList``.
        """
        cols = len(table.columns)
        to_row = table.to_row
        sql = f"INSERT OR REPLACE INTO {table.name} VALUES (?{', ?' * cols})"
        with self.loading(fresh=False):
            self._db.execute(f"DELETE FROM {table.name}")
            self._insert_rows(sql, ((kb, *to_row(v)) for kb, v in entries))
            if table.nested is not None:
                self._owners.pop(table.nested.name, None)
            return self.count_rows(table, b"")

    def load_set(self, table: SetTable, owner: bytes, members: Iterable[bytes]) -> int:
        """Replace ``owner``'s rows of ``table`` with ``members``; return the number kept."""
        with self.loading(fresh=False):
            self._db.execute(f"DELETE FROM {table.name} WHERE owner = ?", (owner,))
            n = self._insert_rows(
                f"INSERT OR IGNORE INTO {table.name} VALUES (?, ?)", ((owner, m) for m in members)
            )
            self._owners.pop(table.name, None)
            return n if n >= 0 else self.count_rows(table, owner)

    def _insert_rows(self, sql: str, rows: Iterable[tuple[Any, ...]]) -> int:
        """``executemany``; in a fresh load, committed every ``LOAD_CHUNK_ROWS`` rows.

        Returns the rows changed (``rowcount``), or -1 if SQLite did not say.
        """
        cur = self._db.cursor()
        if not self._staging:
            cur.executemany(sql, rows)
            return cur.rowcount
        total = 0
        for batch in itertools.batched(rows, _LOAD_BATCH):
            cur.executemany(sql, batch)
            total = -1 if cur.rowcount < 0 or total < 0 else total + cur.rowcount
            self._staged_rows += len(batch)
            if self._staged_rows >= LOAD_CHUNK_ROWS:
                self._commit_chunk()
            if self._consumed is not None and self._position is not None:
                self._consumed(self._position())  # the input is consumed up to here
        return total

    def _commit_chunk(self) -> None:
        """End a fresh load's chunk: commit (no fsync), drop written pages from the cache."""
        self._db.execute("COMMIT")
        self._db.execute("BEGIN")
        self._staged_rows = 0
        _drop_cached(self._staging_path)

    # -- flush ---------------------------------------------------------------------------

    def flush(
        self,
        maps: Sequence[SqliteStateMap[Any, Any]] = (),
        sets: Mapping[SetTable, Mapping[bytes, Set[Any]]] | None = None,
        *,
        label: bytes | None = None,
        complete_sets: bool = True,
        in_txn: Callable[[sqlite3.Connection], None] | None = None,
    ) -> None:
        """Write the given versions to SQLite in one transaction and make them the anchors.

        ``maps``: store-backed map versions (nested DRep delegator sets included).
        ``sets``: per relation, owner -> that owner's set in the flushed state (a view of
        this store, or any ``Set``, which replaces the owner's rows). With
        ``complete_sets`` every owner on disk that is not listed loses its rows (a
        retired pool). ``label`` tags the new anchor. ``in_txn`` (the sqlite UTxO backend,
        M7.6.3) is called once with the writer connection, after the maps and sets and
        immediately before the label, so its writes commit or roll back with them; an
        exception from it rolls the whole flush back. The callback runs under the store
        lock, inside the commit transaction, and must not open other connections.

        Design provenance: the removed V1's ``flushLedgerDB`` = ``splitForFlushing`` +
        ``bsWrite`` (see ``changelog``). V2, the pinned flavour, has no flush; a version a
        forker pins must stay readable after a flush passes it (decision 1, M7.6.3).
        """
        with self._lock:
            self._check_open()
            if self._in_load:
                raise RuntimeError("flush during a load")
            done: list[_Done] = []
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for m in maps:
                    self._flush_map(m, done)
                for table, owners in (sets or {}).items():
                    for owner, s in owners.items():
                        done.append(self._flush_set(table, owner, s))
                    if complete_sets:
                        gone = self._disk_owners(table) - set(owners)
                        self._db.cursor().executemany(
                            f"DELETE FROM {table.name} WHERE owner = ?", ((o,) for o in gone)
                        )
                        for o in gone:
                            done.append((None, None, table.name, o, True, ()))
                        self._owners[table.name] = set(owners)
                if in_txn is not None:
                    in_txn(self._db)
                if label is not None:
                    self._set_label(label)
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                self._owners.clear()
                raise
            bumped: set[tuple[str, bytes]] = set()
            for _lin, _n, name, owner, changed, _keys in done:
                if changed and (name, owner) not in bumped:
                    bumped.add((name, owner))
                    self._gens[(name, owner)] = self._gens.get((name, owner), 0) + 1
            for lin, n, name, owner, _changed, keys in done:
                if lin is not None and n is not None:
                    lin.advance_anchor(n, keys, self.stamp(name, owner))

    def _flush_map(self, m: SqliteStateMap[Any, Any], done: list[_Done]) -> None:
        if not isinstance(m, SqliteStateMap) or m.node.lineage.store is not self:
            raise TypeError(f"not a map of this store: {m!r}")
        n = m.node
        lin = n.lineage
        table: MapTable = lin.table
        cum = lin.cumulative(n)
        db = self._db
        nested = table.nested
        if lin.fresh:
            db.execute(f"DELETE FROM {table.name}")
            if nested is not None:
                # every owner's rows go: views of them (held in older values) go stale
                for o in self._disk_owners(nested):
                    done.append((None, None, nested.name, o, True, ()))
                db.execute(f"DELETE FROM {nested.name}")
                self._owners.pop(nested.name, None)
        dels = [(kb,) for kb, v in cum.items() if v is DELETED]
        cols = len(table.columns)
        to_row = table.to_row
        db.cursor().executemany(f"DELETE FROM {table.name} WHERE key = ?", dels)
        db.cursor().executemany(
            f"INSERT OR REPLACE INTO {table.name} VALUES (?{', ?' * cols})",
            ((kb, *to_row(v)) for kb, v in cum.items() if v is not DELETED),
        )
        if nested is not None and table.nested_set is not None:
            for kb, v in cum.items():
                if v is DELETED:
                    db.execute(f"DELETE FROM {nested.name} WHERE owner = ?", (kb,))
                    done.append((None, None, nested.name, kb, True, ()))
                else:
                    done.append(self._flush_set(nested, kb, table.nested_set(v)))
        done.append((lin, n, table.name, b"", lin.fresh or bool(cum), cum.keys()))

    def _flush_set(self, table: SetTable, owner: bytes, s: Set[Any]) -> _Done:
        db = self._db
        if (
            isinstance(s, SqliteStateSet)
            and s.node.lineage.store is self
            and s.table is table
            and s.owner == owner
        ):
            n = s.node
            lin = n.lineage
            cum = lin.cumulative(n)
            if lin.fresh:
                db.execute(f"DELETE FROM {table.name} WHERE owner = ?", (owner,))
            db.cursor().executemany(
                f"DELETE FROM {table.name} WHERE owner = ? AND member = ?",
                ((owner, mb) for mb, v in cum.items() if v is DELETED),
            )
            db.cursor().executemany(
                f"INSERT OR IGNORE INTO {table.name} VALUES (?, ?)",
                ((owner, mb) for mb, v in cum.items() if v is not DELETED),
            )
            return (lin, n, table.name, owner, lin.fresh or bool(cum), cum.keys())
        db.execute(f"DELETE FROM {table.name} WHERE owner = ?", (owner,))
        member_blob = table.member_blob
        db.cursor().executemany(
            f"INSERT OR IGNORE INTO {table.name} VALUES (?, ?)",
            ((owner, member_blob(x)) for x in s),
        )
        return (None, None, table.name, owner, True, ())

    def _disk_owners(self, table: SetTable) -> set[bytes]:
        o = self._owners.get(table.name)
        if o is None:
            o = {r[0] for r in self._db.execute(f"SELECT DISTINCT owner FROM {table.name}")}
            self._owners[table.name] = o
        return o

    # -- housekeeping --------------------------------------------------------------------

    def checkpoint(self) -> None:
        """Fold the WAL back into the database file and truncate it."""
        with self._lock:
            if not self._closed and not self._in_load:
                self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def disk_bytes(self) -> int:
        """Database plus WAL and shared-memory files, in bytes."""
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self._path}{suffix}")
            if p.exists():
                total += os.path.getsize(p)
        return total

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError(f"{self._path}: store is closed")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._epoch += 1
            for db in self._readers:
                db.close()
            self._readers.clear()
            self._db.close()

    def __enter__(self) -> StateStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"StateStore({self._path.name})"


class ReaderLease:
    """A scan's read connection, given back to the pool exactly once.

    A generator's ``finally`` never runs if the generator is dropped before its first
    ``next`` (``zip`` over an empty map and a store map does that), which would leave
    the connection in its read transaction, pinning the WAL, until the garbage
    collector closed it. The lease also gives it back when it is collected.
    """

    __slots__ = ("_db", "_store")

    def __init__(self, store: StateStore, db: sqlite3.Connection) -> None:
        self._store = store
        self._db: sqlite3.Connection | None = db

    def release(self) -> None:
        db, self._db = self._db, None
        if db is not None:
            self._store._release(db)

    def __del__(self) -> None:
        self.release()


def _rows(first: list[Any], fetch: Callable[[], list[Any]]) -> Iterator[Any]:
    batch = first
    while batch:
        yield from batch
        batch = fetch()


def _merge(
    rows: Iterator[Any],
    over: list[tuple[bytes, Any]],
    table: MapTable | None,
    store: StateStore,
    lease: ReaderLease | None,
    pin: tuple[int, str, dict[bytes, int]] | None = None,
) -> Iterator[tuple[bytes, Any]]:
    """Anchor rows (ascending key) merged with the cumulative diff (ascending key).

    ``pin`` (a table with nested sets, ``StateStore._pin``): a row's value holds a view
    of its owner's nested rows as they are when the value is built. Built after a flush
    that rewrote them, that view would show a newer version than the scan's, so the
    scan raises ``StaleVersionError`` instead (as the removed V1's ``RewindReadFwdError``
    did; see ``changelog`` for V2's behaviour).
    """
    try:
        from_row = None if table is None else table.from_row
        i = 0
        n_over = len(over)
        row = next(rows, None)
        while row is not None or i < n_over:
            if row is not None and (i >= n_over or row[0] < over[i][0]):
                kb = row[0]
                if from_row is None:
                    v: Any = True
                elif pin is None:
                    v = from_row(store, kb, row[1:])
                else:
                    with store._lock:
                        epoch, name, gens = pin
                        if store._epoch != epoch or store._gens.get((name, kb), 0) != gens.get(
                            kb, 0
                        ):
                            raise StaleVersionError(
                                f"{name}: rewritten by a flush while the scan ran"
                            )
                        v = from_row(store, kb, row[1:])
                yield kb, v
                row = next(rows, None)
                continue
            kb, v = over[i]
            i += 1
            if row is not None and row[0] == kb:
                row = next(rows, None)
            if v is not DELETED:
                yield kb, v
    finally:
        if lease is not None:
            lease.release()
