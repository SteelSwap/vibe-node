# Plutus

Plutus script evaluation: the contract API (data types, languages, cost models, evaluation results and the Conway script context), and the evaluation pipeline.

## Contracts

The public API other systems code against. Each module mirrors one Haskell module, named in its `__haskell_api__`.

### Cardano.Ledger.Plutus.Language

::: vibe.cardano.ledger.core.plutus.language
    options:
      show_source: false
      members_order: source

### Cardano.Ledger.Plutus.ExUnits

::: vibe.cardano.ledger.core.plutus.ex_units
    options:
      show_source: false
      members_order: source

### Cardano.Ledger.Plutus.CostModels

::: vibe.cardano.ledger.core.plutus.cost_models
    options:
      show_source: false
      members_order: source

### Cardano.Ledger.Plutus.Evaluate

::: vibe.cardano.ledger.core.plutus.evaluate
    options:
      show_source: false
      members_order: source

### Cardano.Ledger.Conway.TxInfo

::: vibe.cardano.ledger.eras.conway.tx_info
    options:
      show_source: false
      members_order: source

## Shared types: the core-types facade

Plutus `Data` (`PlutusCore.Data`), its CBOR codec and the plutus-ledger-api version and parameter-name tables (`PlutusLedgerApi.Common.{ProtocolVersions,Versions,ParamName}`) are owned by the uplc fork. vibe imports them only through this facade, which names the source of each.

::: vibe.cardano.core_types
    options:
      show_source: false
      members: false

## Evaluation

The evaluator in use today: deserialize, evaluate, check budget. It is replaced by module 5.10.

::: vibe.cardano.plutus.evaluate
    options:
      show_source: false
      members_order: source

## Test support

### Plutus oracle client

::: vibe.cardano.testing.plutus_oracle
    options:
      show_source: false
      members_order: source

### FakePlutusEvaluator

::: vibe.cardano.testing.fakes.plutus
    options:
      show_source: false
      members_order: source
