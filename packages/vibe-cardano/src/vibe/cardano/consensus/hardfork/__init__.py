"""vibe.cardano.consensus.hardfork — ``Ouroboros.Consensus.HardFork.*`` counterparts.

Mirrors ouroboros-consensus's hard fork combinator: ``History`` (era
summaries, time and epoch conversions), ``Combinator`` (the ``HardForkState``
telescope and the per-era dispatch of ledger, protocol and mempool), and the
Cardano instantiation in ``cardano/`` (``Ouroboros.Consensus.Cardano.*``).

Re-exports nothing (M7 conventions §1): import each symbol from the submodule
that defines it. Importing a contract module below runs this file first, so it
must stay free of implementation imports (``tests/contracts/test_api_layering.py``).
"""
