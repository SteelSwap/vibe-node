"""vibe.cardano.ledger.core: the cardano-ledger-core package (M7 rework).

Mirrors vendor/cardano-ledger/libs/cardano-ledger-core (``Cardano.Ledger.*``):
era-independent base types, ``Coin``, credentials, addresses,
protocol-parameter classes and the ledger state containers. Era packages live
under ``vibe.cardano.ledger.eras.<era>``. The serialization system (m7.1) owns
the wire types and codecs here; the ledger systems (m7.4) own rules, state and
the in-state compact forms (rework plan §2.3).

This ``__init__`` re-exports nothing: contract modules below it must stay
importable without pulling in implementation code (M7 conventions §1). Import
from the submodules.
"""
