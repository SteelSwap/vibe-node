"""Restore a Haskell V2 in-memory snapshot into the sqlite ledger store, and write one from it.

Plan module 6.4, part e (m7.6.4e, VNODE-730, part of VNODE-535).

The node's UTxO lives in the sqlite UTxO group of the single ledger store
(:mod:`~vibe.cardano.storage.ledger_db.v2.sqlite_backend`, on PR #200's
:class:`~vibe.cardano.ledger.state_store.store.StateStore`). A snapshot a
cardano-node 11.2.4 wrote (``ledger/<slot>[_<suffix>]/`` with ``state``,
``tables`` and ``meta``, backend ``utxohd-mem``) restores into that store
with :func:`restore_snapshot_into_store`, and a store version is written
back as the same kind of snapshot with :func:`sqlite_take_snapshot`.

**Haskell.** ``loadSnapshot`` of the in-memory backend
(``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory``,
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:227-275)
gives the checks, their order and their failures: a file at the snapshot's
path is ``ReadSnapshotIsLegacy``; the ``meta`` file's errors are
``ReadMetadataError``; a backend other than ``utxohd-mem`` is
``MetadataBackendMismatch``; a ``state`` the decoder refuses is
``ReadSnapshotFailed``; a state at ``Origin`` is ``InitFailureGenesis``; a
``tables`` file the decoder refuses is ``ReadSnapshotFailed``; and
``crcOfConcat crcState crcTables`` other than ``meta``'s checksum is
``ReadSnapshotDataCorruption``. The table goes into an on-disk table entry by
entry, as cardano-node's snapshot conversion streams an in-memory ``tables``
file into an LSM table: ``yieldInMemoryS`` reads the map one entry at a time
(InMemory.hs:349-413) and ``sinkLsmS`` inserts them in chunks with
``toTxInBytes``/``toTxOutBytes``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:831-876).
The write side is ``implTakeHandleSnapshot`` of the in-memory backend
(InMemory.hs:154-167, ``valuesMKEncoder``), written in pieces as
``sinkInMemoryS`` writes (InMemory.hs:415-449).

**One fresh load.** The restore is one ``StateStore.loading(body,
fresh=True)``: the ``state`` file is decoded with the store, so the
``NewEpochState``'s large maps (and its stake snapshot groups) stream into the
staging file (decision A3), the ``tables`` file streams into the ``utxo``
table, and the backend's ``utxo_schema``, ``rows:utxo`` and the label are
written into the same staging file. It replaces the store only if every check
passes: any failure, the ``ReadSnapshotDataCorruption`` found after the last
row, a decoder failure, or an exception, deletes the staging file and leaves
the store as it was. The store and the UTxO are rebuilt together and the
backend is opened after the swap (:class:`~vibe.cardano.storage.ledger_db.v2.sqlite_backend.SqliteTableBackend`
records the file's identity on open and fails closed on a replaced file).

**Memory.** The UTxO is never a Python ``dict``: the ``tables`` file is mapped,
not read; each entry is decoded, turned into its 34-byte key and MemPack
value and inserted in batches of ``_LOAD_BATCH`` rows (#200's fresh-load
batches); the CRC is kept running as the decoder advances, and the pages it
has passed are dropped from the page cache (``load.release_behind``; Linux).
The in-memory restore holds the decoder's ``dict`` and the handle's copy of it
(``_Tables.__init__``). One copy of the input is still made on both paths:
cbor2's ``CBORTokenReader`` copies a mapped input onto the heap (measured: an
8 MB ``mmap`` allocates 8 MB), so the file's bytes are held once while it is
decoded, whatever the path; that is the decoder's, not this module's.

**Failures.** The checks, their order and the ``SnapshotFailure`` classes are
:func:`~vibe.cardano.storage.ledger_db.snapshots.load_snapshot`'s, and a missing
``state`` or ``tables`` file raises the same ``FsError``. The ``tables`` decoder
is the in-memory restore's, read entry by entry
(:func:`~vibe.cardano.consensus.shelley.snapshot_codec.stream_tables_with_hint`,
the same arms, version gates and messages as ``read_tables_with_hint``), and
``readIncremental``'s chunk rule (``TrailingBytes`` only inside the chunk the
decoder ended in) is :func:`~vibe.cardano.storage.ledger_db.snapshots._read_incremental_over`'s.
The ``state`` decoder is the Cardano codec's *with a store*
(``read_disk_ext_ledger_state(d, store)``), and that is not the in-memory
restore's decode: with a store the Conway gov state's record headers are
checked and its pulser's ``psDRepState`` is decoded into the store
(``dec_gov_state_into_store``), as Haskell decodes the whole gov state, while
``load_snapshot`` keeps the gov state as one undecoded term
(``UndecodedGovState``). So a snapshot whose gov state is well-formed CBOR but
not a valid ``ConwayGovState`` there (a ``drepDelegs`` set tagged 259, say)
loads in memory and is ``ReadSnapshotFailed`` here, as in Haskell
(``allowTag``, cardano-ledger-binary ``Decoding/Decoder.hs:1338-1345``); and
damage inside the gov state that both paths refuse can be reported at a
different offset with a different text. Every other damage case tested
(``test_sqlite_restore.py``) answers exactly as ``load_snapshot``. The
in-memory path's acceptance is a Haskell disagreement, registered as a
strict-xfail divergence (``tests/conformance/divergences/chaindb.toml``,
EPOCH-10, owner M7.4.3: typing the gov state at load, held to C2).

The LedgerDB uses it through the sqlite store backend's ``Resources``
(:mod:`~vibe.cardano.storage.ledger_db.v2.sqlite_handle`, M7.6.9d):
``open_state_ref_from_snapshot`` is :func:`restore_snapshot_into_store` and
the handle's ``take_handle_snapshot`` is :func:`sqlite_take_handle_snapshot`
over its layers merged with its version.
"""

from __future__ import annotations

import mmap
import zlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.ledger.state_store.load import release_behind

# StateStore internal: public seam in VNODE-597
from vibe.cardano.ledger.state_store.store import StateStore
from vibe.cardano.storage.fs.api import (
    AllowExisting,
    FsPath,
    HasFS,
    ReadMode,
    WriteMode,
    h_put_all,
    mk_fs_path,
    with_file,
)
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    InitFailureGenesis,
    InitFailureRead,
    MetadataBackendMismatch,
    ReadMetadataError,
    ReadSnapshotDataCorruption,
    ReadSnapshotFailed,
    ReadSnapshotIsLegacy,
    SnapshotFailure,
)
from vibe.cardano.storage.ledger_db.v2.backend import GenLabel, TableBase
from vibe.cardano.storage.ledger_db.v2.sqlite_backend import (
    _META_PUT,
    _SCHEMA,
    _SCHEMA_KEY,
    UTXO,
    SqliteTableBackend,
    _rows_key,
)

__all__ = [
    "RestoredSnapshot",
    "StoreSnapshotCodec",
    "restore_snapshot_into_store",
    "sqlite_take_handle_snapshot",
    "sqlite_take_snapshot",
]

type TablesSink = Callable[[Iterator[tuple[bytes, bytes]]], int]
"""Takes the table's entries as LSM's bytes and returns the number of distinct keys stored."""


@dataclass(frozen=True, slots=True)
class StoreSnapshotCodec[S]:
    """The codecs the store restore and write need, from ``CodecConfig blk``.

    * ``snapshot``: the in-memory backend's :class:`~vibe.cardano.storage.ledger_db.snapshots.SnapshotCodec`
      (the ``state`` encoder, the header hash of the old envelope, ``getTip``);
    * ``decode_ext_ledger_state_into``: ``decodeDiskExtLedgerState ccfg`` with
      the state's large maps streamed into the store;
    * ``stream_tables_with_hint``: ``decodeTablesWithHint st`` entry by entry,
      each handed to the sink as ``(toTxInBytes, toTxOutBytes)``;
    * ``encode_tables_with_hint_chunks``: ``encodeTablesWithHint st`` in
      pieces, from the entries as stored, given their number.

    Haskell: the ``CodecConfig blk`` of ``loadSnapshot`` and
    ``implTakeSnapshot`` (V2/InMemory.hs:189-275), and the key and value
    bytes of ``LSMConstraints`` (LSM.hs:139-173).
    """

    snapshot: sn.SnapshotCodec[S, Any]
    decode_ext_ledger_state_into: Callable[[Decoder, StateStore], S]
    stream_tables_with_hint: Callable[[S, Decoder, TablesSink], int]
    encode_tables_with_hint_chunks: Callable[
        [S, int, Iterable[Iterable[tuple[bytes, bytes]]]], Iterator[bytes]
    ]


@dataclass(frozen=True, slots=True)
class RestoredSnapshot[S]:
    """A snapshot restored into the store: the state, its tip, the backend opened on the store and its version.

    ``state``'s large maps are views of the store's anchor; ``base`` is the
    backend's committed version (``base.gen_label`` is the snapshot's point
    with the restore's generation, ``base.rows["utxo"]`` the UTxO's size).

    Haskell: the ``(StateRef extLedgerSt handle, pt)`` that ``loadSnapshot``
    returns (V2/InMemory.hs:231-275).
    """

    state: S
    point: RealPoint
    backend: SqliteTableBackend
    base: TableBase


class _Refused(Exception):
    """vibe-only: carries a ``SnapshotFailure`` out of the fresh load, which then discards the staging file."""

    def __init__(self, failure: SnapshotFailure) -> None:
        super().__init__(failure)
        self.failure = failure


class _RunningCrc:
    """The CRC-32 of ``data`` up to the decoder's offset, advanced before its pages are dropped."""

    __slots__ = ("_crc", "_data", "_done")

    def __init__(self, data: bytes | mmap.mmap) -> None:
        self._data = data
        self._done = 0
        self._crc = 0

    def advance(self, offset: int) -> None:
        if offset > self._done:
            with memoryview(self._data) as v:
                self._crc = zlib.crc32(v[self._done : offset], self._crc)
            self._done = offset

    def upto(self, end: int) -> int:
        if end < self._done:  # never: the decoder's offset only grows
            with memoryview(self._data) as v:
                return zlib.crc32(v[:end])
        self.advance(end)
        return self._crc


def _read_incremental_into[A](
    has_fs: HasFS[Any],
    store: StateStore,
    decoder: Callable[[Decoder], A],
    path: FsPath,
) -> tuple[A, int] | sn.ReadIncrementalErr:
    """``readIncremental`` of ``path`` inside the restore's fresh load.

    The file is mapped (``read_incremental``'s rule); the decoder runs in a
    load that joins the restore's, with the decoder's offset as the input
    position, so after every batch the store writes the CRC advances and the
    pages behind it are dropped. The answer is
    :func:`~vibe.cardano.storage.ledger_db.snapshots._read_incremental_over`'s.

    Haskell: ``readIncremental`` (Util/CBOR.hs:198-232); ``streamingFile``'s
    running ``updateCRC`` (V2/InMemory.hs:349-372).
    """
    with with_file(has_fs, path, ReadMode()):  # a missing file: withFile's FsError
        file_path = has_fs.unsafe_to_file_path(path)
    with open(file_path, "rb") as f:
        size = f.seek(0, 2)
        data: bytes | mmap.mmap = (
            b"" if size == 0 else mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        )
    try:
        with release_behind(file_path, data) as rel:
            crc = _RunningCrc(data)

            def consumed(offset: int) -> None:
                crc.advance(offset)
                rel.advance(offset)

            def decode(d: Decoder) -> A:
                # joins the restore's fresh load (never a load of its own)
                return store.loading(
                    lambda: decoder(d), fresh=True, position=d.offset, consumed=consumed
                )

            # readIncremental's answer; snapshots-internal, shared on purpose
            return sn._read_incremental_over(data, decode, crc.upto)
    finally:
        if isinstance(data, mmap.mmap):
            try:
                data.close()
            except BufferError:
                # a decoded value still references the mapping; unmapped when it is collected
                pass


def _show(err: sn.ReadIncrementalErr) -> SnapshotFailure:
    # snapshots-internal: the same text as ``load_snapshot``'s ``ReadSnapshotFailed``
    return InitFailureRead(ReadSnapshotFailed(sn._show_read_incremental_err(err)))


def restore_snapshot_into_store[S](
    has_fs: HasFS[Any],
    codec: StoreSnapshotCodec[S],
    ds: DiskSnapshot,
    store: StateStore,
    *,
    gen_no: int = 0,
    make_backend: Callable[[StateStore], SqliteTableBackend] = SqliteTableBackend,
) -> RestoredSnapshot[S] | SnapshotFailure:
    """``loadSnapshot`` of ``ds`` into ``store``: the failures of the in-memory restore, in its order.

    ``has_fs`` is mounted at the LedgerDB's directory (``<db>/ledger/``). On
    success the store holds exactly the snapshot: the ``state``'s large maps,
    the ``tables`` file's UTxO in the ``utxo`` table, ``rows:utxo`` and the
    label ``GenLabel(slot, hash, gen_no)`` of the snapshot's point; then
    ``make_backend(store)`` opens the UTxO backend on it. On a failure
    (returned, as Haskell's ``ExceptT``) or an exception the store is as it
    was. Every view made on the store before the call is invalidated either
    way (a fresh load's rule), so a backend opened on it before must be
    closed and opened again.

    Haskell: ``loadSnapshot`` (V2/InMemory.hs:227-275) with the table filled
    as ``sinkLsmS`` fills one (LSM.hs:831-876).
    """
    if has_fs.does_file_exist(sn.snapshot_to_dir_path(ds)):
        return InitFailureRead(ReadSnapshotIsLegacy())
    meta_path = sn.show_fs_path(sn.snapshot_to_metadata_path(ds))
    meta = sn.load_snapshot_metadata(has_fs, ds)
    if not isinstance(meta, sn.SnapshotMetadata):
        return InitFailureRead(ReadMetadataError(meta_path, meta))
    if meta.snapshot_backend is not sn.SnapshotBackend.UTXOHD_MEM:
        return InitFailureRead(ReadMetadataError(meta_path, MetadataBackendMismatch()))
    sc = codec.snapshot

    def body() -> tuple[S, RealPoint]:
        read = _read_incremental_into(
            has_fs,
            store,
            lambda d: sn.decode_l_backwards_compatible(
                d, lambda d_: codec.decode_ext_ledger_state_into(d_, store), sc.decode_header_hash
            ),
            sn.snapshot_to_state_path(ds),
        )
        if isinstance(read, sn.ReadFailed | sn.TrailingBytes):
            raise _Refused(_show(read))
        st, crc_state = read
        pt = sc.get_tip(st)
        if pt is None:
            raise _Refused(InitFailureGenesis())
        # StateStore internal: public seam in VNODE-597 (the staging file's writer)
        db = store._db
        db.execute(UTXO.ddl())
        insert = f"INSERT OR REPLACE INTO {UTXO.sql} VALUES (?, ?)"
        count = f"SELECT count(*) FROM {UTXO.sql}"

        def sink(entries: Iterator[tuple[bytes, bytes]]) -> int:
            # StateStore internal: public seam in VNODE-597 (batched, chunk-committed inserts)
            store._insert_rows(insert, entries)
            return int(db.execute(count).fetchone()[0])

        def tables_decoder(d: Decoder) -> int:
            d.decode_list_len_of(1)  # valuesMKDecoder's 1-list
            return codec.stream_tables_with_hint(st, d, sink)

        tables = _read_incremental_into(
            has_fs, store, tables_decoder, sn.snapshot_to_tables_path(ds)
        )
        if isinstance(tables, sn.ReadFailed | sn.TrailingBytes):
            raise _Refused(_show(tables))
        rows, crc_tables = tables
        if sn.crc_of_concat(crc_state, crc_tables) != meta.snapshot_checksum:
            raise _Refused(InitFailureRead(ReadSnapshotDataCorruption()))
        db.executemany(_META_PUT, [(_SCHEMA_KEY, _SCHEMA), (_rows_key(UTXO.name), rows)])
        store.set_label(GenLabel(int(pt.slot), bytes(pt.hash), gen_no).encode())
        return st, pt

    try:
        st, pt = store.loading(body, fresh=True)
    except _Refused as r:
        return r.failure
    backend = make_backend(store)
    base = backend.committed()
    assert base is not None  # the label was written with the rows
    return RestoredSnapshot(st, pt, backend, base)


def sqlite_take_handle_snapshot[S](
    has_fs: HasFS[Any], codec: StoreSnapshotCodec[S], base: TableBase
) -> Callable[[S, str], int]:
    """``takeHandleSnapshot`` of a store version: write ``<name>/tables`` from ``base``, return its CRC-32.

    The ``utxo`` table is read in key order (``Ord TxIn``) in the backend's
    batches (``implReadAll``'s 100,000) and written piece by piece with
    ``valuesMKEncoder``'s 1-list, so the file has the in-memory backend's
    bytes without the table in memory. The values are written as stored,
    as the in-memory handle writes its ``Data.Map``.

    Haskell: ``implTakeHandleSnapshot`` (V2/InMemory.hs:154-167), written as
    ``sinkInMemoryS`` writes (V2/InMemory.hs:415-449).
    """

    def take(hint: S, snapshot_name: str) -> int:
        has_fs.create_directory_if_missing(True, mk_fs_path([snapshot_name]))
        pieces = codec.encode_tables_with_hint_chunks(
            hint, base.rows[UTXO.name], base.iter_all(UTXO.name)
        )
        crc = 0
        with with_file(
            has_fs, mk_fs_path([snapshot_name, "tables"]), WriteMode(AllowExisting.MUST_BE_NEW)
        ) as h:
            for piece in _with_list_prefix(pieces):
                h_put_all(has_fs, h, piece)
                crc = zlib.crc32(piece, crc)
        return crc

    return take


def _with_list_prefix(pieces: Iterator[bytes]) -> Iterator[bytes]:
    """``encodeListLen 1 <>`` the pieces (``valuesMKEncoder``, Ledger/Tables.hs:276-282)."""
    yield b"\x81"
    yield from pieces


def sqlite_take_snapshot[S](
    has_fs: HasFS[Any],
    codec: StoreSnapshotCodec[S],
    tracer: sn.SnapshotTracer,
    suffix: str | None,
    state: S,
    base: TableBase,
) -> tuple[DiskSnapshot, RealPoint] | None:
    """``implTakeSnapshot`` of ``state`` with the tables of the store version ``base``.

    The container's rules are :func:`~vibe.cardano.storage.ledger_db.snapshots.take_snapshot`'s
    (the name, the existing-snapshot check, the traces, ``state`` then
    ``tables`` then ``meta``, backend ``utxohd-mem``), so either node can
    restore what this writes.

    Haskell: ``implTakeSnapshot`` (V2/InMemory.hs:189-227).
    """
    return sn.take_snapshot(
        has_fs,
        codec.snapshot,
        tracer,
        suffix,
        state,
        sqlite_take_handle_snapshot(has_fs, codec, base),
    )
