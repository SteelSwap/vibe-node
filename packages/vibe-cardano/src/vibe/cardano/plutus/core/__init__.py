"""vibe.cardano.plutus.core: port of plutus-core 1.71 (``PlutusCore.*``, ``UntypedPlutusCore.*``).

Contract modules here (rework plan §2.2, S5 row): :mod:`vibe.cardano.plutus.core.data`.
This ``__init__`` stays free of implementation imports so that importing a
contract module never pulls in an implementation (contract layering guard).
"""
