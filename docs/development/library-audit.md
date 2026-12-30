# Python Library Audit

This document evaluates Python library candidates for each vibe-node subsystem. Every dependency is a trade-off: less code to write vs. more attack surface to maintain. We apply a consistent decision framework and score each candidate against six criteria.

## Decision Framework

Each library receives one of four verdicts:

| Verdict | Meaning | When to Apply |
|---------|---------|---------------|
| **USE** | Adopt as a dependency; contribute upstream for gaps | Well-maintained, covers majority of needs, compatible license |
| **FORK** | Fork and maintain ourselves | Good code but poorly maintained or abandoned; we need control |
| **REUSE** | Extract specific code with attribution (license permitting) | Small, well-isolated pieces worth lifting; rest of library not useful |
| **BUILD** | Implement from spec | Nothing suitable exists, or existing options introduce unacceptable coupling |

### Evaluation Criteria

Every candidate is scored on six dimensions (1–5 scale):

| Criterion | What We Measure |
|-----------|----------------|
| **Maintenance** | Release cadence, last release date, open issue triage, CI health |
| **License** | Compatibility with AGPL-3.0 (our license); contribution strategy |
| **Python 3.14** | Wheels or confirmed support for Python 3.14 (our target runtime) |
| **Performance** | Adequate for node-level throughput (not just wallet-level) |
| **Coupling** | Can we use the pieces we need without pulling in the whole library? |
| **Bus Factor** | Number of active maintainers; community breadth |

---

## Summary Table

| Subsystem | Verdict | Library/Approach | Rationale |
|-----------|---------|-----------------|-----------|
| **Serialization & Ledger Types** | USE | pycardano (uses cbor2 internally) | Cardano CBOR serialization, transaction types, address handling — all eras |
| **Crypto (Ed25519, VRF)** | BUILD | `_sodium`: pybind11 over the libsodium commit cardano-node pins (`vendor/libsodium-iog`) | The node's verdicts are libsodium's; any other Ed25519 library can disagree at the edges |
| **Crypto (hashing)** | USE | `hashlib` (stdlib) | Blake2b-224/256 |
| **Crypto (KES)** | BUILD | Sum6KES port of cardano-base over `_sodium` Ed25519 | Key-evolving signatures; byte layout and seed expansion must match cardano-base |
| **Networking** | USE | asyncio (stdlib) | Zero-dependency; sufficient for multiplexed TCP; broader ecosystem support |
| **Plutus** | USE (Elder's fork) | uplc, Elder Millenial's fork (`vendor/uplc`, decision B5) | plutus 1.71 structure and semantics; verified against Haskell only (the 1.71 conformance corpus, the ledger-API goldens, the 11.2.4 node's `applyTx`) |
| **Storage** | USE | PyArrow + DuckDB + SQLite (stdlib) | Arrow tables + dict for hot state; DuckDB for analytics; SQLite for metadata |

---

## Detailed Evaluations

### 1. Serialization, Ledger Types & Cryptography — pycardano

pycardano is the most mature Python library for the Cardano ecosystem. It provides CBOR serialization (via cbor2), Ed25519 cryptography (via PyNaCl), transaction types for all eras, and address handling. Rather than building our own layers on top of the same underlying libraries, **we use pycardano directly** and contribute back improvements as we find gaps.

#### pycardano

| Criterion | Score | Notes |
|-----------|-------|-------|
| Maintenance | 4 | v0.19.2 (Mar 2026); active development; Conway/Chang support added |
| License | 4 | MIT — compatible with AGPL-3.0; contribution flows are one-way (we can use MIT in AGPL) |
| Python 3.14 | 3 | No explicit 3.14 wheels published; likely works but untested |
| Performance | 3 | Designed for wallet-level throughput, but adequate for our initial sync targets |
| Coupling | 3 | Types are separable from the transaction builder; we use the type/serialization/crypto layers only |
| Bus Factor | 3 | ~27 contributors; Jerry (cffls) is the primary maintainer; Catalyst-funded |

**Verdict: USE.** pycardano provides the Cardano-specific serialization, type definitions, and Ed25519 crypto we need. Using it directly avoids reimplementing cbor2 wrappers, CBOR tag handling, address encoding, and Ed25519 signing that pycardano already does correctly and has been tested against mainnet.

#### What pycardano gives us

| Capability | pycardano Module | What We Avoid Building |
|-----------|-----------------|----------------------|
| **CBOR serialization** | `serialization.py` (uses cbor2) | CDDL tag handling, canonical encoding, `CBORSerializable` base class |
| **Transaction types** | `transaction.py` | `Transaction`, `TransactionBody`, `TransactionOutput`, `Value`, multi-asset maps |
| **Address handling** | `address.py` | Bech32 encoding, network discrimination, stake address derivation |
| **Hash types** | `hash.py` | `TransactionHash`, `ScriptHash`, `DatumHash`, `BlockHash` |
| **Native scripts** | `nativescript.py` | Timelock, multi-sig, and other native script types |
| **Plutus types** | `plutus.py` | `PlutusData`, `PlutusV1Script`, `PlutusV2Script`, `PlutusV3Script` |
| **Ed25519 signing** | `crypto.py` (uses PyNaCl) | Key generation, signing, verification |

#### What we build on top of pycardano

pycardano was designed for wallet use (construct and submit transactions). A node needs additional structures that pycardano doesn't cover:

| Component | Why pycardano Doesn't Cover It | Our Approach |
|-----------|-------------------------------|-------------|
| **Block headers** | Wallets don't parse block headers | Build in `vibe.cardano.consensus` using pycardano's CBOR primitives |
| **Protocol state** | Epoch boundaries, stake snapshots, protocol parameters | Build in `vibe.cardano.ledger` |
| **Per-era block types** | pycardano uses one `Transaction` class for all eras | Extend with era-specific block wrappers |
| **Streaming deserialization** | pycardano materializes full objects | Build lazy/streaming decoder for sync performance if profiling shows need |
| **VRF crypto** | Cardano's ECVRF not implemented in any Python library | `_sodium` extension over the pinned libsodium (see below) |
| **KES key evolution** | Sum-composition over Ed25519; consensus-only | Port of cardano-base `SumKES` over `_sodium` Ed25519 |
| **UPLC evaluation** | Script evaluation with cost accounting | Build from Plutus Core spec (see Plutus section) |

#### Contributing back to pycardano

We will **contribute upstream** whenever we find and fix issues. Specifically:

- **CBOR round-trip fidelity** — if we find cases where pycardano doesn't round-trip canonical CBOR correctly for node-level use, we fix it upstream
- **Python 3.14 support** — if we hit compatibility issues, we contribute fixes
- **Conway-era gaps** — if governance structures or new certificate types are missing, we add them
- **Performance improvements** — if profiling reveals hot spots in pycardano's serialization path, we optimize upstream rather than forking
- **cbor2 pure Python mode** — pycardano already uses `cbor2pure` to avoid C extension bugs with Cardano's CBOR; any fixes go upstream to both projects

This follows our project principle: **contribute upstream, don't fork**.

#### Era Coverage

| Era | pycardano Coverage | Node Gaps |
|-----|-------------------|-----------|
| Byron | Minimal (bootstrap addresses) | Byron block headers, epoch boundary blocks |
| Shelley | Good | Block headers, protocol state transitions |
| Allegra–Mary | Good | Timelock scripts, multi-asset mint/burn rules |
| Alonzo | Good | Phase-2 validation context, cost model application |
| Babbage | Good | Reference inputs, inline datums at block level |
| Conway | Partial (maturing) | DRep voting, governance actions, treasury withdrawals |

#### Serialization Considerations

pycardano uses cbor2 internally. Key points for node use:

- **cbor2 pure Python mode** — pycardano uses `cbor2pure` (a pure Python fork) to avoid C extension deserialization bugs with Cardano's CBOR. This is already handled.
- **Canonical encoding** — pycardano supports `canonical=True` via cbor2; we must verify round-trip fidelity against real mainnet blocks and fix upstream if needed
- **Tag handling** — Cardano-specific tags (tag 24 for embedded CBOR, tag 258 for sets) are handled by pycardano's `CBORSerializable`

### 2. Cryptography — libsodium, through PyNaCl and one small extension

The Haskell node does all of its signature and VRF work through libsodium, so
every verdict it gives (accept or reject a signature, a VRF proof) is
libsodium's. Ed25519 libraries disagree at the edges (non-canonical `S`,
small-order or non-canonical points, mixed-order keys), so vibe-node must give
libsodium's verdict on every one of them. `cryptography` uses OpenSSL, whose
Ed25519 accepts keys libsodium rejects, so it is not used anywhere.

#### Ed25519 (DSIGN, KES leaves): PyNaCl

**Verdict: USE (tech decision B4).** cardano-node 11.2.4 pins IOG's libsodium
fork at `dbb48cce` (reports 1.0.18); PyNaCl 1.6.2 bundles upstream libsodium
1.0.20-stable. The Ed25519 code of the two is the same: `open.c` differs only by
a memory fence, `sign.c` only in the non-deterministic-signing branch neither
build compiles, and the functions that decide a verdict
(`ge25519_frombytes_negate_vartime`, `ge25519_is_canonical`,
`ge25519_has_small_order`, `sc25519_is_canonical`,
`ge25519_double_scalarmult_vartime`) are byte-identical. That reading is backed
by a differential test, `tests/crypto/test_ed25519_differential.py`: all 198
fixed-size Wycheproof `ed25519_test.json` vectors, the 12 ed25519-speccheck
cases, 2,888 crafted edge cases (every small-order and non-canonical encoding
as `A` and `R`, `S + kL`, mixed-order `A` and `R` for each torsion point,
messages up to 1 MiB) and 100,000 seeded mutations. Its golden verdicts come
from the pinned IOG build (`scripts/ed25519-golden.sh`); PyNaCl disagrees on
none, and its key derivation and signatures are byte-identical. `pynacl` is
pinned exactly (`==1.6.2`) and is bumped only together with that test.
`vibe.cardano.crypto.dsign` is the only module that imports it (enforced by
`tests/binary/test_forbidden_imports.py`).

#### Praos VRF: `_sodium` (BUILD)

**Verdict: BUILD.** The `crypto_vrf_ietfdraft03_*` VRF exists only in IOG's
libsodium fork, so no packaged library has it. A small pybind11 extension
(`vibe.cardano.crypto._sodium`) over `vendor/libsodium-iog`, pinned to the
commit cardano-node 11.2.4 uses, exposes exactly the VRF functions cardano-base
binds: `crypto_vrf_ietfdraft03_{keypair_from_seed,prove,verify,proof_to_hash}`.
`uv sync` builds it through scikit-build-core, and it is mandatory: there is no
pure-Python fallback. It is checked against the `vrf_ver03_*` vectors and the
VRF proofs in 100 real preview headers (see
[Crypto](../node-reference/cardano/crypto/index.md)).

#### KES (Key-Evolving Signatures)

**Verdict: BUILD.** KES is a consensus-only primitive (wallets never evolve
operational keys). `vibe.cardano.crypto.kes` ports cardano-base's `SumKES` and
`SingleKES`, with the same sign-key layout, seed expansion (BLAKE2b-256 from
`hashlib`) and update rule, and signs and verifies its leaves through `dsign`.
It is tested against cardano-cli keys and real preview header signatures.

#### `cryptography`

Not a dependency of `vibe-cardano` any more. The forge loop's legacy cold-key
signing now calls `dsign.ed25519_sign`.

---

### 3. Networking

The Cardano node uses a custom TCP multiplexer carrying typed miniprotocols (chain-sync, block-fetch, tx-submission, keep-alive, etc.). This is a long-lived connection model with backpressure.

#### asyncio (stdlib)

| Criterion | Score | Notes |
|-----------|-------|-------|
| Maintenance | 5 | Part of CPython; maintained by core team |
| License | 5 | PSF — compatible with everything |
| Python 3.14 | 5 | It *is* Python 3.14 |
| Performance | 4 | Adequate for multiplexed TCP; Cardano protocol is not high-frequency |
| Coupling | 5 | Zero dependencies |
| Bus Factor | 5 | CPython core team |

#### trio

| Criterion | Score | Notes |
|-----------|-------|-------|
| Maintenance | 4 | v0.32.0; active development; 7k+ GitHub stars |
| License | 5 | MIT/Apache-2.0 — compatible with AGPL-3.0 |
| Python 3.14 | 4 | Likely works but no explicit 3.14 wheels verified |
| Performance | 4 | Structured concurrency model is cleaner; slightly better under load |
| Coupling | 3 | Trio's nursery model infects the entire call stack; harder to integrate with asyncio-based libraries |
| Bus Factor | 3 | Nathaniel Smith is the primary driver; smaller contributor pool than asyncio |

**Verdict: USE asyncio.** The decision is pragmatic:

- **Zero dependency cost** — asyncio is stdlib
- **Ecosystem compatibility** — most Python async libraries (httpx, websockets, etc.) target asyncio first
- **Sufficient for our workload** — Cardano's multiplexer carries a handful of miniprotocol streams per peer; this isn't a 100k-connection web server
- **Structured concurrency via TaskGroup** — Python 3.11+ added `asyncio.TaskGroup`, providing trio-style structured concurrency without the ecosystem lock-in

trio's structured concurrency model is genuinely better designed, but the ecosystem switching cost is not justified for our use case.

---

### 4. Ledger Types

pycardano's ledger type coverage is evaluated in **Section 1** above (Serialization, Ledger Types & Cryptography). Summary: **USE pycardano** for transaction types, address handling, hash types, native scripts, and Plutus data types. Build node-specific structures (block headers, protocol state, epoch boundaries) on top.

---

### 5. Plutus

A Cardano node must evaluate Plutus Core scripts (UPLC) with exact cost accounting to determine transaction validity. This is one of the hardest subsystems — the evaluator must match the Haskell node's behavior bit-for-bit on cost model outputs.

#### uplc (Elder Millenial's fork)

The evaluator is the uplc package as forked by Elder Millenial (`vendor/uplc`, `https://github.com/theeldermillenial/uplc`, MIT, `LICENSE.txt`). The fork began as OpShin's uplc and has been reworked module by module into a port of plutus 1.71.0.0, the version cardano-node 11.2.4 links: `PlutusCore.Data`, the flat codec, the CEK machine with typed errors, the builtins with their semantics variants A-G, costing, and plutus-ledger-api's `deserialiseScript`, `mkEvaluationContext` and `evaluateScriptRestricting`/`Counting` with the V1-V3 script-context types. Elder holds the copyright of the vibe-node code moved into it and has granted it under the fork's MIT licence.

| Criterion | Score | Notes |
|-----------|-------|-------|
| Maintenance | 5 | maintained in step with vibe-node; pinned by commit (8c88c5c5, fork master at the uplc#26 merge, the faster CEK machine, on top of the uplc#25 merge, builtin names as plutus 1.71 prints them, and the uplc#24 merge, the pyblst fork built against blst 0.3.15, on top of the uplc#23 merge, the cbor2 6.3.0.post1 index bump) |
| License | 5 | MIT, compatible with AGPL-3.0; copied plutus sources listed in `NOTICE.md` (Apache-2.0) |
| Python 3.14 | 5 | tested on 3.14 with vibe-node |
| Performance | 3 | pure-Python iterative CEK; the Plutus share of the worst case fits the 250 ms gate on a workstation (devnet run pending); native CEK planned (B6) |
| Coupling | 4 | reached only through `vibe.cardano.core_types`; the ledger path is guarded (`tests/plutus/test_ledger_path_guard.py`) |
| Provenance | 5 | ported from plutus 1.71 only; the legacy text dialect was removed (uplc#17); every known difference from Haskell is in `docs/divergences.md` with its ledger-path reachability (review finding PLU-15, closed by M7.5.10) |

**Verdict: USE, as Elder's fork** (decision B5, 2026-12-22). The plan to replace it by an in-repo plutus port (rework plan, PLU-15) was withdrawn by B5: the port lives in the fork, and vibe-node keeps no evaluator of its own.

#### What the fork gives us, and how it is checked

| Capability | Haskell (plutus 1.71.0.0) | Checked against |
|-----------|---------------|---------|
| CEK machine and builtins (batches 1-6) | `UntypedPlutusCore.Evaluation.Machine.Cek`, `PlutusCore.Default.Builtins` | the 1.71 conformance corpus: 4,739 tests, none skipped (`tests/plutus/conformance/test_conformance_1_71.py`) |
| Costing and semantics variants | `PlutusCore.Evaluation.Machine.ExBudgetingDefaults`, `MachineParameters` | the corpus budgets; negative on-chain parameters through the 11.2.4 ledger oracle (`tests/plutus/ledger/test_evaluate.py`) |
| `deserialiseScript`, `mkEvaluationContext`, `evaluateScript*` | `PlutusLedgerApi.Common.*` | the fork's `ledger_api_1.71.0.0.golden.json` and the live oracle (`tests/plutus/test_ledger_api_eval_haskell.py`) |
| V1-V3 script-context types | `PlutusLedgerApi.V1/V2/V3` | cardano-ledger's `translations.cbor` goldens through the oracle (`tests/plutus/ledger/test_txinfo_*.py`) |
| The whole phase 2 of a transaction | cardano-ledger's UTXOS over all of the above | 43 transactions through the 11.2.4 node's `applyTx` (`tests/plutus/ledger/test_phase2_haskell.py`) |

#### Consensus-critical issues (status at M7.5.10)

!!! success "Issue #35: PlutusMap Duplicate Keys (resolved by the port)"
    The Haskell node preserves duplicate keys in CBOR-encoded PlutusData maps. The original `uplc` package deduplicated them because `cbor2` drops duplicates during decoding (OpShin/uplc#35), so a script that looks at duplicate keys would see different data than the Haskell node.

    **Status:** resolved by porting `PlutusCore.Data` (module m7.5.2), which decodes maps as association lists, keeping every key in order, checked against plutus 1.71.0.0's `uplc` on duplicate and unsorted keys (`packages/vibe-cardano/tests/plutus/data/`). It lives in the fork (`uplc.data_codec`) and vibe imports it through `vibe.cardano.core_types`. Module 5.10 deleted the property test in `tests/property/test_cbor_roundtrip.py` that only documented cbor2's last-writer-wins behaviour for this issue.

| Issue | Severity | Status |
|-------|----------|------|
| Cost model verified against a non-Haskell evaluator | High | resolved: every budget check is against Haskell (the 1.71 corpus, the ledger oracle) |
| `SerialiseData` CBOR fidelity | High | resolved by the `PlutusCore.Data` port (m7.5.2); the 64/65-byte boundary also through `applyTx` (5.10) |
| Integer division edge cases | Medium | covered by the 1.71 conformance corpus |
| Per-era base cost model | Medium | resolved: the cost model and semantics come from the variant the (language, protocol version) selects, with the on-chain parameters applied (`mkEvaluationContext`) |
| `ConsByteString` out of range | Low | resolved: modulo 256 in variants A, B, D, F, a failure in C, E, G; PlutusV2 at PV 10 and 11 and PlutusV3 at PV 11 agree with `applyTx` (5.10) |
| Ed25519 length checks were `assert` statements (CRYPTO-17) | Low | resolved in the fork (uplc#12, #14, #16); held under `python -O` (`tests/plutus/ledger/test_evaluate.py`) |

#### Plutus crypto bindings

The signature-verification and BLS12-381 builtins are computed in C, as in
Haskell, where plutus-core's `PlutusCore.Crypto.{Ed25519,Secp256k1,BLS12_381.*}`
call cardano-crypto-class's FFI. The bindings are **dependencies of the uplc
fork, not of vibe-node**: vibe-node gets them by depending on uplc, and none of
them is a direct vibe-node dependency.

| Binding | C library | cardano-node 11.2.4 links | Pin (decision B7) |
|---|---|---|---|
| python-secp256k1-cardano (`pysecp256k1`, ctypes) | system libsecp256k1 | libsecp256k1 0.3.2 (`acf5c55a`, iohk-nix) | fork master's `install_secp256k1.sh` builds 0.3.2 with the iohk-nix flags (theeldermillenial/uplc#14) |
| pyblst | blst compiled into the extension | blst 0.3.15 (`supranational/blst` `v0.3.15`, `6d960cd0`, portable, iohk-nix `overlays/crypto/libblst.nix`) | `pyblst==0.3.15+blst.0.3.15` from the theeldermillenial/pyblst fork at `517c595c` (fork PR #1: blst pinned to `6d960cd0` with the `portable` feature, and `BlstP{1,2}Element.deserialize` bound), pinned by theeldermillenial/uplc#24 (M7.5.5b, VNODE-467). PyPI's pyblst 0.3.15 compiles in blst 0.3.16, and the local version label refuses it. The fork has no wheels: it builds from source with a Rust toolchain |
| PyNaCl | libsodium bundled in the wheel | IOG libsodium `dbb48cce` | PyNaCl 1.6.2 (decision B4): the builtin gives the IOG libsodium's verdict on all 103,110 cases of M7.1.2's corpus (`tests/plutus/test_ed25519_builtin_haskell_corpus.py`) |

- **Size checks before the C call.** The fork checks every argument size
  before it calls the library, in Haskell's order and with Haskell's messages:
  ECDSA keys of 33 bytes (a 65-byte uncompressed key is rejected), 64-byte
  signatures and 32-byte messages (`PlutusCore/Crypto/Secp256k1.hs:44-106`,
  sizes from cardano-crypto-class `SECP256K1/Constants.hsc`); Schnorr 32-byte
  x-only keys and 64-byte signatures; Ed25519 32-byte keys and 64-byte
  signatures (`PlutusCore/Crypto/Ed25519.hs`); BLS12-381 uncompress inputs of
  exactly 48 or 96 bytes (`blsUncompress`, cardano-crypto-class
  `BLS12_381/Internal.hs:949-963`) and a hash-to-group DST of at most 255
  bytes (`PlutusCore/Crypto/BLS12_381/G1.hs:177-179` and its G2 twin). These checks came with fork #14, which the `vendor/uplc` pin includes; the secp256k1 and Ed25519
  boundaries are checked against goldens from the Haskell plutus 1.71.0.0
  `uplc` under semantics variants E and G, and the BLS12-381 ones by the
  plutus-conformance corpus.
- **Fail fast at import.** Haskell links these libraries, so a node never runs
  without them. The fork mirrors that since #14: `import uplc` raises
  `CryptoLibraryError` when libsecp256k1 or pyblst is missing or too old.
  vibe-node has it since module 5.7b moved the pin to the #18 merge
  (b683ab15); the earlier pin turned a missing library into a script failure
  ([plutus gaps](../specs/gaps/plutus.md#plutus-the-uplc-pin-before-14-turned-a-missing-crypto-library-into-a-script-failure)).
- **Locating libsecp256k1.** `PYSECP_SO`, or else the default loader search.
  vibe-node's test setup no longer guesses install paths
  ([testing guide](../reference/testing.md#crypto-libraries-for-the-plutus-builtins)).

#### Performance Acceleration Plan

Pure Python CEK machine will be **10-100x slower than Haskell** for compute-heavy scripts. For a syncing node processing thousands of scripts per block, this is a likely bottleneck. Our acceleration roadmap:

| Phase | Approach | Expected Speedup | Effort |
|-------|----------|------------------|--------|
| **1. Profile first** | Identify actual bottlenecks during sync | Baseline | Low |
| **2. Cython** | Compile CEK step loop + builtin dispatch | 5-20x | Low — drop-in, same code |
| **3. Rust/PyO3** | Rewrite CEK inner loop if Cython isn't enough | 50-100x | High |

**Phase 1 is mandatory before any optimization.** We don't know yet whether UPLC evaluation is actually the bottleneck vs. CBOR deserialization, storage I/O, or network latency. Profile against real mainnet blocks first.

#### pyaiken: not used

The audit once proposed pyaiken as a second evaluator to compare against. It is not a dependency and is not used: the project's verification sources are the Haskell node, its libraries and the specs only, so every Plutus check compares with plutus 1.71 or the 11.2.4 node. A faster evaluator, if needed, is decision B6's native CEK (Backlog).

---

### 6. Storage

The Haskell node uses three storage layers: ImmutableDB (append-only chain history), VolatileDB (recent forks), and LedgerDB (ledger state snapshots). We need to choose backends that can handle:

- **ImmutableDB**: Sequential writes, random reads by slot/hash, ~100GB+ for mainnet
- **VolatileDB**: Small working set, frequent updates, fork tracking
- **LedgerDB**: Large key-value state (UTxO set: ~15M entries), snapshotting

#### PyArrow (Selected — Hot State)

| Criterion | Score | Notes |
|-----------|-------|-------|
| Maintenance | 5 | v23.0.1 (Feb 2026); very active; Apache Foundation backing |
| License | 5 | Apache-2.0 — compatible with AGPL-3.0 |
| Python 3.14 | 5 | Published wheels for 3.14 |
| Performance | 5 | Columnar tables + Python dict index: 0.23 μs lookups, 0.37 ms/block apply at 1M UTxOs |
| Coupling | 4 | ~20 MB dependency; rich API but we use a focused subset (Table, IPC, compute) |
| Bus Factor | 5 | Apache Arrow project; broad industry adoption |

**Why Arrow + Python dict for hot state:**

- **Fastest point lookups** — Python dict gives O(1) lookups at 0.23 μs, 9x faster than LMDB
- **86x faster block apply** — batch mutations via dict + columnar storage outperform LMDB's B+ tree by a wide margin
- **DuckDB analytics for free** — DuckDB can query Arrow tables with zero-copy, enabling SQL-based stake distribution computation, address queries, and debugging without any separate data pipeline
- **Arrow IPC for persistence** — LZ4-compressed IPC files are 1.8x smaller than LMDB on disk and support memory-mapped zero-copy reload
- **No single-writer bottleneck** — unlike LMDB, shardable for future Leios concurrency

**Limitations:**

- Python dict uses ~100 bytes/entry (~1.4 GiB at 15M UTxOs) — if memory is tight, a NumPy hash table (22 B/entry) can substitute with a 7x lookup speed trade-off
- No built-in transactional crash safety — crash recovery follows the Haskell node: ledger snapshots plus block replay, with full ChainDB validation after an unclean shutdown ([Data Architecture — Crash Recovery](data-architecture.md#crash-recovery))

#### LMDB (py-lmdb) — Evaluated, Not Selected

| Criterion | Score | Notes |
|-----------|-------|-------|
| Maintenance | 4 | v1.7.3 (Jul 2025); healthy release cadence |
| License | 5 | OpenLDAP Public License — permissive |
| Python 3.14 | 3 | Supports 3.9+; no explicit 3.14 verification |
| Performance | 3 | 2.12 μs lookups, 31.85 ms/block apply at 1M UTxOs — 9x and 86x slower than Arrow+Dict |
| Coupling | 5 | Minimal API |
| Bus Factor | 3 | Single primary maintainer |

**Verdict: NOT SELECTED.** Benchmarks at 1M UTxOs showed Arrow+Dict outperforms LMDB on every metric except baseline RSS. LMDB's single-writer limitation is also a concern for Leios concurrency. The Haskell team is already developing an LSM-tree backend to replace LMDB — following their current choice doesn't future-proof us.

#### SQLite (stdlib)

| Criterion | Score | Notes |
|-----------|-------|-------|
| Maintenance | 5 | Part of CPython; SQLite itself is one of the most-tested C libraries in existence |
| License | 5 | Public domain — compatible with everything |
| Python 3.14 | 5 | It *is* Python 3.14 |
| Performance | 3 | Good for structured queries; not optimal for high-throughput key-value workloads |
| Coupling | 5 | Zero dependencies |
| Bus Factor | 5 | CPython core team + SQLite consortium |

**Why SQLite for metadata:**

- **Schema flexibility** — chain metadata (block index, slot-to-hash mapping, epoch boundaries) benefits from SQL queries
- **WAL mode** — concurrent readers with a single writer; good enough for metadata access patterns
- **Zero deployment cost** — no additional dependency to install or configure

#### DuckDB + PyArrow

| Criterion | Score | Notes |
|-----------|-------|-------|
| Maintenance | 5 | v1.5.0 (Mar 2026); very active; well-funded (DuckDB Labs) |
| License | 5 | MIT — compatible with AGPL-3.0 |
| Python 3.14 | 5 | Published wheels for 3.14 |
| Performance | 5 | Vectorized columnar execution; fastest analytical engine in Python |
| Coupling | 3 | Heavy dependency (~100MB); analytical-oriented, not transactional |
| Bus Factor | 5 | DuckDB Labs team; CWI Amsterdam backing |

**Verdict: SELECTED for analytics layer.** DuckDB is wrong for the OLTP hot path (point lookups, block mutations) but perfect as an **analytics layer over our Arrow tables**:

- **Zero-copy query over Arrow** — DuckDB reads Arrow tables directly without data movement
- **Stake distribution** — `GROUP BY` over 15M UTxOs at epoch boundaries, vectorized
- **Address balance queries** — SQL over the live UTxO set for node-to-client queries
- **Debugging and monitoring** — full SQL over live node state

DuckDB is never on the block validation hot path. It's an on-demand analytics engine that gets our Arrow tables for free.

#### RocksDB (python-rocksdb)

| Criterion | Score | Notes |
|-----------|-------|-------|
| Maintenance | 1 | Last significant update years ago; multiple abandoned forks on GitHub |
| License | 4 | Apache-2.0 / GPL-2.0 (RocksDB itself) — compatible |
| Python 3.14 | 1 | No evidence of 3.14 support; stale C++ bindings |
| Performance | 5 | RocksDB itself is excellent (used by Cardano's Haskell node via C FFI) |
| Coupling | 3 | Key-value API is clean, but C++ build dependency is heavy |
| Bus Factor | 1 | Python bindings are effectively unmaintained |

**Verdict: NOT SELECTED.** The Python bindings are abandoned. Arrow+Dict provides superior performance without C++ build dependency headaches.

#### Storage Architecture Decision

| Storage Layer | Backend | Rationale |
|---------------|---------|-----------|
| **ImmutableDB** | Chunked flat files | Append-only CBOR blocks; slot-indexed; same pattern as Haskell |
| **VolatileDB** | Arrow table + Python dict | Hash-indexed recent blocks; fast fork tracking |
| **LedgerDB** | Arrow table + Python dict | 15M+ UTxO entries; 0.23 μs lookups; 86x faster block apply than LMDB |
| **Ledger snapshots** | Arrow IPC (LZ4) | Periodic state dumps; 1.8x smaller than CBOR; zero-copy reload |
| **Analytics** | DuckDB over Arrow | Zero-copy SQL for stake distribution, address queries, debugging |
| **ChainIndex** | SQLite | Slot/hash lookups; epoch boundary queries; structured metadata |

See the full **[Data Architecture Evaluation](data-architecture.md)** for benchmarks and rationale.

---

## Recommendations Summary

```mermaid
graph LR
    subgraph "USE — Adopt as dependency"
        PYCARDANO["pycardano<br/>Serialization, types, Ed25519"]
        CRYPTO["_sodium<br/>pinned libsodium: Ed25519, VRF"]
        ASYNCIO["asyncio<br/>Networking"]
        PYARROW["pyarrow<br/>Hot storage + IPC"]
        DUCKDB["duckdb<br/>Analytics layer"]
        SQLITE["sqlite3<br/>Chain index"]
    end

    subgraph "USE — Adopt as dependency (cont.)"
        UPLC["uplc<br/>UPLC evaluator + cost model"]
    end

    subgraph "BUILD — From spec"
        VRF["VRF / KES<br/>over _sodium"]
        KES["KES<br/>Sum-composition"]
        BLOCKS["Block headers<br/>Protocol state"]
        CEKACCEL["CEK accelerator<br/>Cython/Rust if needed"]
    end

    PYCARDANO -.-> |"uses internally"| CBOR2["cbor2"]
    PYCARDANO -.-> |"uses internally"| PYNACL["PyNaCl"]

    style PYCARDANO fill:#2d6a4f,color:#fff
    style CRYPTO fill:#2d6a4f,color:#fff
    style ASYNCIO fill:#2d6a4f,color:#fff
    style PYARROW fill:#2d6a4f,color:#fff
    style DUCKDB fill:#2d6a4f,color:#fff
    style SQLITE fill:#2d6a4f,color:#fff
    style CBOR2 fill:#6c757d,color:#fff
    style PYNACL fill:#6c757d,color:#fff
    style UPLC fill:#2d6a4f,color:#fff
    style VRF fill:#e76f51,color:#fff
    style KES fill:#e76f51,color:#fff
    style BLOCKS fill:#e76f51,color:#fff
    style CEKACCEL fill:#e76f51,color:#fff
```

### Dependency Footprint

Total runtime dependencies added by this audit:

| Package | Size | Purpose |
|---------|------|---------|
| pycardano | ~5 MB (incl. cbor2, PyNaCl) | Serialization, ledger types, Ed25519 |
| uplc | ~2 MB (incl. pyblst, secp256k1) | UPLC evaluator, cost model, flat encoding |
| PyNaCl | ~1 MB (libsodium bundled) | Ed25519 (DSIGN, KES leaves) |
| pyarrow | ~20 MB | Arrow tables, IPC, compute |
| duckdb | ~100 MB | Analytics over Arrow tables |

**Total: ~137 MB** of additional dependencies. asyncio and sqlite3 are stdlib (zero cost). The bulk is DuckDB (~100 MB), which is an optional analytics layer — the core node runs with pycardano + uplc + pyarrow plus PyNaCl and the `_sodium` VRF extension (libsodium linked statically, well under 1 MB).

### What We Build Ourselves

| Component | Spec Source | Estimated Complexity |
|-----------|-----------|---------------------|
| Block headers & protocol state | Cardano ledger formal specs | Medium — era-specific block wrappers on top of pycardano types |
| `_sodium` bindings | IETF draft-irtf-cfrg-vrf-03 + IOG libsodium fork; RFC 8032 | Done: pybind11 extension, tested against cardano-base vectors and preview headers |
| KES implementation | Ouroboros Praos spec (sum composition) | Medium — tree-based key evolution using Ed25519 primitives |
| UPLC performance layer | uplc package + Cython/Rust acceleration | Medium — CEK machine hot path compilation if profiling shows need |
| Multiplexer | ouroboros-network-framework | Medium — segment framing, backpressure, mini-protocol dispatch |
| Storage engine | ouroboros-consensus (Storage) | High — ImmutableDB/VolatileDB/LedgerDB abstractions over Arrow+Dict |

### Risk Register

| Risk | Mitigation |
|------|-----------|
| pycardano CBOR round-trip fidelity on edge cases | Conformance test suite comparing round-trip output against Haskell-encoded blocks; contribute fixes upstream |
| pycardano performance at node-level throughput | Profile early; build streaming deserializer if pycardano's per-object allocation is a bottleneck during sync |
| pycardano doesn't support Python 3.14 | Contribute 3.14 compatibility upstream; pycardano's dependencies (cbor2, PyNaCl) already support 3.14 |
| Python dict memory at mainnet scale (1.4 GiB for 15M entries) | NumPy hash table fallback (0.3 GiB) available; total architecture still well under Haskell's 24 GiB |
| Native extension build across platforms | libsodium is built from the vendored submodule and linked statically by `uv sync`, so every platform runs the same commit |
| uplc PlutusMap duplicate key bug (issue #35) causes consensus divergence | Resolved by porting `PlutusCore.Data` (m7.5.2) into the uplc fork, verified against the 1.71 `uplc` oracle |
| uplc budgets differ from Haskell's | Checked against Haskell only: the plutus 1.71 conformance corpus and the 11.2.4 node's `applyTx` (M7.5.10); real-chain scripts with the live devnet battery (M7.0.6 with M7.5.10) |
| uplc pure Python CEK machine too slow for sync | Profile first; Cython compilation of hot path as Phase 2; Rust/PyO3 rewrite as Phase 3 if needed |
