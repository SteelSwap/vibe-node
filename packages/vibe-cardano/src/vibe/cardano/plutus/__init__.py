"""vibe.cardano.plutus: the pre-rework Plutus bridge, now empty.

Plutus evaluation is the uplc fork's (Elder's decision B5, 2026-12-22): it
holds the plutus-core 1.71 port (``Data`` and its codec, AST, flat, builtins,
costing, CEK machine) and the plutus-ledger-api pieces (versions, parameter
names, and the evaluation layer as ``uplc.ledger_api``). vibe imports the
types it shares with the fork only through :mod:`vibe.cardano.core_types`.
The ledger's side of Plutus lives with the ledger, in
``vibe.cardano.ledger.core.plutus`` and ``vibe.cardano.ledger.eras.conway.tx_info``.

Module 5.8 deleted the pre-rework ``evaluate`` and ``cost_model``; modules 5.9a
and 5.9b deleted ``context`` (the hand-written ``TxInfoBuilder``), replaced by the
ledger's translation in ``vibe.cardano.ledger.eras.conway.tx_info``. The package is
empty and re-exports nothing.
"""
