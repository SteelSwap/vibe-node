# Dependency Audit — Phase 6 M6.1

**Date:** 2026-03-22
**Version:** v0.5.0
**Auditor:** Agent Millenial

## Summary

27 dependency workarounds were found across the codebase. pycardano has the most (11), followed by cbor2pure (5), cross-dependency structural patterns (5), uplc (3), and cryptography/PyNaCl (3). The three cryptography/PyNaCl workarounds are resolved: Ed25519 goes through one module, `crypto/dsign.py`, on PyNaCl's libsodium, checked against the libsodium cardano-node pins.

| Dependency | Workarounds | Severity | Primary Issue |
|-----------|-------------|----------|---------------|
| **pycardano** | 11 | High | Missing Block/Byron types; incomplete era coverage; dual-type architecture |
| **cbor2pure** | 5 | Medium | Semantic tag conflict workaround (now partially redundant); no indefinite-length list API |
| **Cross-dependency** | 5 | Medium | Block format variability; CBOR re-encoding roundtrips |
| **uplc** | 3 | Low | Missing cost model injection API; CBOR roundtrip for data conversion |
| **cryptography/PyNaCl** | 3 (resolved) | — | All Ed25519 through `dsign` (PyNaCl, differential-tested against the pinned libsodium); `cryptography` dropped |

---

## cbor2pure Workarounds (5)

### 1.1 `_strip_tag()` manual CBOR tag parsing
- **File:** `serialization/block.py:52-86`
- **Issue:** cbor2 C extension interprets tags 0-5 as semantic types (datetime, bignum, etc.) before any `tag_hook`. Cardano uses tags 0-7 for era identification.
- **Workaround:** Manual byte-level tag parsing to extract era tag without full CBOR decode.
- **Removable:** Partially — we use cbor2pure which avoids C bindings, but the function is kept for performance (avoids full decode just for era detection).

### 1.2 Duplicated `_strip_tag()` in transaction.py
- **File:** `serialization/transaction.py:106-132`
- **Issue:** Same as 1.1, duplicated for standalone use.
- **Removable:** Yes — should be deduplicated into shared utility (M6.2 will handle).

### 1.3 `_loads()` wrapper and `_decode_tagged_block()`
- **File:** `serialization/block.py:87, 351-365`
- **Issue:** Strips tag first, then decodes payload separately to avoid semantic tag interpretation.
- **Removable:** Yes — with cbor2pure exclusive usage.

### 1.4 Definite-length list encoding for tx-submission
- **File:** `network/txsubmission.py:188-202`
- **Issue:** cbor2pure lacks indefinite-length list API. Haskell uses indefinite-length, but accepts both.
- **Removable:** Partially — works but technically non-conformant encoding.

### 1.5 `import cbor2pure as cbor2` alias pattern
- **File:** All 32+ production source files
- **Issue:** Permanent choice to avoid cbor2 C binding bugs.
- **Removable:** No — deliberate permanent pattern.
- **Note:** Test files still use bare `import cbor2` — acceptable since tests don't hit the C binding bug path.

---

## cbor2 6.x fork

Tech decision B1 puts the generic CBOR pieces in Elder's cbor2 fork (branch
`cardano/6.1.5`, Rust core). Module 1.1c (VNODE-592) is the first vibe-node
user: `vibe.cardano.binary.reader.CborReader` reads every head through
`cbor2.CBORTokenReader` (theeldermillenial/cbor2#1: absolute start/end
offsets, `preferred` flag, errors with an `offset`). It is the only module
allowed to import `cbor2` (`ALLOWED` in
`packages/vibe-cardano/tests/binary/test_forbidden_imports.py`). The cborg
acceptance rules stay in vibe-node: the expected-type check, the `TokenType`
table, one-byte bignum tags, and `0xf8` followed by a byte below 32, which
cborg accepts and RFC 8949 (and therefore cbor2) rejects. So do cborg's
failure offsets and messages: cbor2 reports every error at the token's start
in its own words, while cborg fails after the head when a definite string's
payload is cut short, and says `end of input`, `expected bytes` or `invalid
UTF8`. `CborReader.read_token` maps one to the other.

**Install.** Until the fork publishes wheels, `pyproject.toml` takes cbor2
from git at a pinned commit and builds it with Rust. setuptools-scm derives
`6.1.5.post4.post3`, which is not a valid PEP 440 version, for a commit three
past the `6.1.5.post4` tag, so `[tool.uv.extra-build-variables]` sets
`SETUPTOOLS_SCM_PRETEND_VERSION` for the build. Both go away when the source
switches to the fork's wheels (`find-links`). Docker images wait for the
wheels and get no Rust toolchain.

**Blocker: one `cbor2` per environment.** Installing cbor2 6 replaces cbor2
5.8 for every package, and two of them do not work with it:

| Package | What breaks under cbor2 6 |
|---|---|
| `cbor2pure` 5.8 (fork branch `fix/cbor2pure-indefinite-roundtrip`) | imports `CBORDecodeValueError` and `FrozenDict` from `cbor2` (both removed in 6), and its decoder assigns to `CBORTag.value`, which is read-only in 6 |
| pycardano 0.19.2 (PyPI) | imports `FrozenDict` from `cbor2`, and decodes through `cbor2pure` |

With the two names aliased in a local experiment, 322 tests still fail
(against 16 on `main` in the same local setup, all of them local-environment
checks: vendor pins, the Haskell toolbox and the oracle images), almost all on the read-only `CBORTag.value`. Module
1.1c therefore stays a draft until pycardano comes from the fork's cbor2 6
branch and the modules below stop importing `cbor2pure`.

**`cbor2pure` importers in vibe-node** (29 source files, December 2026), by
owning module:

| File (under `packages/vibe-cardano/src/vibe/cardano/` unless noted) | Owner |
|---|---|
| `network/handshake/codec.py`, `network/handshake_protocol.py` | m7.7.4 handshake-n2n-bundle, m7.8.1 n2c-handshake-v23 |
| `network/keepalive.py`, `network/peersharing.py` | m7.7.5 peersharing-keepalive |
| `network/txsubmission/codec.py` | m7.7.6 txsubmission-inbound, m7.7.11 txsubmission-outbound |
| `network/chainsync.py`, `network/chainsync_protocol.py` | m7.7.7 chainsync-blockfetch-servers, m7.7.8 chainsync-client |
| `network/blockfetch/codec.py`, `network/blockfetch_protocol.py` | m7.7.7, m7.7.9 blockfetch-client |
| `network/local_chainsync.py` | m7.8.14 local-chainsync |
| `network/local_statequery.py` | m7.8.6 lsq-query-codecs |
| `network/local_txsubmission.py` | m7.8.10 local-txsubmission |
| `network/local_txmonitor.py` | m7.8.11 local-txmonitor |
| `packages/vibe-core/src/vibe/core/protocols/runner.py` | m7.7.3 driver-limits |
| `serialization/block.py`, `serialization/transaction.py` | m7.1.14 legacy-serialization-removal |
| `forge/block.py` | m7.1.12 block-body-integrity-forge |
| `node/forge_loop.py` | m7.8.15 forge |
| `node/run.py`, `node/__main__.py`, `node/peer_manager.py` | m7.7.12 n2n-diffusion-wiring |
| `ledger/alonzo.py`, `ledger/alonzo_types.py` | m7.4.26 ledger-legacy-removal |
| `ledger/byron.py` | m7.4.27 byron-ledger-pbft |
| `plutus/cost_model.py`, `plutus/evaluate.py` | m7.5.8 ledger-language-costmodels, m7.5.10 ledger-evaluate |
| `storage/chaindb.py` | m7.6.9 chaindb-cutover |
| `sync/mithril.py` | m7.2.7 imm-cutover-mithril-inplace |
| `sync/replay.py` | m7.6.4 ledgerdb-snapshots-replay |

Two more cborg-semantics readers outside `binary/` (`plutus/core/data.py`
and the interim `ledger/core/_cbor.py`) should move onto `CborReader` so there
is one reader (gap entry "CBOR comes from Python libraries").

---

## pycardano Workarounds (11)

### 2.1-2.4 Transaction deserialization fallbacks
- **Files:** `serialization/transaction.py:161-228`, `serialization/eval_pycardano.py:500-572`
- **Issue:** pycardano fails on Conway-specific fields (voting_procedures, proposal_procedures), some Alonzo witness types, Babbage output extensions.
- **Workaround:** `try/except` wrappers that fall back to raw CBOR dicts. Body type is `TransactionBody | dict`.
- **Removable:** Yes — if pycardano fork adds full Conway/Babbage support.

### 2.5-2.8 Dual-interface `getattr` defensive access
- **Files:** `ledger/delegation.py:80-88`, `ledger/shelley.py:502-503, 535-538`, `node/run.py:614-644`
- **Issue:** Code must handle both pycardano `TransactionBody`/`Address` objects and raw dicts/bytes.
- **Workaround:** Pervasive `getattr(obj, "field", None)`, `hasattr()` checks.
- **Removable:** Partially — could define a unified transaction interface Protocol type.

### 2.9 Auxiliary data architecture mismatch
- **File:** `ledger/alonzo.py:1045-1050`
- **Issue:** pycardano stores `auxiliary_data` on `Transaction`, not `TransactionWitnessSet`. Our validation receives witness set separately.
- **Removable:** No — architectural difference in pycardano.

### 2.10-2.11 Optional import + CBOR roundtrip conversion
- **Files:** `plutus/evaluate.py:217-234, 259-270`
- **Issue:** No direct pycardano-to-uplc PlutusData conversion. CBOR roundtrip used as bridge.
- **Removable:** Yes — if direct conversion API existed.

---

## uplc Workarounds (3)

### 3.1 Cost model parameters not wired
- **File:** `plutus/evaluate.py:99-100, 404-406`
- **Issue:** Uses uplc's hardcoded default cost models instead of on-chain protocol parameters.
- **Removable:** Yes — when uplc API supports parameter injection.

### 3.2 Double-CBOR unwrap with fallback
- **File:** `plutus/evaluate.py:146-156`
- **Issue:** On-chain scripts have varying CBOR wrapping levels. Code tries both.
- **Removable:** No — spec-compliant handling of on-chain format variability.

### 3.3 De Bruijn normalization for test comparison
- **File:** `tests/conformance/test_uplc_conformance.py:150-159`
- **Issue:** Variable naming differences between uplc Python and Plutus reference.
- **Removable:** No — standard lambda calculus comparison technique.

---

## cryptography / PyNaCl Workarounds (3, resolved)

The KES leaf, the OCert cold signature and the Shelley VKey-witness check
(`crypto/kes.py`, `crypto/ocert.py`, `ledger/shelley.py`) used to verify Ed25519
through `cryptography` or PyNaCl and to catch `except Exception` around it. All
three now call `vibe.cardano.crypto.dsign.ed25519_verify`, which returns a
boolean. There is nothing left to catch: a wrong key or signature size is a
`DSIGNSizeError` raised before libsodium is called. `dsign` is the only module
that imports PyNaCl; `tests/crypto/test_ed25519_differential.py` checks its
verdicts against those of the libsodium commit cardano-node pins (zero
disagreements over Wycheproof, ed25519-speccheck, 2,888 crafted edge cases and
100,000 seeded mutations). `cryptography` is no longer a dependency.

---

## Fork Action Plan

| Dependency | Fork? | Priority Fixes | Upstream PR? |
|-----------|-------|---------------|-------------|
| **cbor2pure** | Yes → SteelSwap/cbor2 | Indefinite-length list API; audit edge cases | Yes |
| **cbor2** (6.x) | Yes → theeldermillenial/cbor2 `cardano/6.1.5` | Token reader with offsets, strictness options, pre-encoded splicing (#1); prebuilt wheels | Yes (generic RFC 8949 features) |
| **uplc** | Yes → SteelSwap/uplc | String-04 escape parsing; cost model parameter API | Yes |
| **pycardano** | Yes → SteelSwap/pycardano | Conway field support; type stub completion; Block types (stretch) | Yes |
| **cryptography** | No | None: dropped from `vibe-cardano` (Ed25519 is PyNaCl via `dsign`) | N/A |

## Fork Maintenance Strategy

- Pin packages to SteelSwap fork via pyproject.toml git references
- Track upstream releases — rebase patches on each upstream release
- If upstream merges our PRs, switch back to upstream and drop the fork
- Acceptable divergence window: 6 months before we escalate (write minimal replacement)
