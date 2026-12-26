"""vibe.cardano.ledger.eras.alonzo.rules: the Alonzo transition rules (``Cardano.Ledger.Alonzo.Rules``).

Mirrors vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Rules. Conway
reuses their failure types and helpers (``Alonzo.ValidationTagMismatch``,
``Alonzo.when2Phase``, ``Alonzo.AlonzoUtxoEvent``, and UTXOW's datum, redeemer and
integrity-hash checks) and runs some of their transitions inside its own rules (Conway's
BBODY runs ``Alonzo.bbodyTransition``). This ``__init__`` re-exports nothing (M7
conventions §1): import from the submodules.
"""
