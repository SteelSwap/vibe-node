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
| The fork's `docs/divergences.md` ([uplc #18](https://github.com/theeldermillenial/uplc/pull/18), open; [the page on its branch](https://github.com/theeldermillenial/uplc/blob/m7.5.7-ledger-api-eval/docs/divergences.md)) | every known behaviour of the fork that differs from plutus 1.71.0.0, with the Haskell reference, the uplc entry point, and whether it can be reached from the ledger path (the entry points that port what a node calls). `tests/test_ledger_path_divergences.py` in the fork pins both sides of the tooling entries. |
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
- **The CEK machine (5.6, finding PLU-13).** The iterative machine with typed
  errors is on fork `master` (#16). The corpus itself already agrees at the
  pin: m7.5.6 replaced vibe-node's lenient corpus test with a strict runner,
  `packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py`,
  which runs the plutus 1.71.0.0 corpus as plutus-conformance's `Spec.hs` runs
  Haskell's (variant G, cost model E), and every case passes with no
  divergence entries (PLU-14).
- **Crypto builtins (5.5b).** At the pin the size checks already give
  Haskell's verdict on all 49 boundary programs (variants E and G, with
  libsecp256k1 0.3.2). Failing at import when a library is missing, and the
  checks in Haskell's order with Haskell's messages, are on fork `master`
  (#14).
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
  an accept/reject split. The ledger oracle's `plutus.deserialise_script`
  confirms Haskell's verdict, and the five cases are strict xfails (PLU-6) in
  `plutus.toml` (m7.5.7). The fix is #18's `deserialise_script`, reached
  through 5.10's pin bump.

## The March 2026 list

The first version of this page (2026-03-22, uplc 1.3.2) listed 14 gaps. Where
each one stands now:

| # | March gap | Now |
|---|---|---|
| 1 | V3 flat decoder accepts trailing bytes | Closed. The flat decoder's strict end check is module 5.1 (verified). At the pin, `unflatten` with a ledger language runs the ledger's rules: a remainder after the CBOR bytestring is rejected from PlutusV3 on, and allowed for V1 and V2. |
| 2 | On-chain cost-model parameters not wired in | Closed on the parameter side: the ledger's `CostModel` (5.8) carries the on-chain parameters with their 1.71 names, and `uplc.ledger_api.machine_parameters_for(..., ledger_params=...)` applies them. Building the evaluation context from them is 5.7's (uplc #18, still open). |
| 3 | Duplicate `Data` map keys lost | Closed. Fork #11 replaced uplc's `Data` decoder with `uplc.data_codec`; `PlutusMap` keeps order and duplicate keys (module 5.2, verified). |
| 4 | secp256k1 length checks missing | Closed on verdicts at the pin: uplc checks the ECDSA and Ed25519 sizes and the pysecp256k1 binding the Schnorr ones, and all 49 boundary programs get Haskell's answer (module 5.5b). Haskell's check order and messages are on fork `master` (#14). See [plutus gaps](../specs/gaps/plutus.md#plutus-crypto-builtins-go-through-python-bindings-python-secp256k1-pyblst-not-cardano-crypto-class-ffi). |
| 5 | BLS12-381 an optional dependency | pyblst stays a uplc fork dependency, not a direct vibe-node one. On fork `master` (#14) `import uplc` fails if pyblst or libsecp256k1 is missing; that reaches vibe-node with 5.10's pin bump. See [plutus gaps](../specs/gaps/plutus.md#plutus-the-pinned-uplc-turns-a-missing-crypto-library-into-a-script-failure). |
| 6 | Builtin availability not enforced per Plutus version | Closed at the pin: `unflatten` with a ledger language and protocol version checks builtin availability, constant type sizes and `constr` arity by (language, protocol version), from module 5.3's tables. |
| 7 | Unknown builtins cost nothing | Closed in the fork in March (uplc #7); costing is now 5.4's. |
| 8 | V3 `ScriptPurpose` constructors | Open; the Conway script context is module 5.9b. |
| 9 | Budget exhaustion found by matching a string | Gone with the old bridge (5.8 deleted `plutus/evaluate.py`). Typed evaluation errors are the CEK machine's (#16, module 5.6). |
| 10 | Only 100 of the conformance cases run | Closed. The fork runs the whole plutus 1.71.0.0 corpus (eval, budget, flat and flat_expected tiers). |
| 11 | Bitwise builtins (CIP-0122) not checked against the full corpus | Covered by the full corpus in the fork's runner. |
| 12 | `eval()` defaults to the V3 cost model | Still true of the tooling: `uplc.tools.eval` defaults are not the ledger's machine parameters (an entry in the fork's divergences page). The ledger path takes its parameters from `machine_parameters_for`. |
| 13 | RIPEMD-160 API correctness | Covered by the corpus's `ripemd_160` cases and the semantics-variant goldens recorded from Haskell's `uplc`. |
| 14 | `load_network_config` file-extension bug | Closed in the fork in March (uplc #7). |
