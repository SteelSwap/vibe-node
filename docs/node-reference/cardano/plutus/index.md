# Plutus

Plutus script evaluation: the contract API (data types, languages, cost models, evaluation results and the Conway script context), and the evaluation pipeline.

## Contracts

The public API other systems code against. Each module mirrors one Haskell module, named in its `__haskell_api__`.

### PlutusCore.Data

::: vibe.cardano.plutus.core.data
    options:
      show_source: false
      members_order: source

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

## plutus-ledger-api

The port of plutus-ledger-api 1.71 (`PlutusLedgerApi.*`). Module 5.3 provides the version and parameter-name tables; deserialisation, evaluation contexts and evaluation follow in module 5.7.

### PlutusLedgerApi.Common.ProtocolVersions

::: vibe.cardano.plutus.ledger_api.protocol_versions
    options:
      show_source: false
      members_order: source

### PlutusLedgerApi.Common.Versions

::: vibe.cardano.plutus.ledger_api.versions
    options:
      show_source: false
      members_order: source

### PlutusLedgerApi.Common.ParamName and V1-V4 ParamName

::: vibe.cardano.plutus.ledger_api.param_name
    options:
      show_source: false
      members_order: source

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
