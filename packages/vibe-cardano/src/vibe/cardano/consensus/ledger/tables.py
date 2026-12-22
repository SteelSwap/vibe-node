"""UTxO ledger tables: the UTxO lives next to ``NewEpochState``, not inside it.

Haskell's LedgerDB V2 holds, for every retained state, a ``StateRef``: the ledger
state with *empty* tables (``l blk EmptyMK``) and a handle on its tables
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:140-164).
For a Shelley-based era the table is the UTxO, and ``unstowLedgerTables`` moves it
out of ``NewEpochState``: the ``utxosUtxo`` field is left as ``mempty`` and the map
becomes the ``ValuesMK`` table; ``stowLedgerTables`` puts it back
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:424-456,
through ``slUtxoL`` :494-501; the class is
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Tables.hs:245-248).
vibe does the same (Elder's decision A2): the in-memory ``NewEpochState`` has an empty
UTxO and the UTxO is read through a ``UTxOTables``.

``UTxOTables`` is the read side of a table that the NewEpochState code needs: a
batch point lookup (``read``), a range read in ``TxIn`` order (``read_range``) and the
size (``tables_size``). They are ``LedgerTablesHandle``'s ``read``/``readRange``/
``tablesSize`` (LedgerSeq.hs:107-136) without the era argument and without ``IO``.
S6's memory-mapped Arrow store (decision A1) implements it; the only implementation
here is ``InMemoryUTxOTables``, for tests and goldens.

Encoding a ``NewEpochState`` for a golden or a stowed snapshot stows the UTxO from
the tables only while it is being written: ``ledger_state_codec.encode_new_epoch_state``
takes the tables and streams them into the ``utxosUtxo`` field, so no stowed state is
ever built (``stow_ledger_tables`` exists for tests and conversion).
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from vibe.cardano.ledger.core.state.utxo import EMPTY_UTXO, UTxO

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.tx_in import TxIn
    from vibe.cardano.ledger.core.tx_out import CompactTxOut
    from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__all__ = [
    "InMemoryUTxOTables",
    "UTxOTables",
    "iter_tables",
    "stow_ledger_tables",
    "unstow_ledger_tables",
]

#: Entries per ``read_range`` call when streaming a whole table.
RANGE_CHUNK = 65536


class UTxOTables(Protocol):
    """The UTxO table of one ledger state: ``TxIn`` to the in-state ``TxOut``.

    Haskell: ``LedgerTables (LedgerState (ShelleyBlock proto era)) ValuesMK``, read
    through ``LedgerTablesHandle`` (LedgerSeq.hs:107-136).
    """

    def read(self, keys: Iterable[TxIn]) -> Mapping[TxIn, CompactTxOut]:
        """The entries of ``keys`` that are present (``read``: ``Map.restrictKeys``, InMemory.hs:110-119)."""
        ...

    def read_range(
        self, start: TxIn | None, count: int
    ) -> tuple[Mapping[TxIn, CompactTxOut], TxIn | None]:
        """Up to ``count`` entries with keys strictly after ``start`` (from the first if ``None``).

        The mapping iterates in ascending ``TxIn`` order (Haskell ``Ord``: transaction
        id, then index, compared as numbers, not as MemPack bytes; ``iter_tables``
        checks it); the second value is the last key returned, ``None`` when
        nothing was left (``readRange``, LedgerSeq.hs:110-125; the InMemory backend's
        ``Map.split`` then ``Map.take``, InMemory.hs:121-128).
        """
        ...

    @property
    def tables_size(self) -> int:
        """Number of entries (``tablesSize``, LedgerSeq.hs:135-136)."""
        ...


class InMemoryUTxOTables:
    """A ``UTxOTables`` over a ``dict``; the sorted key list is built on first range read.

    Haskell: the InMemory backend's ``ValuesMK`` handle
    (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs:75-128).

    A ``dict`` is taken as is, not copied (the table never writes to it), so
    unstowing a decoded state does not hold the UTxO twice.
    """

    __slots__ = ("_m", "_sorted")

    def __init__(self, entries: Mapping[TxIn, CompactTxOut] | None = None) -> None:
        self._m: dict[TxIn, CompactTxOut] = (
            entries if type(entries) is dict else dict(entries or {})
        )
        self._sorted: list[TxIn] | None = None

    def read(self, keys: Iterable[TxIn]) -> dict[TxIn, CompactTxOut]:
        m = self._m
        return {k: m[k] for k in keys if k in m}

    def read_range(
        self, start: TxIn | None, count: int
    ) -> tuple[dict[TxIn, CompactTxOut], TxIn | None]:
        if self._sorted is None:
            self._sorted = sorted(self._m)
        keys = self._sorted
        i = 0 if start is None else bisect_right(keys, start)
        chunk = keys[i : i + count]
        m = self._m
        return {k: m[k] for k in chunk}, (chunk[-1] if chunk else None)

    @property
    def tables_size(self) -> int:
        return len(self._m)


def iter_tables(
    tables: UTxOTables, chunk: int = RANGE_CHUNK
) -> Iterator[tuple[TxIn, CompactTxOut]]:
    """Every entry in ascending ``TxIn`` order, ``chunk`` entries per ``read_range``.

    Fails if the table yields a key that is not strictly after the previous one.
    Haskell's ``readRange`` lets a backend's storage order differ from ``Ord``
    (LedgerSeq.hs:116-120) because the result is a ``Map``; the encoder here streams
    the entries straight into ``utxosUtxo``, so the order must be ``Ord`` itself. The
    trap: the MemPack key (``pack_tx_in``) stores the index little-endian, so sorting
    packed keys by bytes misorders indices from 256 on.
    """
    start: TxIn | None = None
    prev: TxIn | None = None
    while True:
        values, last = tables.read_range(start, chunk)
        if last is None:
            return
        for k, v in values.items():
            if prev is not None and not prev < k:
                raise ValueError(f"UTxO table out of TxIn order: {k!r} after {prev!r}")
            prev = k
            yield k, v
        start = last


def unstow_ledger_tables(nes: NewEpochState) -> tuple[NewEpochState, InMemoryUTxOTables]:
    """Move the UTxO out of ``nes``: the state with an empty ``utxosUtxo``, and the table.

    Haskell: ``unstowLedgerTables`` for ``LedgerState (ShelleyBlock proto era)``
    (Ledger.hs:443-456): ``slUtxoL st mempty`` returns the old UTxO and the state
    with ``mempty`` in its place.
    """
    utxo = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo
    return _with_utxo(nes, EMPTY_UTXO), InMemoryUTxOTables(utxo.un_utxo)


def stow_ledger_tables(nes: NewEpochState, tables: UTxOTables) -> NewEpochState:
    """Put the whole table back into ``utxosUtxo`` (tests and conversion only).

    Haskell: ``stowLedgerTables`` (Ledger.hs:428-442), ``slUtxoL st (UTxO m)``. This
    materialises the whole UTxO in memory; encoding never needs it, because
    ``encode_new_epoch_state(nes, era, tables)`` streams the table instead.
    """
    return _with_utxo(nes, UTxO(dict(iter_tables(tables))))


def _with_utxo(nes: NewEpochState, utxo: UTxO) -> NewEpochState:
    """``slUtxoL``: ``nesEsL . esLStateL . lsUTxOStateL . utxoL`` (Ledger.hs:494-501)."""
    es = nes.nes_es
    ls = es.es_l_state
    us = replace(ls.ls_utxo_state, utxos_utxo=utxo)
    return replace(nes, nes_es=replace(es, es_l_state=replace(ls, ls_utxo_state=us)))
