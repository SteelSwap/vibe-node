"""vibe.cardano.consensus — the consensus layer (Ouroboros Praos and the HFC).

This package mirrors ``ouroboros-consensus`` (``Ouroboros.Consensus.*``) and
``ouroboros-consensus-protocol`` (``Ouroboros.Consensus.Protocol.*``). Import
every symbol from the submodule that defines it, as Haskell code imports from
the defining module.

This ``__init__`` deliberately re-exports nothing. Importing a contract module
under ``vibe.cardano.consensus`` runs this file first, so it must stay free of
implementation imports (contract-layering guard, rework plan §2.2,
``tests/contracts/test_api_layering.py``).
"""
