# Plutus / Script Evaluation

## Overview

Plutus Core interpreter implementing the CEK abstract machine, cost models for resource accounting, and the bridge between ledger validation and script execution. In the M7 rework it is system **S5** (`m7.5.*`); the target is plutus **1.71.0.0**, the version cardano-node 11.2.4 links.

## Governing Specs

| Spec Source | Key Sections |
|-------------|-------------|
| plutus specs, cost model docs | See [specs index](../../specs/index.md) |
| Haskell reference | `vendor/plutus` at tag `1.71.0.0`, `vendor/cardano-ledger` (`Cardano.Ledger.Plutus.*`, `Cardano.Ledger.Conway.TxInfo`) |

## Haskell Package Structure

plutus-core (1,084 functions), untyped-plutus-core (558), cost-model (302), plutus-ledger-api (179). Key namespace: `PlutusCore.Evaluation.Machine` (144 functions). The ledger side lives in cardano-ledger-core (`Cardano.Ledger.Plutus.{Language,CostModels,Evaluate,ExUnits}`) and in each era's `TxInfo`.

## Module Decomposition

The contract modules (m7.5.0) fix the public API every other system codes against. Each carries `__haskell_api__` naming its Haskell module, imports only the standard library and other contracts, and is checked by `tests/contracts/test_api_layering.py`. Functions owned by a later module raise `NotImplementedError` naming that module.

```mermaid
flowchart LR
    subgraph contracts["S5 contracts (m7.5.0)"]
        L["ledger/core/plutus/language.py<br/>Cardano.Ledger.Plutus.Language"]
        C["ledger/core/plutus/cost_models.py<br/>Cardano.Ledger.Plutus.CostModels<br/>(+ ExUnits, language views)"]
        E["ledger/core/plutus/evaluate.py<br/>Cardano.Ledger.Plutus.Evaluate"]
        T["ledger/eras/conway/tx_info.py<br/>Cardano.Ledger.Conway.TxInfo"]
    end
    L --> C --> E
    U["uplc fork<br/>uplc.ast PlutusData, uplc.data_codec,<br/>uplc.ledger_api"] --> CT["core_types.py<br/>(facade)"]
    CT --> L & T
    L --> T
    E -. "PlutusEvaluator protocol" .-> F["testing/fakes/plutus.py<br/>FakePlutusEvaluator"]
    S1["S1 serialization"] --> L & C
    S4["S4 ledger rules (UTXOS)"] --> E & T
```

| Contract | Haskell module | Implemented now | Filled in by |
|---|---|---|---|
| `ledger/core/plutus/language.py` | `Cardano.Ledger.Plutus.Language` | `Language`, text forms, script tags, `guardPlutus`, the `PlutusArgs` shapes; `hashPlutusScript`, `decodePlutusRunnable`, `isValidPlutus` (5.8) | 5.10 |
| `ledger/core/plutus/cost_models.py` | `Cardano.Ledger.Plutus.CostModels` (also the Alonzo language view) | the whole module (5.8): `CostModel`, `CostModels`, JSON, CBOR, `updateCostModels`, `getLanguageView`, `encodeLangViews` | 5.7 (the evaluation context) |
| `ledger/core/plutus/evaluate.py` | `Cardano.Ledger.Plutus.Evaluate` | `PlutusWithContext`, `ScriptResult` and its monoid, `CollectError`, the `PlutusEvaluator` protocol | 5.10 |
| `ledger/eras/conway/tx_info.py` | `Cardano.Ledger.Conway.TxInfo` | `ConwayContextError` constructors and CBOR tags (8-15); the PlutusV1/V2 `toPlutusTxInfo`, `toPlutusScriptPurpose`, `toPlutusArgs` and `guardConwayFeaturesForPlutusV1V2` (5.9a, run in `tx_info_v1v2.py`) | 5.9b (PlutusV3, the PV 11 disjointness check, the `ContextError` encoder) |

Module 5.9a added the implementation modules of the PlutusV1/V2 translation, each a port of one cardano-ledger module at the 11.2.4 pin:

| Module | Haskell module | What it holds |
|---|---|---|
| `ledger/core/plutus/tx_info.py` | `Cardano.Ledger.Plutus.TxInfo` | `TxOutSource`, `transAddr`, `transCred`, `transTxIn`, `transTxId`, `transDataHash`, `slotToPOSIXTime` (the `PastHorizon` of the HFC `EpochInfo`), `transCoinToValue`, `transExUnits`, `transDatum` |
| `ledger/core/plutus/to_plutus_data.py` | `Cardano.Ledger.Plutus.ToPlutusData` | every instance, as `*_to_data` / `*_from_data` pairs (used by PlutusV3, 5.9b) |
| `ledger/eras/alonzo/plutus/context.py` | `Cardano.Ledger.Alonzo.Plutus.Context` | `PlutusPurpose` (`AsIx`/`AsItem`), the era's `Inject` instances (`PlutusEra`), `Either` as `ContextFailure` |
| `ledger/eras/alonzo/plutus/tx_info.py` | `Cardano.Ledger.Alonzo.Plutus.TxInfo` | `AlonzoContextError`, `transValidityInterval` (closed `to`), `transTxOut`, `transTxBodyCerts`, `transWithdrawals`, `transTxWitsDatums`, `transMintValue` (zero-ADA entry), `transValue`, `transTxCert(Common)`, `transPlutusPurpose`, `toPlutusV1Args`; the lenses over the facade's `Tx` |
| `ledger/eras/babbage/tx_info.py` | `Cardano.Ledger.Babbage.TxInfo` | `BabbageContextError`, `transTxOutV1` (reference script, inline datum, Byron refused), `transTxOutV2`, `transTxInInfoV1/V2`, `transTxRedeemers`, Babbage's V1/V2 `toPlutusTxInfo` (reference inputs refused first), `toPlutusV2Args` |
| `ledger/eras/conway/tx_info_v1v2.py` | `Cardano.Ledger.Conway.TxInfo` (V1/V2 half) | Conway's `Inject` instances, its `transTxOutV1` (no reference-script check), `guardConwayFeaturesForPlutusV1V2`, `transTxCertV1V2`, its `transValidityInterval` (strict upper bound), the V1/V2 `toPlutusTxInfo` |

The inputs are the facade's `Tx`, `TxOut` and `TxIn` (decision 1; the card's "no pycardano types on this path" predates it). The evidence is in `packages/vibe-cardano/tests/plutus/ledger/` and the [script-context gaps](../../specs/gaps/plutus.md#script-context-m759a-plutusv1v2-translation).

The flat layer (m7.5.1) is the uplc fork's: the untyped AST, `DefaultUni` and the strict, iterative flat decoder and encoder (`uplc.ast`, `uplc.universe`, `uplc.value`, `uplc.flat_decoder`, `uplc.flat_encoder`; Haskell `UntypedPlutusCore.Core.{Type,Instance.Flat}`, `PlutusCore.Default.Universe`, `PlutusCore.Flat.Decoder`, `PlutusCore.Flat.Filler`, `PlutusCore.FlatInstances`), reached only through `vibe.cardano.core_types` (`unflatten`). vibe keeps no copy.

The language-view symbols live in `cost_models.py` because the contract list in the layering test has no `language_view.py`; `ExUnits` and `Prices` are in `ex_units.py`.

The `vibe.cardano.plutus` package root no longer re-exports the old evaluator, so importing the package does not pull in the `uplc` dependency (the layering guard). Module 5.8 deleted the old bridge, `plutus/evaluate.py` and `plutus/cost_model.py`, with its tests and the timing benchmark that called it (nothing in production imported them). Module 5.9a deleted the V1/V2 builders of `plutus/context.py` (`build_v1`, `build_v2`, `build_script_context_v1`/`_v2`) and their tests; the V3 part stays until 5.9b replaces it.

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

The legacy Alonzo-era validators (`ledger/alonzo_types.py`, `alonzo.py`, `babbage.py`, `conway.py`) now re-export `ExUnits`, `Prices`, `Language` and `CostModels` from these modules, and their script fee is Haskell's `txscriptfee` (the ceiling of the summed price). They are kept as shims until S4a removes them.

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

**Module 5.6 (the new CEK machine).** The uplc fork carries the measurement now, so it no longer needs vibe's evaluator (theeldermillenial/uplc#20, refreshed onto fork master by merge; the devnet timing run is its only open item). Its `tests/oracle/max_budget_cases.py` ports the four workloads above. The plutus 1.71.0.0 `uplc` fits the iteration counts and records the results and budgets in `tests/golden/max_budget.golden.json`: at `n` and `n + 1`, in counting mode, and in restricting mode at the transaction budget, where `n + 1` runs out at Haskell's exact point. The fork's `tests/test_max_budget.py` checks the machine against them, and `benchmarks/cek_max_budget.py` times it. The counts equal the table above.

Fork master's iterative CEK (theeldermillenial/uplc#16), on a development workstation (20 runs, not the devnet host):

| Workload | Iterations | Budget matches Haskell | Median | p99 | Max |
|---|---|---|---|---|---|
| `loop` | 4,819 | yes | 87 ms | 198 ms | 198 ms |
| `sha2-10KiB` | 333 | yes | 8 ms | 19 ms | 19 ms |
| `ed25519` | 184 | yes | 4 ms | 12 ms | 12 ms |
| `bls-miller-loop` | 26 | yes | 7 ms | 7 ms | 7 ms |

The Plutus share of the worst case now fits inside 250 ms, but the gate is set on the whole `applyTx`, phase 1 included. These are workstation numbers, so neither gate item is decided yet: devnet verification pending. The new machine is in vibe's `vendor/uplc` pin since module 5.7b.

## Test Strategy

- **CEK machine and conformance corpus (5.6):** `packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py` (markers `golden`, `conformance`) runs the plutus 1.71.0.0 corpus from `vendor/plutus/plutus-conformance/test-cases/uplc/evaluation` through the uplc fork's CEK machine as plutus-conformance's `haskell/Spec.hs` runs Haskell's (`mkCekEvaluator runCekNoEmit`, `PlutusConformance.CekEvaluator`): counting mode, semantics variant G (`def` = `maxBound`), cost model E (`defaultCostModelParamsForTesting`) and `defaultCaserBuiltinFor newestPV`. Each case runs from its `.uplc` text and from its `.flat` bytes, with an evaluation test (alpha-equivalent to `.uplc.expected` or `.flat.expected`, failure markers exactly) and a budget test (the printed budget or the failure marker exactly equal to `.budget.expected`), following `PlutusConformance.Common` (`discoverTests`, `getInputProg`, `getTestedValue`, `compareAlphaEq`, `decodeFlatExpected`). A free variable is a decode error, as `mkCekEvaluator` makes it, and only the parser's, the de Bruijn pass's and the flat decoder's rejection exceptions count as a parse/decode error, and only the machine's own `RuntimeError` failures (with no `NotImplementedError`, `RecursionError` or `MemoryError` in the cause chain) count as an evaluation failure; any other exception fails the test. A further tier checks that the flat encoder reproduces Haskell's `.flat` and `.flat.expected` bytes. As in `Spec.hs` (`failingEvaluationTests = []`, `failingBudgetTests = []`) nothing is skipped or expected to fail: at the `vendor/uplc` pin every case passes in every tier. The fork's own suite runs the same corpus (`tests/test_plutus_conformance.py`), with typed evaluation errors and deep-term goldens (theeldermillenial/uplc#16, in the pin since 5.7b).
- **Random-term differential (5.6):** in the uplc fork (theeldermillenial/uplc#20; it reaches vibe with the next `vendor/uplc` repin). `tests/oracle/random_term_cases.py` draws 2702 closed terms with fixed Hypothesis seeds (and `PYTHONHASHSEED=0`) from the fork's own strategies in `tests/test_roundtrips.py` (`uplc_program_valid`, `uplc_expr_valid`, `uplc_constant`, `uplc_data`): 401 generic programs, 254 closed terms applied and forced so their bodies run, 1503 type-directed applications of all 106 builtins (`toBuiltinMeaning` signatures; some mistyped, mis-forced or partial; real Ed25519, BIP-340 and ECDSA signatures, sometimes with one bit flipped), 225 `case` terms over `constr` values and builtin constants, 79 `delay`/`force`/`error` terms, and 240 `sizes` terms: the size-dependent integer and bytestring builtins on arguments whose sizes differ by many words or bytes (added in the wave K review, after a constant memory cost for six builtins, `divideInteger` and `quotientInteger`'s `subtracted_sizes` among them, went unseen by the small draws and, for those two, by the plutus-conformance corpus). `tests/oracle/record_random_terms.py` records each one from the plutus 1.71.0.0 `uplc evaluate` in the oracle sidecar image (by image ID) under the default variant G, whose cost model is E (`cekCostModelForVariant DefaultFunSemanticsVariantG = cekCostModelVariantE`, `ExBudgetingDefaults.hs:159`): in counting mode the result (as flat) or the error class and the exact budget, and in restricting mode at a seeded limit the outcome and the remaining budget. `tests/test_random_term_differential.py` checks the fork's CEK against them in CI with no sidecar: every term agrees (1614 values and 1088 failures in 9 error classes; 1757 restricting runs out of budget and 549 within it). It also asserts the corpus applies every builtin in a term Haskell evaluates, and has mutation checks: one more unit of any step cost (CPU or memory) or of the startup cost, a flipped `lessThanInteger`, the pre-van-Rossem caser, a constant `divideInteger`/`quotientInteger` memory cost and a slippage of 1 are each caught; so is a constant in place of any one builtin's CPU or memory costing function (212 mutants, run in review).
- **Versions and parameter names (5.3):** in the uplc fork's suite (`tests/test_ledger_api_versions.py`, `tests/test_ledger_api_param_name.py`), which re-reads the batches, the availability tables, `maxBoundsByPV`, the protocol-version names and the four `ParamName` enums from the plutus 1.71 sources and ports the assertions of plutus-ledger-api's `Spec/Versions.hs` and `Spec/CostModelParams.hs`. The fork reads a frozen copy of those sources (`tests/plutus_sources/1.71.0.0`), so vibe's `packages/vibe-cardano/tests/plutus/test_ledger_api_haskell_pin.py` keeps them tied to vibe's own `vendor/plutus`: every file of the fork's snapshot must be byte-identical to `vendor/plutus`, and the protocol-version names, `knownPVs`, the `PlutusLedgerLanguage` constructors, `ledgerLanguageIntroducedIn` and the four `ParamName` enums are re-parsed from `vendor/plutus` and compared with the facade. A plutus bump (for example while tracking 11.3, VNODE-598) therefore fails vibe's CI until the fork's tables follow. The halves of those Haskell tests that run `deserialiseScript` or `mkEvaluationContext` are ported by 5.7, in the fork (`tests/test_ledger_api_eval.py`).
- **Cost models, language views and script checks (5.8):** `packages/vibe-cardano/tests/plutus/test_cost_models_haskell.py` (markers `golden`, `conformance`). It checks `get_language_view` against cardano-ledger's own `Golden.hs` vectors (`exampleLangDepViewPV1/PV2`, read from `vendor/`). It replays the pinned ledger oracle's answers in `packages/vibe-cardano/tests/ledger/golden/cost_models.oracle.jsonl` (`python -m vibe.tools.oracle.cost_model_vectors`, `--check` to compare). These cover the `costModels` of the cardano-ledger `pparams.json` goldens, 34 hand-built CBOR inputs on both sides of version 9 (with cborg's offset and message for each rejection), and seven Conway minting transactions. Each transaction has a zero `script_data_hash`, so Haskell's `PPViewHashesDontMatch` reports the hash it computed; vibe's `encode_lang_views` gives the same hash, the policy ids equal `hash_plutus_script`, and `MalformedScriptWitnesses` names exactly the scripts `is_valid_plutus` rejects. The test also replays m7.0.10b's `cost_models` and `updateCostModels` rows. A devnet check (a Haskell-accepted Plutus transaction) is a strict xfail owned by 5.10.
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
| Budgets with negative on-chain cost-model parameters, checked through the 11.2.4 ledger oracle | Haskell's `uplc evaluate` cannot load such a model; the ledger allows them | VNODE-571 (M7.5.10), comment of 2026-12-23 | 5.10 runs the differential |
| The Hypothesis differential of every variant-dependent builtin against the 1.71 sidecar under A-G | not committed with 5.5a | VNODE-461 (M7.5.5a) | the differential is committed |
| pyblst built against blst 0.3.15, the version cardano-node 11.2.4 links | approved by Elder, not done | VNODE-467 (M7.5.5b), comment of 2026-12-23 | the fork pins it; 5.5b stays *merged* until then |
| The Ed25519 builtin's verdicts against IOG's libsodium (decision B4), or routing it through M7.1.2's DSIGN | not done | VNODE-467 (M7.5.5b) | the differential or the reroute |
| `blsDeserialize` for the cardano-base serde vectors (strict xfail) | pyblst has no uncompressed decode; no 11.2.4 builtin uses one | VNODE-467 (M7.5.5b) | pyblst or the fork gains `blst_p{1,2}_deserialize` |
| libsecp256k1 0.3.2 in CI and the node images ([gap](../../specs/gaps/plutus.md#plutus-ci-and-the-node-images-use-the-distributions-libsecp256k1-not-the-pinned-032)) | belongs to the CI and image owners | VNODE-490 (M7.0.15) | 0.15 builds 0.3.2 |
| ~~The random-term differential against the 1.71 sidecar under E and G~~ | **done** (wave K): 2702 seeded closed terms, every builtin (and the size-dependent ones on far-apart sizes), case/constr, delay/force and error; every term agrees with the plutus 1.71.0.0 `uplc` on result or error class and exact budget, in counting and restricting mode (theeldermillenial/uplc#20, `tests/test_random_term_differential.py`) | VNODE-479 (M7.5.6) | done |
| The timing gate on the devnet host | no devnet; the benchmark is theeldermillenial/uplc#20 (refreshed onto fork master, awaiting Elder's merge) | VNODE-479 (M7.5.6); the faster CEK, M7.5.12 (VNODE-578, Backlog), only if the gate fails | a devnet run |
| A plan for a native CEK machine in Rattle or Rust (decision B6): design note, Python binding, platform matrix, verification plan | plan only, not scheduled | VNODE-595 (M7.5.12b), Backlog (low) | Elder schedules it |
| 5.9a: the PlutusV1/V2 translation (Babbage and Conway) and the fork's V1/V2 types (uplc#19, merged; `vendor/uplc` at 9fcabb1d) | built on branch `m7.5.9a-txinfo-common-v1v2`, awaiting review | VNODE-555 (M7.5.9a), In Progress | Elder merges it |
| Haskell's own `ContextError` for the V1-restriction cases (`test_context_error_live` is skipped) | no ledger-oracle op runs `toPlutusTxInfo` on a transaction; the cases are checked against the Haskell source | VNODE-555 (M7.5.9a), comment | an oracle op `plutus.tx_info` |
| Wiring the V1/V2 translation into UTXOS (`collectPlutusScriptsWithContext`) | UTXOS is S4's | M7.4.9b | 4.9b wires it, after 5.10 |
| Pre-Conway genesis-delegation and MIR certificates in the Babbage translation (90 of the Babbage golden's 100 V1/V2 instances carry one) | no decoder for them (the fork's or vibe's) | M7.1.15 | M7.1.15 decodes them |
| 5.9b: Conway `TxInfo` and `ScriptContext` (the Conway `translations.cbor` xfail) | needs 5.9a, M7.1.11 and M7.4.3 | VNODE-564 (M7.5.9b), Todo | those merge |
| 5.10: the ledger's `PlutusEvaluator`, the devnet `script_data_hash` check (strict xfail), the lazily rendered `PlutusFailure` text, the live battery for the printer, `collectPlutusScriptsWithContext`'s merge order, and no default `eval` | needs 5.7 and 5.9b | VNODE-571 (M7.5.10), Todo; the items are in its comments | 5.9b merges |
| Alonzo and Babbage `TxInfo` (2 golden xfails): the Alonzo era's V1 instance and the Alonzo/Babbage `EraPlutusContext` instances (5.9a built Babbage's two `toPlutusTxInfo` functions, which the restriction tests use) | DEFER-LOW: Mithril start, no genesis sync | VNODE-575 (M7.5.11), Backlog | Elder's go-ahead |
| Builtin failure logs in `Verbose` mode ([gap](../../specs/gaps/plutus.md#plutus-builtin-failure-logs-are-not-emitted-in-verbose-mode)) | log output only; the ledger validates in `Quiet` mode | no card yet | Elder files one |
| How the Haskell node bounds a deep `PlutusFailure` text in an N2C reply | not measured | no card yet; it belongs with M7.8.10 (VNODE-531) | it is measured |
| The LIVE-9 golden from the preview block with the 500-deep redeemer | needs the preview block bytes | VNODE-619, Backlog | ops data |
| The uplc fork hygiene (uplc#21, merged on the fork) | folded into 5.9a's repin (`vendor/uplc` at 9fcabb1d includes it) | VNODE-621, In Progress | 5.9a merges |
| The plutus-oracle sidecar (`infra/plutus-oracle`, uplc 1.71.0.0) as a plug-in of the oracle toolbox, pinned by image ID like the others | the toolbox had not landed when 5.0 merged | VNODE-620, Backlog (low) | the next oracle toolbox change |
| The 24 numbered critical gaps at the top of the [Plutus gap page](../../specs/gaps/plutus.md) still marked `Our status: TODO` (Phase 1 pipeline, M6.10 audit) | never triaged against the M7 modules | no card yet | each is closed, given an owner, or marked not applicable |
