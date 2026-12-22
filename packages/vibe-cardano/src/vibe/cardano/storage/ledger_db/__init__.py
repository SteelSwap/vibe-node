"""LedgerDB: the ledger states of the last k blocks, their tables and snapshots.

Mirrors ``Ouroboros.Consensus.Storage.LedgerDB`` (ouroboros-consensus 5.5.0.0,
cardano-node 11.2.4). The contract is :mod:`vibe.cardano.storage.ledger_db.api`;
the V2 in-memory implementation lands in later modules of the M7 rework
(6.3 LedgerSeq and forkers, 6.4 snapshots and replay).

This ``__init__`` re-exports nothing, so importing the contract never imports
an implementation (contract layering rule, ``packages/vibe-cardano/CONVENTIONS.md``).
"""
