"""vibe.cardano.ledger.core: the cardano-ledger-core package (M7 rework).

Mirrors vendor/cardano-ledger/libs/cardano-ledger-core. The serialization
system (m7.1) owns the wire types and codecs here; the ledger systems (m7.4)
own rules, state and the in-state compact forms (rework plan §2.3).

This ``__init__`` re-exports nothing: import from the submodules.
"""
