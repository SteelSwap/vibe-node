"""vibe.cardano.storage: ChainDB, ImmutableDB, VolatileDB and LedgerDB.

Mirrors ``Ouroboros.Consensus.Storage``. Import from the submodules. The
package ``__init__`` re-exports nothing: it is the parent of the contract
modules (``chain_db.api``, ``ledger_db.api``, ``immutable_db.api``,
``volatile_db.api`` and ``fs.api``), and importing a contract must not import
an implementation (contract layering rule,
``packages/vibe-cardano/CONVENTIONS.md``).

- ``chain_db``, ``ledger_db``, ``immutable_db``, ``volatile_db``, ``fs``: the
  M7 contracts and, as they land, their implementations.
- ``chaindb``, ``ledger``, ``chain_follower``, ``ledger_seq``: the pre-M7
  implementations, replaced module by module. The live node's VolatileDB is
  already ``volatile_db`` (M7.2.6) and its ImmutableDB ``immutable_db``
  (M7.2.7, opened in place on a Haskell or Mithril ``db/``).
"""
