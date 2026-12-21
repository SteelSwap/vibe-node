"""vibe.cardano.ledger.eras: one package per ledger era (M7 rework).

``ledger/eras/<era>/`` mirrors vendor/cardano-ledger/eras/<era>/impl: the era's
types and its STS rules. This ``__init__`` re-exports nothing (M7 conventions
§1): import from the submodules.
"""
