# Consensus

Ouroboros Praos consensus primitives — epoch nonce evolution, slot arithmetic, and the Hard Fork Combinator validation layer.

The `vibe.cardano.consensus` package `__init__` re-exports nothing: import each symbol from the module that defines it, as Haskell code imports from the defining `Ouroboros.Consensus.*` module. This keeps the consensus contract modules importable without dragging in implementation code (contract-layering guard, `tests/contracts/test_api_layering.py`). Chain order has one home, `comparePraos` (`Ouroboros.Consensus.Protocol.Praos.Common`), which the rework ports in M7.3.5.

## Contracts (m7.3.0a)

The Praos and header-validation contracts: Haskell records and functions at
their final paths, with stubs until their plan modules land. The module map is
in [Consensus subsystem](../../../development/subsystems/consensus.md#contracts).

::: vibe.cardano.consensus.protocol.abstract
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.protocol.praos_common
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.protocol.praos
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.protocol.leader
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.protocol.hotkey
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.header_validation
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.shelley.block
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.shelley.integrity
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.forecast
    options:
      show_source: false
      members_order: source

## Modules

### Nonce Evolution

Epoch nonces are the source of per-slot leader-election randomness. Each epoch's nonce derives from the previous epoch's nonce combined with VRF outputs from the stability window (first 2/3 of the epoch).

::: vibe.cardano.consensus.nonce
    options:
      show_source: false
      members_order: source

### Slot Arithmetic

Wall-clock to slot conversion, epoch boundary detection, and slot timing for the forge loop.

::: vibe.cardano.consensus.slot_arithmetic
    options:
      show_source: false
      members_order: source

### Hard Fork Combinator

Multi-era block validation dispatching — routes validation to the correct era handler.

::: vibe.cardano.consensus.hfc
    options:
      show_source: false
      members_order: source
