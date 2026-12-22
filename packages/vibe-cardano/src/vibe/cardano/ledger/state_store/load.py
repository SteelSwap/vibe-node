"""Decode snapshot maps and sets straight into a ``StateStore`` (no full map in memory).

The ledger-state decoders call these when their ``Interns`` carries a store. Each one
runs the same version-gated combinator as the in-memory decoder (``decode_map_into``,
``decode_set_into``: same length forms, duplicate rules and failure messages) and hands
the entries to the store as they are decoded. Keys go in as their ``Ord``-preserving
key bytes (``rows``), so the ascending-order check below version 2 compares bytes.

``mapped``/``load_new_epoch_state`` decode a snapshot file in place (a read-only
``mmap``): the input's pages are file-backed and reclaimable, not a copy on the heap.
"""

from __future__ import annotations

import mmap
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

__all__ = ["dec_map_into_store", "dec_set_into_store", "load_new_epoch_state", "mapped"]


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


def load_new_epoch_state(path: Path | str, era: EraCodec, store: StateStore) -> NewEpochState:
    """``decode_new_epoch_state`` of the file ``path`` (exactly one ``NewEpochState``) into ``store``.

    The file is mapped, not read; the store load is atomic (``StateStore.loading``).
    """
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import decode_new_epoch_state

    with mapped(path) as data:
        return decode_new_epoch_state(data, era, store)


def dec_map_into_store(
    d: VersionedDecoder,
    store: StateStore,
    table: MapTable,
    decode_key: Callable[[VersionedDecoder], bytes],
    decode_value: Callable[[VersionedDecoder, bytes], Any],
) -> SqliteStateMap[Any, Any]:
    """``decodeMap`` of ``table``'s entries into ``store``; the flushed version's view."""
    with store.loading(fresh=False):
        decode_map_into(d, decode_key, decode_value, lambda it: store.load_map(table, it))
        return store.anchor_map(table)


def dec_set_into_store(
    d: VersionedDecoder, store: StateStore, table: SetTable, owner: bytes
) -> SqliteStateSet[Any]:
    """``decodeSet`` of credentials into ``owner``'s rows of ``table``; its view."""
    with store.loading(fresh=False):
        decode_set_into(d, dec_credential_key, lambda it: store.load_set(table, owner, it))
        return store.anchor_set(table, owner)
