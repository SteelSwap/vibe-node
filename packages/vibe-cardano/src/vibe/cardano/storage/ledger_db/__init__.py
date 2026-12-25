"""LedgerDB: the ledger states of the last k blocks, their tables and snapshots.

Mirrors ``Ouroboros.Consensus.Storage.LedgerDB`` (ouroboros-consensus 5.5.0.0,
cardano-node 11.2.4). The contract is :mod:`vibe.cardano.storage.ledger_db.api`;
the V2 core (module 6.3) is :mod:`vibe.cardano.storage.ledger_db.v2` with
:mod:`~vibe.cardano.storage.ledger_db.forker`, :mod:`~vibe.cardano.storage.ledger_db.args`
and :mod:`~vibe.cardano.storage.ledger_db.diff`; snapshots and replay are module 6.4.

This ``__init__`` re-exports nothing, so importing the contract never imports
an implementation (contract layering rule, ``packages/vibe-cardano/CONVENTIONS.md``).
"""
