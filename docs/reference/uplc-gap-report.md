# uplc Gap Report: uplc fork vs Haskell plutus 1.71.0.0

The pass/fail test for vibe-node is agreement with the Haskell node, and for
Plutus that means agreement with plutus-core and plutus-ledger-api 1.71.0.0,
the versions cardano-node 11.2.4 links. A script must get the same verdict and
the same budget from vibe-node as from Haskell.

This page used to be a hand-kept list of uplc bugs (March 2026). Differences
are now recorded where the code that has them lives. This page points there
and closes out the March list.

## Where differences are recorded

| Record | What it holds |
|---|---|
| The fork's [`docs/divergences.md`](https://github.com/theeldermillenial/uplc/blob/master/docs/divergences.md) (added by [uplc #18](https://github.com/theeldermillenial/uplc/pull/18)) | every known behaviour of the fork that differs from plutus 1.71.0.0, with the Haskell reference, the uplc entry point, and whether it can be reached from the ledger path (the entry points that port what a node calls). `tests/test_ledger_path_divergences.py` in the fork pins both sides of the tooling entries. |
| [Plutus gap analysis](../specs/gaps/plutus.md) | spec-versus-Haskell gaps, and the deliberate deviations: a Python evaluator (B5), CPython `int` arithmetic, crypto through Python bindings, the core-types facade |
| `tests/conformance/divergences/plutus.toml` | each vibe-node test that disagrees with Haskell today, run as a strict xfail with the module that fixes it |
| [Fork page](uplc-fork-plan.md) | which modules the fork delivers, and the commit vibe-node pins |

That page says that no entry there changes a verdict or a budget on the
ledger path. The entries that a node can reach concern error
text, logs and rendering cost. They matter because a node sends that text to
clients, in the `PlutusFailure` of a rejected transaction's N2C `ApplyTxErr`.

## Known differences at vibe-node's pin

vibe-node pins `vendor/uplc` at `b683ab15`, the merge of uplc #18 on fork
`master` (module 5.7b). The pin holds every fork module so far: the costing
of 5.4 (#15, finding PLU-3), the crypto loading and checks of 5.5b (#14), the
CEK machine with typed errors of 5.6 (#16, PLU-13), the removal of the
LegacyAiken dialect (#17) and the plutus-ledger-api entry points of 5.7 (#18,
PLU-8). vibe's script path goes through those entry points:
`decode_plutus_runnable` calls `deserialise_script` and the ledger's
`CostModel` builds its evaluation context with `mk_evaluation_context`, both
through `vibe.cardano.core_types`.

`packages/vibe-cardano/tests/plutus/test_ledger_api_eval_haskell.py` checks
that path against plutus-ledger-api 1.71.0.0: the 49 decode cases, the 8163
corpus decodes, the 11 cost-model cases and the 37 evaluations of the
PlutusV1-V3 rows of the fork's oracle golden, and the same cases again on the
live 11.2.4 ledger oracle when its pinned image is built. All of them agree.

What still differs, all of it text or logs rather than verdicts or budgets
(the fork's divergences page has the full list):

- **Flat failure text.** Haskell embeds `show` of flat's `DecodeException`,
  which holds memory addresses, inside `CBORDeserialiseError`; uplc keeps the
  constructor, offset and message. See
  [plutus gaps](../specs/gaps/plutus.md#plutus-flat-failure-text-inside-cbordeserialiseerror-is-not-reproducible).
- **Builtin failure logs in `Verbose` mode.** uplc emits only `trace`
  output. The ledger evaluates in `Quiet` mode, so validation is unaffected.
  See [plutus gaps](../specs/gaps/plutus.md#plutus-builtin-failure-logs-are-not-emitted-in-verbose-mode).
- **A Python exception inside the machine** propagates where Haskell reports
  `PanicMachineError`, and the `PlutusFailure` text must be rendered lazily
  (the two entries after the `Verbose` one in the plutus gaps page).

## The March 2026 list

The first version of this page (2026-03-22, uplc 1.3.2) listed 14 gaps. Where
each one stands now:

| # | March gap | Now |
|---|---|---|
| 1 | V3 flat decoder accepts trailing bytes | Closed. The flat decoder's strict end check is module 5.1 (verified). `deserialise_script` (5.7) runs the ledger's rules: a remainder after the CBOR bytestring is rejected from PlutusV3 on, and allowed for V1 and V2. |
| 2 | On-chain cost-model parameters not wired in | Closed on the parameter side: the ledger's `CostModel` (5.8) carries the on-chain parameters with their 1.71 names, and `uplc.ledger_api.machine_parameters_for(..., ledger_params=...)` applies them. The ledger's `CostModel` builds its evaluation context from them with plutus's `mkEvaluationContext` (5.7, uplc #18). |
| 3 | Duplicate `Data` map keys lost | Closed. Fork #11 replaced uplc's `Data` decoder with `uplc.data_codec`; `PlutusMap` keeps order and duplicate keys (module 5.2, verified). |
| 4 | secp256k1 length checks missing | Closed: all 49 boundary programs get Haskell's answer (module 5.5b), and since #14 uplc runs the checks in Haskell's order with Haskell's messages. See [plutus gaps](../specs/gaps/plutus.md#plutus-crypto-builtins-go-through-python-bindings-python-secp256k1-pyblst-not-cardano-crypto-class-ffi). |
| 5 | BLS12-381 an optional dependency | pyblst stays a uplc fork dependency, not a direct vibe-node one. Since #14, which is in the pin, `import uplc` fails if pyblst or libsecp256k1 is missing. See [plutus gaps](../specs/gaps/plutus.md#plutus-the-uplc-pin-before-14-turned-a-missing-crypto-library-into-a-script-failure). |
| 6 | Builtin availability not enforced per Plutus version | Closed: `deserialise_script` checks builtin availability, constant type sizes and `constr` arity by (language, protocol version), from module 5.3's tables. |
| 7 | Unknown builtins cost nothing | Closed in the fork in March (uplc #7); costing is now 5.4's. |
| 8 | V3 `ScriptPurpose` constructors | Open; the Conway script context is module 5.9b. |
| 9 | Budget exhaustion found by matching a string | Gone with the old bridge (5.8 deleted `plutus/evaluate.py`). Typed evaluation errors are the CEK machine's (#16, module 5.6). |
| 10 | Only 100 of the conformance cases run | Closed. The fork runs the whole plutus 1.71.0.0 corpus (eval, budget, flat and flat_expected tiers). |
| 11 | Bitwise builtins (CIP-0122) not checked against the full corpus | Covered by the full corpus in the fork's runner. |
| 12 | `eval()` defaults to the V3 cost model | Still true of the tooling: `uplc.tools.eval` defaults are not the ledger's machine parameters (an entry in the fork's divergences page). The ledger path takes its parameters from the evaluation context `mk_evaluation_context` builds. |
| 13 | RIPEMD-160 API correctness | Covered by the corpus's `ripemd_160` cases and the semantics-variant goldens recorded from Haskell's `uplc`. |
| 14 | `load_network_config` file-extension bug | Closed in the fork in March (uplc #7). |
