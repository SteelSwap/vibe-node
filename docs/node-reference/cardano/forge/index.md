# Forge

Block production — VRF leadership check and block assembly.

## Modules

### Block forging API (contract)

`BlockForging`, `ForgeBlockArgs`, `ShouldForge` and the forge-state results copied from `Ouroboros.Consensus.Block.Forging`, plus `BlockContext`/`mkCurrentBlockContext` (`Ouroboros.Consensus.NodeKernel.Forge`) and `forgeShelleyBlock` (`Ouroboros.Consensus.Shelley.Ledger.Forge`).

::: vibe.cardano.forge.api
    options:
      show_source: false
      members_order: source

### Leader Election

Checks whether the node is elected slot leader using the VRF and relative stake.

::: vibe.cardano.forge.leader
    options:
      show_source: false
      members_order: source

### Block Assembly

Assembles a complete block from a leadership proof, mempool transactions, and cryptographic credentials.

::: vibe.cardano.forge.block
    options:
      show_source: false
      members_order: source
