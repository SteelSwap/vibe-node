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

**`legacy_cbor`: what changed from the deployed node, and what did not.** The
baseline is what `main`'s node did at runtime, which is not plain `cbor2pure`:
the node always imported pycardano 0.19.2, and pycardano's `serialization.py`
patches cbor2pure on import. It pops the tag-258 decoder, so a set stays
`CBORTag(258, [...])` in wire order, and it replaces the array decoder, so an
indefinite-length array is an `IndefiniteFrozenList`: a frozen `FrozenList`,
not a `list`, which `cbor2pure.dumps` cannot encode. The first version of this
PR compared against plain `cbor2pure` and missed both; review caught it (see
the PR's review-fix section). The codecs themselves are redesigned by their own
rework modules.

| Deployed node: cbor2pure 5.8.1 (fork branch `fix/cbor2pure-indefinite-roundtrip`) patched by pycardano 0.19.2 | cbor2 6.x | `legacy_cbor` |
|---|---|---|
| Tag 258 stays `CBORTag(258, [...])`, elements in wire order | Decodes a `set` / `frozenset` | `CBORTag(258, [...])` in wire order, with and without `raw_tags` |
| Indefinite arrays decode to `IndefiniteFrozenList` (not a `list`) in every position, and cannot be re-encoded | No such type; the framing is reported to `array_hook` | `IndefiniteArray`, a `list` subclass (a `tuple` in a map key); `dumps` writes it back indefinite |
| Indefinite maps, byte and text strings decode to `IndefiniteMap` / `IndefiniteByteString` / `IndefiniteTextString` and re-encode indefinite, strings with their chunks | Reported to `indefinite_map_hook`, `indefinite_string_hook` (chunk lengths) | The same three types, built by those hooks; `dumps` writes them back through `encoders` |
| `loads(..., raw_tags=True)` returns every tag as `CBORTag` | No `raw_tags`; `semantic_decoders` can override any tag | `raw_tags=True` overrides all 23 tags cbor2 6 decodes itself |
| No decoder for tags 52/54 (IP addresses) | Decodes them | Kept as `CBORTag`; tag 55799's content returned as decoded, not forced immutable |
| `tag_hook(decoder, tag)`, `object_hook(decoder, dict)` | `tag_hook(tag, immutable)`, `object_hook(map, immutable)` | Not exposed; the only caller passed an identity `tag_hook` and now passes none |
| Decode errors are `ValueError` / `EOFError`; encode errors `TypeError` / `ValueError` | `CBORDecodeError` / `CBOREncodeError` are none of these | Re-raised as subclasses that are both, so the codecs' `except ValueError` still sees them |
| No depth limit on decode beyond Python's recursion limit (about 500 levels; about 50,000 under the deployment shim) | `max_depth=400` by default; decoding is iterative | `max_depth=sys.maxsize`, as cborg (no limit) |
| Encoding is pure Python: about 200 levels at the default recursion limit, about 20,000 under the shim, on any thread | The fork's encoder (6.1.5.post5, fork PR #3) is iterative: arrays, maps and tags nest on a heap stack, on any thread, up to `max_depth` (100,000 levels by default; deeper raises `CBOREncodeValueError`). Hooks in `encoders` that call back into the encoder recurse, one native re-entry per level | Definite nesting encodes on any thread (preview's 16,053-level metadata, a block-sized 90,112-level item); the 100,000 limit is above anything a block body can hold. The `Indefinite*` encoders are such hooks, so an indefinite chain (nested Plutus Data constructors) still recurses on the C stack, about 3,800 levels in 8 MB in the build measured: for those the node starts its threads with a 64 MiB stack and `dumps` retries an overflow on a 256 MiB thread |
| `memoryview` cannot be encoded | Encoded as an array of integers | Refused, as before |
| `CBORDecoder(fp).decode()` leaves `fp` just past the item | Same | `legacy_cbor.load(fp)` |
| `canonical=True` sorts map keys by encoded length, then bytes | Same | Deleted in m7.1.14a: no src path encoded canonically, so `dumps` takes no `canonical` argument (it was the same, including for `IndefiniteMap`, while it existed) |

**The behaviour changes**, each pinned with its count by
`packages/vibe-cardano/tests/serialization/test_legacy_cbor.py`:

- **Indefinite arrays are lists now.** `isinstance(x, list)` is true for a
  nested indefinite array, where on `main` it was false. A miniprotocol message
  sent as an indefinite array was rejected on `main` only because of that;
  Haskell rejects it on purpose (`decodeListLen` fails on `0x9f`), so every
  legacy codec now checks `type(msg) is list` at the top of the message
  (`packages/vibe-cardano/tests/network/test_indefinite_message_array.py`).
  Peer sharing used to normalise such a message to a list on `main`; it now
  rejects it, as Haskell does. In a map key an indefinite array decodes as a
  `tuple`, where `main` kept an `IndefiniteFrozenList`.
- **Indefinite arrays re-encode indefinite.** `main` could not encode an
  `IndefiniteFrozenList`; `transaction.py`'s tx-hash fallbacks first turned it
  into a definite list, so the bytes and the hash came out wrong. `dumps` now
  writes it back as pycardano's own `default_encoder` does. A map-key array
  re-encodes definite.
- **Inputs `main` accepted that are now rejected**, all rejected by the Haskell
  node too except the first: `0xf8` followed by a byte below 32 (5.8 decoded a
  simple value; cborg accepts it, and `vibe.cardano.binary` follows cborg); a
  lone break code where an item is expected (5.8 returned its internal break
  marker); malformed standard tags (a tag 30 that is not a two-element array,
  which 5.8 turned into a `Fraction`; a tag 0 that is not a string; a bignum
  whose content is not a byte string).
- **Inputs `main` rejected that are now accepted:** an empty bignum (`c240`,
  `c25fff`) decodes to 0.
- **Error classes:** a malformed standard tag that failed with `TypeError` is
  now a decode error (`ValueError`); input that 5.8 read past a lone break code
  or a `0xf8` simple value before running out (`EOFError`) now fails at that
  byte (`ValueError`); a length beyond `sys.maxsize` is an `EOFError`, where
  5.8 said `ValueError`. Since cbor2 6.3.0.post1 (M7.1.4d) a malformed element
  inside a tag-30 rational fails at that element ("error decoding rational:
  expected integer", a `ValueError`), so 14 more mutated inputs that 5.8 read
  past to the end (`EOFError`), and one with a length beyond `sys.maxsize`
  behind such an element, are `ValueError`s; a rational cut short is still an
  `EOFError`. The golden's tally in `test_legacy_cbor.py` counts them.
- **Tag 35 holding bytes** (a regular expression, non-raw decoding only): 5.8
  wrote the pattern's `repr` back, cbor2 6 writes the bytes.

**How it was measured.** 7,845 inputs (the 417 small inputs of the golden, the
428 vendored consensus and ledger `.cbor` files, 4,000 mutations of those files
and 3,000 random byte strings) went through `cbor2pure.loads` with pycardano
imported (on `main`'s environment) and `legacy_cbor.loads`, with and without
`raw_tags`, then through `dumps` and `dumps(canonical=True)` (the golden test
checks only `dumps` since m7.1.14a deleted the canonical path). The deployed
decoder accepts 3,860 of them (3,980 with `raw_tags`); `legacy_cbor` rejects
130 of those (123 with `raw_tags`), all in the categories above, and accepts 1
that `main` rejected (an empty bignum). Where both decode, the values are
identical except for 10 inputs with an indefinite array in a map key (9 small
ones and the Alonzo `translations.cbor` golden). `main` could not re-encode 434
of the decoded values (477 with `raw_tags`), all because they hold an
`IndefiniteFrozenList`; every other re-encoding is byte-identical except the
one tag-35 input. Error classes differ on 110 (67 with `raw_tags`) of the
inputs both reject. The golden test keeps this comparison: 6,433 rows recorded
by `golden/record_legacy_cbor_baseline.py` in `main`'s environment, which also
checks the re-encodings `main` could not do against pycardano's
`default_encoder`. The earlier golden, recorded without pycardano, is gone.

**Install.** cbor2 comes from the fork's published `6.3.0.post1` release
(tag `6.3.0.post1`, 67 assets with a `SHA256SUMS`: upstream cbor2 6.3.0 merged
into the cardano line by theeldermillenial/cbor2#6, on top of #1 token reader and
strict options, #2 wheel builds, #3 iterative encoder, and the tag-30 work of #4
and #7, below). Until M7.1.4d (VNODE-686) it was `6.1.5.post5` (#1 to #3).
pycardano and uplc are pinned to commits on their forks:

**The tag-30 change (6.3.0.post1, M7.1.4d).** cbor2's own tag-30 decoder reads
a rational as cardano-ledger-binary's `decodeRationalWithoutTag` does
(`Decoding/Decoder.hs:464-525`): a definite or indefinite array, every element
through cborg's `decodeInteger` (an integer head, or a bignum whose tag head is the
one byte `0xc2`/`0xc3` around a definite byte string), exactly two elements, and a
denominator other than zero, each refusal with Haskell's text after `error decoding
rational: `. Before it, `30([n, null])` decoded to `n`, and floats, wrong lengths,
longer bignum heads and bignums over indefinite bytes were accepted. On the 1102
rows of `conway_rationals.oracle.jsonl` whose rational starts with the one-byte
tag-30 head, `cbor2.loads` now gives the 11.2.4 oracle's verdict and text on every
row (`test_the_cbor2_fork_alone_reads_tag_30_as_haskell`); 6.1.5.post5 disagreed in
verdict on 178 of them. The pycardano fork still decodes tag 30 with its own
`semantic_decoders` entry (`_strict.decode_rational`), which takes the elements
after cbor2 has resolved their tags, so a longer bignum head reaches it as a plain
`BigNum` (held off: [milestones](../development/milestones.md), S1/S3/S5). vibe's
Conway verdict does not depend on it: vibe's own certificate, proposal and
`PParamsUpdate` decoders refuse those rows too.


| Package | Source today | Why |
|---|---|---|
| `cbor2` | the release's prebuilt wheels, through an explicit flat index on its `expanded_assets` page | the fork's `6.3.0.post1` release; the pycardano and uplc forks name the same index (theeldermillenial/pycardano#23, theeldermillenial/uplc#23), so the lock holds one cbor2 |
| `pycardano` | git, `theeldermillenial/pycardano` commit `35268a67`, the fork's `main` at the merge of #26 (off-plan, VNODE-782: lazy imports), on top of the #25 merge (`4781d47a`, M7.1.4d), the #24 merge (`38b8049c`, M7.1.12) and the #23 merge (`d90657b`, the cbor2 6.3.0.post1 index bump); `vendor/pycardano` is the same commit | #11 (cbor2 6 backend), #12 (strict Conway decoding, brought onto `main` by #13), #14, #15 (lean, immutable hash, credential and `TxIn` types, Haskell's address decoder and texts, version 0.20.0) #16 (Haskell's definite or indefinite record decoders and `invalidKey` texts on the transaction, certificate and governance path), #17 (upstream sync), #18 (M7.1.4e: Shelley to Babbage genesis delegation and MIR certificates and the `Update`/`PParamsUpdate` of body key 6) #19 (M7.1.4d: indefinite byte and text strings and tag 55799 refused below version 12, malformed tag-30 rationals refused), #20 (M7.1.8: the `MultiAsset` size bound, PlutusV3 reference scripts refused in Babbage, a null under an optional map key refused), #21 (M7.1.11: Plutus data at any depth, tags 25, 28, 29 and 256 kept and refused), #22 (M7.1.10b: `NativeScript` at any depth, with `decodeInt` and `decodeWord64` bounds) #23 (M7.1.4d: the cbor2 index bumped to the `6.3.0.post1` release, no code change), #24 (M7.1.12: transaction metadata decoded, validated, encoded and re-decoded at any nesting depth) #25 (M7.1.4d: tag 30 left to cbor2's rational decoder when it has one, its texts mapped to Haskell's) and #26 (the chain-context backends, the CIP modules, `txbuilder`, `change` and `coinselection` loaded on first attribute access, public API unchanged; see below). Since m7.1.4 the fork is vibe's wire layer for hashes, credentials, inputs, witnesses and address parsing, through `vibe.cardano.core_types` only |
| `uplc` | the `vendor/uplc` submodule (editable path source) at `8c88c5c5`, the fork's `master` at the merge of #26 (the faster CEK machine, M7.5.12), on top of the #25 merge (`1f4560d5`, builtin names as plutus 1.71 prints them, M7.5.1) and the merge of #24 (pyblst pinned to the theeldermillenial/pyblst fork built against blst 0.3.15, M7.5.5b), on top of the #23 merge (`a87125d1`, the cbor2 6.3.0.post1 index bump) | #11 to #18: cbor2 6, the plutus 1.71 core codecs, builtins, semantics variants and cost models (#11, #12), crypto loading (#14), costing (#15), the CEK machine (#16), plutus-core syntax only (#17) the plutus-ledger-api evaluation entry points (#18), then the V1/V2 and V3 script-context types (#19, #22), the CEK benchmark and random-term differential (#20), fork hygiene (#21), the cbor2 6.3.0.post1 index bump (#23, no code change) and the pyblst fork pin (#24; `pyblst==0.3.15+blst.0.3.15`, built from source with Rust); see the [uplc fork page](uplc-fork-plan.md) |

**pycardano's import cost (fork PR #26, VNODE-782).** Up to `4781d47a`,
`import pycardano` loaded every chain-context backend (BlockFrost, Ogmios v5 and
v6, Kupo, cardano-cli) with their client libraries, the CIP modules and the
transaction builder, none of which vibe uses. Fork PR #26 loads them on first
attribute access (PEP 562 `__getattr__`), so every public name still resolves
from the same place. vibe imports none of them (an AST scan of `src`,
`packages`, `tests`, `infra`, `scripts` and `benchmarks` finds no import of the 70
lazily loaded names), so only import time and memory change, never a decode.
Peak RSS (`ru_maxrss`) after the import in a fresh interpreter, macOS arm64,
Python 3.14, three runs each:

| Import | Before (`4781d47a`) | After (`35268a67`) | Change |
|---|---|---|---|
| `vibe.cardano.node.run` | 109.6 MiB (109.1 to 119.9), 1068 modules | 72.2 MiB (72.0 to 72.7), 593 modules | -37.4 MiB, -475 modules |
| `pycardano` | 85.7 MiB (84.9 to 86.2), 796 modules | 53.1 MiB (52.5 to 53.3), 317 modules | -32.6 MiB, -479 modules |

The figures are medians, with the range in brackets.

`cbor2` is a direct dependency of `vibe-cardano` and `vibe-core`, pinned
`==6.3.0.post1`, with this source in the root `pyproject.toml`:

```toml
[tool.uv.sources]
cbor2 = { index = "cbor2-fork" }

[[tool.uv.index]]
name = "cbor2-fork"
url = "https://github.com/theeldermillenial/cbor2/releases/expanded_assets/6.3.0.post1"
format = "flat"
explicit = true
```

`explicit = true` matters: without it uv also looks at PyPI for cbor2 and can
pick upstream cbor2 6.3.0, a different library without the fork's token reader
and strict options. The release has wheels for CPython 3.10 to 3.15 (free-threaded
wheels for 3.14 and 3.15) on Linux (manylinux and musllinux, x86_64 and
aarch64), macOS arm64 and Windows (win32, amd64, arm64), so installing needs no
Rust toolchain. The earlier git
pin of commit `8f9f603` needed one, and a `[tool.uv.extra-build-variables]`
pretend version, because setuptools-scm derived `6.1.5.post4.post3` (not PEP
440) for that commit; both are gone. pycardano's git source needs neither
(poetry-core, pure Python).

A GitHub `expanded_assets` page publishes no hashes, so `uv.lock` records the
wheel and sdist URLs without sha256 values and uv does not check them. The
release's `SHA256SUMS` lists them; the wheels checked against it by hand match.

A new fork release has to be picked up in all three places at once (this
repository, the pycardano fork and the uplc fork): uv refuses a resolution in
which two packages name different cbor2 sources.

**Docker.** `infra/devnet/Dockerfile.vibe-node` and
`infra/preview-sync/Dockerfile.preview-sync` install a Rust toolchain (rustup,
added for pycardano's native dependencies) and git in their build stage, and
run `uv sync --frozen`. With the release index, cbor2 installs from a wheel;
the Rust step is needed only if another dependency still builds from source.
Neither image was rebuilt for this change (the devnet host is locked).

**Guard.** `test_forbidden_imports.py` also checks the whole repository:
no file imports `cbor2pure` (or the `cbor` and `flynn` packages); both
`pyproject.toml` files pin `cbor2==6.3.0.post1`, the root source is the fork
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
| ~~`network/local_statequery.py`~~ | deleted by m7.8.12c lsq-server-forker (the listener's LocalStateQuery reads through `vibe.cardano.binary` via the m7.8.2a codec) |
| ~~`network/local_txsubmission.py`~~ | deleted by m7.8.10b local-txsubmission (the server reads through `vibe.cardano.binary` via the m7.8.2a codec) |
| ~~`network/local_txmonitor.py`~~ | deleted by m7.8.11a local-txmonitor (the server reads through `vibe.cardano.binary` via the m7.8.2a codec) |
| `packages/vibe-core/src/vibe/core/protocols/runner.py` (plain `cbor2`, framing only) | m7.7.3 driver-limits |
| `serialization/block.py`, `serialization/transaction.py` | m7.1.14 legacy-serialization-removal |
| `forge/block.py` | m7.8.8 forge-block (builds the body with m7.1.12a's `mk_alonzo_block_body`; rework plan §2.3 #9) |
| `node/forge_loop.py` | m7.8.15 forge |
| `node/run.py`, `node/__main__.py`, `node/peer_manager.py` | m7.7.12 n2n-diffusion-wiring |
| ~~`ledger/alonzo.py`, `ledger/alonzo_types.py`~~ | deleted by m7.4.21 conway-ledger-mempool, with the other flat validators (no live caller) |
| `ledger/byron.py` | m7.4.27 byron-ledger-pbft |
| ~~`plutus/cost_model.py`, `plutus/evaluate.py`~~ | deleted by m7.5.8 ledger-language-costmodels (nothing in production imported them) |
| `storage/chaindb.py` | m7.6.9 chaindb-cutover |
| ~~`sync/mithril.py`~~ | off `legacy_cbor`: m7.2.7 imm-cutover-mithril-inplace; m7.4.26 ledger-legacy-removal deleted its two positional ledger-snapshot decoders (`bootstrap_protocol_params`, `bootstrap_delegation_state`); m7.3.14b deleted the last `legacy_cbor` use, the nonce bootstrap's `_extract_nonce_fields`, so the module is off `legacy_cbor` |
| `sync/replay.py` | m7.6.4 ledgerdb-snapshots-replay |

Several of them re-encode decoded values instead of keeping the original
bytes (the tx-body hash fallback in `serialization/transaction.py`, header
re-encoding in `serialization/block.py`, `sync/replay.py`,
`storage/chaindb.py` and `node/peer_manager.py`, the script-integrity
datums in `ledger/alonzo_types.py`). That is wrong against Haskell, which
hashes the bytes it received (`MemoBytes`, `Annotator`), with either CBOR
library; their owning modules replace it.

**What m7.1.14a removed, and the ratchet.** Part m7.1.14a (VNODE-714, under
VNODE-553) deleted the parts of the three legacy modules that no src path
reached, with the tests that only exercised them:
`serialization/transaction.py`'s bytes-level `decode_block_body` and
`decode_block_transactions` (the live body decode is
`decode_block_body_from_array`, called by `node/peer_manager.py` and
`sync/replay.py`, the latter deleted at M7.6.9d), and in `legacy_cbor` the `canonical` argument of `dumps`
(with its canonical map ordering) and the unused re-exports `CBORDecodeError`,
`CBOREncodeError`, `CBORPreEncoded`, `CBORSimpleValue` and `undefined`.
`serialization/block.py` lost nothing: every function in it is reached from
`select_view_bridge.py`, `storage/chaindb.py`, `node/peer_manager.py`,
`node/run.py` or `sync/mithril.py` (the first two deleted at the M7.6.9d
ChainDB cutover). `test_forbidden_imports.py` keeps the
deleted names out (`LEGACY_SERIALIZATION_DELETED`, also in `RETIRED_NAMES`,
checked for imports and attribute use), and freezes the files that reach the
three modules, by import in any spelling or a dotted-path string
(`LEGACY_SERIALIZATION_IMPORTERS`: 60 files, 78 file-module pairs, 25 of them
under `src/`). That set may only shrink, and a file that stops importing must
leave the table. It closes no finding on its own: STOR-IV-5, CPH-17, LTX-6,
EPOCH-07, SER-1, SER-2, SER-12, SER-16, SER-M2, CRYPTO-5, CRYPTO-6, EVID-MISS-2
and BHFC-1's network residual close when the last live re-encoding path goes
(M7.6.9, M7.7.12, M7.7.8, M7.8.9, M7.2.7), and M7.1.14 then deletes the modules.

The interim cborg-semantics reader outside `binary/` (`ledger/core/_cbor.py`)
was deleted: its codecs read through `VersionedDecoder` and write through
`binary/encoder.py` (VNODE-625), so `binary/` holds the one reader. The Plutus
`Data` reader moved to the uplc fork (`uplc.data_codec`, m7.5.2b). The
interim ledger-state encoder `ledger/core/_encoder.py` (`Enc`) was deleted too
(M7.4.1b, VNODE-625): every ledger-state, query and rule-failure codec writes
through `binary/encoder.py`, so `binary/` also holds the one encoder (gap entry
"CBOR comes from Python libraries").

---

## pycardano Workarounds (11)

### 2.1-2.4 Transaction deserialization fallbacks
- **Files:** `serialization/transaction.py:161-228`, `serialization/eval_pycardano.py:500-572`
- **Issue:** pycardano fails on Conway-specific fields (voting_procedures, proposal_procedures), some Alonzo witness types, Babbage output extensions.
- **Workaround:** `try/except` wrappers that fall back to raw CBOR dicts. Body type is `TransactionBody | dict`.
- **Removable:** Yes — if pycardano fork adds full Conway/Babbage support.

### 2.5-2.8 Dual-interface `getattr` defensive access
- **Files:** ~~`ledger/delegation.py:80-88`~~ (file deleted by m7.4.26), `ledger/shelley.py:502-503, 535-538`, `node/run.py:614-644`
- **Issue:** Code must handle both pycardano `TransactionBody`/`Address` objects and raw dicts/bytes.
- **Workaround:** Pervasive `getattr(obj, "field", None)`, `hasattr()` checks.
- **Removable:** Partially — could define a unified transaction interface Protocol type.

### 2.9 Auxiliary data architecture mismatch
- **File:** `ledger/alonzo.py:1045-1050`
- **Issue:** pycardano stores `auxiliary_data` on `Transaction`, not `TransactionWitnessSet`. Our validation receives witness set separately.
- **Removable:** No — architectural difference in pycardano.

### 2.10-2.11 Optional import + CBOR roundtrip conversion (removed)
- **Files:** `plutus/evaluate.py` (deleted by m7.5.8)
- **Issue:** No direct pycardano-to-uplc PlutusData conversion. CBOR roundtrip used as bridge.
- **Removed:** m7.5.8 deleted the bridge. `Data` now comes from the uplc fork through `vibe.cardano.core_types` (m7.5.2b).

---

## uplc Workarounds (3)

### 3.1 Cost model parameters not wired (bridge removed)
- **File:** `plutus/evaluate.py` (deleted by m7.5.8)
- **Issue:** Used uplc's hardcoded default cost models instead of on-chain protocol parameters.
- **Status:** The bridge is gone. The ledger's `CostModel` (`ledger/core/plutus/cost_models.py`) now carries the on-chain parameters tagged with the 1.71 names. Module 5.7 turns them into the evaluation context.

### 3.2 Double-CBOR unwrap with fallback (removed)
- **File:** `plutus/evaluate.py` (deleted by m7.5.8)
- **Issue:** Tried both CBOR wrapping levels of a script.
- **Status:** Replaced by `decode_plutus_runnable`, which calls plutus 1.71's `deserialiseScript` (the uplc fork's) on exactly the on-chain `PlutusBinary`, as Haskell does.

### 3.3 De Bruijn normalization for test comparison
- **File:** `packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py` (`_alpha_key`, m7.5.6; it replaced `tests/conformance/test_uplc_conformance.py`)
- **Issue:** Variable naming differences between uplc Python and Plutus reference.
- **Removable:** No. It is how Haskell's own runner compares programs (`compareAlphaEq`, plutus-conformance `PlutusConformance.Common`).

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
| **cbor2** (6.x) | Yes → theeldermillenial/cbor2 `cardano/6.1.5` | Token reader with offsets, strictness options, pre-encoded splicing (#1), release wheels on the GitHub release (#2), iterative encoder (#3), upstream 6.3.0 (#6), tag 30 read as Haskell's `decodeRationalWithoutTag` (#4, #7): all in the `6.3.0.post1` release | Yes for the generic RFC 8949 features; the tag-30 reading departs from the tag's registration and stays on the fork |
| **uplc** | Yes → theeldermillenial/uplc (`vendor/uplc`) | owns the Plutus evaluation layer and the plutus-ledger-api types (decision B5); modules and pins on the [uplc fork page](uplc-fork-plan.md) | Yes |
| **pycardano** | Yes → theeldermillenial/pycardano | cbor2 6 backend (#11), strict Conway decoding (#12, through #13), both merged on `main`; type stub completion | Yes |
| **cryptography** | No | None: dropped from `vibe-cardano` (Ed25519 is PyNaCl via `dsign`) | N/A |

## Fork Maintenance Strategy

- Pin packages to SteelSwap fork via pyproject.toml git references
- Track upstream releases — rebase patches on each upstream release
- If upstream merges our PRs, switch back to upstream and drop the fork
- Acceptable divergence window: 6 months before we escalate (write minimal replacement)
