"""Decode snapshot maps and sets straight into a ``StateStore`` (no full map in memory).

The ledger-state decoders call these when their ``Interns`` carries a store. Each one
runs the same version-gated combinator as the in-memory decoder (``decode_map_into``,
``decode_set_into``: same length forms, duplicate rules and failure messages) and hands
the entries to the store as they are decoded. Keys go in as their ``Ord``-preserving
key bytes (``rows``), so the ascending-order check below version 2 compares bytes.

``mapped``/``load_new_epoch_state`` decode a snapshot file in place (a read-only
``mmap``): the input's pages are file-backed and reclaimable, not a copy on the heap.
``release_behind`` then drops them from the page cache as the decoder passes them
(Linux), so a load does not leave the whole snapshot cached (and charged to the
process's cgroup) on top of the store it writes.
"""

from __future__ import annotations

import mmap
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoder import VersionedDecoder, decode_map_into, decode_set_into
from vibe.cardano.ledger.core.state_codec import dec_credential_key
from vibe.cardano.ledger.state_store.rows import MapTable, SetTable
from vibe.cardano.ledger.state_store.store import StateStore
from vibe.cardano.ledger.state_store.views import SqliteStateMap, SqliteStateSet

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import EraCodec

__all__ = [
    "RELEASE_MODES",
    "RELEASE_STEP",
    "InputRelease",
    "dec_map_into_store",
    "dec_set_into_store",
    "load_new_epoch_state",
    "mapped",
    "release_behind",
]

RELEASE_STEP = 8 * 2**20  # drop the input behind the decoder every 8 MiB it advances
RELEASE_MODES = ("both", "fadvise", "madvise", "off")
_CAN_DROP = hasattr(os, "posix_fadvise")  # Linux (and other POSIX); not macOS


@contextmanager
def mapped(path: Path | str) -> Iterator[mmap.mmap | bytes]:
    """A read-only map of ``path`` for the decoder (``b""`` for an empty file).

    ``VersionedDecoder`` reads an ``mmap`` in place (``binary.reader``); every value it
    returns is an independent ``bytes``, so nothing decoded refers to the map after it
    is closed. ``MADV_SEQUENTIAL`` where the platform has it: the decoder reads once,
    front to back.
    """
    with open(path, "rb") as f:
        if f.seek(0, 2) == 0:
            yield b""
            return
        m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    try:
        if hasattr(mmap, "MADV_SEQUENTIAL"):
            m.madvise(mmap.MADV_SEQUENTIAL)
        yield m
    finally:
        m.close()


class InputRelease:
    """Drops a mapped snapshot's pages from the page cache behind the decoder.

    ``advance(offset)`` is called with the decoder's offset after every batch a fresh
    load writes (``StateStore.loading(body, consumed=...)``). Once the page-aligned offset is
    ``step`` past the last drop, the range in between is dropped; ``finish`` drops the
    rest of the file. The ranges are contiguous, increasing and page-aligned (the last
    ends at the file's size).

    **Never read again.** The streaming decoders read forwards. The only re-read of
    earlier bytes is ``with_slice`` (it slices ``[start, offset)`` when its term ends),
    and every ``with_slice`` in the ledger-state decoders wraps one ``decode_term``
    or ``skip_term`` (the undecoded gov state, reward update, a ``TxOut`` in its CBOR
    form; base-type slices): no store load, so no ``advance``, runs inside one, and a range handed to
    ``advance`` is never read again (``test_input_pages_are_released_behind_the_decoder``
    asserts it at every drop). A re-read would still be correct, only slower: the file
    is read-only, so a dropped page faults back in.

    **Which call.** ``mode``: ``both`` (the default) is ``madvise(MADV_DONTNEED)`` on the
    range of the mapping, then ``posix_fadvise(POSIX_FADV_DONTNEED)`` on the file.
    ``madvise`` alone only unmaps the pages from this process (``RssFile`` falls, the
    page cache and the cgroup's ``file`` do not); ``fadvise`` alone skips pages still
    mapped, which is every page the decoder touched. ``off``: bookkeeping only. On a
    platform without ``posix_fadvise`` (macOS) nothing is dropped.
    """

    __slots__ = ("_data", "_done", "_fd", "_mode", "_size", "_step")

    def __init__(
        self,
        path: Path | str,
        data: mmap.mmap | bytes,
        *,
        mode: str = "both",
        step: int = RELEASE_STEP,
    ) -> None:
        if mode not in RELEASE_MODES:
            raise ValueError(f"release mode {mode!r}")
        if step <= 0 or step % mmap.PAGESIZE:
            raise ValueError(f"release step {step} is not a positive multiple of the page size")
        self._data, self._mode, self._step = data, mode, step
        self._size = len(data)
        self._done = 0
        mapped_file = type(data) is mmap.mmap and _CAN_DROP and mode in ("both", "fadvise")
        self._fd = os.open(path, os.O_RDONLY) if mapped_file else None

    def advance(self, offset: int) -> None:
        """The decoder is at ``offset`` and never reads before it: drop up to its page."""
        end = min(offset, self._size)
        end -= end % mmap.PAGESIZE
        if end - self._done >= self._step:
            self._drop_pages(self._done, end)
            self._done = end

    def finish(self) -> None:
        """Drop the rest of the file (the decode ended, or failed)."""
        try:
            if self._done < self._size:
                self._drop_pages(self._done, self._size)
                self._done = self._size
        finally:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None

    def _drop_pages(self, start: int, end: int) -> None:
        if type(self._data) is not mmap.mmap or not _CAN_DROP:
            return
        if self._mode in ("both", "madvise") and hasattr(mmap, "MADV_DONTNEED"):
            self._data.madvise(mmap.MADV_DONTNEED, start, end - start)
        if self._fd is not None:
            os.posix_fadvise(self._fd, start, end - start, os.POSIX_FADV_DONTNEED)


@contextmanager
def release_behind(
    path: Path | str,
    data: mmap.mmap | bytes,
    *,
    mode: str = "both",
    step: int = RELEASE_STEP,
) -> Iterator[InputRelease]:
    """An ``InputRelease`` for ``data`` (``mapped(path)``); the rest is dropped on exit.

    Pass its ``advance`` as ``StateStore.loading(body, fresh=True, consumed=...)``.
    """
    rel = InputRelease(path, data, mode=mode, step=step)
    try:
        yield rel
    finally:
        rel.finish()


def load_new_epoch_state(
    path: Path | str,
    era: EraCodec,
    store: StateStore,
    *,
    step: int = RELEASE_STEP,
) -> NewEpochState:
    """``decode_new_epoch_state`` of the file ``path`` (exactly one ``NewEpochState``) into ``store``.

    The file is mapped, not read, and its pages are dropped from the page cache behind
    the decoder (``release_behind``, every ``step`` bytes). The store load is
    atomic (``StateStore.loading``).
    """
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import decode_new_epoch_state

    with mapped(path) as data, release_behind(path, data, step=step) as rel:
        return store.loading(  # the decoder's fresh load joins this one
            lambda: decode_new_epoch_state(data, era, store), fresh=True, consumed=rel.advance
        )


def dec_map_into_store(
    d: VersionedDecoder,
    store: StateStore,
    table: MapTable,
    decode_key: Callable[[VersionedDecoder], bytes],
    decode_value: Callable[[VersionedDecoder, bytes], Any],
) -> SqliteStateMap[Any, Any]:
    """``decodeMap`` of ``table``'s entries into ``store``; the flushed version's view."""

    def load() -> SqliteStateMap[Any, Any]:
        decode_map_into(d, decode_key, decode_value, lambda it: store.load_map(table, it))
        return store.anchor_map(table)

    return store.loading(load, fresh=False, position=d.offset)


def dec_set_into_store(
    d: VersionedDecoder, store: StateStore, table: SetTable, owner: bytes
) -> SqliteStateSet[Any]:
    """``decodeSet`` of credentials into ``owner``'s rows of ``table``; its view."""

    def load() -> SqliteStateSet[Any]:
        decode_set_into(d, dec_credential_key, lambda it: store.load_set(table, owner, it))
        return store.anchor_set(table, owner)

    return store.loading(load, fresh=False, position=d.offset)
