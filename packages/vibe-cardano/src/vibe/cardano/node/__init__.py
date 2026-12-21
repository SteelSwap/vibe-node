"""vibe.cardano.node -- the node: kernel, runtime and orchestration.

The kernel contract is :mod:`vibe.cardano.node.kernel_api`
(``Ouroboros.Consensus.NodeKernel``); the runtime entry point is
:func:`vibe.cardano.node.run.run_node`. This ``__init__`` re-exports nothing:
importing a contract under this package runs it, so it must stay free of
implementation imports (contract-layering guard, rework plan §2.2). Import
each symbol from the submodule that defines it.
"""
