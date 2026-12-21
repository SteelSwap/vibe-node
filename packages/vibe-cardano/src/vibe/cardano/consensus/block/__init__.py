"""vibe.cardano.consensus.block: ``Ouroboros.Consensus.Block.*`` (block-level types).

Submodules:

* ``real_point``: ``Ouroboros.Consensus.Block.RealPoint`` (:class:`RealPoint`,
  a point that is never genesis).

This ``__init__`` deliberately re-exports nothing. Importing a contract module
under ``vibe.cardano.consensus.block`` runs this file first, so it must stay
free of implementation imports (contract-layering guard, rework plan §2.2,
``tests/contracts/test_api_layering.py``).
"""
