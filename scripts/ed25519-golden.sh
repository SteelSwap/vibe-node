#!/usr/bin/env bash
# ed25519-golden.sh — regenerate the golden Ed25519 verdicts from the libsodium
# cardano-node 11.2.4 pins.
#
# vibe-node verifies Ed25519 through PyNaCl; cardano-node verifies through
# crypto_sign_ed25519_verify_detached of input-output-hk/libsodium @ dbb48cce
# (vendor/libsodium-iog). This script builds that commit as a shared library in
# a temporary directory, downloads the Wycheproof and ed25519-speccheck vectors
# at pinned commits (checking their SHA-256), and runs
# packages/vibe-cardano/tests/crypto/ed25519_corpus.py, which records the pinned
# build's verdicts (through ctypes) on those vectors, the crafted edge cases and
# the seeded mutations into
# packages/vibe-cardano/tests/crypto/fixtures/ed25519_differential.json.
# test_ed25519_differential.py then checks PyNaCl against that file.
#
# Run it only when the corpus generator or the libsodium pin changes; the
# output is deterministic, so an unchanged corpus gives a byte-identical file.
#
# Prerequisites: a C compiler and make; curl; uv.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

WYCHEPROOF_COMMIT=cb2308fa39a7451e03405ef4796d62dc9924d82d
WYCHEPROOF_SHA256=ea80ffebac085e21cb9d3e903e7fa2b448d96702da5b31f061d0b83b430b74b3
SPECCHECK_COMMIT=65519336fda78a3d016e947df6d82848aca0c9da
SPECCHECK_SHA256=08e47a36d9aead288664930505584f353fff113ab854f2800db1e4f5b3540450

if [ ! -f vendor/libsodium-iog/configure ]; then
    git submodule update --init vendor/libsodium-iog
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

echo "=== Building vendor/libsodium-iog as a shared library ==="
mkdir -p "$WORK/build"
(cd "$WORK/build" && "$REPO_ROOT/vendor/libsodium-iog/configure" --prefix="$WORK/install" \
    --enable-shared --disable-static --disable-dependency-tracking >/dev/null && \
    make -j"$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)" >/dev/null && make install >/dev/null)
LIB="$(ls "$WORK"/install/lib/libsodium.so 2>/dev/null || ls "$WORK"/install/lib/libsodium.dylib)"

fetch() {  # url sha256 out
    curl -sSfL "$1" -o "$3"
    echo "$2  $3" | shasum -a 256 -c - >/dev/null || { echo "ERROR: $1 does not match its pinned SHA-256" >&2; exit 1; }
}
mkdir -p "$WORK/vectors/wycheproof" "$WORK/vectors/speccheck"
fetch "https://raw.githubusercontent.com/C2SP/wycheproof/$WYCHEPROOF_COMMIT/testvectors_v1/ed25519_test.json" \
    "$WYCHEPROOF_SHA256" "$WORK/vectors/wycheproof/ed25519_test.json"
fetch "https://raw.githubusercontent.com/novifinancial/ed25519-speccheck/$SPECCHECK_COMMIT/cases.json" \
    "$SPECCHECK_SHA256" "$WORK/vectors/speccheck/cases.json"

echo "=== Recording verdicts ==="
uv run python packages/vibe-cardano/tests/crypto/ed25519_corpus.py \
    --libsodium "$LIB" \
    --wycheproof "$WORK/vectors/wycheproof/ed25519_test.json" \
    --speccheck "$WORK/vectors/speccheck/cases.json"
