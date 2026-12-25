"""vibe.cardano.plutus: the pre-rework Plutus bridge, on its way out.

Plutus evaluation is the uplc fork's (Elder's decision B5, 2026-12-22): it
holds the plutus-core 1.71 port (``Data`` and its codec, AST, flat, builtins,
costing, CEK machine) and the plutus-ledger-api pieces (versions, parameter
names, and the evaluation layer as ``uplc.ledger_api``). vibe imports the
types it shares with the fork only through :mod:`vibe.cardano.core_types`.
The ledger's side of Plutus lives with the ledger, in
``vibe.cardano.ledger.core.plutus`` and ``vibe.cardano.ledger.eras.conway.tx_info``.

Module 5.8 deleted the pre-rework ``evaluate`` and ``cost_model``. ``context``
stays until modules 5.9a/5.9b delete it; import it by its full module path.
This ``__init__`` re-exports nothing.
"""
