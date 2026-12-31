"""The VolatileDB implementation: ``blocks-N.dat`` files and an index in RAM.

Mirrors ``Ouroboros.Consensus.Storage.VolatileDB.Impl``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/VolatileDB/Impl.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Impl.hs``).

On disk the DB is a directory of block files (Impl.hs:73-91)::

    blocks-0.dat  blocks-1.dat  ...

Each file is the concatenation of up to ``max_blocks_per_file`` (1000)
blocks in their disk encoding, in the order they were put, with nothing
else. File ids order numerically (``blocks-20.dat`` < ``blocks-100.dat``)
and say nothing about which blocks a file holds; names without a file id are
ignored and traced.

* ``put_block`` appends the block's bytes to the current file with one
  unbuffered write and returns after it (no write buffer, no writer thread,
  no ``fsync``, as Haskell's ``hPutAll``), then records the block in the
  index; a full file is closed and the next one started. A block already
  stored is not written again.
* ``garbage_collect`` deletes whole files whose highest slot is below the
  given slot; the current file is never deleted. No file is ever modified in
  place, so a crash at any moment leaves at worst a torn last block, which
  the next ``open_db`` truncates.
* Reads look the block up in the index and read the bytes from its file.

RAM holds only the index: per block an
:class:`~vibe.cardano.storage.volatile_db.types.InternalBlockInfo` (file,
offset, size, the seven-field ``BlockInfo`` and the nested context), plus
one hash set per file and the successor sets. No block bytes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.binary.decoding import DecoderError, DecoderErrorLeftover
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import ChainHash, MaxSlotNo
from vibe.cardano.storage.fs.api import (
    AllowExisting,
    AppendMode,
    HasFS,
    ReadMode,
    h_get_exactly_at,
    h_put_all,
    mk_fs_path,
    with_file,
)
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    BlockComponentSpec,
    GetApply,
    GetPure,
)
from vibe.cardano.storage.volatile_db import file_info as FileInfo
from vibe.cardano.storage.volatile_db import index as Index
from vibe.cardano.storage.volatile_db.api import (
    BlockInfo,
    ClosedDBError,
    CorruptBlockError,
    ParseError,
    TrailingDataError,
)
from vibe.cardano.storage.volatile_db.parser import extract_block_info
from vibe.cardano.storage.volatile_db.state import (
    DbClosed,
    OpenState,
    VolatileDBEnv,
    append_open_state,
    close_open_handles,
    mk_open_state,
    with_open_state,
    write_open_state,
)
from vibe.cardano.storage.volatile_db.types import (
    BlockAlreadyHere,
    BlocksPerFile,
    BlockValidationPolicy,
    DBAlreadyClosed,
    DBClosed,
    FileId,
    InternalBlockInfo,
    TraceEvent,
    VolatileDbCodec,
    mk_blocks_per_file,
)
from vibe.cardano.storage.volatile_db.util import (
    delete_map_set,
    file_path,
    insert_map_set,
    wrap_fs_error,
)

__all__ = [
    "DEFAULT_MAX_BLOCKS_PER_FILE",
    "VolatileDBImpl",
    "VolatileDbArgs",
    "open_db",
]

DEFAULT_MAX_BLOCKS_PER_FILE = mk_blocks_per_file(1000)
"""Haskell: ``volMaxBlocksPerFile = mkBlocksPerFile 1000`` of ``defaultArgs``
(Impl.hs:179-189)."""


@dataclass(frozen=True, slots=True)
class VolatileDbArgs[H, Blk]:
    """Everything :func:`open_db` needs, in Haskell's field order.

    The fields ``defaultArgs`` leaves as ``noDefault`` are required; the rest
    carry its defaults: 1000 blocks per file, no tracer, ``NoValidation``.

    Haskell: ``VolatileDbArgs`` (Impl.hs:159-174) and ``defaultArgs``
    (Impl.hs:179-189).

    Attributes:
        check_integrity: The integrity check of ``GET_VERIFIED_BLOCK`` and of
            parsing under ``ValidateAll`` (``volCheckIntegrity``);
            :func:`~.cardano_codec.cardano_check_integrity` for Cardano.
        codec: The block codec (``volCodecConfig`` with the serialisation
            instances); :class:`~.cardano_codec.CardanoVolatileCodec`.
        has_fs: The file system rooted at the VolatileDB directory (``volHasFS``).
        max_blocks_per_file: When to start a new file (``volMaxBlocksPerFile``).
        tracer: Receives the trace events (``volTracer``).
        validation_policy: Whether opening checks every block's integrity
            (``volValidationPolicy``).
    """

    check_integrity: Callable[[Blk], bool]
    codec: VolatileDbCodec[Blk, Any]
    has_fs: HasFS[H]
    max_blocks_per_file: BlocksPerFile = DEFAULT_MAX_BLOCKS_PER_FILE
    tracer: Callable[[TraceEvent], None] | None = None
    validation_policy: BlockValidationPolicy = field(default=BlockValidationPolicy.NO_VALIDATION)


def open_db[H, Blk](args: VolatileDbArgs[H, Blk]) -> VolatileDBImpl[H, Blk]:
    """Open the DB in ``args.has_fs``'s root, creating it if missing: parse
    every ``blocks-N.dat``, truncating each at its first undecodable,
    corrupt (``ValidateAll``) or duplicate block, and rebuild the index.

    File-system errors are raised as they are, not wrapped (``openDB`` does
    not wrap them either).

    Haskell: ``openDB`` (Impl.hs:200-239).
    """
    has_fs = args.has_fs
    has_fs.create_directory_if_missing(True, mk_fs_path([]))
    ost = mk_open_state(
        args.codec,
        has_fs,
        args.check_integrity,
        args.validation_policy,
        args.tracer,
        args.max_blocks_per_file,
    )
    env = VolatileDBEnv(
        has_fs, ost, args.max_blocks_per_file, args.check_integrity, args.codec, args.tracer
    )
    return VolatileDBImpl(env)


class VolatileDBImpl[H, Blk]:
    """The :class:`~.api.VolatileDB` returned by :func:`open_db` (it satisfies
    the protocol structurally).

    Haskell: the ``VolatileDB`` record built by ``openDB`` (Impl.hs:229-238).
    """

    def __init__(self, env: VolatileDBEnv[H, Blk]) -> None:
        self._env = env

    # -- closeDB -------------------------------------------------------------

    def close_db(self) -> None:
        """Close the DB. A second ``close_db`` only traces ``DBAlreadyClosed``;
        on a DB closed by an error it raises ``ClosedDBError`` with that error
        (the poisoned lock).

        Haskell: ``closeDBImpl`` (Impl.hs:245-257).
        """
        env = self._env

        def mark_closed() -> OpenState | None:
            with env.mutex:
                st = env.state
                if isinstance(st, DbClosed):
                    if st.poison is not None:
                        raise ClosedDBError(st.poison)
                    return None
                env.state = DbClosed(None)
                return st

        closed = env.lock.with_write_access(mark_closed)
        if closed is None:
            env.trace(DBAlreadyClosed())
            return
        with wrap_fs_error():
            close_open_handles(env.has_fs, closed)
        env.trace(DBClosed())

    # -- getBlockComponent -----------------------------------------------------

    def get_block_component(self, component: BlockComponentSpec, hash: bytes) -> Any | None:
        """``component`` of the block with ``hash``, read from its file;
        ``None`` if the block is not stored. A block that fails to decode
        raises ``ParseError``/``TrailingDataError`` and closes the DB, as does
        ``CorruptBlockError`` from ``GET_VERIFIED_BLOCK``.

        Haskell: ``getBlockComponentImpl`` (Impl.hs:259-358).
        """
        env = self._env

        def action(has_fs: HasFS[H], ost: OpenState) -> Any | None:
            ibi = ost.rev_map.get(hash)
            if ibi is None:
                return None
            return self._component(has_fs, ibi, hash, component)

        return with_open_state(env, action)

    def _component(
        self,
        has_fs: HasFS[H],
        ibi: InternalBlockInfo,
        hash: bytes,
        component: BlockComponentSpec,
    ) -> Any:
        bi = ibi.block_info
        if isinstance(component, GetPure):
            return component.value
        if isinstance(component, GetApply):
            fn = self._component(has_fs, ibi, hash, component.fn)
            return fn(self._component(has_fs, ibi, hash, component.arg))
        match component:
            case BlockComponent.GET_HASH:
                return hash
            case BlockComponent.GET_SLOT:
                return bi.slot_no
            case BlockComponent.GET_IS_EBB:
                return bi.is_ebb
            case BlockComponent.GET_BLOCK_SIZE:
                return ibi.block_size
            case BlockComponent.GET_HEADER_SIZE:
                return bi.header_size
            case BlockComponent.GET_NESTED_CTXT:
                return ibi.nested_ctxt
            case BlockComponent.GET_RAW_BLOCK:
                return _read_at(has_fs, ibi, ibi.block_offset, ibi.block_size)
            case BlockComponent.GET_RAW_HEADER:
                return _read_at(has_fs, ibi, ibi.block_offset + bi.header_offset, bi.header_size)
            case BlockComponent.GET_BLOCK:
                raw = _read_at(has_fs, ibi, ibi.block_offset, ibi.block_size)
                return self._parse(ibi, hash, lambda: self._env.codec.decode_disk(raw))
            case BlockComponent.GET_HEADER:
                raw = _read_at(has_fs, ibi, ibi.block_offset + bi.header_offset, bi.header_size)
                return self._parse(
                    ibi, hash, lambda: self._env.codec.decode_disk_dep(ibi.nested_ctxt, raw)
                )
            case BlockComponent.GET_VERIFIED_BLOCK:
                blk = self._component(has_fs, ibi, hash, BlockComponent.GET_BLOCK)
                if not self._env.check_integrity(blk):
                    raise CorruptBlockError(hash)
                return blk
        raise TypeError(f"not a BlockComponent: {component!r}")

    @staticmethod
    def _parse(ibi: InternalBlockInfo, hash: bytes, decode: Callable[[], Any]) -> Any:
        """Haskell: ``throwParseErrors`` (Impl.hs:336-358)."""
        pt = RealPoint(ibi.block_info.slot_no, hash)
        try:
            return decode()
        except DecoderErrorLeftover as e:
            raise TrailingDataError(ibi.file, pt, e.leftover) from e
        except DecoderError as e:
            raise ParseError(ibi.file, pt, e) from e

    # -- putBlock --------------------------------------------------------------

    def put_block(self, block: Blk) -> None:
        """Append ``block`` to the current file and index it; returns once the
        bytes are written. A block whose hash is stored is skipped (traced as
        ``BlockAlreadyHere``). After the file's ``max_blocks_per_file``-th
        block the next file is started.

        Haskell: ``putBlockImpl`` (Impl.hs:360-438).
        """
        env = self._env
        codec = env.codec

        def mod(has_fs: HasFS[H], ost: OpenState) -> None:
            info = extract_block_info(codec, block)
            if info.hash in ost.rev_map:
                env.trace(BlockAlreadyHere(info.hash))
                return
            written = h_put_all(has_fs, ost.write_handle, codec.encode_disk(block))  # type: ignore[arg-type]
            if self._update_state_after_write(ost, info, codec.get_nested_ctxt(block), written):
                _next_file(has_fs, ost)

        append_open_state(env, mod)

    def _update_state_after_write(
        self, ost: OpenState, info: BlockInfo, nested_ctxt: object, bytes_written: int
    ) -> bool:
        """Record the block just written; whether the current file is now full.

        Haskell: ``updateStateAfterWrite`` (Impl.hs:403-438).
        """
        fi = Index.lookup(ost.write_id, ost.current_map)
        if fi is None:
            raise AssertionError(
                "VolatileDB invariant violation:Current write file not found in Index."
            )
        FileInfo.add_block(info.slot_no, info.hash, fi)
        ibi = InternalBlockInfo(
            file=ost.write_path,
            block_offset=ost.write_offset,
            block_size=bytes_written,
            block_info=info,
            nested_ctxt=nested_ctxt,
        )
        with self._env.mutex:
            ost.own_maps()
            ost.rev_map[info.hash] = ibi
            insert_map_set(info.prev_hash, info.hash, ost.succ_map)
            new_max = MaxSlotNo(info.slot_no)
            if ost.max_slot_no < new_max:
                ost.max_slot_no = new_max
            ost.write_offset += bytes_written
        return FileInfo.is_full(self._env.max_blocks_per_file, fi)

    # -- garbageCollect ----------------------------------------------------------

    def garbage_collect(self, slot_no: int) -> None:
        """Delete every file, except the current one, whose blocks all have a
        slot **less than** ``slot_no``, and drop their blocks from the index;
        then recompute the highest slot from the remaining files.

        Haskell: ``garbageCollectImpl`` (Impl.hs:440-505) and
        ``garbageCollectFile`` (Impl.hs:507-543).
        """
        env = self._env

        def files_to_gc(ost: OpenState) -> list[tuple[FileId, FileInfo.FileInfo]]:
            # Impl.hs:498-505: never the current file.
            return [
                (fid, fi)
                for fid, fi in Index.to_asc_list(ost.current_map)
                if FileInfo.can_gc(fi, slot_no) and fid != ost.write_id
            ]

        # The cheap check before the exclusive lock (Impl.hs:460-465).
        with env.mutex:
            useful = bool(files_to_gc(env.open_state()))
        if not useful:
            return

        def mod(has_fs: HasFS[H], ost: OpenState) -> None:
            # The whole collection runs under the mutex, so the getters (which
            # take it) wait for it to end and see only the state before or
            # after it: Haskell's getters ``RAWLock.read`` the state, which
            # retries while a writer holds the lock (``getterSTM``,
            # Impl.hs:605-616; ``read``, RAWLock.hs:213-224, see state.py).
            with env.mutex:
                for fid, fi in files_to_gc(ost):
                    self._garbage_collect_file(has_fs, ost, fid, fi)
                ost.max_slot_no = FileInfo.max_slot_no_in_files(Index.elems(ost.current_map))

        write_open_state(env, mod)

    def _garbage_collect_file(
        self, has_fs: HasFS[H], ost: OpenState, file_id: FileId, fi: FileInfo.FileInfo
    ) -> None:
        """Remove the file (one system call), then its blocks from the indices.
        Call under :attr:`~.state.VolatileDBEnv.mutex` (see ``garbage_collect``).

        Haskell: ``garbageCollectFile`` (Impl.hs:507-543).
        """
        has_fs.remove_file(file_path(file_id))
        ost.own_maps()
        rev = ost.rev_map
        deleted_pairs = [(rev[h].block_info.prev_hash, h) for h in fi.hashes if h in rev]
        for h in fi.hashes:
            rev.pop(h, None)
        for prev, h in deleted_pairs:
            delete_map_set(prev, h, ost.succ_map)
        ost.current_map = Index.delete(file_id, ost.current_map)

    # -- STM getters -------------------------------------------------------------

    def _snapshot(self) -> OpenState:
        """The open state with its maps marked shared (``getterSTM``,
        Impl.hs:605-616). Call under the mutex.
        """
        ost = self._env.open_state()
        ost.shared = True
        return ost

    def filter_by_predecessor(self) -> Callable[[ChainHash], frozenset[bytes]]:
        """Haskell: ``filterByPredecessorImpl`` (Impl.hs:545-551)."""
        with self._env.mutex:
            succ = self._snapshot().succ_map
        empty: frozenset[bytes] = frozenset()
        return lambda prev: succ.get(prev, empty)

    def get_block_info(self) -> Callable[[bytes], BlockInfo | None]:
        """Haskell: ``getBlockInfoImpl`` (Impl.hs:553-559)."""
        with self._env.mutex:
            rev = self._snapshot().rev_map

        def lookup(h: bytes) -> BlockInfo | None:
            ibi = rev.get(h)
            return None if ibi is None else ibi.block_info

        return lookup

    def get_max_slot_no(self) -> MaxSlotNo:
        """Haskell: ``getMaxSlotNoImpl`` (Impl.hs:561-566)."""
        with self._env.mutex:
            return self._env.open_state().max_slot_no


def _read_at[H](has_fs: HasFS[H], ibi: InternalBlockInfo, offset: int, size: int) -> bytes:
    """``withFile ... ReadMode`` and ``hGetExactlyAt`` (Impl.hs:297-306)."""
    with with_file(has_fs, ibi.file, ReadMode()) as h:
        return h_get_exactly_at(has_fs, h, size, offset)


def _next_file[H](has_fs: HasFS[H], ost: OpenState) -> None:
    """Close the current file and start ``blocks-<id + 1>.dat`` (it must not
    exist).

    Haskell: ``nextFile`` (Impl.hs:572-603).
    """
    new_id = ost.write_id + 1
    file = file_path(new_id)
    has_fs.h_close(ost.write_handle)  # type: ignore[arg-type]
    h = has_fs.h_open(file, AppendMode(AllowExisting.MUST_BE_NEW))
    ost.write_handle = h  # type: ignore[assignment]
    ost.write_path = file
    ost.write_id = new_id
    ost.write_offset = 0
    ost.current_map = Index.insert(new_id, FileInfo.empty(), ost.current_map)
