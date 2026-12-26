"""vibe.cardano.ledger.eras.dijkstra: the cardano-ledger-dijkstra package, decode-only.

Mirrors vendor/cardano-ledger/eras/dijkstra/impl/src/Cardano/Ledger/Dijkstra as far
as the hard-fork mempool needs it (m7.1.13b): a ``GenTx`` sent under the Dijkstra
index while the ledger is Conway. The era itself (blocks, headers, ledger rules,
Dijkstra-only content) is the upgrade track's (VNODE-598). This ``__init__``
re-exports nothing (M7 conventions §1): import from the submodules.
"""
