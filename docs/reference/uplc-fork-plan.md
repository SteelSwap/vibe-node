# uplc Fork

vibe-node evaluates Plutus scripts with Elder Millenial's fork of the Python
`uplc` package. Under decision B5 of the M7 rework the fork owns the Plutus
evaluation layer and the plutus-ledger-api types: the untyped Plutus Core AST
and flat codec, `Data` and its CBOR codec, the builtins and their semantics
variants, costing, the CEK machine, and the ledger-api tables and entry points.
Each piece is a port of plutus-core and plutus-ledger-api **1.71.0.0**, the
versions cardano-node 11.2.4 links. vibe-node keeps no copy of any of it.

This page replaces the March 2026 fork plan, which is summarised under
[History](#history-the-march-2026-plan). The places where the fork differs
from Haskell are listed in the [uplc gap report](uplc-gap-report.md).

## Where things are

| What | Where |
|---|---|
| Fork repository | [theeldermillenial/uplc](https://github.com/theeldermillenial/uplc), default branch `master`, forked from [OpShin/uplc](https://github.com/OpShin/uplc) |
| How to use it, including how to evaluate as the ledger does | the fork's [README](https://github.com/theeldermillenial/uplc/blob/master/README.md) |
| Licences: the Apache-2.0 plutus files and the MIT grant for code ported from vibe-node | the fork's [NOTICE.md](https://github.com/theeldermillenial/uplc/blob/master/NOTICE.md) |
| Every known difference from plutus 1.71.0.0, and whether a node can reach it | the fork's [`docs/divergences.md`](https://github.com/theeldermillenial/uplc/blob/master/docs/divergences.md), added by [uplc #18](https://github.com/theeldermillenial/uplc/pull/18) |
| How vibe-node imports it | `vibe.cardano.core_types`, the one facade for shared types (see the [Plutus subsystem page](../development/subsystems/plutus.md)) |

## How vibe-node pins it

- **Submodule.** `vendor/uplc` is a git submodule of the fork. The root
  `pyproject.toml` installs it as an editable path source
  (`uplc = { path = "vendor/uplc", editable = true }`), and `vibe-cardano`
  declares `uplc>=1.3.2`. The fork still carries upstream's version number,
  1.3.2.
- **One cbor2.** The fork depends on the cbor2 6.x fork's `6.3.0.post1`
  release (since theeldermillenial/uplc#23, M7.1.4d) and names the same wheel
  index as vibe-node and the pycardano fork.
  uv refuses two different cbor2 sources in one resolution, so a new cbor2
  release bumps all three together.
- **One import path.** vibe code imports uplc types only through
  `vibe.cardano.core_types`. `tests/contracts/test_core_types_facade.py` fails
  if a vibe module imports a facade type from anywhere else or defines a class
  with the same name.
- **Tied to `vendor/plutus`.** The fork's suite reads a frozen copy of the
  plutus 1.71.0.0 sources (`tests/plutus_sources/1.71.0.0`).
  `packages/vibe-cardano/tests/plutus/test_ledger_api_haskell_pin.py` requires
  that copy to be byte-identical to vibe's `vendor/plutus` and re-parses the
  version and parameter-name tables from `vendor/plutus`. A plutus bump
  therefore fails vibe's CI until the fork follows.

| | Commit | Contents |
|---|---|---|
| vibe-node's pin (`vendor/uplc`) | `8c88c5c5` | fork `master`: the merge of uplc #26 (the faster CEK machine, M7.5.12), after the #25 merge (builtin names printed as plutus 1.71's, M7.5.1) and the merge of uplc #24 (pyblst pinned to the theeldermillenial/pyblst fork built against blst 0.3.15, M7.5.5b), after the #23 merge (the cbor2 6.3.0.post1 index bump, M7.1.4d, no code change), so #11 to #24 (#19: the V1/V2 script-context types, 5.9a; #20: the CEK random-term differential, whole-transaction-budget goldens and benchmark, 5.6; #21: hygiene; #22: the V3 script-context types, 5.9b). Wave K moved the pin from `d92c2846`, the #22 head, which 5.9b had pinned before #22 merged, to the #22 merge `c425ecff`; wave S (M7.1.4d) moved it on to the #23 merge (`a87125d1`), M7.5.5b to the #24 merge, M7.5.1 to the #25 merge (`1f4560d5`) and M7.5.12 to the #26 merge |
| Open | none | |

The next fork PR to merge on `master` reaches vibe-node with the next pin
bump (step 3 of [Changing the fork](#changing-the-fork)).

## What the fork delivers

Each row is a vibe-node M7 module whose code lives in the fork. "State" comes
from the module's status file (`docs/status/<module>.toml`): *merged* means
the module has landed, *verified* that its Haskell evidence is complete. The
M7 status table on the [milestones page](../development/milestones.md) is
generated from those files.

| Module | In the fork | Haskell (plutus 1.71.0.0) | Fork PR | In vibe's pin | State |
|---|---|---|---|---|---|
| 5.1 core AST and flat | `uplc.ast`, `uplc.universe`, `uplc.value`, `uplc.flat_decoder`, `uplc.flat_encoder` (ported from vibe #183) | `UntypedPlutusCore.Core.Type`, `UntypedPlutusCore.Core.Instance.Flat`, `PlutusCore.Default.Universe`, `PlutusCore.Flat.*`, `PlutusCore.FlatInstances` | #11, #13 | yes | verified |
| 5.2 Plutus `Data` | `uplc.data_codec` (ported from vibe #182; vibe's copy deleted by 5.2b, #223) | `PlutusCore.Data` (`encodeData`, `decodeData`, `serialiseData`, `memoryUsage`) | #11, #13 | yes | verified |
| 5.3 versions and parameter names | `uplc.ledger_api.{versions,protocol_versions,param_name}` (ported from vibe #181) | `PlutusLedgerApi.Common.{Versions,ProtocolVersions}`, `PlutusLedgerApi.V1..V4.ParamName` | #11, #13 | yes | verified |
| 5.5a builtin semantics variants | variants A-G, cost models A-E, `uplc.ledger_api.machine_parameters` | `BuiltinSemanticsVariant DefaultFun`, `toBuiltinMeaning`, the variant choice of `mkEvaluationContext` | #12 (through #13) | yes | verified |
| 5.4 costing | `uplc.sat_int`, `uplc.cost_stream`, `uplc.ex_memory_usage`, the costing functions in `uplc.cost_model` | `Data.SatInt`, `PlutusCore.Evaluation.Machine.{CostStream,ExMemoryUsage}`, `CostingFun.Core`, `CostModelInterface.applyParams` | #15 | yes (since 5.7b) | merged |
| 5.5b crypto builtins | `uplc.crypto_libs`: libsecp256k1 and pyblst load at import, or the import fails; pyblst is the fork built against blst 0.3.15 | the plutus-core `with-crypto` build that cardano-node uses | #14, #24 | yes (#14 since 5.7b, #24 since M7.5.5b) | merged |
| 5.6 CEK machine | the iterative machine in `uplc.machine`, with typed evaluation errors | `UntypedPlutusCore.Evaluation.Machine.Cek.Internal` | #16, #20 | yes (#16 since 5.7b, #20 since wave K) | merged |
| 5.7 ledger-api evaluation | `uplc.ledger_api.{serialised_script,evaluation_context,eval}` | `PlutusLedgerApi.Common.{SerialisedScript,Eval}`, `V1..V4.EvaluationContext` | #18 | yes (since 5.7b) | verified |

Fork PR #12 also ports builtin batches 6 and 7 and the `Value` and array
constants, which brought the plutus 1.71.0.0 conformance corpus to 1009 of
1009 in the fork's runner. The vibe module for batch 6 (5.5c) is *verified*:
its builtins are in the pin, checked against goldens recorded from plutus
1.71.0.0 `uplc`. Fork PR #17 (Plane VNODE-617) removed the LegacyAiken text dialect,
so the fork reads and prints only plutus-core 1.71.0.0 syntax.

These stay on the vibe-node side, not in the fork: the ledger's `Language`,
`CostModel` and `PlutusBinary` checks (5.8, `ledger/core/plutus/`), the
script context (`TxInfo`, 5.9a and 5.9b) and the ledger's evaluate step
(`Cardano.Ledger.Plutus.Evaluate`, 5.10). The ledger side calls the fork's 5.7
entry points through `vibe.cardano.core_types`: `decode_plutus_runnable`
calls `deserialise_script`, and a `CostModel`'s evaluation context is
`mk_evaluation_context`'s, built when first asked for, as Haskell's lazy
`cmEvaluationContext` is. 5.10's evaluator will call
`evaluate_script_restricting` / `evaluate_script_counting` the same way.

## Changing the fork

1. Open a PR on the fork against `master`. Port from plutus 1.71.0.0 and cite
   the Haskell module and function, as vibe-node does.
2. Record any difference from Haskell in the fork's `docs/divergences.md`, and
   say whether the ledger path can reach it.
3. After it merges, a vibe-node PR moves the `vendor/uplc` gitlink and
   `uv.lock` to the new `master` commit. If that PR conflicts, merge
   `origin/main` into it.
4. Code that moves from vibe-node into the fork needs Elder Millenial's MIT
   grant, recorded in the fork's `NOTICE.md`.

## History: the March 2026 plan

The first version of this page (2026-03-22) planned three fixes to OpShin's
uplc 1.3.2, which `plutus/evaluate.py` and `plutus/context.py` used then:

| March item | What happened |
|---|---|
| Haskell `\DDD` and `\oOOO` string escapes (conformance case `string-04`) | fixed in the fork (uplc #1, and again in #9) |
| An API to inject on-chain cost-model parameters | `uplc.ledger_api.machine_parameters_for(..., ledger_params=...)` at the pin; plutus's `applyParams` semantics with 5.4 (#15) |
| The `string-04` conformance failure | fixed with the escapes; the fork now runs the whole plutus 1.71.0.0 corpus |

The March bridge in vibe-node (`plutus/evaluate.py`, `plutus/cost_model.py`)
was deleted by module 5.8 (#237).
