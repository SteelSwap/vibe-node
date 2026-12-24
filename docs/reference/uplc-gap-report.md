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
| The fork's `docs/divergences.md` ([uplc #18](https://github.com/theeldermillenial/uplc/pull/18), draft; [the page on its branch](https://github.com/theeldermillenial/uplc/blob/m7.5.7-ledger-api-eval/docs/divergences.md)) | every known behaviour of the fork that differs from plutus 1.71.0.0, with the Haskell reference, the uplc entry point, and whether it can be reached from the ledger path (the entry points that port what a node calls). `tests/test_ledger_path_divergences.py` in the fork pins both sides of the tooling entries. |
| [Plutus gap analysis](../specs/gaps/plutus.md) | spec-versus-Haskell gaps, and the deliberate deviations: a Python evaluator (B5), CPython `int` arithmetic, crypto through Python bindings, the core-types facade |
| `tests/conformance/divergences/plutus.toml` | each vibe-node test that disagrees with Haskell today, run as a strict xfail with the module that fixes it |
| [Fork page](uplc-fork-plan.md) | which modules the fork delivers, and the commit vibe-node pins |

The page on #18's branch says that no entry there changes a verdict or a
budget on the ledger path. The entries that a node can reach concern error
text, logs and rendering cost. They matter because a node sends that text to
clients, in the `PlutusFailure` of a rejected transaction's N2C `ApplyTxErr`.

## Known differences at vibe-node's pin

vibe-node pins `vendor/uplc` at `f334fd9`. Fork `master` is ahead of it, so
some fixes have not reached vibe-node yet. They arrive with module 5.10's pin
bump:

- **Costing (5.4, finding PLU-3).** The plutus 1.71 costing (`SatInt`, the
  `ExMemoryUsage` size streams, `CostStream`, cost models A-E) is on fork
  `master` (#15), not at the pin.
- **The CEK machine (5.6, findings PLU-13 and PLU-14).** The iterative machine
  with typed errors is on fork `master` (#16). vibe-node's corpus test,
  `tests/conformance/test_uplc_conformance.py`, runs uplc's tooling
  defaults, and its disagreements are the PLU-14 entries in `plutus.toml`,
  owned by m7.5.6, which replaces that test.
- **Crypto builtins (5.5b).** Failing at import when a library is missing, and
  Haskell's size checks before the C calls, are on fork `master` (#14).
- **An indefinite-length outer bytestring in a script.** At the pin,
  `uplc.tools.unflatten(script, ledger_language=..., protocol_version=...)`,
  which vibe's `decode_plutus_runnable` and `is_valid_plutus` call through
  `vibe.cardano.core_types`, reads the outer CBOR with indefinite lengths
  allowed (`uplc/tools.py:68`, `_unwrap_script_bytes`). It accepts a script
  whose outer bytestring is indefinite (`5f ... ff`); checked 2026-12-24 with
  a one-constant PlutusV3 program at protocol version 10. Haskell's
  `deserialiseScript` takes one definite-length bytestring and rejects it
  with `CBORDeserialiseError` (`dfOffset = 0`, `ExpectedBytes`), as the
  fork's divergences page records against plutus-ledger-api 1.71.0.0. No
  node path calls `is_valid_plutus` yet. Once the UTXOW checks
  (`MalformedScriptWitnesses`, `MalformedReferenceScripts`) use it, this is
  an accept/reject split. The fix is #18's `deserialise_script`, reached
  through 5.10's pin bump.

## The March 2026 list

The first version of this page (2026-03-22, uplc 1.3.2) listed 14 gaps. Where
each one stands now:

| # | March gap | Now |
|---|---|---|
| 1 | V3 flat decoder accepts trailing bytes | Closed. The flat decoder's strict end check is module 5.1 (verified). At the pin, `unflatten` with a ledger language runs the ledger's rules: a remainder after the CBOR bytestring is rejected from PlutusV3 on, and allowed for V1 and V2. |
| 2 | On-chain cost-model parameters not wired in | Closed on the parameter side: the ledger's `CostModel` (5.8) carries the on-chain parameters with their 1.71 names, and `uplc.ledger_api.machine_parameters_for(..., ledger_params=...)` applies them. Building the evaluation context from them is 5.7's (uplc #18, still a draft). |
| 3 | Duplicate `Data` map keys lost | Closed. Fork #11 replaced uplc's `Data` decoder with `uplc.data_codec`; `PlutusMap` keeps order and duplicate keys (module 5.2, verified). |
| 4 | secp256k1 length checks missing | On fork `master` (#14, module 5.5b), not at the pin. |
| 5 | BLS12-381 an optional dependency | On fork `master` (#14): the import fails if pyblst is missing. |
| 6 | Builtin availability not enforced per Plutus version | Closed at the pin: `unflatten` with a ledger language and protocol version checks builtin availability, constant type sizes and `constr` arity by (language, protocol version), from module 5.3's tables. |
| 7 | Unknown builtins cost nothing | Closed in the fork in March (uplc #7); costing is now 5.4's. |
| 8 | V3 `ScriptPurpose` constructors | Open; the Conway script context is module 5.9b. |
| 9 | Budget exhaustion found by matching a string | Gone with the old bridge (5.8 deleted `plutus/evaluate.py`). Typed evaluation errors are the CEK machine's (#16, module 5.6). |
| 10 | Only 100 of the conformance cases run | Closed. The fork runs the whole plutus 1.71.0.0 corpus (eval, budget, flat and flat_expected tiers). |
| 11 | Bitwise builtins (CIP-0122) not checked against the full corpus | Covered by the full corpus in the fork's runner. |
| 12 | `eval()` defaults to the V3 cost model | Still true of the tooling: `uplc.tools.eval` defaults are not the ledger's machine parameters (an entry in the fork's divergences page). The ledger path takes its parameters from `machine_parameters_for`. |
| 13 | RIPEMD-160 API correctness | Covered by the corpus's `ripemd_160` cases and the semantics-variant goldens recorded from Haskell's `uplc`. |
| 14 | `load_network_config` file-extension bug | Closed in the fork in March (uplc #7). |
