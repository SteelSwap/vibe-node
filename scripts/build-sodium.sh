#!/usr/bin/env bash
# build-sodium.sh — build (or check) the mandatory _sodium (Praos VRF) extension.
#
# `uv sync` already builds it: vibe-cardano's build backend is scikit-build-core,
# which compiles vendor/libsodium-iog (the libsodium commit cardano-node 11.2.4
# pins) and the pybind11 module in packages/vibe-cardano/CMakeLists.txt. This
# script checks that the extension loads and rebuilds it if it does not (or if
# FORCE=1, e.g. after changing the C++ source or the submodule). Exits non-zero
# unless `vibe.cardano.crypto._sodium` imports afterwards.
#
# Usage:
#   ./scripts/build-sodium.sh            # no-op if a working build is present
#   FORCE=1 ./scripts/build-sodium.sh    # rebuild anyway
#
# Prerequisites: a C/C++17 compiler and make. pybind11 is a build requirement;
# scikit-build-core installs cmake into the build environment if none is on PATH.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

has_sodium() {
    uv run python -c "from vibe.cardano.crypto import _sodium; \
print('_sodium OK, libsodium', _sodium.SODIUM_VERSION)"
}

if [ -z "${FORCE:-}" ] && has_sodium 2>/dev/null; then
    exit 0
fi

if [ ! -f vendor/libsodium-iog/configure ]; then
    echo "Initializing the libsodium-iog submodule..."
    git submodule update --init vendor/libsodium-iog
fi

echo "=== Building vibe-cardano with the _sodium extension ==="
uv sync --reinstall-package vibe-cardano

has_sodium || { echo "ERROR: vibe.cardano.crypto._sodium does not load" >&2; exit 1; }
