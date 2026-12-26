"""vibe.cardano.ledger.eras.babbage.rules: the Babbage transition rules (``Cardano.Ledger.Babbage.Rules``).

Mirrors vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules. Conway
reuses their failure types and helpers (``Babbage.expectScriptsToPass``,
``Babbage.babbageEvalScriptsTxInvalid``, ``Babbage.updateUTxOState``, and
``babbageUtxowTransition``, which is Conway's UTXOW transition). This ``__init__``
re-exports nothing (M7 conventions §1): import from the submodules.
"""
