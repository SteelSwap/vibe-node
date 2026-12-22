# Dependency Audit — Phase 6 M6.1

**Date:** 2026-03-22
**Version:** v0.5.0
**Auditor:** Agent Millenial

## Summary

27 dependency workarounds were found across the codebase. pycardano has the most (11), followed by cbor2pure (5), cross-dependency structural patterns (5), uplc (3), and cryptography/PyNaCl (3). The three cryptography/PyNaCl workarounds are resolved: Ed25519 goes through one module, `crypto/dsign.py`, on PyNaCl's libsodium, checked against the libsodium cardano-node pins.

| Dependency | Workarounds | Severity | Primary Issue |
|-----------|-------------|----------|---------------|
| **pycardano** | 11 | High | Missing Block/Byron types; incomplete era coverage; dual-type architecture |
| **cbor2pure** | 5 (removed) | — | Removed in m7.1.1c: the legacy modules use `legacy_cbor` on the cbor2 6.x fork |
| **Cross-dependency** | 5 | Medium | Block format variability; CBOR re-encoding roundtrips |
| **uplc** | 3 | Low | Missing cost model injection API; CBOR roundtrip for data conversion |
| **cryptography/PyNaCl** | 3 (resolved) | — | All Ed25519 through `dsign` (PyNaCl, differential-tested against the pinned libsodium); `cryptography` dropped |

---

## cbor2pure Workarounds (5)

`cbor2pure` was removed in module 1.1c; see [cbor2 6.x fork](#cbor2-6x-fork). The entries below are the March 2026 audit, kept as the record.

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
`cardano/6.1.5`, Rust core). Since module 1.1c (VNODE-592) it is the only CBOR
library in vibe-node: `cbor2pure` is gone, and pycardano and uplc come from
forks that use cbor2 6 too, so the environment holds exactly one `cbor2`.

**Who uses it, and how.**

- `vibe.cardano.binary.reader.CborReader` reads every head through
  `cbor2.CBORTokenReader` (theeldermillenial/cbor2#1: absolute start/end
  offsets, `preferred` flag, errors with an `offset`). The cborg acceptance
  rules stay in vibe-node: the expected-type check, the `TokenType` table,
  one-byte bignum tags, and `0xf8` followed by a byte below 32, which cborg
  accepts and RFC 8949 (and therefore cbor2) rejects. So do cborg's failure
  offsets and messages: cbor2 reports every error at the token's start in its
  own words, while cborg fails after the head when a definite string's payload
  is cut short, and says `end of input`, `expected bytes` or `invalid UTF8`.
  `CborReader.read_token` maps one to the other. Among the rebuilt modules
  (`GUARDED` in `packages/vibe-cardano/tests/binary/test_forbidden_imports.py`)
  only `binary/reader.py` may import `cbor2`.
- The legacy modules (network codecs, `serialization/`, `forge/`, `node/`,
  `storage/`, `sync/`, `plutus/`, the legacy ledger) used to import
  `cbor2pure`. They now import `vibe.cardano.serialization.legacy_cbor`, a
  port of the `cbor2pure` behaviour they depend on, on top of cbor2 6 (below).
- `vibe.core.protocols.runner` frames each incoming mini-protocol message with
  `cbor2.CBORDecoder` (it only needs the item's length), so `vibe-core` now
  declares the `cbor2` dependency it always had in practice.

**`legacy_cbor`: what changed from cbor2pure 5.8, and what did not.** The aim
is the same decoded values and the same bytes, so this PR changes no wire
behaviour; the codecs themselves are redesigned by their own rework modules.

| cbor2pure 5.8.1 (fork branch `fix/cbor2pure-indefinite-roundtrip`) | cbor2 6.x | `legacy_cbor` |
|---|---|---|
| Indefinite arrays, maps, byte and text strings decode to `IndefiniteArray` / `IndefiniteMap` / `IndefiniteByteString` / `IndefiniteTextString` and re-encode indefinite, strings with their chunks | No such types; the framing is reported to `array_hook`, `indefinite_map_hook`, `indefinite_string_hook` (chunk lengths) | The same four types, built by those hooks; `dumps` writes them back through `encoders` |
| `loads(..., raw_tags=True)` returns every tag as `CBORTag` | No `raw_tags`; `semantic_decoders` can override any tag | `raw_tags=True` overrides all 23 tags cbor2 6 decodes itself |
| No decoder for tags 52/54 (IP addresses) | Decodes them | Kept as `CBORTag`; tag 55799's content returned as decoded, not forced immutable |
| `tag_hook(decoder, tag)`, `object_hook(decoder, dict)` | `tag_hook(tag, immutable)`, `object_hook(map, immutable)` | Not exposed; the only caller passed an identity `tag_hook` and now passes none |
| Decode errors are `ValueError` / `EOFError`; encode errors `TypeError` / `ValueError` | `CBORDecodeError` / `CBOREncodeError` are none of these | Re-raised as subclasses that are both, so the codecs' `except ValueError` still sees them |
| No depth limit beyond Python's recursion limit (about 500 levels; about 50,000 under the deployment shim) | `max_depth=400` by default; decoding is iterative | `max_depth=sys.maxsize`, as cborg (no limit) |
| `memoryview` cannot be encoded | Encoded as an array of integers | Refused, as before |
| `CBORDecoder(fp).decode()` leaves `fp` just past the item | Same | `legacy_cbor.load(fp)` |
| `canonical=True` sorts map keys by encoded length, then bytes | Same | Same, including for `IndefiniteMap` |

What still differs, all on input the Haskell node rejects as well unless
noted: cbor2 6 rejects `0xf8` followed by a byte below 32 (5.8 decoded a
simple value; cborg accepts it, and `vibe.cardano.binary` follows cborg), a
lone break code (5.8 returned its internal break marker), malformed standard
tags (a tag 30 that is not a two-element array, a tag 0 that is not a string,
a bignum whose content is not a byte string, which 5.8 raised as `TypeError`
or coerced) and an empty bignum `c240` (5.8 rejected it, 6 decodes 0). Lengths
beyond `sys.maxsize` are an EOF error rather than a `ValueError`. Re-encoding a
decoded tag-258 set walks a Python set, so the order was already
process-random (`PYTHONHASHSEED`) for elements holding byte strings, and for
elements holding maps or tags it also depends on how cbor2 hashes its frozen
map and `CBORTag`, which differs between 5.8 and 6.

These rows were measured, not assumed: 15,555 inputs (every vendored
consensus golden and ledger `.cbor` file, every hex field of the repo's JSONL
vectors, 71 hand-written indefinite/tag/simple-value cases, 4,000 mutations of
real items, 4,000 random byte strings and 4,000 random structures with
indefinite forms and tags) went through `cbor2pure.loads` (on `main`'s
environment) and `legacy_cbor.loads`, with and without `raw_tags`, then
through `dumps` and `dumps(canonical=True)`, and through the stream decoder
for its end position. Where both decode (10,095 inputs; 10,857 with
`raw_tags`) the decoded values are identical, types and chunk lists included,
and so are the re-encoded bytes, except for 9 inputs whose tag-258 sets hold
maps or tags (the set order above; their canonical encodings, and all
`raw_tags` encodings, are identical). The
stream end positions agree wherever both decode.

**Install.** None of the fork PRs is merged and no wheels are released, so
three sources are temporary pins:

| Package | Source today | Why |
|---|---|---|
| `cbor2` | git, `theeldermillenial/cbor2` commit `8f9f603` | theeldermillenial/cbor2#1; its head `441f04f` adds only CI changes, and `8f9f603` is the commit the pycardano and uplc forks pin, so the lock holds one cbor2 |
| `pycardano` | git, `theeldermillenial/pycardano` commit `ec42c89` | #12 (`cardano/conway-strict`, stacked on #11 `feat/cbor2-indefinite`): cbor2 6 backend, strict Conway decoding |
| `uplc` | the `vendor/uplc` submodule (editable path source), now at `659ad08` | #12 (`plutus-1.71-gaps`, stacked on #11 `plutus-1.71-core`): cbor2 6, plutus 1.71 builtins, semantics variants and cost models |

`cbor2` is a direct dependency of `vibe-cardano` and `vibe-core`, pinned
`==6.1.5.post5`. Built from git, setuptools-scm derives `6.1.5.post4.post3`
for `8f9f603` (three commits past the `6.1.5.post4` tag), which is not a valid
PEP 440 version, so `[tool.uv.extra-build-variables]` sets
`SETUPTOOLS_SCM_PRETEND_VERSION=6.1.5.post5` for the build; building it needs a
Rust toolchain. pycardano's git source needs neither (poetry-core, pure
Python). Once Elder merges the fork PRs and tags `6.1.5.post5`, the cbor2 pin
becomes an explicit flat index on the release's assets and both workarounds go:

```toml
[tool.uv.sources]
cbor2 = { index = "cbor2-fork" }

[[tool.uv.index]]
name = "cbor2-fork"
url = "https://github.com/theeldermillenial/cbor2/releases/expanded_assets/6.1.5.post5"
format = "flat"
explicit = true
```

**Docker.** `infra/devnet/Dockerfile.vibe-node` and
`infra/preview-sync/Dockerfile.preview-sync` already install a Rust toolchain
(rustup, added for pycardano's native dependencies) and git in their build
stage, and run `uv sync --frozen`. So until the wheels exist they build cbor2
from the pinned commit, with the same pretend version, and fetch pycardano from
git. Neither image was rebuilt for this change (the devnet host is locked).
When the flat index replaces the git pin, cbor2 installs from a wheel and the
Rust step is needed only if another dependency still builds from source.

**Guard.** `test_forbidden_imports.py` also checks the whole repository:
no file imports `cbor2pure` (or the `cbor` and `flynn` packages); both
`pyproject.toml` files pin `cbor2==6.1.5.post5`, the root source is the fork
(a 40-character commit or the explicit fork index), `uv.lock` holds one
`cbor2`, from the fork, and no `cbor2pure`; and the installed distribution is
the fork's (version, `CBORTokenReader`/`CBORPreEncoded`, and `direct_url.json`
when there is one).

**Before this change.** The 1.1c branch installed cbor2 6 next to `cbor2pure`
5.8 and pycardano 0.19.2 from PyPI. Both import names cbor2 6 removed
(`CBORDecodeValueError`, `FrozenDict`), and `cbor2pure` assigns to
`CBORTag.value`, which is read-only in 6, so most of the node failed to
import: CI's unit job reported 127 failures and errors.

**Modules on `legacy_cbor`** (the former `cbor2pure` importers, 29 source
files, December 2026), by owning module. Each moves onto `vibe.cardano.binary`
and its encoders in its own module:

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
| `packages/vibe-core/src/vibe/core/protocols/runner.py` (plain `cbor2`, framing only) | m7.7.3 driver-limits |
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

Several of them re-encode decoded values instead of keeping the original
bytes (the tx-body hash fallback in `serialization/transaction.py`, header
re-encoding in `serialization/block.py`, `sync/replay.py`,
`storage/chaindb.py` and `node/peer_manager.py`, the script-integrity
datums in `ledger/alonzo_types.py`). That is wrong against Haskell, which
hashes the bytes it received (`MemoBytes`, `Annotator`), with either CBOR
library; their owning modules replace it.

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
| **cbor2pure** | Removed (m7.1.1c) | Replaced by `legacy_cbor` on the cbor2 6.x fork | N/A |
| **cbor2** (6.x) | Yes → theeldermillenial/cbor2 `cardano/6.1.5` | Token reader with offsets, strictness options, pre-encoded splicing (#1, open); release wheels on the GitHub release (#2, open; none released yet) | Yes (generic RFC 8949 features) |
| **uplc** | Yes → theeldermillenial/uplc (`vendor/uplc`) | cbor2 6, plutus 1.71 builtins, semantics variants and cost models (#11, #12, open); cost model parameter API | Yes |
| **pycardano** | Yes → theeldermillenial/pycardano | cbor2 6 backend (#11), strict Conway decoding (#12), both open; type stub completion | Yes |
| **cryptography** | No | None: dropped from `vibe-cardano` (Ed25519 is PyNaCl via `dsign`) | N/A |

## Fork Maintenance Strategy

- Pin packages to SteelSwap fork via pyproject.toml git references
- Track upstream releases — rebase patches on each upstream release
- If upstream merges our PRs, switch back to upstream and drop the fork
- Acceptable divergence window: 6 months before we escalate (write minimal replacement)
