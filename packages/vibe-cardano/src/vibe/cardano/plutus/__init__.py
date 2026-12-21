"""vibe.cardano.plutus: Plutus script evaluation (plutus-core / plutus-ledger-api 1.71 port).

The M7 rework (plan module m7.5) replaces the old uplc bridge with a port that
follows the Haskell package boundaries:

* ``vibe.cardano.plutus.core``: plutus-core (``Data``, AST, flat, builtins,
  costing, CEK machine). Contract: :mod:`vibe.cardano.plutus.core.data`.
* ``vibe.cardano.plutus.ledger_api``: plutus-ledger-api (versions, script
  deserialisation, evaluation contexts, V1/V2/V3 contexts).
* The ledger's Plutus bridge lives with the ledger, in
  ``vibe.cardano.ledger.core.plutus`` and ``vibe.cardano.ledger.eras.conway.tx_info``.

The pre-rework modules ``evaluate``, ``cost_model`` and ``context`` stay until
modules 5.3/5.8, 5.9a/5.9b and 5.10 delete them; import them by their full
module path. This ``__init__`` re-exports nothing, so importing a contract
under this package never pulls in an implementation (contract layering guard).
"""
