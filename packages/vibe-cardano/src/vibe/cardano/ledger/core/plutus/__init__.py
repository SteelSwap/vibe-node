"""vibe.cardano.ledger.core.plutus: the ledger's Plutus bridge (``Cardano.Ledger.Plutus.*``).

Contract modules (rework plan §2.2, S5 row): ``language``, ``cost_models`` and
``evaluate``. This ``__init__`` re-exports nothing, so importing a contract
never pulls in an implementation (contract layering guard).
"""
