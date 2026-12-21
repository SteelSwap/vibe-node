"""vibe.cardano.ledger.core -- the cardano-ledger-core package.

Mirrors ``libs/cardano-ledger-core`` (``Cardano.Ledger.*``): era-independent
base types, ``Coin``, credentials, addresses, protocol-parameter classes and
the ledger state containers. Era packages live under
``vibe.cardano.ledger.eras.<era>``.

This ``__init__`` re-exports nothing: contract modules below it must stay
importable without pulling in implementation code (M7 conventions §1).
"""
