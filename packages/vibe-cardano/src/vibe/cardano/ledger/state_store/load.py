"""Decode snapshot maps and sets straight into a ``StateStore`` (no full map in memory).

The ledger-state decoders call these when their ``Interns`` carries a store. Each one
runs the same version-gated combinator as the in-memory decoder (``decode_map_into``,
``decode_set_into``: same length forms, duplicate rules and failure messages) and hands
the entries to the store as they are decoded. Keys go in as their ``Ord``-preserving
key bytes (``rows``), so the ascending-order check below version 2 compares bytes.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.binary.decoder import VersionedDecoder, decode_map_into, decode_set_into
from vibe.cardano.ledger.core.state_codec import dec_credential_key
from vibe.cardano.ledger.state_store.rows import MapTable, SetTable
from vibe.cardano.ledger.state_store.store import StateStore
from vibe.cardano.ledger.state_store.views import SqliteStateMap, SqliteStateSet

__all__ = ["dec_map_into_store", "dec_set_into_store"]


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
