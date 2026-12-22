"""vibe.cardano.node: the node runtime (Cardano.Node, Ouroboros.Consensus.Node).

Import from the submodules. This package ``__init__`` re-exports nothing, so
importing a node contract (``kernel_api`` for ``Ouroboros.Consensus.NodeKernel``,
``configuration``, ``topology``, ``protocol.shelley``) never loads the runtime
(plan §2.2 layering guard). The entry point is ``python -m vibe.cardano.node``
(``__main__``); the run shell is :func:`vibe.cardano.node.run.run_node`.
"""
