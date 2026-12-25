# Crypto

Cardano's cryptographic primitives: Ed25519 signatures (DSIGN), the VRF used for
leader election, Key Evolving Signatures (KES), operational certificates, and
the decoders for the key and certificate files a block producer starts with.

## libsodium verdicts, as the Haskell node gets them

The Haskell node does all of this through libsodium. `cardano-crypto-class`
binds `crypto_sign_ed25519_*` for Ed25519, and `cardano-crypto-praos` binds
`crypto_vrf_ietfdraft03_*` from IOG's libsodium fork for the VRF; cardano-node
11.2.4 pins that fork at `dbb48cce` (vendored at `vendor/libsodium-iog`).
Ed25519 implementations disagree at the edges: non-canonical `S`, small-order
or non-canonical points, mixed-order keys. Each such edge is a possible
disagreement on block or transaction validity, so vibe must give libsodium's
verdict every time.

- **Ed25519** (`dsign`, and through it the KES leaves and the OCert cold
  signature) uses **PyNaCl**, whose wheels bundle upstream libsodium
  1.0.20-stable. Its Ed25519 code is the same as the pinned fork's (the
  verdict-deciding functions in `ed25519_ref10.c` are byte-identical), and a
  differential test proves it on the inputs where libraries differ (below).
  `dsign` is the only module allowed to import PyNaCl.
- **The Praos VRF** exists only in IOG's fork, so vibe builds that fork into a
  small mandatory pybind11 extension, `_sodium`, which binds only the four
  `crypto_vrf_ietfdraft03_*` functions cardano-base binds.

`cryptography` (OpenSSL Ed25519, which accepts keys libsodium rejects) is not
used anywhere.

```mermaid
flowchart LR
    subgraph py["vibe.cardano.crypto"]
        DS["dsign<br/>Ed25519"]
        KES["kes<br/>Sum6KES"]
        VRF["vrf<br/>PraosVRF"]
        OC["ocert"]
        TE["text_envelope"]
    end
    NACL["PyNaCl 1.6.2<br/>(bundled libsodium 1.0.20)"]
    SO["_sodium<br/>(pybind11, VRF only, mandatory)"]
    LS["libsodium @ vendor/libsodium-iog<br/>(the cardano-node 11.2.4 pin)"]
    KES -->|leaf sign/verify| DS
    OC -->|cold signature| DS
    TE --> KES & OC
    TE -->|cborHex| BIN["vibe.cardano.binary<br/>(cborg decoder)"]
    DS --> NACL
    VRF --> SO
    SO --> LS
    NACL -. "differential test:<br/>0 disagreements" .- LS
```

The `_sodium` extension is **mandatory**. There is no Python fallback, and
calling a VRF function without it raises an `ImportError` that says how to
build it. `uv sync` builds it: the `vibe-cardano` build backend is
scikit-build-core, which compiles libsodium from the submodule and links it
statically into `_sodium`. `./scripts/build-sodium.sh` checks that it loads and
rebuilds it if it does not (`FORCE=1` rebuilds anyway). If the
`vendor/libsodium-iog` submodule is not checked out (the docs workflow), the
package installs without `_sodium` (the CMake warning is hidden by `uv sync`);
VRF calls then raise that `ImportError`.

### The Ed25519 differential test

`tests/crypto/test_ed25519_differential.py` compares PyNaCl's verdicts with
golden verdicts recorded from the pinned IOG libsodium
(`scripts/ed25519-golden.sh` builds `vendor/libsodium-iog` as a shared library
and calls `crypto_sign_ed25519_verify_detached` through ctypes):

| Part | Inputs |
|---|---|
| Wycheproof `ed25519_test.json` | 198 fixed-size vectors, including the mixed-order "acceptable" keys (12 wrong-length signatures are a size error before libsodium) |
| ed25519-speccheck `cases.json` | the 12 cases that separate cofactored, cofactorless and strict verifiers |
| crafted | 2,888: every small-order and non-canonical encoding as `A` and as `R` (48 encodings), `S + kL` for every `k` that fits, `S = L`, high bits of `S`, `A + T` and `R + T` for each of the 8 torsion points, messages of 0 bytes to 1 MiB |
| mutations | 100,000: 2,000 keys, each from its own BLAKE2b counter stream with a fixed label, 50 mutations each, checked in 20 parallel chunks (bit flips in `R`, `S`, `A` and the message; `S + kL`; small-order `R` and `A`; `A + T`; foreign and random keys) |

PyNaCl disagrees with the pinned build on none of them, and the corpus digest
also proves that PyNaCl's key derivation and signatures are byte-identical to
the pinned build's. `pynacl` is pinned exactly; a bump must pass this test.

`text_envelope` reads the `cborHex` of key and opcert files with the shared
decoder of `vibe.cardano.binary`, as cardano-api reads them with
cardano-binary's `decodeFull'`. The opcert's inner `OCert` goes through
`decode_record_named` (`CBORGroup`, `decodeRecordNamed "CBORGroup"`), so an
indefinite-length `OCert` list is accepted exactly as Haskell accepts it.

| Haskell (cardano-base) | libsodium | vibe |
|---|---|---|
| `Ed25519.genKeyDSIGN` / `deriveVerKeyDSIGN` | `crypto_sign_ed25519_seed_keypair` (PyNaCl `crypto_sign_seed_keypair`) | `dsign.gen_key_dsign`, `dsign.ed25519_derive_vk` |
| `Ed25519.signDSIGN` | `crypto_sign_ed25519_detached` (PyNaCl `crypto_sign`, first 64 bytes) | `dsign.ed25519_sign` |
| `Ed25519.verifyDSIGN` | `crypto_sign_ed25519_verify_detached` (PyNaCl `crypto_sign_open`, which calls it) | `dsign.ed25519_verify` |
| `Praos.keypairFromSeed` | `crypto_vrf_ietfdraft03_keypair_from_seed` | `vrf.vrf_keypair_from_seed` |
| `Praos.prove` / `verify` / `outputFromProof` | `crypto_vrf_ietfdraft03_prove` / `_verify` / `_proof_to_hash` | `vrf.vrf_prove` / `vrf_verify` / `vrf_proof_to_hash` |
| `SumKES` / `SingleKES` over `Ed25519DSIGN` | the Ed25519 functions above | `kes` |

## How it is checked against Haskell

| Check | Source of truth | Test |
|---|---|---|
| RFC 8032 test vectors; the cardano-base DSIGN regression (a 33-byte sign key does not decode) | RFC 8032, `Test.Crypto.Regressions` | `test_dsign.py` |
| Ed25519 edge cases (S ≥ L, small-order R and A, non-canonical encodings, mixed-order A) | verdicts recorded from libsodium at the pinned commit | `test_dsign.py` |
| PyNaCl vs the pinned libsodium: Wycheproof, ed25519-speccheck, 2,888 crafted cases, 100,000 seeded mutations | verdicts recorded from libsodium at the pinned commit | `test_ed25519_differential.py` |
| VRF `vrf_ver03_*` vectors | cardano-base `cardano-crypto-praos/test_vectors` | `test_vrf_vectors.py` |
| KES sign key layout (608 bytes), derived vk, signing at all 64 periods | a `cardano-cli node key-gen-KES` key | `test_kes_haskell_compat.py` |
| opcert, cold vkey, VRF and KES key files; `key-hash-VRF` | files written (the KES key: re-read) by cardano-cli 11.2.4 | `test_text_envelope.py`, `test_vrf_vectors.py` |
| text-envelope edge cases (missing `description`, whitespace in `cborHex`, non-minimal and chunked byte strings, indefinite-length opcert lists) | verdicts of cardano-cli 11.2.4 on the same bytes | `test_text_envelope.py` |
| text-envelope payloads decode as cardano-binary `decodeFull'` does (non-canonical heads accepted, leftover bytes rejected) | the shared `vibe.cardano.binary` decoder (cborg rules) | `test_text_envelope.py` |
| OCert cold signature, KES signature and VRF output of the real preview headers (100 sampled headers, three Haskell-written ImmutableDB chunks, three chain segments) | blocks a Haskell node adopted | `packages/vibe-cardano/tests/protocol/praos/test_header_preview.py` (m7.1.5) |

All of these are `golden` tests in `packages/vibe-cardano/tests/crypto/` (the
preview headers: `tests/protocol/`) and run
in CI without a Haskell node.

## Modules

### DSIGN (Ed25519)

::: vibe.cardano.crypto.dsign
    options:
      show_source: false
      members_order: source

### VRF

VRF prove/verify and Praos-specific value extraction (leader value, nonce value).

::: vibe.cardano.crypto.vrf
    options:
      show_source: false
      members_order: source

### KES

`Sum6KES` as cardano-base defines it: the sign key is `(sk, r_1, vk_0, vk_1)`
at each level, child seeds are expanded with `Blake2b-256(0x01 ‖ seed)` and
`Blake2b-256(0x02 ‖ seed)`, the right half is generated from `r_1` at the
half-way update, and `r_1` is then zeroed.

::: vibe.cardano.crypto.kes
    options:
      show_source: false
      members_order: source

### KES sign key serialization

::: vibe.cardano.crypto.kes_serialization
    options:
      show_source: false
      members_order: source

### Operational Certificates

Operational certificate validation, the cold-key signature, and the KES period
mapping. `maxKESEvolutions` and `slotsPerKESPeriod` are genesis parameters and
are always passed in. There are no mainnet defaults.

::: vibe.cardano.crypto.ocert
    options:
      show_source: false
      members_order: source

### Text envelopes (key and certificate files)

Strict decoders for `KesSigningKey_ed25519_kes_2^6`, `VrfSigningKey_PraosVRF`,
`StakePoolVerificationKey_ed25519`, `NodeOperationalCertificate` and the
matching verification keys. They accept and reject what cardano-cli 11.2.4
does: all three JSON fields are required, `cborHex` is plain base16, byte
strings must be definite-length, and the opcert's inner `OCert` list may be
indefinite-length (`decodeRecordNamed`). A wrong `type`, malformed CBOR or
trailing bytes is an error. Nothing is ever generated in place of a missing or
bad file.

::: vibe.cardano.crypto.text_envelope
    options:
      show_source: false
      members_order: source
