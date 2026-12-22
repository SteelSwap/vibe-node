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
        D["plutus/core/data.py<br/>PlutusCore.Data"]
        L["ledger/core/plutus/language.py<br/>Cardano.Ledger.Plutus.Language"]
        C["ledger/core/plutus/cost_models.py<br/>Cardano.Ledger.Plutus.CostModels<br/>(+ ExUnits, language views)"]
        E["ledger/core/plutus/evaluate.py<br/>Cardano.Ledger.Plutus.Evaluate"]
        T["ledger/eras/conway/tx_info.py<br/>Cardano.Ledger.Conway.TxInfo"]
    end
    L --> C --> E
    D --> L
    L --> T
    E -. "PlutusEvaluator protocol" .-> F["testing/fakes/plutus.py<br/>FakePlutusEvaluator"]
    S1["S1 serialization"] --> L & C
    S4["S4 ledger rules (UTXOS)"] --> E & T
```

| Contract | Haskell module | Implemented now | Filled in by |
|---|---|---|---|
| `plutus/core/data.py` | `PlutusCore.Data` | the `Data` type (`Constr`/`Map`/`List`/`I`/`B`) with iterative equality and hashing; the CBOR codec (`encode_data`, `decode_data`, `decode_data_at`, `serialise_data`) and `memory_usage` (5.2) | done (5.2) |
| `ledger/core/plutus/language.py` | `Cardano.Ledger.Plutus.Language` | `Language`, text forms, script tags, `guardPlutus`, the `PlutusArgs` shapes | 5.8, 5.10 |
| `ledger/core/plutus/cost_models.py` | `Cardano.Ledger.Plutus.CostModels` (also `ExUnits` and the Alonzo language view) | value types; `emptyCostModels`, `mkCostModels` | 5.8 |
| `ledger/core/plutus/evaluate.py` | `Cardano.Ledger.Plutus.Evaluate` | `PlutusWithContext`, `ScriptResult` and its monoid, `CollectError`, the `PlutusEvaluator` protocol | 5.10 |
| `ledger/eras/conway/tx_info.py` | `Cardano.Ledger.Conway.TxInfo` | `ConwayContextError` constructors and CBOR tags (8-15) | 5.9a, 5.9b |

`ExUnits` and the language-view symbols live in `cost_models.py` because the contract list in the layering test has no `ex_units.py` or `language_view.py`.

The `vibe.cardano.plutus` package root no longer re-exports the old evaluator, so importing the package does not pull in the `uplc` dependency (the layering guard). The old modules (`plutus/evaluate.py`, `plutus/cost_model.py`, `plutus/context.py`) stay until their replacements land (5.10, 5.8, 5.9a/b); 5.3 already removed the version and parameter-name tables from `plutus/cost_model.py`.

### Versions and parameter names (m7.5.3)

`vibe.cardano.plutus.ledger_api` ports plutus-ledger-api 1.71 module for module. Module 5.3 provides the tables that decide what a script may use; module 5.7 applies them when it deserialises a script.

| Module | Haskell | What it decides |
|---|---|---|
| `ledger_api/protocol_versions.py` | `PlutusLedgerApi.Common.ProtocolVersions` | names for the major protocol versions (`alonzo_pv` = 5 … `van_rossem_pv` = 11, `dijkstra_pv` = 12, `future_pv` = `maxBound`) |
| `ledger_api/versions.py` | `PlutusLedgerApi.Common.Versions` | which ledger languages, Plutus Core versions and builtins (batches 1-7) are available at each (ledger language, protocol version); `max_bounds_by_pv` |
| `ledger_api/param_name.py` | `PlutusLedgerApi.Common.ParamName`, `PlutusLedgerApi.V{1,2,3,4}.ParamName` | each language's cost-model parameter names in on-chain (enum) order; `tag_with_param_names` pairs the ledger's bare integer list with them |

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

## Untyped Plutus Core and the flat decoder (m7.5.1)

A script reaches the ledger as CBOR-wrapped bytes in the `flat` format. `vibe.cardano.plutus.core.flat.decode_program` turns them into a de Bruijn term (`vibe.cardano.plutus.core.term`) and accepts or rejects exactly what plutus-core 1.71's `unflatWith (decodeProgram ...)` accepts or rejects. Module 5.7 wraps it in the CBOR layer and passes the ledger's limits through three hooks, as `deserialiseScript` does.

```mermaid
flowchart LR
    B["flat bytes"] --> V["version<br/>3 Naturals"]
    V --> T["term<br/>4-bit tags, explicit stack"]
    T -->|"constant"| U["type tags<br/>decodeKindedUni + checkStar"]
    U --> HC{{"check_constant"}}
    HC --> VAL["value<br/>integer, bytes, UTF-8, list, array,<br/>pair, Data (CBOR), Value"]
    T -->|"builtin"| HB{{"check_builtin"}}
    T -->|"constr"| HK{{"check_constr<br/>(field count)"}}
    T --> F["closing filler 0*1"]
    F --> E{"input fully used?"}
    E -->|no| R["FlatDecodeError"]
    E -->|yes| P["Program"]
```

What the decoder copies from Haskell, each pinned by a frozen Haskell answer:

| Behaviour | Haskell |
|---|---|
| Nothing may follow the closing filler, not even one bit | `strictDecoder` / `postAlignedDecoder` (flat `Decoder/Run.hs`, `Filler.hs`) |
| The closing filler may span several zero bytes; integers may be over-long (`0x80 0x00` is 0); byte strings may use short chunks | flat `dFiller`, `dNatural`, `dByteString_` |
| `constr` tags and variable indices above 2^64-1 are rejected | `dWord64` |
| `constr` and `case` are rejected before version 1.1.0 | `decodeTerm` |
| Builtin tags 0-105 decode (101-105 are names only in 1.71); 106-127 fail | `instance Flat DefaultFun` |
| Constant types must be well kinded, of kind `*`, and use every tag | `decodeKindedUni`, `withApplicable`, `checkStar` |
| BLS12-381 constants never decode from flat | the `Flat` instances of `G1`, `G2`, `MlResult` |
| `Value` constants must be canonical (sorted, no zero, keys up to 32 bytes, 128-bit quantities) | `buildValueWith` |
| Terms and types of any depth decode (a 200,000-deep term included) | the decoder is not depth-limited |

Free variables are not a decode error on chain; the conformance runner and `uplc` reject them when naming variables, so the tests apply `check_closed` where they compare with those tools. `vibe.cardano.plutus.core.text` parses and prints the textual syntax for tests only; the node never parses text.

`Data` constants decode through module 5.2's iterative `decode_data_at` (`vibe.cardano.plutus.core.data`), so a deeply nested `Data` constant cannot raise `RecursionError`. Haskell's `FlatViaSerialise` runs `deserialiseOrFail`, which accepts trailing bytes after a `Data` constant's CBOR item, and so does the spec (`dData(t) = (t', d)` for some `t'`). The flat decoder therefore discards `decode_data_at`'s end offset instead of calling the ledger's leftover-rejecting `decode_data`. The frozen case `data-trailing-cbor` checks this.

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

## Timing feasibility (rework plan, "The timing gate")

Haskell 11.2.4 discards a tx whose validation takes longer than the 1 s mempool soft timeout, so the rework plan (docs/development/rework-plan.md) gates a worst-case Conway tx at **250 ms p99** for full `applyTx`. `benchmarks/plutus_feasibility.py` sizes the Plutus share early: it times today's evaluator (`vibe.cardano.plutus.evaluate.evaluate_script`, the vendored `uplc` Python package) on scripts that spend a whole tx budget (10,000,000,000 CPU, 14,000,000 memory). The Haskell evaluator in the oracle counts each script's budget, and the iteration count is the largest that fits.

Result (5 runs each, on a development workstation with Python 3.14, not the devnet host):

| Workload | Iterations | CPU (Haskell) | Memory (Haskell) | vibe budget matches | Median | Max | Gate |
|---|---|---|---|---|---|---|---|
| `loop`: CEK steps, cheap integer builtins | 4,819 | 3,302,051,972 | 13,997,378 | yes | 658 ms | 840 ms | **fail** |
| `sha2-10KiB`: `sha2_256` over 10 KiB | 333 | 9,973,396,524 | 1,137,866 | yes | 130 ms | 242 ms | pass |
| `ed25519`: `verifyEd25519Signature` | 184 | 9,986,362,794 | 704,778 | yes | 48 ms | 108 ms | pass |
| `bls-miller-loop`: 2 uncompressions and a Miller loop | 26 | 9,945,946,972 | 110,382 | yes | 10 ms | 17 ms | pass |

The machine-bound script, which spends the memory budget on about 140,000 CEK steps, takes 2.6 to 3.4 times the whole-tx gate for Plutus alone, before phase 1 and the script context. The builtin-bound scripts are within the gate. Today's evaluator therefore cannot meet the timing gate. Module 5.6 (the new CEK machine) repeats this measurement on the devnet host. If it still fails there, module 5.12 (a faster implementation of the same machine) starts the same day (decision D4).

## Test Strategy

- **Versions and parameter names (5.3):** `packages/vibe-cardano/tests/plutus/ledger_api/` re-reads the batches, the availability tables, `maxBoundsByPV`, the protocol-version names and the four `ParamName` enums from the vendored plutus 1.71 sources (marker `golden`), checks that plutus's own `costModelParamNames.golden.txt` is a prefix of the PlutusV3 names, and ports the assertions of plutus-ledger-api's `Spec/Versions.hs` and `Spec/CostModelParams.hs`. The halves of those Haskell tests that run `deserialiseScript` or `mkEvaluationContext` are ported by 5.7.
- **Contracts:** `packages/vibe-cardano/tests/plutus/test_contracts.py` reads `Language`'s constructors, text forms, script tags and `guardPlutus` thresholds and the Conway context-error CBOR tags from the vendored Haskell sources, so a submodule bump that changes them fails the test.
- **Flat codec:** `packages/vibe-cardano/tests/plutus/core/test_flat_corpus.py` decodes every `.flat` file of the plutus-conformance 1.71 corpus. Each must be accepted or rejected as the Haskell `.flat.expected` says, be alpha-equivalent to its `.uplc` text and re-encode to the identical bytes. The same holds for every program in `.flat.expected`. The builtin and type tag tables are read from the vendored Haskell sources. `test_flat_mutations.py` replays 1,087 malformed and edge-case programs against Haskell's answers, which are frozen from the sidecar in `flat_mutations.golden.json`. For each rejected program the golden also records which Haskell step rejected it (the flat decoder, or the free-variable check `uplc` runs when naming variables), so a program Haskell's flat decoder rejects must be rejected by `decode_program` itself: on chain `deserialiseScript` never runs the free-variable check. An `oracle` test regenerates them live.
- **Oracle:** the sidecar corpus check above. Later modules use the same client (`vibe.cardano.testing.plutus_oracle`) for differentials the corpus cannot cover: builtin semantics variants A-F, mutated flat programs and random terms.
- **Data (5.2):** `packages/vibe-cardano/tests/plutus/core/`. `test_data_golden.py` (marker `golden`) decodes the `DataStability.hs` pairs and re-encodes the expected value to Haskell's bytes, checks every datum, redeemer and inline datum of cardano-ledger's Alonzo/Babbage/Conway `golden/tx.cbor` against the `Examples.hs` values and every `Data` in `golden/translations.cbor` (about 6,900) for a byte-exact round trip, and replays the recorded `uplc` 1.71.0.0 answers (`golden/data_oracle_1.71.0.0.json`) for 80 decode and 26 encode boundary cases (64/65-byte strings, bignums at ±2^64, constructor tags 6/7/127/128/1400/1401/2^64-1/2^64, tag 102 forms, non-minimal heads, other CBOR types, depth 100,000) and for `memory_usage`, read off `equalsData` CPU budgets. `test_data_oracle.py` (marker `oracle`) asks the live sidecar the same cases; `python -m vibe.cardano.testing.plutus_data_oracle --record PATH` re-records them. The decode cases embed the CBOR as a flat `data` constant, which `uplc` decodes with `deserialiseOrFail`: that path ignores bytes after the value, while the ledger's `decodeFull'` (`decode_data`) rejects them, so module 5.1's flat decoder must use `decode_data_at`.
- **Consumers:** other systems' unit tests use `FakePlutusEvaluator` (`vibe.cardano.testing.fakes.plutus`), which replays recorded per-script verdicts and combines them as `evalPlutusScripts` does. A fake test is never Haskell verification.

## Phase Assignment

**Implementation Phase:** 5. **Rework:** S5 modules 5.0-5.10 (and 5.12 if the timing gate demands it); see the rework plan (docs/development/rework-plan.md).
