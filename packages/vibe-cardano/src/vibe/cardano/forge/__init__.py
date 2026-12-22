"""vibe.cardano.forge -- block forging (``Ouroboros.Consensus.Block.Forging`` and friends).

The contract is :mod:`vibe.cardano.forge.api`. This ``__init__`` re-exports
nothing: importing the contract runs it, so it must stay free of
implementation imports (contract-layering guard, rework plan §2.2). Import
each symbol from the submodule that defines it.
"""
