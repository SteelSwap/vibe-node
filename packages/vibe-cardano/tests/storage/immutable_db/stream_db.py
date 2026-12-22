"""Streaming test harness: an ImmutableDB environment built straight from files.

Opening a DB (``openDB``, validation) is M7.2.2 and appending is M7.2.3, so
these helpers build what :func:`~vibe.cardano.storage.immutable_db.iterator.stream_impl`
needs by hand:

* :func:`open_fixture_db` opens Haskell-written chunk triples with the tip
  taken from the last secondary entry (its block number from the header);
* :func:`write_db` writes a synthetic chain in Haskell's layout (finalised
  past chunks, empty chunks for skipped ones, EBBs in relative slot 0, the
  current chunk's primary index ending at its last filled slot), the shape
  ``appendBlockImpl`` (Impl.hs:498-623) leaves on disk;
* :class:`StreamEnv` is the environment, with ``withOpenState``'s contract
  (``ClosedDBError`` when closed; an ``FsError`` is wrapped as
  ``FileSystemError``, and any ``UnexpectedFailure`` closes the DB);
* :class:`StreamDB` is an ``ImmutableDB`` whose ``stream`` is ``stream_impl``,
  for the API helpers (``stream_all``, ``stream_after_point``, ...).
"""

from __future__ import annotations

import hashlib
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import ORIGIN, Origin
from vibe.cardano.storage.fs.api import (
    AllowExisting,
    AppendMode,
    FsError,
    HasFS,
    MountPoint,
    h_put_all,
    with_file,
)
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import primary, secondary
from vibe.cardano.storage.immutable_db.api import (
    BlockComponentSpec,
    ClosedDBError,
    FileSystemError,
    GetApply,
    GetPure,
    Iterator,
    MissingBlock,
    StreamFrom,
    StreamTo,
    Tip,
    UnexpectedFailure,
)
from vibe.cardano.storage.immutable_db.chunks import (
    ChunkInfo,
    chunk_index_of_slot,
    chunk_slot_for_block_or_ebb,
    max_relative_index,
    slot_no_of_ebb,
)
from vibe.cardano.storage.immutable_db.index import file_backed_index
from vibe.cardano.storage.immutable_db.iterator import stream_impl
from vibe.cardano.storage.immutable_db.state import OpenState, close_open_handles, mk_open_state
from vibe.cardano.storage.immutable_db.types import EBB, Block
from vibe.cardano.storage.immutable_db.util import fs_path_chunk_file
from vibe.core.rwlock import RWLock

from .haskell_db import PREVIEW_CHUNK_INFO, copy_fixtures, shelley_header_fields


def components(*cs: BlockComponentSpec) -> BlockComponentSpec:
    """A component returning the tuple of ``cs``, built from ``GetPure`` and
    ``GetApply`` as Haskell's ``(,,) <$> a <*> b <*> c``.
    """

    def collect(n: int, acc: tuple[Any, ...] = ()) -> Any:
        if n == 0:
            return acc
        return lambda x: collect(n - 1, (*acc, x))

    spec: BlockComponentSpec = GetPure(collect(len(cs)))
    for c in cs:
        spec = GetApply(spec, c)
    return spec


class StreamEnv[H]:
    """An ``IteratorEnv``: the files, the chunk geometry and one open state."""

    def __init__(
        self,
        has_fs: HasFS[H],
        chunk_info: ChunkInfo,
        ost: OpenState[H],
        *,
        check_integrity: Callable[[Any], bool] = lambda _b: True,
        codec_config: object = None,
    ) -> None:
        self.has_fs = has_fs
        self.chunk_info = chunk_info
        self.codec_config = codec_config
        self.check_integrity = check_integrity
        self.ost: OpenState[H] | None = ost
        self.lock = RWLock()

    def with_open_state[R](self, action: Callable[[HasFS[H], OpenState[H]], R]) -> R:
        with self.lock.read():
            ost = self.ost
            if ost is None:
                raise ClosedDBError()
            try:
                try:
                    return action(self.has_fs, ost)
                except FsError as e:  # wrapFsError (Impl/Util.hs:111-118)
                    raise FileSystemError(e) from e
            except UnexpectedFailure:
                self.close()
                raise

    def close(self) -> None:
        ost, self.ost = self.ost, None
        if ost is not None:
            close_open_handles(self.has_fs, ost)


class StreamDB[H]:
    """The parts of an ``ImmutableDB`` streaming needs: tip, stream, close."""

    def __init__(self, env: StreamEnv[H]) -> None:
        self.env = env

    def close_db(self) -> None:
        self.env.close()

    def get_tip(self) -> Tip | Origin:
        return self.env.with_open_state(lambda _fs, ost: ost.current_tip)

    def get_block_component(self, component: BlockComponentSpec, point: RealPoint) -> Any:
        raise NotImplementedError("M7.2.3")

    def append_block(self, block: object) -> None:
        raise NotImplementedError("M7.2.3")

    def stream(
        self, component: BlockComponentSpec, start: StreamFrom, end: StreamTo
    ) -> Iterator[Any] | MissingBlock:
        return stream_impl(self.env, component, start, end)

    def get_block_at_or_after_point(self, point: RealPoint) -> Any:
        raise NotImplementedError("M7.2.3")


def _open[H](
    has_fs: HasFS[H], chunk_info: ChunkInfo, current_chunk: int, tip: Tip | Origin, **kw: Any
) -> StreamDB[H]:
    index = file_backed_index(has_fs, chunk_info)
    ost = mk_open_state(has_fs, index, current_chunk, tip, AllowExisting.ALLOW_EXISTING)
    return StreamDB(StreamEnv(has_fs, chunk_info, ost, **kw))


# ---------------------------------------------------------------------------
# Haskell-written fixtures
# ---------------------------------------------------------------------------


def dir_tip(chunk_dir: Path, chunk_info: ChunkInfo = PREVIEW_CHUNK_INFO) -> tuple[int, Tip]:
    """The current chunk and tip of a Haskell-written ImmutableDB directory
    (Shelley-based blocks only): the highest-numbered chunk, and the last
    entry of the last non-empty secondary index, with the block number read
    from that block's header. ``openDB`` (M7.2.2) does this properly.
    """
    numbers = sorted(int(p.stem) for p in chunk_dir.glob("*.chunk") if p.stem.isdigit())
    assert numbers, f"no chunk files in {chunk_dir}"
    for chunk in reversed(numbers):
        raw = (chunk_dir / f"{chunk:05d}.secondary").read_bytes()
        if raw:
            break
    else:
        raise AssertionError("an empty DB has no tip")
    last = secondary.get_entry(raw, len(raw) - secondary.ENTRY_SIZE, False)
    with (chunk_dir / f"{chunk:05d}.chunk").open("rb") as f:
        f.seek(last.block_offset + last.header_offset)
        hdr = f.read(last.header_size)
    assert isinstance(last.block_or_ebb, Block)
    tip = Tip(last.block_or_ebb.slot, False, shelley_header_fields(hdr).block_no, last.header_hash)
    return numbers[-1], tip


def open_dir(chunk_dir: Path, chunk_info: ChunkInfo = PREVIEW_CHUNK_INFO, **kw: Any) -> StreamDB:
    """Open a Haskell-written ImmutableDB directory in place (opens the
    current chunk's files for appending, as ``mkOpenState`` does, without
    writing to them).
    """
    current, tip = dir_tip(chunk_dir, chunk_info)
    fs = io_has_fs(MountPoint(str(chunk_dir)))
    return _open(fs, chunk_info, current, tip, **kw)


def open_fixture_db(dest: Path, chunks: tuple[int, ...], **kw: Any) -> StreamDB[Any]:
    """Copy fixture ``chunks`` into ``dest`` and open them, the last one as
    the current chunk.
    """
    copy_fixtures(dest, chunks)
    return open_dir(dest, **kw)


# ---------------------------------------------------------------------------
# Synthetic chains in Haskell's layout
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SynthBlock:
    """A test block: an opaque byte string with a header slice whose
    Blake2b-256 is the block's hash.
    """

    slot: int
    is_ebb: bool
    block_no: int
    raw: bytes
    header_offset: int
    header_size: int

    @property
    def header(self) -> bytes:
        return self.raw[self.header_offset : self.header_offset + self.header_size]

    @property
    def hash(self) -> bytes:
        return hashlib.blake2b(self.header, digest_size=32).digest()

    @property
    def point(self) -> RealPoint:
        return RealPoint(self.slot, self.hash)

    def tip(self) -> Tip:
        return Tip(self.slot, self.is_ebb, self.block_no, self.hash)


def synth_block(slot: int, is_ebb: bool, block_no: int, body_size: int = 16) -> SynthBlock:
    """A block of ``3 + 24 + body_size`` bytes; the header is bytes 3..27."""
    header = slot.to_bytes(8) + block_no.to_bytes(8) + (b"EBB!" if is_ebb else b"BLK!") + b"hdr!"
    body = hashlib.shake_256(header).digest(body_size)
    return SynthBlock(slot, is_ebb, block_no, b"\x82\x07\x84" + header + body, 3, len(header))


def write_db[H](
    has_fs: HasFS[H], chunk_info: ChunkInfo, blocks: Sequence[SynthBlock]
) -> tuple[int, Tip | Origin]:
    """Write ``blocks`` (in chain order) as Haskell would have appended them;
    returns the current chunk and the tip.
    """
    by_chunk: dict[int, list[tuple[int, SynthBlock]]] = {}
    for b in blocks:
        boe = EBB(chunk_index_of_slot(chunk_info, b.slot)) if b.is_ebb else Block(b.slot)
        if b.is_ebb:
            assert slot_no_of_ebb(chunk_info, boe.epoch) == b.slot  # type: ignore[union-attr]
        cs = chunk_slot_for_block_or_ebb(chunk_info, boe)
        by_chunk.setdefault(cs.chunk_index, []).append((cs.chunk_relative.index, b))
    last_chunk = max(by_chunk) if by_chunk else 0
    for chunk in range(last_chunk + 1):
        items = by_chunk.get(chunk, [])
        data = bytearray()
        entries: list[secondary.Entry] = []
        filled: set[int] = set()
        for idx, b in items:
            entries.append(
                secondary.Entry(
                    len(data),
                    b.header_offset,
                    b.header_size,
                    zlib.crc32(b.raw),
                    b.hash,
                    EBB(chunk) if b.is_ebb else Block(b.slot),
                )
            )
            filled.add(idx)
            data += b.raw
        if chunk < last_chunk:  # finalised: every slot of the chunk
            n_slots = max_relative_index(chunk_info.chunk_size) + 1
        else:  # current chunk: up to the last filled slot
            n_slots = max(filled) + 1 if filled else 0
        offsets = [0]
        for i in range(n_slots):
            offsets.append(offsets[-1] + (secondary.ENTRY_SIZE if i in filled else 0))
        index = primary.mk(chunk, offsets)
        assert index is not None
        primary.write(has_fs, chunk, index)
        secondary.write_all_entries(has_fs, chunk, entries)
        with with_file(
            has_fs, fs_path_chunk_file(chunk), AppendMode(AllowExisting.ALLOW_EXISTING)
        ) as h:
            if data:
                h_put_all(has_fs, h, bytes(data))
    return last_chunk, blocks[-1].tip() if blocks else ORIGIN


def open_synth_db[H](
    has_fs: HasFS[H], chunk_info: ChunkInfo, blocks: Sequence[SynthBlock], **kw: Any
) -> StreamDB[H]:
    """Write ``blocks`` and open them."""
    current, tip = write_db(has_fs, chunk_info, blocks)
    return _open(has_fs, chunk_info, current, tip, **kw)
