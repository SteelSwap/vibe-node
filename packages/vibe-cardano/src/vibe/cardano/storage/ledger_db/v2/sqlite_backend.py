"""The sqlite UTxO backend: the UTxO table group of the node's single ledger store.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs,
pin ``release-ouroboros-consensus-5.5.0.0``) is the on-disk V2 backend this
mirrors: one table of ``TxInBytes`` keys and ``TxOutBytes`` values
(``UTxOTable``, LSM.hs:124; the byte encodings at :139-170), written by
inserts and deletes (``implDuplicateWithDiffs``, :262-302), read by key
batches (``implRead``, :304-336), by ``LIMIT`` ranges after a key
(``implReadRange``, :338-366) and in batches of 100,000 (``implReadAll``,
:368-379). Where LSM duplicates a table per handle, this store keeps one
committed version and makes older committed versions readable through the
seam's :class:`~vibe.cardano.storage.ledger_db.v2.backend.PinRegistry`
(pin by pre-images); the handle layer above keeps the newer versions as
diffs (handle-style note §3).

:class:`SqliteTableBackend` implements
:class:`~vibe.cardano.storage.ledger_db.v2.backend.TableBackend` on PR #200's
:class:`~vibe.cardano.ledger.state_store.store.StateStore` (Elder's decision
1, 2026-12-22: one sqlite file under ``<db>/ledger/``, one label):

* **One commit, one label.** :meth:`SqliteTableBackend.commit` is
  ``StateStore.flush`` (``state_store/store.py:1167-1254``) with the UTxO
  overlay written by its ``in_txn`` callback: ONE ``BEGIN IMMEDIATE`` writes
  the anchor state's account maps and delegator sets (#200's maps and
  sets), the UTxO rows, the row counts, then the label
  (:meth:`~vibe.cardano.storage.ledger_db.v2.backend.GenLabel.encode`) and
  the anchor's groups (``flush(groups=)``, M7.4.4c, which also retires and
  reaps the unreferenced groups in that transaction). WAL
  and ``synchronous=FULL`` are the store's (``_connect``, ``store.py:354-363``),
  so the commit is durable when it returns.
* **Base check, before the flush and inside its transaction.** Under the
  store lock, which every writer of the store takes, the commit compares
  ``meta``'s label with the base's before it calls ``flush``, and raises
  :class:`~vibe.cardano.storage.ledger_db.v2.backend.BaseSupersededError`
  unless they are equal, so of two commits on one base exactly one wins and
  the other writes nothing. The check comes first because ``flush`` writes
  #200's maps before its callback runs, and a stale map version would fail
  there with #200's ``StaleVersionError`` (``changelog.py``), not the
  seam's error. The callback repeats the check after ``BEGIN IMMEDIATE`` as
  a second guard.
* **Writes.** The old rows of the touched keys are ``SELECT``-ed first
  (``IN`` chunks of #200's ``_IN_CHUNK``, 500), which tells each key's case:
  ``DELETE`` by key for a removed row, ``UPDATE`` for a key on disk,
  ``INSERT`` for a fresh one (never ``INSERT OR REPLACE``: #200's
  follow-up measured 26 µs against 5.4 µs per row), each an ``executemany``
  in chunks of #200's ``_LOAD_BATCH`` (8,192). The same old rows are the
  commit's pre-images: they go to
  :meth:`~vibe.cardano.storage.ledger_db.v2.backend.PinRegistry.capture`
  inside the transaction, on every commit, pinned or not (the reconciliation
  of 2026-12-22).
* **Try-lock.** :meth:`SqliteTableBackend.try_commit` takes #200's store
  lock (``StateStore._lock``, a re-entrant ``_StoreLock``, ``store.py:366``)
  without waiting, with its ``try_acquire`` probe (``tryTakeMVar``), and
  undoes the hold in a ``finally`` with ``release_to``; a blocking
  :meth:`~SqliteTableBackend.commit` takes it with ``with``, its masked
  ``withMVar``. While another holder has it (a commit, or 4.4c's
  epoch-boundary SNAP) ``try_commit`` returns ``None`` having written
  nothing, and the next fold catches up. The lock re-enters for its holder,
  so a non-blocking acquire would succeed on the thread that already holds
  it; ``try_commit`` treats that as busy too.
* **Reads never take the store lock.** :class:`TableBase` reads run on this
  backend's own pool of reader connections (#200's reader pragmas:
  ``_READER_CACHE_KIB``, ``query_only=1``, ``store.py:163``, :761-762), at
  most :data:`READERS` of them with blocking checkout. Each read is one or
  more short read transactions that read the label *C* first, then the
  rows, and end before the read returns (``iter_all`` pages by key,
  ``key > last ORDER BY key LIMIT n``, one transaction per batch, none open
  across a ``yield``); the rows are then corrected with the registry's
  pre-images for ``seen_gen = C``. WAL readers are not blocked by a writer,
  so a read never waits for a commit's fsync or for SNAP.

Scope: the UTxO group only. #200's map and set views keep their own reads
(``StateStore.read_value``/``existing_keys`` on the writer connection, and
``StateStore.scan``'s one read transaction per pass); moving them onto pins
and paging ``scan`` is VNODE-597's. Their rows are written by this
commit, but their pre-images are not captured here; that is VNODE-597's too.
The registry is :class:`~vibe.cardano.storage.ledger_db.v2.reference_store.ReferencePinRegistry`
until VNODE-597's shared module replaces it through ``make_registry``.

``tables`` names the key-value tables the backend owns: :data:`UTXO` in the
node. The conformance kit adds stand-in tables for its account rows (see
:mod:`vibe.cardano.testing.sqlite_backend_harness`); their rows reach the
commit through ``state_parts`` as #200's account rows will.

**The backend checks that the store file is its own.** #200's
``loading(fresh=True)`` builds a new file and renames it over the store
(``_staged_load`` and ``_swap_in``, ``store.py:1015-1107``); the new file has
no ``utxo`` table, and ``_swap_in`` closes only #200's own readers. The
backend records the file's identity (device and inode) on open and checks
it before every commit, on every reader checkout and after opening a
reader: once the file is replaced, every read and commit raises
:class:`StoreMismatchError` and the backend closes its readers, which still
hold the replaced file (a read already inside its transaction when the swap
lands finishes on the replaced file: it began before the swap). A store that
carries a label but no UTxO rows of this backend (``utxo_schema`` and
``rows:utxo`` missing in ``meta``: #200's ``flush`` or ``flush_ledger_state``
with a label, a fresh load followed by a flush) is refused on open and by
:meth:`SqliteTableBackend.committed` with the same error, never adopted as an
empty UTxO. A snapshot restore rebuilds the tables and the UTxO together
and opens the backend after it (handle-style note §11):
:func:`vibe.cardano.storage.ledger_db.v2.sqlite_snapshot.restore_snapshot_into_store`
(module 6.4e, VNODE-730).
"""

from __future__ import annotations

import collections
import itertools
import os
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from vibe.cardano.core_types import TxId, TxIn
from vibe.cardano.ledger.state_store.rows import SetTable

# StateStore internal: public seam in VNODE-597
from vibe.cardano.ledger.state_store.store import (
    _IN_CHUNK,
    _LOAD_BATCH,
    _READER_CACHE_KIB,
    StateStore,
    _connect,
)
from vibe.cardano.ledger.state_store.views import SqliteStateMap
from vibe.cardano.storage.ledger_db.api import StateRef
from vibe.cardano.storage.ledger_db.v2.backend import (
    ABSENT,
    BaseSupersededError,
    GenLabel,
    HandleClosedError,
    PinHandle,
    PinnedBase,
    PinRegistry,
    PreImage,
    TableBase,
)
from vibe.cardano.storage.ledger_db.v2.locks import LockLevel, ordered
from vibe.cardano.storage.ledger_db.v2.reference_store import ReferencePinRegistry

__all__ = [
    "READERS",
    "UTXO",
    "BlobTable",
    "SqliteStateParts",
    "SqliteTableBackend",
    "StoreMismatchError",
    "TxOutBytesDecodeError",
    "from_tx_in_bytes",
    "from_tx_out_bytes",
    "to_tx_in_bytes",
    "to_tx_out_bytes",
]

READERS = 4
"""Pooled reader connections per backend (handle-style note §4.2), checked out blocking."""

_BATCH = 100_000  # rows per ``iter_all`` batch: ``implReadAll``'s 100000 (LSM.hs:375-377)
_LABEL_SQL = "SELECT value FROM meta WHERE key = 'label'"
_META_PUT = "INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value"
_SCHEMA_KEY = "utxo_schema"
_SCHEMA = 1


@dataclass(frozen=True, slots=True)
class BlobTable:
    """vibe-only: one key-value table of the backend: seam name, SQL name, key and value columns.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.UTxOTable`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:124), the table it stands for.
    """

    name: str
    sql: str
    key: str = "k"
    value: str = "v"

    def ddl(self) -> str:
        """``CREATE TABLE`` for the table: a ``BLOB`` primary key, ``WITHOUT ROWID``."""
        return (
            f"CREATE TABLE IF NOT EXISTS {self.sql} ({self.key} BLOB PRIMARY KEY,"
            f" {self.value} BLOB NOT NULL) WITHOUT ROWID"
        )


UTXO = BlobTable("utxo", "utxo", "txin", "txout")
"""The UTxO: ``TxInBytes`` keys and ``TxOutBytes`` values (LSM.hs:139-170), opaque here.

The value contract (VNODE-597, 2026-12-22): a key is the 34-byte ``TxIn``, the
32-byte TxId then the TxIx as a big-endian ``u16``, so the B-tree's byte
order is ``Ord TxIn``. A value is the raw MemPack ``CompactTxOut`` bytes
exactly as ``vibe.cardano.ledger.core.mempack`` produces them (#191, checked
against every entry of a Haskell preview ``tables`` file), WITHOUT the CBOR
bytestring wrapper ``encodeMemPack`` adds in the ``tables`` file and in
``UTxOState``'s map. Values are stored in the era form of the state that
wrote them (:func:`to_tx_out_bytes`) and decoded for the reading state's era
(:func:`from_tx_out_bytes`), as LSM does: its ``implDuplicateWithDiffs``
ignores ``st0`` and has no ``upgradeTables`` (LSM.hs:262-302); the read-era
decode is the upgrade."""


class TxOutBytesDecodeError(RuntimeError):
    """A stored value the reading state's era cannot unpack: Haskell's ``error`` in
    ``fromTxOutBytes`` ("There was an error deserializing a TxOut from the LSM
    backend.", LSM.hs:146-156), which ends the node.
    """


def to_tx_out_bytes(
    state: Any, txout: Any, pack: Callable[[Any, Any], bytes] | None = None
) -> bytes:
    """``toTxOutBytes st txout``: the value's ``indexedPackByteArray`` for ``state``.

    ``pack`` is the ledger's ``IndexedMemPack`` (default: the Cardano one,
    :func:`vibe.cardano.storage.ledger_db.ext_ledger.indexed_pack_tx_out`).
    The LSM backend writes a block's inserts with the state after it
    (``forgetLedgerTables st1``, LSM.hs:298-302).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.toTxOutBytes`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:141-144).
    """
    if pack is None:
        from vibe.cardano.storage.ledger_db.ext_ledger import indexed_pack_tx_out as pack
    return pack(state, txout)


def from_tx_out_bytes(
    state: Any, raw: bytes, unpack: Callable[[Any, bytes], Any] | None = None
) -> Any:
    """``fromTxOutBytes st raw``: unpack a stored value in ``state``'s era.

    ``unpack`` is the ledger's ``IndexedMemPack`` (default: the Cardano one,
    :func:`vibe.cardano.storage.ledger_db.ext_ledger.indexed_unpack_tx_out`,
    which unpacks in the era of the state's telescope tip). A failure is
    :class:`TxOutBytesDecodeError` with Haskell's message (its ``error``).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.fromTxOutBytes`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:146-156),
    called by ``implRead``, ``implReadRange`` and ``implReadAll`` (:304-379).
    """
    if unpack is None:
        from vibe.cardano.storage.ledger_db.ext_ledger import indexed_unpack_tx_out as unpack
    try:
        return unpack(state, raw)
    except Exception as err:
        raise TxOutBytesDecodeError(
            "There was an error deserializing a TxOut from the LSM backend.\n"
            "This will likely result in a restart-crash loop.\n"
            f"The error: {err!r}"
        ) from err


def from_tx_in_bytes(raw: bytes) -> TxIn:
    """A ``utxo`` key back to its ``TxIn``: the 32-byte TxId and the big-endian ``u16`` index.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.fromTxInBytes`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:175-186),
    over ``MemPack BigEndianTxIn`` (ouroboros-consensus-cardano Shelley/Ledger/Ledger.hs:329-356).
    """
    if len(raw) != 34:
        raise ValueError(f"a utxo key is 34 bytes, not {len(raw)}")
    return TxIn(TxId(bytes(raw[:32])), int.from_bytes(raw[32:], "big"))


def to_tx_in_bytes(txin: TxIn) -> bytes:
    """``toTxInBytes``: the 34-byte key (the inverse of :func:`from_tx_in_bytes`).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.toTxInBytes`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:170-173).
    """
    return bytes(txin.transaction_id) + txin.index.to_bytes(2, "big")


class StoreMismatchError(RuntimeError):
    """vibe-only: the store file is not, or is no longer, one whose UTxO this backend holds.

    Raised on open and by ``committed`` for a labelled store with no UTxO
    rows of this backend, and by every read and commit after #200's fresh
    load replaced the file the backend opened. No Haskell counterpart: an
    LSM session owns its directory (``LSM.hs:214-238``).
    """


def _file_id(path: os.PathLike[str] | str) -> tuple[int, int]:
    st = os.stat(path)
    return (st.st_dev, st.st_ino)


@dataclass(frozen=True, slots=True)
class SqliteStateParts:
    """vibe-only: what a commit writes from the anchor state besides the UTxO overlay.

    ``maps`` and ``sets`` are #200's ``flush`` arguments (the state's
    store-backed account maps and its delegator sets; ``ledger_state_store_parts``,
    ``state_store/ledger.py:37-58``, builds them from a ``NewEpochState``).
    ``rows`` are rows of the backend's other tables (``tables``), as
    ``(table, key, value or None)``: the kit's stand-ins for account rows.
    ``groups``, if not ``None``, goes to #200's ``flush(groups=)`` (M7.4.4c):
    the anchor's frozen table groups, recorded as ``meta``'s ``groups`` row in
    the same transaction (``None`` keeps the recorded ones).
    """

    maps: Sequence[SqliteStateMap[Any, Any]] = ()
    sets: Mapping[SetTable, Mapping[bytes, Set[Any]]] | None = None
    complete_sets: bool = True
    rows: tuple[tuple[str, bytes, bytes | None], ...] = ()
    groups: tuple[int, ...] | None = None


def _no_parts(_state: Any) -> SqliteStateParts:
    return SqliteStateParts()


def _rows_key(table: str) -> str:
    return f"rows:{table}"


class _RegistryHold:
    """The registry's pin and this backend's count of it, released together once."""

    __slots__ = ("gen", "handle", "released")

    def __init__(self, gen: int, handle: PinHandle) -> None:
        self.gen = gen
        self.handle = handle
        self.released = False


class _Base:
    """One committed version (unpinned): answers while it is the newest, or while some pin holds it."""

    __slots__ = ("_enc", "_label", "_rows", "_store")

    def __init__(self, be: SqliteTableBackend, label: GenLabel, rows: Mapping[str, int]) -> None:
        self._store = be
        self._label = label
        self._enc = label.encode()
        self._rows = dict(rows)

    @property
    def gen_label(self) -> GenLabel:
        return self._label

    @property
    def rows(self) -> Mapping[str, int]:
        return self._rows

    def _check(self) -> None:
        pass

    def get_many(self, table: str, keys: Sequence[bytes]) -> dict[bytes, bytes]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.implRead`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:304-336)."""
        self._check()
        # StateStore internal: public seam in VNODE-597
        return self._store._get_many(self._label.gen_no, self._enc, table, keys)

    def range_after(self, table: str, start: bytes | None, n: int) -> list[tuple[bytes, bytes]]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.implReadRange`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:338-366)."""
        self._check()
        # StateStore internal: public seam in VNODE-597
        return self._store._range_after(self._label.gen_no, self._enc, table, start, n)

    def iter_all(self, table: str) -> Iterator[list[tuple[bytes, bytes]]]:
        """Pages by key (``key > last``): one ``range_after`` per batch, so one short read per batch.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.implReadAll`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:368-379).
        """
        start: bytes | None = None
        batch = self._store.batch_rows
        while True:
            rows = self.range_after(table, start, batch)
            if not rows:
                return
            yield rows
            start = rows[-1][0]


class _Pinned(_Base):
    """A pin on one version; answers for it until closed."""

    __slots__ = ("_closed", "_hold")

    def __init__(
        self,
        be: SqliteTableBackend,
        label: GenLabel,
        rows: Mapping[str, int],
        hold: _RegistryHold,
    ) -> None:
        super().__init__(be, label, rows)
        self._hold = hold
        self._closed = False

    def _check(self) -> None:
        if self._closed:
            raise HandleClosedError(f"pin on generation {self._label.gen_no} is closed")

    def close(self) -> None:
        """Release the pin (idempotent).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.close`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:89-90).
        """
        if self._closed:
            return
        self._closed = True
        # StateStore internal: public seam in VNODE-597
        self._store._release(self._hold)

    def __enter__(self) -> _Pinned:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class SqliteTableBackend:
    """vibe-only: the sqlite UTxO ``TableBackend`` over PR #200's ``StateStore``.

    ``store`` is the node's one ledger store under ``<db>/ledger/``; the
    backend creates its tables in it, never opens or closes the store, and
    owns only its reader connections (:meth:`close`). ``state_parts`` maps
    the anchor ``StateRef``'s state to what the commit writes besides the
    overlay (:class:`SqliteStateParts`; the node passes one built on #200's
    ``ledger_state_store_parts``). ``make_registry`` builds the pin registry
    (default :class:`~vibe.cardano.storage.ledger_db.v2.reference_store.ReferencePinRegistry`;
    VNODE-597's shared module plugs in here).

    ``hooks`` is test instrumentation (the conformance kit's commit and read
    hooks), empty in the node: ``before_begin`` (at the start of a commit,
    before the store lock), ``before_commit`` (after the commit's last row
    write; the label write and ``COMMIT`` follow), ``after_commit`` (after
    ``COMMIT``, before the new label is recorded as the newest) and
    ``after_rows`` (after a read's transaction ended, before its pre-image
    lookup). ``on_reader`` is called once with each new reader connection
    (the kit's read-transaction log).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.newLSMLedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:214-238), the on-disk handle it stands for; ``V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), the class behind it.
    """

    def __init__(
        self,
        store: StateStore,
        state_parts: Callable[[Any], SqliteStateParts] = _no_parts,
        *,
        tables: Sequence[BlobTable] = (UTXO,),
        batch_rows: int = _BATCH,
        readers: int = READERS,
        make_registry: Callable[[], PinRegistry[bytes]] = ReferencePinRegistry,
        on_reader: Callable[[sqlite3.Connection], None] | None = None,
    ) -> None:
        if readers < 1:
            raise ValueError("a backend needs at least one reader connection")
        self._store = store
        self._state_parts = state_parts
        self._tables = {t.name: t for t in tables}
        self.batch_rows = batch_rows
        self.registry = make_registry()
        self.hooks: dict[str, Callable[[], None]] = {}
        self._on_reader = on_reader
        self._max_readers = readers
        self._idle: list[sqlite3.Connection] = []
        self._all_readers: list[sqlite3.Connection] = []
        self._pool = threading.Condition(threading.Lock())  # leaf: the reader pool
        self._opening = 0  # reader slots reserved by a checkout that is connecting
        self._closed = False
        self._replaced = False  # the store file was replaced under the backend
        self._pins_lock = threading.Lock()  # L3 leaf: the pin counts and the newest label
        self._pins: collections.Counter[int] = collections.Counter()
        # StateStore internal: public seam in VNODE-597
        with store._lock:
            # StateStore internal: public seam in VNODE-597
            db = store._db
            raw = db.execute(_LABEL_SQL).fetchone()
            r = db.execute("SELECT value FROM meta WHERE key = ?", (_SCHEMA_KEY,)).fetchone()
            if raw is not None:  # a labelled store must hold this backend's tables
                self._check_rows_meta(db, schema=r is not None)
            if r is not None and r[0] != _SCHEMA:
                raise RuntimeError(f"{store.path}: utxo schema {r[0]}, expected {_SCHEMA}")
            for t in tables:
                db.execute(t.ddl())
            if r is None:
                db.execute("INSERT INTO meta VALUES (?, ?)", (_SCHEMA_KEY, _SCHEMA))
            self._file = _file_id(store.path)
        self._newest: GenLabel | None = None if raw is None else GenLabel.decode(bytes(raw[0]))

    # --- inspection (the kit) ----------------------------------------------------

    @property
    def store(self) -> StateStore:
        """The ledger store this backend writes into."""
        return self._store

    @property
    def retained_preimages(self) -> int | None:
        """vibe-only: pre-image rows the registry holds, if it can tell."""
        return getattr(self.registry, "retained_rows", None)

    @property
    def newest_preimages(self) -> int:
        """vibe-only: the rows of those that belong to the newest commit (its in-flight protection)."""
        return getattr(self.registry, "newest_rows", 0)

    @contextmanager
    def busy(self) -> Iterator[None]:
        """vibe-only: hold the store lock, as 4.4c's epoch-boundary SNAP does; a ``try_commit`` meanwhile skips."""
        # StateStore internal: public seam in VNODE-597
        with self._store._lock:
            yield

    def close(self) -> None:
        """Close the reader connections (idempotent); the store stays open.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.releaseResources`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:57-58).
        """
        with self._pool:
            self._closed = True
            conns, self._all_readers, self._idle = self._all_readers, [], []
            self._pool.notify_all()
        for db in conns:
            db.close()

    # --- the seam ----------------------------------------------------------------

    def committed(self) -> TableBase | None:
        """The newest committed version as found on open, ``None`` for an empty store.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.tryNewestFirst`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:586-653), the check it serves.
        """
        with self._read_txn() as db:
            raw = db.execute(_LABEL_SQL).fetchone()
            if raw is None:
                return None
            rows = self._check_rows_meta(db, schema=True)
        label = GenLabel.decode(bytes(raw[0]))
        return _Base(self, label, rows)

    def create_and_populate_from_genesis(
        self,
        genesis_state: Any,
        entries: Iterable[tuple[str, bytes, bytes]],
        label: GenLabel,
    ) -> TableBase:
        """The first version: ``entries``, the genesis state's parts and ``label``, in one transaction.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.tableFromValuesMK`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:593-614), via ``V2.Backend.createAndPopulateStateRefFromGenesis`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:60-65).
        """
        parts = self._state_parts(genesis_state)
        rows: collections.Counter[str] = collections.Counter()
        by_table: dict[str, dict[bytes, bytes | None]] = {}
        for table, k, v in itertools.chain(entries, parts.rows):
            by_table.setdefault(table, {})[k] = v

        def write(db: sqlite3.Connection) -> None:
            if db.execute(_LABEL_SQL).fetchone() is not None:  # checked after BEGIN
                raise ValueError("create_and_populate_from_genesis on a non-empty store")
            for table, changes in by_table.items():
                self._write_table(db, table, changes, rows, None)
            self._write_meta(db, rows)
            self._hook("before_commit")

        # StateStore internal: public seam in VNODE-597
        with self._store._lock:
            self._check_file()
            if self._store.label is not None:  # before #200's map writes
                raise ValueError("create_and_populate_from_genesis on a non-empty store")
            self._flush(parts, write, label)
            with ordered(LockLevel.L3_LEAF, self._pins_lock):
                self._newest = label
        return _Base(self, label, rows)

    def commit(
        self,
        base: TableBase,
        anchor: StateRef[Any],
        overlay_sorted: Iterable[tuple[str, bytes, bytes | None]],
        label: GenLabel,
    ) -> TableBase:
        """#200's ``flush`` of the anchor state extended with the UTxO overlay, ONE transaction.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM.implDuplicateWithDiffs`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:262-302), the inserts and deletes it writes; no counterpart for the single transaction.
        """
        new = self._commit(base, anchor, overlay_sorted, label, blocking=True)
        assert new is not None
        return new

    def try_commit(
        self,
        base: TableBase,
        anchor: StateRef[Any],
        overlay_sorted: Iterable[tuple[str, bytes, bytes | None]],
        label: GenLabel,
    ) -> TableBase | None:
        """:meth:`commit` if the store lock is free now, else ``None`` having written nothing.

        "Free" means held by no thread, this one included: the store lock is
        an ``RLock``, which this thread could re-enter if it holds it (a SNAP
        on the compactor's thread), but the fold is skipped then too.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), no counterpart method.
        """
        return self._commit(base, anchor, overlay_sorted, label, blocking=False)

    def pin(self, base: TableBase) -> PinnedBase:
        """Pin by pre-images: a counter in the registry; never waits for a commit or a busy store.

        The registry counts the pin first; the base is then accepted if it
        is the newest recorded label or already pinned, else the pin is
        released and :class:`BaseSupersededError` raised (as
        ``ReferenceTableStore.pin``).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106), the guarantee it provides.
        """
        g = base.gen_label
        handle = self.registry.pin(g.gen_no)
        with ordered(LockLevel.L3_LEAF, self._pins_lock):
            ok = g == self._newest or self._pins[g.gen_no] > 0
            if ok:
                self._pins[g.gen_no] += 1
        if not ok:
            self.registry.release(handle)
            raise BaseSupersededError(f"pin of superseded, unpinned generation {g.gen_no}")
        return _Pinned(self, g, base.rows, _RegistryHold(g.gen_no, handle))

    # --- commit internals ----------------------------------------------------------

    def _hook(self, point: str) -> None:
        fn = self.hooks.get(point)
        if fn is not None:
            fn()

    def _flush(
        self, parts: SqliteStateParts, write: Callable[[sqlite3.Connection], None], label: GenLabel
    ) -> None:
        self._store.flush(
            parts.maps,
            parts.sets,
            label=label.encode(),
            complete_sets=parts.complete_sets,
            groups=parts.groups,
            in_txn=write,
        )
        self._hook("after_commit")

    def _commit(
        self,
        base: TableBase,
        anchor: StateRef[Any],
        overlay_sorted: Iterable[tuple[str, bytes, bytes | None]],
        label: GenLabel,
        *,
        blocking: bool,
    ) -> TableBase | None:
        self._hook("before_begin")
        # StateStore internal: public seam in VNODE-597
        lock = self._store._lock
        if blocking:
            # ``withMVar``: the acquire and the release are masked (PR #263's ``_StoreLock``).
            with lock:
                return self._commit_locked(base, anchor, overlay_sorted, label)
        # ``tryTakeMVar``: the store lock re-enters for its holder, so a holder is busy.
        if lock.owned():
            return None
        start = lock.held()
        try:
            if not lock.try_acquire():
                return None
            return self._commit_locked(base, anchor, overlay_sorted, label)
        finally:
            # Bare probe: undo the hold whatever lands, even right after the acquire or
            # inside the release. The store's redo pattern (state_store/store.py, top of the
            # module; ``_release_nowait``): ``release_to`` is idempotent, so an asynchronous
            # exception that lands in it runs it again, and is raised once the hold is undone.
            landed: BaseException | None = None
            while True:
                try:
                    lock.release_to(start)
                except Exception:
                    if landed is None:
                        raise
                except BaseException as e:
                    landed = e
                    continue
                break
            if landed is not None:
                try:
                    raise landed
                finally:
                    landed = None  # no cycle through this frame (the redo pattern)

    def _commit_locked(
        self,
        base: TableBase,
        anchor: StateRef[Any],
        overlay_sorted: Iterable[tuple[str, bytes, bytes | None]],
        label: GenLabel,
    ) -> TableBase:
        """The commit, with the store lock held."""
        self._check_file()
        # The base check, before flush: flush writes #200's maps before its
        # callback runs, and a map forked from a superseded base fails there
        # with StaleVersionError. Every writer holds the store lock, so the
        # label cannot change between this read and BEGIN IMMEDIATE; the
        # callback checks it again inside the transaction.
        self._check_base(self._store.label, base.gen_label, label)
        parts = self._state_parts(anchor.state)
        rows: collections.Counter[str] = collections.Counter(base.rows)
        by_table: dict[str, dict[bytes, bytes | None]] = {}
        for table, k, v in itertools.chain(overlay_sorted, parts.rows):
            by_table.setdefault(table, {})[k] = v
        base_enc = base.gen_label.encode()
        g = label.gen_no

        def write(db: sqlite3.Connection) -> None:
            raw = db.execute(_LABEL_SQL).fetchone()
            self._check_base(None if raw is None else raw[0], base.gen_label, label, base_enc)
            for table, changes in by_table.items():
                self._write_table(db, table, changes, rows, g)
            self._write_meta(db, rows)
            self._hook("before_commit")

        self._flush(parts, write, label)
        with ordered(LockLevel.L3_LEAF, self._pins_lock):
            self._newest = label  # the bookkeeping, still under the store lock
        return _Base(self, label, rows)

    @staticmethod
    def _check_base(
        raw: Any, base: GenLabel, label: GenLabel, base_enc: bytes | None = None
    ) -> None:
        """The stored label ``raw`` must be ``base``'s, and ``label`` must follow it."""
        enc = base.encode() if base_enc is None else base_enc
        if raw is None or bytes(raw) != enc:
            newest = None if raw is None else GenLabel.decode(bytes(raw))
            raise BaseSupersededError(f"commit on {base}, newest is {newest}")
        if label.gen_no <= base.gen_no:
            raise ValueError(f"label {label} does not follow {base}")

    def _check_rows_meta(self, db: sqlite3.Connection, *, schema: bool) -> dict[str, int]:
        """The ``rows:<table>`` counts of a labelled store; :class:`StoreMismatchError` if any is missing."""
        meta = dict(db.execute("SELECT key, value FROM meta WHERE key LIKE 'rows:%'").fetchall())
        missing = [t for t in sorted(self._tables) if _rows_key(t) not in meta]
        if not schema or missing:
            raise StoreMismatchError(
                f"{self._store.path}: the store carries a label but no rows of"
                f" {missing or sorted(self._tables)} written by this backend"
                f" ({_SCHEMA_KEY} {'present' if schema else 'missing'}); it was flushed"
                " without the UTxO (rebuild it with a snapshot restore)"
            )
        return {t: int(meta[_rows_key(t)]) for t in self._tables}

    def _check_file(self) -> None:
        """:class:`StoreMismatchError` once the store file is not the one this backend opened."""
        if not self._replaced:
            try:
                same = _file_id(self._store.path) == self._file
            except FileNotFoundError:
                same = False
            if same:
                return
            with self._pool:
                self._replaced = True
                idle, self._idle = self._idle, []
                for db in idle:
                    self._all_readers.remove(db)
                self._pool.notify_all()
            for db in idle:  # they hold the replaced file; SQLite does not checkpoint a moved one
                db.close()
        raise StoreMismatchError(
            f"{self._store.path} was replaced (a fresh load) after this backend opened it"
        )

    def _spec(self, table: str) -> BlobTable:
        spec = self._tables.get(table)
        if spec is None:
            raise ValueError(
                f"table {table!r} is not one of this backend's {sorted(self._tables)}"
            )
        return spec

    def _write_table(
        self,
        db: sqlite3.Connection,
        table: str,
        changes: Mapping[bytes, bytes | None],
        rows: collections.Counter[str],
        capture_gen: int | None,
    ) -> None:
        """Read the old rows of ``changes``' keys, capture them, then delete, update and insert."""
        spec = self._spec(table)
        keys = list(changes)
        old: dict[bytes, bytes] = {}
        sel = f"SELECT {spec.key}, {spec.value} FROM {spec.sql} WHERE {spec.key} IN "
        for chunk in itertools.batched(keys, _IN_CHUNK):
            q = sel + f"({','.join('?' * len(chunk))})"
            old.update((bytes(k), bytes(v)) for k, v in db.execute(q, chunk))
        if capture_gen is not None:
            # inside the transaction, before COMMIT makes the label visible;
            # unconditional, so a pin admitted mid-commit is served
            pre: dict[bytes, PreImage[bytes]] = {k: old.get(k, ABSENT) for k in keys}
            self.registry.capture(capture_gen, table, pre)
        dels = [(k,) for k, v in changes.items() if v is None and k in old]
        upds = [(v, k) for k, v in changes.items() if v is not None and k in old]
        ins = [(k, v) for k, v in changes.items() if v is not None and k not in old]
        for sql, params in (
            (f"DELETE FROM {spec.sql} WHERE {spec.key} = ?", dels),
            (f"UPDATE {spec.sql} SET {spec.value} = ? WHERE {spec.key} = ?", upds),
            (f"INSERT INTO {spec.sql} VALUES (?, ?)", ins),
        ):
            for chunk in itertools.batched(params, _LOAD_BATCH):
                db.executemany(sql, chunk)
        rows[table] += len(ins) - len(dels)

    def _write_meta(self, db: sqlite3.Connection, rows: Mapping[str, int]) -> None:
        db.executemany(_META_PUT, [(_rows_key(t), rows.get(t, 0)) for t in sorted(self._tables)])

    # --- read internals ------------------------------------------------------------

    def _checkout(self) -> sqlite3.Connection:
        """A pooled reader on the store file this backend opened; a new one is opened outside the pool lock."""
        with self._pool:
            while True:
                if self._closed:
                    raise RuntimeError("the sqlite UTxO backend is closed")
                if self._idle:
                    db = self._idle.pop()
                    break
                if len(self._all_readers) + self._opening < self._max_readers:
                    self._opening += 1  # reserve the slot; connect without the lock
                    db = None
                    break
                self._pool.wait()
        if db is not None:
            try:
                self._check_file()
            except BaseException:
                self._checkin(db)
                raise
            return db
        try:
            # StateStore internal: public seam in VNODE-597
            db = _connect(self._store.path, _READER_CACHE_KIB)
        except BaseException:
            with self._pool:
                self._opening -= 1
                self._pool.notify()
            raise
        with self._pool:
            self._opening -= 1
            if self._closed:
                self._pool.notify()
                db.close()
                raise RuntimeError("the sqlite UTxO backend is closed")
            self._all_readers.append(db)
        try:
            db.execute("PRAGMA query_only=1")
            self._check_file()  # after the connect: a swap before it is seen here
        except BaseException:
            self._checkin(db)
            raise
        if self._on_reader is not None:
            self._on_reader(db)
        return db

    def _checkin(self, db: sqlite3.Connection) -> None:
        with self._pool:
            if self._closed or self._replaced:
                if db in self._all_readers:
                    self._all_readers.remove(db)
                self._pool.notify()
                db.close()
                return
            self._idle.append(db)
            self._pool.notify()

    @contextmanager
    def _read_txn(self) -> Iterator[sqlite3.Connection]:
        """One short read transaction on a pooled reader; it ends when the block exits."""
        db = self._checkout()
        try:
            db.execute("BEGIN")
            try:
                yield db
            finally:
                db.execute("COMMIT")
        finally:
            self._checkin(db)

    def _seen(self, raw: Any, enc: bytes) -> int | None:
        """``None`` if the label read is the base's own, else the generation *C* it names."""
        if raw is None:
            raise BaseSupersededError("the store has no committed version")
        b = bytes(raw[0])
        return None if b == enc else GenLabel.decode(b).gen_no

    def _check_pinned(self, gen_no: int, cur: int) -> None:
        with ordered(LockLevel.L3_LEAF, self._pins_lock):
            if self._pins[gen_no] == 0:
                raise BaseSupersededError(
                    f"read of generation {gen_no}: superseded by {cur} and not pinned"
                )

    def _get_many(
        self, gen_no: int, enc: bytes, table: str, keys: Sequence[bytes]
    ) -> dict[bytes, bytes]:
        spec = self._spec(table)
        got: dict[bytes, bytes] = {}
        sel = f"SELECT {spec.key}, {spec.value} FROM {spec.sql} WHERE {spec.key} IN "
        with self._read_txn() as db:
            cur = self._seen(db.execute(_LABEL_SQL).fetchone(), enc)
            for chunk in itertools.batched(keys, _IN_CHUNK):
                q = sel + f"({','.join('?' * len(chunk))})"
                got.update((bytes(k), bytes(v)) for k, v in db.execute(q, chunk))
        self._hook("after_rows")
        if cur is not None:
            self._check_pinned(gen_no, cur)
            for k, v in self.registry.pre_images(gen_no, cur, table, keys).items():
                if v is ABSENT:
                    got.pop(k, None)
                else:
                    got[k] = v
        return got

    def _range_after(
        self, gen_no: int, enc: bytes, table: str, start: bytes | None, n: int
    ) -> list[tuple[bytes, bytes]]:
        """``LIMIT n`` current rows per short read, merged with the pre-image keys up to the last; refilled while rows are hidden."""
        spec = self._spec(table)
        out: list[tuple[bytes, bytes]] = []
        pos = start
        first = f"SELECT {spec.key}, {spec.value} FROM {spec.sql} ORDER BY {spec.key} LIMIT ?"
        after = (
            f"SELECT {spec.key}, {spec.value} FROM {spec.sql} WHERE {spec.key} > ?"
            f" ORDER BY {spec.key} LIMIT ?"
        )
        while len(out) < n:
            need = n - len(out)
            with self._read_txn() as db:
                cur = self._seen(db.execute(_LABEL_SQL).fetchone(), enc)
                fetched = (
                    db.execute(first, (need,)) if pos is None else db.execute(after, (pos, need))
                ).fetchall()
            self._hook("after_rows")
            batch = [(bytes(k), bytes(v)) for k, v in fetched]
            exhausted = len(batch) < need
            end = None if exhausted else batch[-1][0]
            if cur is not None:
                self._check_pinned(gen_no, cur)
                batch = self.registry.merge_range(gen_no, cur, table, pos, end, batch)
            out.extend(batch[:need])
            if exhausted:
                break
            pos = end
        return out

    def _release(self, hold: _RegistryHold) -> None:
        with ordered(LockLevel.L3_LEAF, self._pins_lock):
            if hold.released:
                return
            hold.released = True
            self._pins[hold.gen] -= 1
            if self._pins[hold.gen] <= 0:
                del self._pins[hold.gen]
        self.registry.release(hold.handle)
