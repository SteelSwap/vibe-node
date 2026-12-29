"""vibe.cardano.storage: ChainDB, ImmutableDB, VolatileDB and LedgerDB.

Mirrors ``Ouroboros.Consensus.Storage``. Import from the submodules. The
package ``__init__`` re-exports nothing: it is the parent of the contract
modules (``chain_db.api``, ``ledger_db.api``, ``immutable_db.api``,
``volatile_db.api`` and ``fs.api``), and importing a contract must not import
an implementation (contract layering rule,
``packages/vibe-cardano/CONVENTIONS.md``).

- ``chain_db``, ``ledger_db``, ``immutable_db``, ``volatile_db``, ``fs``: the
  contracts and their implementations. The node opens them all through
  ``openChainDB`` (:mod:`vibe.cardano.node.chain_db_open`); the pre-M7
  ChainDB, LedgerDB and chain follower were deleted at the M7.6.9d cutover.
- ``cardano_disk``: the Cardano disk-block codec the ImmutableDB and
  VolatileDB codecs decode with.
"""
