# Plutus / Script Evaluation

## Overview

Plutus Core interpreter implementing the CEK abstract machine, cost models for resource accounting, and the bridge between ledger validation and script execution. In the M7 rework it is system **S5** (`m7.5.*`); the target is plutus **1.71.0.0**, the version cardano-node 11.2.4 links.

## Governing Specs

| Spec Source | Key Sections |
|-------------|-------------|
| plutus specs, cost model docs | See [specs index](../../specs/index.md) |
| Haskell reference | `vendor/plutus` at tag `1.71.0.0`, `vendor/cardano-ledger` (`Cardano.Ledger.Plutus.*`, `Cardano.Ledger.Conway.TxInfo`) |

## Haskell module map

The node reaches Plutus through cardano-ledger; cardano-ledger reaches plutus-ledger-api; plutus-ledger-api runs plutus-core's CEK machine. vibe keeps that layering: the ledger half is vibe's own port, the plutus half is the uplc fork (Elder Millenial's, `vendor/uplc`, MIT), reached only through the core-types facade `vibe.cardano.core_types`.

| Haskell module (11.2.4 pins) | vibe or fork module | What it does |
|---|---|---|
| `Cardano.Ledger.Alonzo.Plutus.Evaluate` (`collectPlutusScriptsWithContext`, `scriptsWithContextFromLedgerTxInfoWithResult`, `evalPlutusScripts`) | `ledger/eras/alonzo/plutus/collect.py` (5.10) | which scripts run, with which context, in which order; run them all |
| `Cardano.Ledger.Conway.UTxO` (`getConwayScriptsNeeded`), `Cardano.Ledger.Babbage.UTxO` (`getBabbageScriptsProvided`), `Cardano.Ledger.Alonzo.UTxO` (`resolveNeededPlutusScriptsWithPurpose`), `Cardano.Ledger.Conway.TxCert` (`getScriptWitnessConwayTxCert`) | `ledger/eras/alonzo/plutus/collect.py` (5.10) | scripts needed and provided, for Conway |
| `Cardano.Ledger.Alonzo.Plutus.TxInfo` (`mkPlutusWithContext`) | `collect.py` (5.10) | one script's `PlutusWithContext`, or the `ContextError` |
| `Cardano.Ledger.Plutus.Evaluate` | `ledger/core/plutus/evaluate.py` (5.0 contract, 5.10) | `PlutusWithContext` and its CBOR, `ScriptResult`, `runPlutusScript`, `evaluatePlutusWithContext`, `explainPlutusEvaluationError`, `CollectError` |
| `Cardano.Ledger.Plutus.Language` | `ledger/core/plutus/language.py` (5.0, 5.8, 5.10) | `Language`, `Plutus`, `PlutusRunnable`, `decodePlutusRunnable`, `PlutusArgs` with `legacyPlutusArgsToData` and its CBOR |
| `Cardano.Ledger.Plutus.CostModels`, `Cardano.Ledger.Alonzo.PParams` (language views) | `ledger/core/plutus/cost_models.py` (5.8) | cost models, the evaluation context per language, language views |
| `Cardano.Ledger.Plutus.ExUnits`, `Cardano.Ledger.Plutus.TxInfo` (`transExUnits`, ...) | `ledger/core/plutus/ex_units.py`, `ledger/core/plutus/tx_info.py`, `evaluate.trans_ex_units` | budgets and the shared translations |
| `Cardano.Ledger.{Alonzo,Babbage,Conway}.TxInfo`, `Cardano.Ledger.Plutus.ToPlutusData` | `ledger/eras/{alonzo,babbage,conway}/…tx_info*.py`, `ledger/core/plutus/to_plutus_data.py` (5.9a, 5.9b) | the `ScriptContext` translation |
| `PlutusLedgerApi.Common.{Eval,SerialisedScript,Versions,ProtocolVersions,ParamName}`, `PlutusLedgerApi.V{1,2,3}.EvaluationContext` | `uplc.ledger_api.*` (fork) | `deserialiseScript`, `mkEvaluationContext`, `evaluateScriptRestricting`/`Counting`, the availability tables |
| `PlutusLedgerApi.V{1,2,3}` types (`ScriptContext`, `TxInfo`, ...) | `uplc.ledger_api.v1/v2/v3` (fork) | the script-context types and their `ToData`/`FromData` |
| `UntypedPlutusCore.Evaluation.Machine.Cek`, `PlutusCore.Default.Builtins`, `PlutusCore.Evaluation.Machine.*` (costing) | `uplc.machine`, `uplc.ast`, `uplc.cost_model` (fork) | the CEK machine, builtins, costing |
| `PlutusCore.Data`, `PlutusCore.Flat`, `UntypedPlutusCore.Core` | `uplc.ast`, `uplc.data_codec`, `uplc.flat_decoder`/`flat_encoder` (fork) | `Data`, its CBOR, the flat script format |

Size of the Haskell side, for scale: plutus-core 1,084 functions, untyped-plutus-core 558, cost-model 302, plutus-ledger-api 179.

```mermaid
flowchart TB
    subgraph S4["S4 ledger rules (not wired yet: M7.4.9b)"]
        UTXOS["UTXOS rule<br/>Babbage expectScriptsToPass"]
    end
    subgraph vibe_era["vibe: era level"]
        COL["eras/alonzo/plutus/collect.py<br/>Alonzo.Plutus.Evaluate + Conway.UTxO"]
        TXI["eras/{alonzo,babbage,conway}/…tx_info*.py<br/>era TxInfo (5.9a/b)"]
    end
    subgraph vibe_core["vibe: ledger core"]
        EV["core/plutus/evaluate.py<br/>Plutus.Evaluate"]
        LANG["core/plutus/language.py<br/>Plutus.Language"]
        CM["core/plutus/cost_models.py<br/>Plutus.CostModels"]
    end
    FAC["core_types.py (facade)"]
    subgraph fork["uplc fork (vendor/uplc)"]
        API["uplc.ledger_api<br/>plutus-ledger-api 1.71"]
        CEK["uplc.machine, uplc.ast, uplc.cost_model<br/>plutus-core 1.71"]
    end
    UTXOS -. "PlutusEvaluator protocol" .-> COL
    COL --> TXI
    COL --> EV
    EV --> LANG & CM
    TXI --> FAC
    EV & LANG & CM --> FAC
    FAC --> API --> CEK
```

## Module Decomposition

The contract modules (m7.5.0) fix the public API every other system codes against. Each carries `__haskell_api__` naming its Haskell module, imports only the standard library and other contracts, and is checked by `tests/contracts/test_api_layering.py`. Functions owned by a later module raise `NotImplementedError` naming that module.

| Contract | Haskell module | Implemented now | Filled in by |
|---|---|---|---|
| `ledger/core/plutus/language.py` | `Cardano.Ledger.Plutus.Language` | `Language`, text forms, script tags, `guardPlutus`, the `PlutusArgs` shapes; `hashPlutusScript`, `decodePlutusRunnable`, `isValidPlutus` (5.8); `legacyPlutusArgsToData` and the `PlutusArgs` CBOR (5.10) | done |
| `ledger/core/plutus/cost_models.py` | `Cardano.Ledger.Plutus.CostModels` (also the Alonzo language view) | the whole module (5.8): `CostModel`, `CostModels`, JSON, CBOR, `updateCostModels`, `getLanguageView`, `encodeLangViews` | done |
| `ledger/core/plutus/evaluate.py` | `Cardano.Ledger.Plutus.Evaluate` | `PlutusWithContext` and its CBOR, `ScriptResult` and its monoid, `transExUnits`, `evaluatePlutusWithContext`, `runPlutusScript(WithLogs)`, `explainPlutusEvaluationError` (lazy text), `CollectError` and its encoder, the `PlutusEvaluator` protocol (5.10) | M7.8.10 (the `pretty pwcArgs` text and the held `CollectError` payloads) |
| `ledger/eras/conway/tx_info.py` | `Cardano.Ledger.Conway.TxInfo` | `ConwayContextError` constructors and CBOR tags (8-15); `toPlutusTxInfo`, `toPlutusScriptPurpose` and `toPlutusArgs` for PlutusV1/V2 (5.9a, run in `tx_info_v1v2.py`) and PlutusV3 (5.9b, run in `tx_info_v3.py`), `guardConwayFeaturesForPlutusV1V2`, `scriptPurposeToScriptInfo`, `checkReferenceInputsNotDisjointFromInputs`; `encode_conway_context_error` (M7.8.10c), with Babbage's and Alonzo's sums in `babbage/tx_info.py` and `alonzo/plutus/tx_info.py` | |

Module 5.9a added the implementation modules of the PlutusV1/V2 translation, each a port of one cardano-ledger module at the 11.2.4 pin:

| Module | Haskell module | What it holds |
|---|---|---|
| `ledger/core/plutus/tx_info.py` | `Cardano.Ledger.Plutus.TxInfo` | `TxOutSource`, `transAddr`, `transCred`, `transTxIn`, `transTxId`, `transDataHash`, `slotToPOSIXTime` (the `PastHorizon` of the HFC `EpochInfo`), `transCoinToValue`, `transExUnits`, `transDatum` |
| `ledger/core/plutus/to_plutus_data.py` | `Cardano.Ledger.Plutus.ToPlutusData` | every instance, as `*_to_data` / `*_from_data` pairs (used by PlutusV3, 5.9b) |
| `ledger/eras/alonzo/plutus/context.py` | `Cardano.Ledger.Alonzo.Plutus.Context` | `PlutusPurpose` (`AsIx`/`AsItem`), the era's `Inject` instances (`PlutusEra`), `Either` as `ContextFailure` |
| `ledger/eras/alonzo/plutus/tx_info.py` | `Cardano.Ledger.Alonzo.Plutus.TxInfo` | `AlonzoContextError`, `transValidityInterval` (closed `to`), `transTxOut`, `transTxBodyCerts`, `transWithdrawals`, `transTxWitsDatums`, `transMintValue` (zero-ADA entry), `transValue`, `transTxCert(Common)`, `transPlutusPurpose`, `toPlutusV1Args`; the lenses over the facade's `Tx`. The lenses step over witness-set and body values with `skip_well_formed` and read each datum and redeemer `Data` to the end `decodeData` reached, so a chunked bignum (plutus-core's `encodeInteger` above 64 bytes) translates as in Haskell ([gap](../../specs/gaps/serialization.md#serialization-the-script-integrity-spans-and-the-txinfo-read-a-chunked-bignum-data-as-haskells-typed-decoders-do)); `rdmrs_tx_wits` reads the break of an indefinite redeemer key or entry ([gap](../../specs/gaps/serialization.md#serialization-the-witness-records-vibe-re-reads-after-the-decoder-take-an-indefinite-array-as-haskells-record-decoders-do)) |
| `ledger/eras/babbage/tx_info.py` | `Cardano.Ledger.Babbage.TxInfo` | `BabbageContextError`, `transTxOutV1` (reference script, inline datum, Byron refused), `transTxOutV2`, `transTxInInfoV1/V2`, `transTxRedeemers`, Babbage's V1/V2 `toPlutusTxInfo` (reference inputs refused first), `toPlutusV2Args` |
| `ledger/eras/conway/tx_info_v1v2.py` | `Cardano.Ledger.Conway.TxInfo` (V1/V2 half) | Conway's `Inject` instances, its `transTxOutV1` (no reference-script check), `guardConwayFeaturesForPlutusV1V2`, `transTxCertV1V2`, its `transValidityInterval` (strict upper bound), the V1/V2 `toPlutusTxInfo` |
| `ledger/eras/conway/tx_info_v3.py` (5.9b) | `Cardano.Ledger.Conway.TxInfo` (V3 half) | the V3 `transTxId`/`transTxIn`/`transTxInInfoV3`, `transMintValue` (no zero-ADA entry), Conway's `transTxBodyWithdrawals`, `transTxCert` (the PV 9 deposit omission), `transDRep`, `transDelegatee`, `transPlutusPurposeV3`, the governance translations (`transVoter`, `transGovActionId`, `transGovAction`, `transVotingProcedures`, `transProposal`, `ToPlutusData PParamsUpdate`), `toPlutusV3Args`, `scriptPurposeToScriptInfo`, `checkReferenceInputsNotDisjointFromInputs` and the V3 `toPlutusTxInfo` |

The inputs are the facade's `Tx`, `TxOut` and `TxIn` (decision 1; the card's "no pycardano types on this path" predates it). The evidence is in `packages/vibe-cardano/tests/plutus/ledger/` and the script-context gaps for [V1/V2](../../specs/gaps/plutus.md#script-context-m759a-plutusv1v2-translation) and [V3](../../specs/gaps/plutus.md#script-context-m759b-plutusv3-translation). The newcomer view of a V3 script's single argument is in [how Plutus works](../../how-it-works/plutus.md).

The flat layer (m7.5.1) is the uplc fork's: the untyped AST, `DefaultUni` and the strict, iterative flat decoder and encoder (`uplc.ast`, `uplc.universe`, `uplc.value`, `uplc.flat_decoder`, `uplc.flat_encoder`; Haskell `UntypedPlutusCore.Core.{Type,Instance.Flat}`, `PlutusCore.Default.Universe`, `PlutusCore.Flat.Decoder`, `PlutusCore.Flat.Filler`, `PlutusCore.FlatInstances`), reached only through `vibe.cardano.core_types` (`unflatten`). vibe keeps no copy.

The language-view symbols live in `cost_models.py` because the contract list in the layering test has no `language_view.py`; `ExUnits` and `Prices` are in `ex_units.py`.

The `vibe.cardano.plutus` package root no longer re-exports the old evaluator, so importing the package does not pull in the `uplc` dependency (the layering guard). Module 5.8 deleted the old bridge, `plutus/evaluate.py` and `plutus/cost_model.py`, with its tests and the timing benchmark that called it (nothing in production imported them). Module 5.9a deleted the V1/V2 builders of `plutus/context.py` (`build_v1`, `build_v2`, `build_script_context_v1`/`_v2`) and their tests; module 5.9b deleted the rest (`build_v3`, `build_script_context_v3`, the file itself) with `tests/plutus/test_context.py` and `tests/unit/test_txinfo_translation.py`. The package is now empty.

### One owner per type: the core-types facade (m7.5.2b)

A type is never defined in two toolboxes (Elder Millenial, 2026-12-22). Until the long-term shared core-types package exists (Plane VNODE-599), `vibe.cardano.core_types` re-exports the single chosen source of every type vibe shares with a fork it builds on, and every vibe module imports those types from there. Switching a source later means editing only that file.

Plutus `Data` comes from the uplc fork, as in Haskell, where `Data` lives in plutus-core:

| Facade name | Haskell (plutus 1.71.0.0) | Source |
|---|---|---|
| `PlutusData`, `PlutusConstr`, `PlutusMap`, `PlutusList`, `PlutusInteger`, `PlutusByteString` | `data Data = Constr \| Map \| List \| I \| B` (`PlutusCore.Data`) | `uplc.ast` |
| `data_eq`, `data_hash` | derived `Eq` / `Hashable Data` (iterative) | `uplc.data_codec` |
| `encode_data`, `serialise_data`, `decode_data`, `decode_data_at`, `DataDecodeError`, `memory_usage` | `encodeData`, the `serialiseData` builtin, `decodeData` (whole input / in a stream), `ExMemoryUsage Data` | `uplc.data_codec` |
| `PlutusLedgerLanguage`, `PlcVersion`, `MajorProtocolVersion`, `MaxBounds`, the availability tables and protocol-version names | `PlutusLedgerApi.Common.{Versions,ProtocolVersions}` | `uplc.ledger_api` |
| `CostModelApplyWarn`, `param_names`, `tag_with_param_names`, ... | `PlutusCore.Evaluation.Machine.CostModelInterface`, `PlutusLedgerApi.Common.ParamName` | `uplc.ledger_api.param_name` |

Ledger code compares and hashes `Data` with `data_eq`/`data_hash`. The ledger's `Language` (`Cardano.Ledger.Plutus.Language`) and plutus-ledger-api's `PlutusLedgerLanguage` stay two types, as in Haskell; they have the same constructors in the same order, so they convert by `int`.

`tests/contracts/test_core_types_facade.py` fails if any vibe file imports a facade name from anywhere else, or imports `uplc.data_codec`/`uplc.ledger_api` directly; if any vibe file defines a class, function or alias with a facade name; or if the two language enums drift apart. Contracts may import the facade (it imports no vibe module), which `tests/contracts/test_api_layering.py` allows and checks.

Module 5.2b deleted vibe's own copies, which had been ported into the fork: `plutus/core/data.py` (#182) and `plutus/ledger_api/{versions,param_name,protocol_versions}.py` (#181), with their unit tests (the fork's suite runs the same Haskell vectors). `CostModelApplyWarn` left `ledger/core/plutus/cost_models.py` for the same reason.

### Versions and parameter names (m7.5.3, now in the uplc fork)

`uplc.ledger_api` ports plutus-ledger-api 1.71 module for module (moved from vibe's `plutus/ledger_api/` by 5.2b). These tables decide what a script may use; module 5.7 applies them when it deserialises a script.

| Module | Haskell | What it decides |
|---|---|---|
| `uplc.ledger_api.protocol_versions` | `PlutusLedgerApi.Common.ProtocolVersions` | names for the major protocol versions (`alonzo_pv` = 5 … `van_rossem_pv` = 11, `dijkstra_pv` = 12, `future_pv` = `maxBound`) |
| `uplc.ledger_api.versions` | `PlutusLedgerApi.Common.Versions` | which ledger languages, Plutus Core versions and builtins (batches 1-7) are available at each (ledger language, protocol version); `max_bounds_by_pv` |
| `uplc.ledger_api.param_name` | `PlutusLedgerApi.Common.ParamName`, `PlutusLedgerApi.V{1,2,3,4}.ParamName` | each language's cost-model parameter names in on-chain (enum) order; `tag_with_param_names` pairs the ledger's bare integer list with them |

Availability depends on **both** the ledger language and the protocol version, and it is not cumulative across languages:

```mermaid
flowchart LR
    subgraph PV10["PV 10 (Plomin)"]
        A1["PlutusV1: batch 1<br/>Plutus Core 1.0.0"]
        A2["PlutusV2: batches 1-3, 4b<br/>Plutus Core 1.0.0"]
        A3["PlutusV3: batches 1-5<br/>Plutus Core 1.0.0, 1.1.0"]
    end
    subgraph PV11["PV 11 (van Rossem)"]
        B["PlutusV1, V2, V3: batches 1-6<br/>Plutus Core 1.0.0, 1.1.0<br/>constant type tags ≤ 32, constr tag ≤ 1024"]
    end
    A1 & A2 & A3 --> B
```

Batch 7 is keyed at `future_pv`, so no chain enables it; PlutusV4 and Plutus Core 1.2.0 start at PV 12 (upgrade track). The written Plutus Core specification still describes the older, cross-language-cumulative tables; that divergence is gap 35 in `docs/specs/gaps/plutus.md`.

The parameter-name order matters because the ledger stores a cost model as a bare list of integers: the *n*-th value belongs to the *n*-th constructor of the language's `ParamName` enum. The pre-rework code sorted the names alphabetically (review finding PLU-9). Plutus 1.71 has 351 names for PlutusV1 and V2 and 369 for V3 and V4 (V4's enum is V3's). A shorter on-chain list (the ledger's initial PlutusV3 model has 251 values) is padded with `maxBound :: Int64`, which prices the newer builtins out of any budget, and a `CMTooFewParamsWarn` is recorded; a longer list is truncated with `CMTooManyParamsWarn`.

## Cost models and language views (m7.5.8)

`ledger/core/plutus/cost_models.py` is the one cost-model type of the node. pparams, genesis, governance and the legacy Alonzo-era validators all use it; pycardano's decoder hands its values over, and nothing else defines a cost model.

| vibe | Haskell (cardano-ledger-core 1.23, Alonzo 1.15) | Notes |
|---|---|---|
| `CostModel`, `mk_cost_model`, `mk_cost_model_lazy` | `CostModel`, `mkCostModel`, `mkCostModelLazy` (CostModels.hs:107-185) | equality and order ignore the evaluation context |
| `parse_cost_models`, `parse_cost_model_as_map/array`, `cost_model_from_map`, `cost_models_to_json` | `parseCostModels`, `parseCostModelAs{Map,Array}`, `costModelFromMap`, `ToJSON` (:204-299) | the genesis and `pparams.json` forms |
| `CostModels`, `update_cost_models`, `mk_cost_models_lenient(_lazy)`, `flatten_cost_models` | the same names (:443-540) | languages vibe does not know stay in `unknown`, as from PV 9 |
| `encode_cost_models`, `decode_cost_models` | `EncCBOR`/`DecCBOR CostModels` (:370-440, :544-549) | before version 9 the decoder accepts only PlutusV1/V2 with exactly 166/175 values |
| `get_language_view`, `encode_lang_views`, `LangDepView` | `getLanguageView`, `encodeLangViews` (Alonzo/PParams.hs:531-585) | the bytes of the `script_data_hash` preimage |
| `hash_plutus_script`, `decode_plutus_runnable`, `is_valid_plutus` | `hashPlutusScript`, `decodePlutusRunnable`, `isValidPlutus` (Language.hs:199-241) | `deserialiseScript` is the uplc fork's, through the core-types facade |

The language view keeps PlutusV1's two historical encoding bugs, so the views for one set of cost models differ by language:

```mermaid
flowchart LR
    CM["CostModels.valid[lang]"] --> Q{lang}
    Q -- PlutusV1 --> V1["tag = bytes(0x00) as CBOR bytes: 4100<br/>params = CBOR bytes wrapping an<br/>indefinite list"]
    Q -- PlutusV2+ --> V2["tag = 01, 02, 03<br/>params = definite list"]
    Q -- no cost model --> N["params = null (f6)"]
    V1 & V2 & N --> M["encodeLangViews: definite map,<br/>keys shortest first, then bytewise"]
    M --> H["hashScriptIntegrity<br/>(redeemers ‖ datums ‖ views), module 1.10a"]
```

The evaluation context is plutus-ledger-api's (module 5.7, the uplc fork's `mk_evaluation_context` through the core-types facade). plutus 1.71's `mkEvaluationContext` checks the parameter count only to record warnings (too few values are padded with `maxBound`), so a cost model never fails because of its length; `applyCostModelParams` is the only place a `CostModelApplyError` can come from. As in Haskell (`fst <$> runWriterT`), the ledger drops the warnings. `CostModel.evaluation_context` starts unbuilt and is built the first time `get_cost_model_evaluation_context` asks for it (or at once by `mk_cost_model`), as Haskell's lazy `cmEvaluationContext` field is: building it applies the parameters to every semantics variant's cost model, which takes several milliseconds per language, and a decoded `PParams` whose cost models never evaluate a script should not pay that.

The legacy Alonzo-era validators (`ledger/alonzo_types.py`, `alonzo.py`, `babbage.py`, `conway.py`) re-exported `ExUnits`, `Prices`, `Language` and `CostModels` from these modules, with Haskell's `txscriptfee` as their script fee, until m7.4.21 deleted them (Conway's LEDGER and MEMPOOL replace them).

## Phase 2: collect and evaluate (m7.5.10)

Module 5.10 ports the ledger's evaluation surface for Conway and publishes it as `ConwayPlutusEvaluator` (`ledger/eras/alonzo/plutus/collect.py`), an implementation of the `PlutusEvaluator` protocol. Nothing calls it yet: the UTXOS rule is S4's, and module M7.4.9b swaps it in for the pending seam. Until then no block or transaction verdict depends on it.

```mermaid
sequenceDiagram
    participant U as UTXOS (M7.4.9b)
    participant C as collect.py
    participant T as era TxInfo (5.9a/b)
    participant E as evaluate.py
    participant F as uplc fork (facade)
    U->>C: collect_plutus_scripts_with_context(epochInfo, systemStart, pp, tx, utxo)
    C->>C: scripts needed (spend, withdraw, cert, mint, vote, propose)<br/>∩ scripts provided (reference + witness), decoded at pp's PV
    loop each needed script, merge
        C->>C: redeemer? cost model for its language?
        C->>T: toPlutusTxInfo (once per language), toPlutusArgs
        C->>C: PlutusWithContext, or NoRedeemer / NoCostModel / BadTranslation
    end
    C-->>U: [PlutusWithContext] (reversed) or CollectErrors
    U->>C: eval_plutus_scripts(pwcs)
    loop every script (no short-circuit)
        C->>E: run_plutus_script(pwc)
        E->>F: evaluate_script_restricting(ll, pv, Quiet, the cost model's context, transExUnits, script, args)
        F-->>E: spent budget, or EvaluationError
    end
    E-->>U: Passes / Fails (ScriptFailure keeps the EvaluationError)
```

The rules that decide verdicts, each traced to the pinned source:

- **Scripts needed** (`getConwayScriptsNeeded`, Conway/UTxO.hs:62-105): spending (ascending inputs at a script address), withdrawing (ascending account addresses), certifying (`getScriptWitnessConwayTxCert`, Conway/TxCert.hs:808-830: a registration without a deposit and pool certificates need none), minting (ascending policies), voting (committee and DRep script voters), proposing (the guardrails script of a `ParameterChange` or `TreasuryWithdrawals`). The index of each item is its place in its whole collection, which is the redeemer index.
- **Scripts provided** (`getBabbageScriptsProvided`, Babbage/UTxO.hs): the reference scripts of the outputs the spending and reference inputs point at, and the witness scripts; only Plutus scripts are kept (`resolveNeededPlutusScriptsWithPurpose`, Alonzo/UTxO.hs:431-465), decoded at the protocol parameters' major version.
- **`merge`** (Alonzo/Plutus/Evaluate.hs:169-184): the contexts come back in reverse order; every `NoRedeemer` is collected; after the first failure a script with a redeemer is skipped, so no `NoCostModel` or `BadTranslation` is computed for it. A cost model that cannot build its evaluation context is `BadTranslation (ImpossibleContextError (show err))` (`mkPlutusWithContext`, Alonzo/Plutus/TxInfo.hs:104-136). The `TxInfo` of a language is built once and only if a script of that language asks (`ConwayTxInfoResult`'s lazy fields).
- **Evaluation** (`evaluatePlutusWithContext`, Evaluate.hs:383-393): `Quiet` mode, the budget is `transExUnits` (steps and memory swap places and saturate at `maxBound :: SatInt`), the machine parameters are the cost model's own evaluation context (`mkEvaluationContext` per language, the semantics variant per protocol version). Nothing on this path reaches uplc's default cost models or default budget (`tools.eval`'s); `test_evaluate.py` patches them to raise. A script that did not deserialise is `CodecError` without evaluation. A Python exception that is not a plutus evaluation failure propagates: a bug is never a failed script.
- **`evalPlutusScripts`** (Evaluate.hs:187-206): every script runs and the results concatenate, so a `Fails` lists every failure in order.
- **The failure text** (`explainPlutusEvaluationError`, Evaluate.hs:402-420): `ScriptFailure` keeps the `EvaluationError` and renders text only when its `message` is read, which only the N2C `ApplyTxErr` encoder does (M7.8.10). The header lines (`script_failure_header_lines`) match Haskell's byte for byte; the arguments' `pretty` lines are held for M7.8.10. The error is quoted with `str()` (Haskell's `show`), never `pretty`.
- **The debug blob**: `encode_plutus_with_context` is `ToCBOR PlutusWithContext` (Evaluate.hs:186-203); its base64 is the second field of `PlutusFailure`. `decode_plutus_with_context` reads it back at its own protocol version.

**CRYPTO-17** (the uplc Ed25519 length checks were `assert` statements, so `python -O` skipped them) is fixed on the pinned fork: uplc#12 (e9428d5) removed the asserts, uplc#14 (8b85de8) made them explicit checks, and uplc#16 (b49ecda) turned them into `BuiltinEvaluationFailure`, as `verifyEd25519Signature` fails (PlutusCore/Crypto/Ed25519.hs:23-45). `test_evaluate.py::test_ed25519_length_checks_hold_under_python_O` runs a 31-byte key under `python -O`, and the Haskell battery rejects the same script.

**Ed25519 verdicts (decision B4, M7.5.5b, wave X):** the fork's `verifyEd25519Signature` (`uplc.ast.verify_ed25519`) checks the 32-byte key, then the 64-byte signature, and calls PyNaCl's `crypto_sign_open`, which is libsodium's `crypto_sign_ed25519_verify_detached`; Haskell's builtin (PlutusCore/Crypto/Ed25519.hs:23-44) does the same through cardano-base's `verifyDSIGN` (Cardano/Crypto/DSIGN/Ed25519.hs:198-210) on the IOG libsodium `dbb48cce`. `packages/vibe-cardano/tests/plutus/test_ed25519_builtin_haskell_corpus.py` runs the builtin over M7.1.2's corpus, whose verdicts were recorded from that libsodium: 222 Wycheproof and speccheck vectors (the 12 wrong-size signatures fail with Haskell's message), 2,888 crafted edge cases (small-order and non-canonical points, S >= L, mixed-order A and R, messages up to 1 MiB) and 100,000 seeded mutations. All 103,110 agree; the fork needed no change. The crafted and external cases also run as CEK programs under every variant A to G. There a second Haskell rule shows: in D to G the message is a `CByteString` (Builtins.hs:1454-1463), so a message over 65,536 bytes fails at unlifting before libsodium runs (Default/Universe.hs:933-941); the fork does the same, and the corpus's four longer messages pin it.

**PLU-15** (`vendor/uplc` is third-party and cited a non-Haskell implementation): under decision B5 the uplc fork stays, as Elder Millenial's fork, MIT-licensed (`vendor/uplc/LICENSE.txt`), with the plutus sources it copies listed in `vendor/uplc/NOTICE.md`. uplc#17 (df52e07) removed the legacy text dialect, and at the pin (c425ecff, the uplc#22 merge) no file of the fork mentions another implementation. Each known behaviour difference from plutus 1.71 is in `vendor/uplc/docs/divergences.md` with whether the ledger path can reach it, and `tests/plutus/test_ledger_path_guard.py` fails if vibe's sources call the fork's tooling instead of its ledger path (its exceptions list has been empty since 5.7b).

## Oracle

Plutus verification uses the Haskell evaluator itself: the **plutus oracle sidecar** (`infra/plutus-oracle/`) runs the `uplc` executable from the plutus `1.71.0.0` release behind a small HTTP API. It follows the Dependency Sidecar pattern: a Dockerfile pinned by digest (base image) and checksum (the release binary), a Flask app, and its own compose file. The image is built locally and never pushed to a registry, and nothing in CI needs it.

```mermaid
sequenceDiagram
    participant T as pytest (oracle marker)
    participant C as vibe.cardano.testing.plutus_oracle
    participant S as plutus-oracle sidecar
    participant U as uplc 1.71.0.0
    T->>C: evaluate(text | flat, variant)
    C->>S: POST /evaluate
    S->>U: uplc evaluate --counting -S G
    U-->>S: result term, CPU/memory budget
    S->>U: uplc convert --of flat (result)
    S-->>C: error class, result (flat), cpu, mem
    C-->>T: OracleResult
```

| Endpoint | Does |
|---|---|
| `GET /health` | status and the `uplc --version` string |
| `GET /model/<A-G>` | `uplc dump-cost-model -S <variant>`: the variant's default cost-model parameters |
| `POST /convert` | a program (text or flat) re-encoded as de Bruijn flat; equal flat bytes mean alpha-equivalent programs |
| `POST /evaluate` | evaluates in counting (or restricting) mode; returns `error_class` (`decode`, `evaluation` or none), the result as text and flat, and the CPU and memory budget |

`uplc evaluate` uses `defaultCekParametersForVariant` and `defaultCaserBuiltinFor newestPV` (`plutus-executables/executables/uplc/Main.hs`), as the plutus-conformance runner does. The corpus records variant **G**, which uses the costs of model E. The ledger picks the variant from the language and major protocol version (`PlutusLedgerApi.MachineParameters`): PlutusV3 runs under E at PV 11 (van Rossem) and under G from PV 12 (Dijkstra), and E and G share one cost model.

**Verification.** `packages/vibe-cardano/tests/plutus/test_oracle_sidecar.py` (marker `oracle`) evaluates 20 corpus cases chosen with a fixed seed, from both their `.uplc` and `.flat` inputs, and requires the result to be alpha-equivalent to `.uplc.expected`/`.flat.expected` and the budget to equal `.budget.expected`, using the conformance runner's comparison rules (`PlutusConformance.Common`). It passes (37 runs: 20 textual and 17 flat inputs). With `VIBE_PLUTUS_CORPUS_SAMPLE=all` it runs the whole `uplc/evaluation` corpus, and that passes too: 1916 runs over 1009 cases.

```bash
docker compose -f infra/plutus-oracle/compose.yml up -d --build
export VIBE_PLUTUS_ORACLE_URL=http://127.0.0.1:8090
uv run pytest packages/vibe-cardano/tests/plutus/test_oracle_sidecar.py -q
```

**Limits.** `uplc` 1.71 cannot override cost-model parameters, so the sidecar always uses a variant's default model; ledger-level checks against protocol-parameter cost models need the cardano-node oracle (module 0.2). Results containing BLS12-381 points have no flat encoding; for those the test compares printed programs up to layout, as the conformance runner's textual fallback does. The sidecar becomes a plug-in of the oracle toolbox (module 0.2) when that lands.

**The ledger oracle's `plutus.*` ops (m7.5.7).** The sidecar runs the `uplc` executable, not the ledger API. For the ledger API, the cardano-node 11.2.4 ledger oracle (`infra/ledger-oracle`, README section "Plutus ledger-API endpoints (m7.5.7)") answers five JSON-lines ops with plutus-ledger-api 1.71.0.0 as the node links it: `plutus.deserialise_script` (`deserialiseScript`), `plutus.mk_evaluation_context` (`V<n>.mkEvaluationContext`), `plutus.evaluate_script` (`evaluateScriptRestricting` / `evaluateScriptCounting`, with the logs, the budget and `show` of the `EvaluationError`), `plutus.tx_info_to_data` (`serialise (toData tiResult)` for one `translations.cbor` instance) and `plutus.ledger_api_from_data` (`fromData @T` of a `Data` for a V1-V3 `ScriptContext` or a V1/V2 `TxInfo`). The last two have the request and answer shapes module 5.9a's recorder uses, from the m7.5.7r image on. The uplc fork's `tests/oracle/record_ledger_api.py` records its `ledger_api_1.71.0.0.golden.json` from the first three; `packages/vibe-cardano/tests/plutus/test_script_cbor_layer_haskell.py` pins the outer CBOR layer of `is_valid_plutus` with answers from the first, and `test_ledger_api_eval_haskell.py` (module 5.7b) runs vibe's script path against that golden and against the live oracle.

## Timing feasibility (rework plan, "The timing gate")

Haskell 11.2.4 discards a tx whose validation takes longer than the 1 s mempool soft timeout, so the rework plan (docs/development/rework-plan.md) gates a worst-case Conway tx at **250 ms p99** for full `applyTx`. The m7.5.0 benchmark (`benchmarks/plutus_feasibility.py`, deleted by 5.8 with the evaluator it timed; it remains in the git history) sized the Plutus share early: it timed the evaluator of that time (`vibe.cardano.plutus.evaluate.evaluate_script`, the vendored `uplc` Python package) on scripts that spend a whole tx budget (10,000,000,000 CPU, 14,000,000 memory). The Haskell evaluator in the oracle counts each script's budget, and the iteration count is the largest that fits.

Result (5 runs each, on a development workstation with Python 3.14, not the devnet host):

| Workload | Iterations | CPU (Haskell) | Memory (Haskell) | vibe budget matches | Median | Max | Gate |
|---|---|---|---|---|---|---|---|
| `loop`: CEK steps, cheap integer builtins | 4,819 | 3,302,051,972 | 13,997,378 | yes | 658 ms | 840 ms | **fail** |
| `sha2-10KiB`: `sha2_256` over 10 KiB | 333 | 9,973,396,524 | 1,137,866 | yes | 130 ms | 242 ms | pass |
| `ed25519`: `verifyEd25519Signature` | 184 | 9,986,362,794 | 704,778 | yes | 48 ms | 108 ms | pass |
| `bls-miller-loop`: 2 uncompressions and a Miller loop | 26 | 9,945,946,972 | 110,382 | yes | 10 ms | 17 ms | pass |

The machine-bound script, which spends the memory budget on about 140,000 CEK steps, takes 2.6 to 3.4 times the whole-tx gate for Plutus alone, before phase 1 and the script context. The builtin-bound scripts are within the gate. Today's evaluator therefore cannot meet the timing gate. Module 5.6 (the new CEK machine) repeats this measurement on the devnet host. If it still fails there, module 5.12 (a faster implementation of the same machine) starts the same day (decision D4).

**Module 5.6 (the new CEK machine).** The uplc fork carries the measurement now, so it no longer needs vibe's evaluator (theeldermillenial/uplc#20, merged and in vibe's `vendor/uplc` pin since wave K; the devnet timing run is its only open item). Its `tests/oracle/max_budget_cases.py` ports the four workloads above. The plutus 1.71.0.0 `uplc` fits the iteration counts and records the results and budgets in `tests/golden/max_budget.golden.json`: at `n` and `n + 1`, in counting mode, and in restricting mode at the transaction budget, where `n + 1` runs out at Haskell's exact point. The fork's `tests/test_max_budget.py` checks the machine against them, and `benchmarks/cek_max_budget.py` times it. The counts equal the table above.

Fork master's iterative CEK (theeldermillenial/uplc#16), on a development workstation (20 runs, not the devnet host):

| Workload | Iterations | Budget matches Haskell | Median | p99 | Max |
|---|---|---|---|---|---|
| `loop` | 4,819 | yes | 87 ms | 198 ms | 198 ms |
| `sha2-10KiB` | 333 | yes | 8 ms | 19 ms | 19 ms |
| `ed25519` | 184 | yes | 4 ms | 12 ms | 12 ms |
| `bls-miller-loop` | 26 | yes | 7 ms | 7 ms | 7 ms |

The Plutus share of the worst case now fits inside 250 ms, but the gate is set on the whole `applyTx`, phase 1 included. These are workstation numbers, so neither gate item is decided yet: devnet verification pending. The new machine is in vibe's `vendor/uplc` pin since module 5.7b.

**The devnet run (m7.5.6c, `infra/devnet/scripts/cek_timing_gate.sh`).** The review of the first job found that the fork's benchmark would report a pass the gate does not support, so the devnet run uses a harness of its own (`infra/devnet/scripts/cek_timing_gate.py`, checked offline by `tests/conformance/test_cek_timing_gate.py`):

- **Budget.** The devnet's own `maxTxExUnits` (cardano-testnet's Alonzo genesis: 10,000,000,000 steps, 140,000,000 memory), read from the environment devnet-init generates for the run. The fork's goldens use 14,000,000 memory, where `loop` runs out of memory after 3.3 billion of its 10 billion steps; at the devnet budget every workload is step bound. The mempool checks a transaction against `maxTxExUnits` (`txMeasureAlonzo`, Shelley/Ledger/Mempool.hs:635-656), and its capacity is two blocks (`computeMempoolCapacity`, Mempool/Capacity.hs:55-90), so the budget is not capped at one block's `maxBlockExUnits`.
- **Haskell side.** The job builds the plutus 1.71.0.0 oracle image (`infra/plutus-oracle`, base image by digest, `uplc` binary by SHA-256) and runs the fork's `record_max_budget.py` at that budget: Haskell fits each workload's iteration count and records its budgets. The golden is printed in the run's console with the oracle's image ID and frozen from there.
- **Workloads.** The fork's four, plus `add-integer` and `unconstr-data` (one cheap builtin per iteration), which the review measured to cost more wall time per budget unit than `loop`.
- **Path.** The node's own phase 2: `decode_plutus_runnable` of the serialised script, the evaluation context of the devnet's `plutusV3CostModel` (`mk_cost_model`), and `evaluate_script_restricting` with `trans_ex_units`, at the devnet's protocol version (10: semantics variant C) and at 11 (preview's: variant E). The fork's benchmark called the machine directly under variant G. The installed uplc must hash the same as the `vendor/uplc` pin, or the run fails.
- **What is compared.** Haskell's `uplc evaluate` has no cost-model or protocol-version option, so its golden is under its default cost model (variant G, cost model E). The gate requires the ledger path's spent budget to equal it exactly, and the program one iteration longer to run out. A difference fails the run, and has to be explained before any verdict.

**Pass rule, fixed before the run.** For every workload at both protocol versions: the budget matches Haskell's, `n + 1` runs out, and the p99 (nearest rank) over `REPS` = 100 timed evaluations, after one warm-up, is at most 250 ms. The maximum is reported, not judged: Haskell's own note says latency spikes cause occasional false alarms (Mempool/API.hs:268-270). The job exits non-zero otherwise (1 timing, 2 budget, 3 golden, 4 provenance), so devnet-run reports the failure. It runs on the devnet host under the exclusive devnet lock. A pass is **the CEK (phase-2) share within 250 ms p99**, not the timing gate: the whole gate (rework plan items 1-3, full `applyTx`) stays held below.

On a development workstation, as a dry run of the harness (uplc's own iteration counts, not yet Haskell's): at the devnet budget, `loop`, `add-integer` and `unconstr-data` take 239 to 289 ms per evaluation, and the other three take under 10 ms. So the CEK share is at or over the limit before the devnet run. If the run confirms it, module 5.12 starts (decision D4).

**The devnet run (devnet window 1, 2026-12-28).** `cek_timing_gate.sh` ran alone on the devnet host (`--exclusive`, commit df2c8ec1, CPython 3.14.11, 100 timed evaluations after one warm-up). The results are in `infra/devnet/results/m7.5.6/`. Every spent budget equals the Haskell golden's, and every program one iteration longer runs out, at both protocol versions. The timing fails:

| workload | iterations (Haskell) | p99 at PV 10 | p99 at PV 11 | CEK share p99 ≤ 250 ms |
|---|---|---|---|---|
| `loop` | 14,595 | 465 ms | 478 ms | FAIL |
| `add-integer` | 11,131 | 471 ms | 493 ms | FAIL |
| `unconstr-data` | 12,662 | 490 ms | 515 ms | FAIL |
| `sha2-10KiB` | 333 | 24 ms | 25 ms | pass |
| `ed25519` | 184 | 8 ms | 17 ms | pass |
| `bls-miller-loop` | 26 | 11 ms | 10 ms | pass |

The dry run's 239 to 289 ms were workstation numbers at uplc's own iteration counts; these are the gate's. The cheap-builtin workloads are about twice the limit for the CEK share alone, so the gate goes to module 5.12 (VNODE-578, decision D4), which this run does not start.

**The faster CEK (module 5.12, devnet host, 2026-12-29).** theeldermillenial/uplc#26, merged on the fork's `master` as `8c88c5c` and in vibe's `vendor/uplc` pin since module 5.12, keeps the plutus-core 1.71 machine's steps, budgets, results and errors and spends less Python per step: frames are tuples, each builtin gets a per-evaluation plan (forces, arity, unlifting, denotation, costing; the budget stream cached by argument sizes), exactly-typed arguments skip the generic unlifting walk, and builtin application is inlined in the loop, with every step still counted before it acts and spent at the same slippage points. The fork checks it with its whole suite unchanged, `tests/test_cek_step_kinds.py` (each step charged to its own `StepKind`) and `tests/test_cek_timing_gate.py` (the six workloads at `n` and `n + 1` against the m7.5.6 golden, counting and restricting, PV 10 and 11). The same `cek_timing_gate.sh` job, run alone on the devnet host (`--exclusive`, the #26 head `795d0fd`, whose tree equals `8c88c5c`'s, CPython 3.14.11, 100 timed evaluations after one warm-up, the same golden byte for byte), passes; results in `infra/devnet/results/m7.5.12/`:

| workload | p99 at PV 10, before → after | p99 at PV 11, before → after | CEK share p99 ≤ 250 ms |
|---|---|---|---|
| `loop` | 465 → 130 ms | 478 → 121 ms | pass |
| `add-integer` | 471 → 121 ms | 493 → 120 ms | pass |
| `unconstr-data` | 490 → 136 ms | 515 → 137 ms | pass |
| `sha2-10KiB` | 24 → 9 ms | 25 → 6 ms | pass |
| `ed25519` | 8 → 3 ms | 17 → 3 ms | pass |
| `bls-miller-loop` | 11 → 10 ms | 10 → 10 ms | pass |

Every budget still equals Haskell's and every `n + 1` still runs out. This settles the CEK share only: the whole-`applyTx` gate (phase 1 and phase 2 of a worst-case transaction at 250 ms p99) and the typical-load mean of at most 10 ms are still owed (M7.4.21, M7.8.9, the C2 differential's timing column), so module 5.12 is `merged`, not `verified`.

## Verification

What is checked against Haskell, how, and with what result at the 5.10 branch (`vendor/uplc` at c425ecff, the uplc#22 merge, the 11.2.4 ledger oracle image `vibe-node/ledger-oracle:11.2.4-e4`). "Live" needs the oracle image and is skipped without it (`oracle` marker); "golden" replays frozen Haskell answers and runs in CI.

| Component | Test | Haskell side | Kind | Result |
|---|---|---|---|---|
| Phase 2 end to end: collect, evaluate, verdict, `CollectErrors`, `PlutusFailure` bytes and header text | `tests/plutus/ledger/test_phase2_haskell.py` | `applyTx` of cardano-node 11.2.4 on a snapshot derived from the devnet's (UTxO, protocol version and cost models patched, `crcOfConcat` recomputed) | live | 52 transactions, all agree (an accepted one must have run a script per redeemer): V1/V2/V3 spending and minting pass; V2/V3 spending and V3 minting with the script from a reference input, and a failing V3 reference script on a reference input and on a spent input; a V3 certifying script for a stake registration with a deposit, passing and failing; at PV 11 a V3 spend whose input is also a reference input (`BadTranslation`) and its V2 twin (accepted); failing scripts with `is_valid` true and false; a passing script with `is_valid` false; three failures in order; one step and one memory unit short of the budget; a V3 non-unit return; `consByteString 256` under V2 at PV 10 and 11 and under V3 at PV 11; `serialiseData` of 64 and 65 bytes; a 65-byte ECDSA key; a 31-byte Ed25519 key; `NoCostModel`; `BadTranslation`; each of the 14 batch-6 builtins at PV 11; a cost-model change before and after |
| Negative cost-model parameters | `tests/plutus/ledger/test_evaluate.py` | `plutus.evaluate_script` (plutus-ledger-api 1.71.0.0) | live | 15 runs (5 parameter sets × 3 budgets), budgets and errors equal |
| `merge` order, `NoRedeemer`, scripts needed over all six purposes | `tests/plutus/ledger/test_collect.py` | Evaluate.hs:142-206, Conway/UTxO.hs:62-105 (not reachable through `applyTx`: UTXOW rejects a missing redeemer first) | source | 11 tests |
| `PlutusWithContext` CBOR, `transExUnits`, no default eval, internal errors, CRYPTO-17 | `tests/plutus/ledger/test_evaluate.py` | Evaluate.hs:186-203, TxInfo.hs:192-194, Eval.hs:306-323 | source | 11 tests |
| Translation (`TxInfo`) | `tests/plutus/ledger/test_txinfo_v1v2.py`, `test_txinfo_v3.py` | cardano-ledger's Babbage and Conway `translations.cbor` goldens | golden | pass (the Conway goldens match) |
| Script decoding, evaluation contexts, evaluation | `tests/plutus/test_ledger_api_eval_haskell.py` | the fork's `ledger_api_1.71.0.0.golden.json` and the live `plutus.*` ops | golden, live | pass |
| CEK machine | `tests/plutus/conformance/test_conformance_1_71.py` | the plutus 1.71.0.0 conformance corpus | golden | 4,739 tests, none skipped (gate C2) |
| Cost models and language views | `tests/plutus/test_cost_models_haskell.py` | `Golden.hs` vectors and recorded oracle answers | golden | pass, with the devnet `script_data_hash` check on the frozen live battery (`tests/conformance/vectors/ledger/plutus-devnet/`, devnet window 1) |

Details by module:

- **CEK machine and conformance corpus (5.6):** `packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py` (markers `golden`, `conformance`) runs the plutus 1.71.0.0 corpus from `vendor/plutus/plutus-conformance/test-cases/uplc/evaluation` through the uplc fork's CEK machine as plutus-conformance's `haskell/Spec.hs` runs Haskell's (`mkCekEvaluator runCekNoEmit`, `PlutusConformance.CekEvaluator`): counting mode, semantics variant G (`def` = `maxBound`), cost model E (`defaultCostModelParamsForTesting`) and `defaultCaserBuiltinFor newestPV`. Each case runs from its `.uplc` text and from its `.flat` bytes, with an evaluation test (alpha-equivalent to `.uplc.expected` or `.flat.expected`, failure markers exactly) and a budget test (the printed budget or the failure marker exactly equal to `.budget.expected`), following `PlutusConformance.Common` (`discoverTests`, `getInputProg`, `getTestedValue`, `compareAlphaEq`, `decodeFlatExpected`). A free variable is a decode error, as `mkCekEvaluator` makes it, and only the parser's, the de Bruijn pass's and the flat decoder's rejection exceptions count as a parse/decode error, and only the machine's own `RuntimeError` failures (with no `NotImplementedError`, `RecursionError` or `MemoryError` in the cause chain) count as an evaluation failure; any other exception fails the test. A further tier checks that the flat encoder reproduces Haskell's `.flat` and `.flat.expected` bytes. As in `Spec.hs` (`failingEvaluationTests = []`, `failingBudgetTests = []`) nothing is skipped or expected to fail: at the `vendor/uplc` pin every case passes in every tier. The fork's own suite runs the same corpus (`tests/test_plutus_conformance.py`), with typed evaluation errors and deep-term goldens (theeldermillenial/uplc#16, in the pin since 5.7b).
- **Random-term differential (5.6):** in the uplc fork (theeldermillenial/uplc#20, in vibe's `vendor/uplc` pin since wave K). `tests/oracle/random_term_cases.py` draws 2702 closed terms with fixed Hypothesis seeds (and `PYTHONHASHSEED=0`) from the fork's own strategies in `tests/test_roundtrips.py` (`uplc_program_valid`, `uplc_expr_valid`, `uplc_constant`, `uplc_data`): 401 generic programs, 254 closed terms applied and forced so their bodies run, 1503 type-directed applications of all 106 builtins (`toBuiltinMeaning` signatures; some mistyped, mis-forced or partial; real Ed25519, BIP-340 and ECDSA signatures, sometimes with one bit flipped), 225 `case` terms over `constr` values and builtin constants, 79 `delay`/`force`/`error` terms, and 240 `sizes` terms: the size-dependent integer and bytestring builtins on arguments whose sizes differ by many words or bytes (added in the wave K review, after a constant memory cost for six builtins, `divideInteger` and `quotientInteger`'s `subtracted_sizes` among them, went unseen by the small draws and, for those two, by the plutus-conformance corpus). `tests/oracle/record_random_terms.py` records each one from the plutus 1.71.0.0 `uplc evaluate` in the oracle sidecar image (by image ID) under the default variant G, whose cost model is E (`cekCostModelForVariant DefaultFunSemanticsVariantG = cekCostModelVariantE`, `ExBudgetingDefaults.hs:159`): in counting mode the result (as flat) or the error class and the exact budget, and in restricting mode at a seeded limit the outcome and the remaining budget. `tests/test_random_term_differential.py` checks the fork's CEK against them with no sidecar, in the fork's CI (`pytest tests`, green on Python 3.10, 3.13 and 3.14 at the pinned commit c425ecff, with `tests/test_max_budget.py`; the fork's dev dependencies, which vibe does not install, are needed to collect them): every term agrees (1614 values and 1088 failures in 9 error classes; 1757 restricting runs out of budget and 549 within it). It also asserts the corpus applies every builtin in a term Haskell evaluates, and has mutation checks: one more unit of any step cost (CPU or memory) or of the startup cost, a flipped `lessThanInteger`, the pre-van-Rossem caser, a constant `divideInteger`/`quotientInteger` memory cost and a slippage of 1 are each caught; so is a constant in place of any one builtin's CPU or memory costing function (212 mutants, run in review).
- **Versions and parameter names (5.3):** in the uplc fork's suite (`tests/test_ledger_api_versions.py`, `tests/test_ledger_api_param_name.py`), which re-reads the batches, the availability tables, `maxBoundsByPV`, the protocol-version names and the four `ParamName` enums from the plutus 1.71 sources and ports the assertions of plutus-ledger-api's `Spec/Versions.hs` and `Spec/CostModelParams.hs`. The fork reads a frozen copy of those sources (`tests/plutus_sources/1.71.0.0`), so vibe's `packages/vibe-cardano/tests/plutus/test_ledger_api_haskell_pin.py` keeps them tied to vibe's own `vendor/plutus`: every file of the fork's snapshot must be byte-identical to `vendor/plutus`, and the protocol-version names, `knownPVs`, the `PlutusLedgerLanguage` constructors, `ledgerLanguageIntroducedIn` and the four `ParamName` enums are re-parsed from `vendor/plutus` and compared with the facade. A plutus bump (for example while tracking 11.3, VNODE-598) therefore fails vibe's CI until the fork's tables follow. The halves of those Haskell tests that run `deserialiseScript` or `mkEvaluationContext` are ported by 5.7, in the fork (`tests/test_ledger_api_eval.py`).
- **Cost models, language views and script checks (5.8):** `packages/vibe-cardano/tests/plutus/test_cost_models_haskell.py` (markers `golden`, `conformance`). It checks `get_language_view` against cardano-ledger's own `Golden.hs` vectors (`exampleLangDepViewPV1/PV2`, read from `vendor/`). It replays the pinned ledger oracle's answers in `packages/vibe-cardano/tests/ledger/golden/cost_models.oracle.jsonl` (`python -m vibe.tools.oracle.cost_model_vectors`, `--check` to compare). These cover the `costModels` of the cardano-ledger `pparams.json` goldens, 34 hand-built CBOR inputs on both sides of version 9 (with cborg's offset and message for each rejection), and seven Conway minting transactions. Each transaction has a zero `script_data_hash`, so Haskell's `PPViewHashesDontMatch` reports the hash it computed; vibe's `encode_lang_views` gives the same hash, the policy ids equal `hash_plutus_script`, and `MalformedScriptWitnesses` names exactly the scripts `is_valid_plutus` rejects. The test also replays m7.0.10b's `cost_models` and `updateCostModels` rows. A devnet check (a Haskell-accepted Plutus transaction) stays a strict xfail, held for the live devnet battery (M7.0.6 with M7.5.10). Meanwhile the 5.10 battery shows the same thing through the oracle: all 52 of its transactions carry a `script_data_hash` vibe computed (PlutusV1, V2 and V3 language views, protocol versions 10 and 11, with and without a PlutusV1 cost model), and Haskell's `applyTx` raises no `PPViewHashesDontMatch` for any of them (33 are accepted, the other 19 fail only in UTXOS).
- **A cost-model change through governance (5.8, PLU-9):** `packages/vibe-cardano/tests/plutus/ledger/test_cost_model_governance_live.py` reads the frozen console of `infra/devnet/scripts/cost_model_governance.sh` (`tests/conformance/vectors/plutus/cost-model-governance/records.jsonl`, with its `*meta.json`, which must name the pinned toolbox image and the full commit). The run moves the devnet's two Haskell nodes to PV 11 with a `HardForkInitiation`, then sends `WORK` and the 14 batch-6 mints under the genesis 251-parameter V3 model (the newer builtins are priced at `maxBound`; `WORK` carries its budget under the new model, which is too little under the genesis one), enacts a `costModels` `ParameterChange` (369-parameter V3 with `addInteger`'s CPU intercept lowered from 100788 to 1000, so an existing on-chain value is re-priced, and 351-parameter V2; `cppCostModels` is a TechnicalGroup parameter, so DRep votes alone ratify it with the empty committee at threshold 0), and sends the same mints again, each also once one step and once one memory unit short of vibe's budget: Haskell evaluates in restricting mode, so these rows pin its cost to vibe's in both dimensions. For every epoch's parameters and every transaction the test checks `ConwayPParams.from_json`, `apply_pp_update` against the enacted parameters, the script integrity hash cardano-cli computed against vibe's `get_language_view`, and vibe's collect and evaluate verdict and `PlutusFailure` bytes against the node's `MsgRejectTx`. Vibe's own GOV, RATIFY and ENACT are not compared (held for M7.4.17). `VIBE_COST_MODEL_GOV_LOG` runs the same checks on a fresh console. The run was made and frozen in devnet window 1 (2026-12-28, commit ee1eab9f): the hard fork was enacted at epoch 2 and the cost-model change at epoch 4; the 15 mints are rejected before the change, accepted after it, and rejected one step or one memory unit short (30), and every record test passes on it. Alongside it: `infra/devnet/scripts/cost_model_governance_inputs.json` (what the run sends, from `phase2_cases`; vibe's input, so it is not under `vectors/`), vibe's verdicts on the same transactions built offline, and vibe's `apply_pp_update` of an offline `ParameterChange` (a mutant where the old values win at existing indices fails it). The integrity hash of the offline transactions is vibe's own, so it is not counted as evidence.
- **Script decoding, evaluation contexts and evaluation (5.7):** `packages/vibe-cardano/tests/plutus/test_ledger_api_eval_haskell.py` (markers `golden`, `conformance`) runs vibe's path, `decode_plutus_runnable`, `mk_cost_model_lazy` with `get_cost_model_evaluation_context`, then the facade's `evaluate_script_restricting` / `evaluate_script_counting`, against plutus-ledger-api 1.71.0.0. The Haskell answers are the PlutusV1-V3 rows of the uplc fork's `ledger_api_1.71.0.0.golden.json` (recorded from the pinned m7.5.7 ledger-oracle image): 49 decode cases with `show` of the `ScriptDecodeError`, the plutus-conformance `.flat` corpus as PlutusV1-V3 scripts at protocol versions 9 to 11 (8163 decodes), 11 cost-model cases and 37 evaluations with logs, budgets and `show` of the `EvaluationError`. When the pinned m7.5.7r image is built, the same cases run against the live oracle, with a script returning `(con integer 1)` that passes as PlutusV1/V2 and is `InvalidReturnValue` as PlutusV3 (PLU-8). The golden's PlutusV4 rows are left out: the ledger evaluates PlutusV4 with the PlutusV3 functions (Language.hs:587-596). A flat failure's text is compared with its memory addresses normalised (gap "flat failure text inside `CBORDeserialiseError` is not reproducible").
- **Contracts:** `packages/vibe-cardano/tests/plutus/test_contracts.py` reads `Language`'s constructors, text forms, script tags and `guardPlutus` thresholds and the Conway context-error CBOR tags from the vendored Haskell sources, so a submodule bump that changes them fails the test.
- **Oracle:** the sidecar corpus check above. Later modules use the same client (`vibe.cardano.testing.plutus_oracle`) for differentials the corpus cannot cover: builtin semantics variants A-F and mutated flat programs. The random-term differential above runs the `uplc` executable of the same sidecar image directly, in bulk, and keeps its answers as goldens in the fork.
- **Data (5.2, through the facade since 5.2b):** the codec is the uplc fork's, and its suite runs the Haskell vectors. vibe keeps the ledger goldens as integration tests of what it imports, in `packages/vibe-cardano/tests/plutus/data/`. `test_data_golden.py` (marker `golden`) decodes the `DataStability.hs` pairs and re-encodes the expected value to Haskell's bytes, checks every datum, redeemer and inline datum of cardano-ledger's Alonzo/Babbage/Conway `golden/tx.cbor` against the `Examples.hs` values and every `Data` in `golden/translations.cbor` (about 6,900) for a byte-exact round trip, and replays the recorded `uplc` 1.71.0.0 answers (`golden/data_oracle_1.71.0.0.json`) for 80 decode and 26 encode boundary cases (64/65-byte strings, bignums at ±2^64, constructor tags 6/7/127/128/1400/1401/2^64-1/2^64, tag 102 forms, non-minimal heads, other CBOR types, depth 100,000) and for `memory_usage`, read off `equalsData` CPU budgets. `test_data_oracle.py` (marker `oracle`) asks the live sidecar the same cases; `python -m vibe.cardano.testing.plutus_data_oracle --record PATH` re-records them. The decode cases embed the CBOR as a flat `data` constant, which `uplc` decodes with `deserialiseOrFail`: that path ignores bytes after the value, while the ledger's `decodeFull'` (`decode_data`) rejects them, so the flat decoder must use `decode_data_at`.
- **Consumers:** other systems' unit tests use `FakePlutusEvaluator` (`vibe.cardano.testing.fakes.plutus`), which replays recorded per-script verdicts and combines them as `evalPlutusScripts` does. A fake test is never Haskell verification.

## Phase Assignment

**Implementation Phase:** 5. **Rework:** S5 modules 5.0-5.10 (and 5.12 if the timing gate demands it); see the rework plan (docs/development/rework-plan.md).

## Held for later (S5)

Work in this lane that is known but held, as of 2026-12-24. Every row names the Plane card that owns it, or says it has none. The [M7 milestones](../milestones.md#split-parts-and-held-work-2026-12-24) list the part cards across all lanes.

| Held item | Why it is held | Owner | Unblocked when |
|---|---|---|---|
| The Hypothesis differential of every variant-dependent builtin against the 1.71 sidecar under A-G | not committed with 5.5a | VNODE-461 (M7.5.5a) | the differential is committed |
| ~~pyblst built against blst 0.3.15, the version cardano-node 11.2.4 links~~ | **done** (M7.5.5b): the uplc fork pins the theeldermillenial/pyblst fork (#1), which compiles blst v0.3.15 (`6d960cd0`) in portable mode, as iohk-nix builds it; theeldermillenial/uplc#24 pins it, and `vendor/uplc` is at the #24 merge (`2e74e803`). The fork has no wheels: `uv sync` builds it from source, which takes a Rust toolchain | VNODE-467 (M7.5.5b) | done |
| ~~The Ed25519 builtin's verdicts against IOG's libsodium (decision B4), or routing it through M7.1.2's DSIGN~~ | **done** (wave X): zero disagreements on M7.1.2's 103,110-case corpus, the 12 wrong-size vectors included, and as programs under A-G (`tests/plutus/test_ed25519_builtin_haskell_corpus.py`); no fork patch | VNODE-467 (M7.5.5b) | done |
| ~~`blsDeserialize` for the cardano-base serde vectors (strict xfail)~~ | **done** (M7.5.5b): the pyblst fork binds `blst_p{1,2}_deserialize` as `BlstP{1,2}Element.deserialize` with `blsDeserialize`'s semantics (BLS12_381/Internal.hs:965-979); all 8 serde vectors give `testVectorSerDe`'s verdicts (`tests/conformance/golden/test_crypto_vectors.py`), and the strict xfail is gone. No 11.2.4 builtin decodes an uncompressed point, so the test calls pyblst directly | VNODE-467 (M7.5.5b) | done |
| libsecp256k1 0.3.2 in CI and the node images ([gap](../../specs/gaps/plutus.md#plutus-ci-and-the-node-images-use-the-distributions-libsecp256k1-not-the-pinned-032)) | belongs to the CI and image owners | VNODE-490 (M7.0.15) | 0.15 builds 0.3.2 |
| ~~The random-term differential against the 1.71 sidecar under E and G~~ | **done** (wave K): 2702 seeded closed terms, every builtin (and the size-dependent ones on far-apart sizes), case/constr, delay/force and error; every term agrees with the plutus 1.71.0.0 `uplc` on result or error class and exact budget, in counting and restricting mode (theeldermillenial/uplc#20, `tests/test_random_term_differential.py`) | VNODE-479 (M7.5.6) | done |
| ~~The CEK share of the timing gate on the devnet host~~ | measured in devnet window 1 (2026-12-28, `infra/devnet/results/m7.5.6/`): every budget equals Haskell's, but `loop`, `add-integer` and `unconstr-data` take 465 to 515 ms p99 against 250 ms, so the gate fails. *Done in M7.5.12 (2026-12-29):* the uplc#26 CEK passes the same job, 120 to 137 ms p99 on those three (`infra/devnet/results/m7.5.12/`) | M7.5.12 (VNODE-578), decision D4 | done |
| The whole timing gate (rework plan items 1-3: full `applyTx` of a worst-case transaction at 250 ms p99, the typical-load mean at most 10 ms, max-size blocks); the CEK runs above settle only its phase-2 share, which passes since M7.5.12 | measurement points 4.21 and 8.9 (full `applyTx`) and 0.9 (a timing column on every differential transaction) | M7.4.21's and M7.8.9's cards; VNODE-552 (M7.0.9) | the C2 differential timing column (m7.int.c2) |
| The fork's own `benchmarks/cek_max_budget.py` and 14,000,000-memory goldens: the benchmark always exits 0, judges the maximum without the budget column and calls the machine under variant G; `max_budget_cases.py`'s `TX_BUDGET` comment calls the 14,000,000 memory conservative; the golden names no oracle image ID. The devnet gate no longer uses them | uplc fork lane, with M7.5.6 | VNODE-479 (comment) | this row | the fork's next change to its max-budget files |
| A plan for a native CEK machine in Rattle or Rust (decision B6): design note, Python binding, platform matrix, verification plan | plan only, not scheduled | VNODE-595 (M7.5.12b), Backlog (low) | Elder schedules it |
| 5.9a: the PlutusV1/V2 translation (Babbage and Conway) and the fork's V1/V2 types (uplc#19, merged; `vendor/uplc` at 9fcabb1d) | built on branch `m7.5.9a-txinfo-common-v1v2`, awaiting review | VNODE-555 (M7.5.9a), In Progress | Elder merges it |
| ~~Haskell's own `ContextError` for the V1-restriction cases~~ Done (route decided by the coordinator, 2026-12-27): `test_context_error_live` reads the pinned e4 oracle's `applyTx` answers on a derived snapshot, frozen in `tests/conformance/vectors/ledger/context_error/` (V1 reference inputs plain, with a reference script, with an inline datum; an inline-datum output) | the goldens' other restriction cases are still checked against the Haskell source | VNODE-555 (M7.5.9a), comment | done |
| Wiring the V1/V2 translation into UTXOS (`collectPlutusScriptsWithContext`) | UTXOS is S4's | M7.4.9b | 4.9b wires it, after 5.10 |
| ~~Pre-Conway genesis-delegation and MIR certificates in the Babbage translation (90 of the Babbage golden's 100 V1/V2 instances carry one)~~ | **done** (M7.1.4e repin, 2026-12-26): the fork decodes them and `trans_tx_cert` gives `DCertGenesis` / `DCertMir`; all 100 Babbage V1/V2 instances are compared byte for byte | M7.1.4e (VNODE-687) | done |
| 5.9b: the PlutusV3 translation (Conway) and the fork's V3 types (uplc#22, merged; `vendor/uplc` at the #22 merge c425ecff) | built on branch `m7.5.9b-txinfo-conway-v3`, awaiting review; the Conway `translations.cbor` xfail is gone | VNODE-564 (M7.5.9b), In Progress | Elder merges the vibe branch |
| ~~Haskell's own `ContextError` for the V3 cases~~ Done the same way (coordinator, 2026-12-27; no `plutus.tx_info` op): 5.9b's `test_context_error_live` gets the PV 11 `ReferenceInputsNotDisjointFromInputs` and its V2 control from the frozen `applyTx` answers | the payload bytes wait for vibe's `ContextError` encoder (M7.8.10) | VNODE-564 (M7.5.9b), comment | done |
| ~~Haskell's answer on the rest of the V1/V2 `ContextError` rows (audit gap G6: tx-utxo-31b `TranslationLogicMissingInput`, 31c `ByronTxOutInContext`, 31h `CertificateNotSupported`, 31i `PlutusPurposeNotSupported`, 31k-31m the proposal, donation and treasury guards) and the order of 31i against 31j/31k~~ Done (2026-12-30) | 49 signed cases on the gate corpus's PV 10 and PV 11 states (`vibe.tools.conformance.v1v2_context_cases`; inputs and manifest committed in `tests/conformance/vectors/ledger/v1v2-context/`, no verdict). By the source the guard (Conway/TxInfo.hs:375-404) runs before the inputs, outputs and certificates, and the script purpose (Alonzo/Plutus/TxInfo.hs:478) only after the `TxInfo`, so 31i should never be Haskell's answer for V1/V2; vibe follows that order today. Frozen once on the devnet host with the pinned e7 image (`answers.jsonl`, `meta.json` names the image ID; `--check` asked again and matched): 98 `applyTx` answers, the same verdict at PV 10 and PV 11 for all 49 cases. Haskell gives the guard error, never `PlutusPurposeNotSupported`, for the six 31i cases, and co-reports `BadInputsUTxO` with `CollectErrors [TranslationLogicMissingInput]` for an unknown input or reference input (31b), as vibe does. Compared in CI through three production paths: the ledger's `applyTxWithFullValidation`, the Conway mempool instance in `pureTryAddTx`'s step order, and the node's `MempoolImpl` with the `MsgRejectTx` frame of the node's N2C codec. The node's N2C `GenTx` decoder is checked on every `MsgSubmitTx` frame against Haskell's `decodeNodeToClient` and TxId (`test_v1v2_context_haskell.py`). vibe gives Haskell's stage, TxId and mempool step on all 98 answers on every path. On the 38 rejections it gives every `ApplyTxError` byte but the `BadTranslation` payload, and the payload is the `EncCBOR` of the error vibe builds. The one difference is PLU-1, the held `ConwayContextError` encoder (row below): vibe cannot write the whole error, and over N2C the node drops the connection where Haskell sends `MsgRejectTx`. It is six strict xfails (`test_vibe_gives_haskells_whole_error`, one per path and version; `divergences/plutus.toml`). No other finding | M7.5.9d (branch `m7.5.9d-v1v2-context-errors`) with M7.5.9a/b; VNODE-571 (comment) | done: answers frozen and the pending mark removed |
| The `ConwayContextError` CBOR encoder ([gap](../../specs/gaps/plutus.md#plutus-the-conwaycontexterror-cbor-encoder-is-not-ported)) | the N2C session differs: the node's `MsgRejectTx` encoding raises, so the connection ends where Haskell sends the error. The verdict is unaffected. The payload encoders it was waiting for exist now (`governance/_wire.py`, UTXOW's `_enc_purpose_item`); the Conway, Babbage and Alonzo sum encoders are what is left. Measured on M7.5.9d's 38 V1/V2 rejections (six strict xfails, `divergences/plutus.toml`) and the gate corpus's `plutus_extra_redeemer` | M7.8.10 (VNODE-531), with M7.1.9 | the sum encoders are ported; the M7.5.9d and gate corpus xfails then XPASS |
| 5.10: the ledger's `PlutusEvaluator` (`collect.py`), the `PlutusWithContext` CBOR, the lazy failure text, the merge order, no default `eval`, the 43-transaction `applyTx` battery and the negative cost-model differential | built on branch `m7.5.10-ledger-evaluate`, awaiting review | VNODE-571 (M7.5.10) | Elder merges it |
| ~~The live cardano-cli battery on the devnet: the devnet `script_data_hash` check and the deep NamedDeBruijn printer layouts~~ | done in devnet window 1 (2026-12-28): `plutus_battery.sh` ran at da1ba95a and is frozen in `tests/conformance/vectors/ledger/plutus-devnet/` (11 accepted, 26 rejected); vibe agrees on all 37 cases, the six deep `NamedDeBruijn` causes and the 11 integrity hashes included | M7.0.6 (devnet) with M7.5.10, VNODE-571 | done |
| The same transactions through vibe-node itself | 4.9b (merged, wave O) wires `ConwayPlutusEvaluator` into UTXOS, but the frozen battery is compared with 5.10's collect and evaluate only | M7.4.9b, VNODE-497 | the frozen battery transactions run through vibe's Conway UTXOS rule |
| V2 `consByteString` 256 at PV 11 (the last PV 11 row of the 5.10 card; the batch-6 builtins at PV 11 are done by the governance run) | no run sends it at PV 11; the battery sends it at PV 10 only, where both accept | M7.5.10 with M7.0.6, VNODE-571 | a V2 `consByteString` 256 mint in the governance runner's after-change phase, run and frozen |
| ~~A cost-model change enacted through governance (proposal, votes, ratification, enactment at the epoch boundary), then a script affordable only under the new model; the evidence PLU-9 (m7.5.8) needed~~ | done in devnet window 1 (2026-12-28): `cost_model_governance.sh` ran at ee1eab9f and is frozen in `tests/conformance/vectors/plutus/cost-model-governance/`; vibe agrees on every record (`test_cost_model_governance_live.py`), so m7.5.8 closes PLU-9 | VNODE-571 (row), VNODE-498 (PLU-9) | done |
| The `pretty pwcArgs` lines of the `PlutusFailure` text (`script_failure_message` raises) | text only: N2C `ApplyTxErr` bytes, never a verdict; needs plutus-ledger-api's `Pretty ScriptContext` and `Pretty (LegacyPlutusArgs l)` | M7.8.10 (VNODE-531) | the printer is ported (best in the fork) |
| `CollectError` payload encoders for certifying, voting and proposing purposes and for `BadTranslation` | text only, as above; needs `TxCert`, `Voter` and `ProposalProcedure` encoders | M7.8.10 (VNODE-531) with M7.1.9 | those encoders exist |
| Wiring `ConwayPlutusEvaluator` into UTXOS, bridging 4.9a's `ConwayTx` and in-state `UTxO` (`CompactTxOut`) to the facade `Tx` and `TxOut` the translation reads | UTXOS is S4's; 4.9a's seam is still pending | M7.4.9b | 4.9b swaps the seam |
| Alonzo and Babbage `TxInfo` (2 golden xfails): the Alonzo era's V1 instance and the Alonzo/Babbage `EraPlutusContext` instances (5.9a built Babbage's two `toPlutusTxInfo` functions, which the restriction tests use) | DEFER-LOW: Mithril start, no genesis sync | VNODE-575 (M7.5.11), Backlog | Elder's go-ahead |
| Builtin failure logs in `Verbose` mode ([gap](../../specs/gaps/plutus.md#plutus-builtin-failure-logs-are-not-emitted-in-verbose-mode)) | log output only; the ledger validates in `Quiet` mode | no card yet | Elder files one |
| How the Haskell node bounds a deep `PlutusFailure` text in an N2C reply | not measured | no card yet; it belongs with M7.8.10 (VNODE-531) | it is measured |
| The LIVE-9 golden from the preview block with the 500-deep redeemer | needs the preview block bytes | VNODE-619, Backlog | ops data |
| The uplc fork hygiene (uplc#21, merged on the fork) | folded into 5.9a's repin (`vendor/uplc` at 9fcabb1d includes it) | VNODE-621, In Progress | 5.9a merges |
| The plutus-oracle sidecar (`infra/plutus-oracle`, uplc 1.71.0.0) as a plug-in of the oracle toolbox, pinned by image ID like the others | the toolbox had not landed when 5.0 merged | VNODE-620, Backlog (low) | the next oracle toolbox change |
| The 24 numbered critical gaps at the top of the [Plutus gap page](../../specs/gaps/plutus.md) still marked `Our status: TODO` (Phase 1 pipeline, M6.10 audit) | never triaged against the M7 modules | no card yet | each is closed, given an owner, or marked not applicable |
