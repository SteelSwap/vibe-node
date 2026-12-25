"""ChainDB: ImmutableDB + VolatileDB + LedgerDB behind one chain-selecting API.

Mirrors ``Ouroboros.Consensus.Storage.ChainDB`` (ouroboros-consensus 5.5.0.0,
cardano-node 11.2.4). The contract modules are:

- :mod:`vibe.cardano.storage.chain_db.api`: the ``ChainDB`` record and
  ``AddBlockPromise`` (``ChainDB.API``);
- :mod:`vibe.cardano.storage.chain_db.follower`: ``Follower`` and ``ChainType``;
- :mod:`vibe.cardano.storage.chain_db.iterator`: ``Iterator``,
  ``IteratorResult`` and ``UnknownRange``;
- :mod:`vibe.cardano.storage.chain_db.chain_diff`: ``ChainDiff``
  (``Ouroboros.Consensus.Fragment.Diff``).

Implementation modules:

- :mod:`vibe.cardano.storage.chain_db.paths`: candidates, iterator paths and
  reachability through the VolatileDB (``ChainDB.Impl.Paths``);
- :mod:`vibe.cardano.storage.chain_db.iterator_impl`: iterators streaming a
  range across the ImmutableDB and the VolatileDB (``ChainDB.Impl.Iterator``);
- :mod:`vibe.cardano.storage.chain_db.follower_impl`: followers of the current
  chain across the ImmutableDB and the in-memory fragment
  (``ChainDB.Impl.Follower``).

This ``__init__`` re-exports nothing, so importing a contract never imports an
implementation (contract layering rule, ``packages/vibe-cardano/CONVENTIONS.md``).
"""
