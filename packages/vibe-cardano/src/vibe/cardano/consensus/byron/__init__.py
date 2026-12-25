"""vibe.cardano.consensus.byron — the Byron block as consensus sees it.

Mirrors ``Ouroboros.Consensus.Byron.*`` (ouroboros-consensus-cardano). Only
what the hard fork combinator needs of Byron exists so far: its era
parameters and its partial ledger config (:mod:`~vibe.cardano.consensus.byron.ledger`).
The Byron ledger and PBFT are DEFER-LOW (plan §7.3).

This ``__init__`` re-exports nothing.
"""
