# Forge

Block production — block assembly. The VRF leadership check is `vibe.cardano.consensus.protocol.leader` (see the consensus reference).

## Modules

### Block forging API (contract)

`BlockForging`, `ForgeBlockArgs`, `ShouldForge` and the forge-state results copied from `Ouroboros.Consensus.Block.Forging`, plus `BlockContext`/`mkCurrentBlockContext` (`Ouroboros.Consensus.NodeKernel.Forge`) and `forgeShelleyBlock` (`Ouroboros.Consensus.Shelley.Ledger.Forge`).

::: vibe.cardano.forge.api
    options:
      show_source: false
      members_order: source

### Block context

`mkCurrentBlockContext` and `blockContextFromPrevHeader` (`Ouroboros.Consensus.NodeKernel.Forge`): which block a forged block connects to, from the current chain fragment and the slot. The contract stubs above call these, and the forge loop calls them once per slot through `vibe.cardano.node.forge_loop.get_block_context` (`getBlockContext`).

::: vibe.cardano.forge.block_context
    options:
      show_source: false
      members_order: source

### Block Assembly

Assembles a complete block from the slot and its leadership proof (`PraosIsLeader`), mempool transactions, and cryptographic credentials.

::: vibe.cardano.forge.block
    options:
      show_source: false
      members_order: source
