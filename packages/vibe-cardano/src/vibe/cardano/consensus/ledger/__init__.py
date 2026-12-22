"""vibe.cardano.consensus.ledger: ``Ouroboros.Consensus.Ledger.*`` counterparts.

Mirrors ouroboros-consensus's ``Ouroboros/Consensus/Ledger/`` modules
(``SupportsMempool``, ``Query``, ``Extended``, ...). This ``__init__``
re-exports nothing, so importing one of the contract modules here never pulls
in an implementation (contract layering, plan §2.2; M7 conventions §1).
Import each symbol from the submodule that defines it.
"""
