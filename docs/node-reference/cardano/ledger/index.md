# Ledger

Ledger rules and types. The M7 rework rebuilds the ledger as a module-by-module
port of cardano-ledger 1.24 (cardano-node 11.2.4): one Python module per
Haskell module, under `vibe.cardano.ledger.core` (cardano-ledger-core),
`vibe.cardano.ledger.eras.<era>` (cardano-ledger-`<era>`),
`vibe.cardano.ledger.small_steps` (small-steps) and `vibe.cardano.ledger.api`.

The pages below start with the **contract modules**: the Haskell-named types
and entry points other systems code against. Entry points that still raise
`NotImplementedError` are filled in by the ledger module named in their
docstring. None of them is wired into the running node yet; ledger
validation goes live only at checkpoint C2 (see the
[rework plan](../../../development/rework-plan.md)).

```mermaid
flowchart LR
  BT["core.base_types<br/>Cardano.Ledger.BaseTypes"] --> PP["eras.conway.pparams<br/>Cardano.Ledger.Conway.PParams"]
  C["core.coin<br/>Cardano.Ledger.Coin"] --> PP
  SS["small_steps<br/>Control.State.Transition.Extended"] --> MP["api.mempool<br/>Shelley.API.Mempool"]
  SS --> V["eras.shelley.api.validation<br/>Shelley.API.Validation"]
  PP --> MP
  BT --> V
```

## Contract modules

### Base types

`Nonce`, `ProtVer`, `Network`, the bounded rationals (`UnitInterval`, …),
`ActiveSlotCoeff`, `Url`, `Mismatch` and `Globals`, each defined once.

::: vibe.cardano.ledger.core.base_types
    options:
      show_source: false
      members_order: source

### Coin

::: vibe.cardano.ledger.core.coin
    options:
      show_source: false
      members_order: source

### STS framework

::: vibe.cardano.ledger.small_steps
    options:
      show_source: false
      members_order: source

### Conway protocol parameters

::: vibe.cardano.ledger.eras.conway.pparams
    options:
      show_source: false
      members_order: source

### Mempool API

::: vibe.cardano.ledger.api.mempool
    options:
      show_source: false
      members_order: source

### Block validation API

::: vibe.cardano.ledger.eras.shelley.api.validation
    options:
      show_source: false
      members_order: source

## Legacy modules

These predate the rework and are deleted module by module as the port
replaces them (rework plan §6).

### Delegation

Stake delegation state machine — registration, pool registration, delegation certificates, and epoch-boundary stake snapshots.

::: vibe.cardano.ledger.delegation
    options:
      show_source: false
      members_order: source
