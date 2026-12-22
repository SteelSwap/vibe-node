"""Disk-backed storage for the large ledger-state maps (decision A3, Plane VNODE-18).

The account maps of ``NewEpochState`` (accounts, instant stake, DReps, the Shelley-era
pointer maps) and the pools' and DReps' delegator sets are kept in one stdlib
``sqlite3`` file per state directory, behind the ``StateMap``/``StateSet`` interfaces
of ``ledger.core.state.state_map``. The records, their field names and their CBOR are
Haskell's; Haskell itself keeps these maps in memory (``Data.Map``), so this package
is a recorded deviation (docs/specs/gaps/ledger.md) made for criterion 6 (memory).

* ``store``: ``StateStore``, the SQLite anchor (WAL, ``synchronous=FULL``), atomic
  batched flushes, snapshot loading;
* ``changelog``: the in-memory diffs of the last k versions (the behaviour to match is
  LedgerDB V2's duplicated ``LedgerTablesHandle``, per decision 1; M7.6.3 adds the
  pinned read view per forker);
* ``views``: ``SqliteStateMap`` / ``SqliteStateSet``, one version each;
* ``rows``: the tables, with keys packed so that byte order is Haskell ``Ord``;
* ``load``: decoders streaming snapshot entries into the store;
* ``ledger``: the ledger-state walks (flush a whole ``NewEpochState``; the
  epoch-boundary active stake as one SQL scan).
"""

from __future__ import annotations

from vibe.cardano.ledger.state_store.changelog import StaleVersionError
from vibe.cardano.ledger.state_store.store import FILE_NAME, StateStore
from vibe.cardano.ledger.state_store.views import SqliteStateMap, SqliteStateSet

__all__ = [
    "FILE_NAME",
    "SqliteStateMap",
    "SqliteStateSet",
    "StaleVersionError",
    "StateStore",
]
