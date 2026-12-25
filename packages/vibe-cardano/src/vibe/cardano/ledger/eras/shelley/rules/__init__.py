"""vibe.cardano.ledger.eras.shelley.rules: the Shelley transition rules (``Cardano.Ledger.Shelley.Rules``).

Mirrors vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules. Conway
reuses several of them unchanged (``type instance EraRule "SNAP" ConwayEra =
Shelley.SNAP ConwayEra``, Conway/Era.hs:245-249). This ``__init__`` re-exports nothing
(M7 conventions §1): import from the submodules.
"""
