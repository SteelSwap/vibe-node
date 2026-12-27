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

## Phase 2 for Conway

`collectPlutusScriptsWithContext` and `evalPlutusScripts` (`Cardano.Ledger.Alonzo.Plutus.Evaluate`), with the Conway scripts-needed and scripts-provided rules (`Cardano.Ledger.Conway.UTxO`, `Cardano.Ledger.Babbage.UTxO`). `ConwayPlutusEvaluator` implements the `PlutusEvaluator` protocol above; the UTXOS rule (M7.4.9b) is its only intended caller.

::: vibe.cardano.ledger.eras.alonzo.plutus.collect
    options:
      show_source: false
      members_order: source

## Shared types: the core-types facade

Plutus `Data` (`PlutusCore.Data`), its CBOR codec, the plutus-ledger-api version and parameter-name tables (`PlutusLedgerApi.Common.{ProtocolVersions,Versions,ParamName}`) and the plutus-ledger-api entry points the ledger calls (`deserialiseScript`, `mkEvaluationContext`, `evaluateScriptRestricting` / `evaluateScriptCounting`, with `ScriptDecodeError`, `EvaluationContext`, `EvaluationError`, its `CodecError` constructor (as `PlutusCodecError`) and `CostModelApplyError`) are owned by the uplc fork. vibe imports them only through this facade, which names the source of each.

::: vibe.cardano.core_types
    options:
      show_source: false
      members: false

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
