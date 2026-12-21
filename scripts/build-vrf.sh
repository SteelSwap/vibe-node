#!/usr/bin/env bash
# build-vrf.sh — Build the VRF native extension (local dev and CI)
#
# Compiles the pybind11 wrapper around IOG libsodium and copies the .so into
# the vibe.cardano.crypto package directory that the project interpreter
# (`uv run python`) imports, so editable installs pick it up. Exits non-zero
# unless `HAS_VRF_NATIVE` is True afterwards.
#
# Usage:
#   ./scripts/build-vrf.sh            # no-op if a working build is present
#   FORCE=1 ./scripts/build-vrf.sh    # rebuild anyway
#
# Prerequisites:
#   - git submodule initialized: git submodule update --init vendor/libsodium-iog
#   - C/C++ compiler (clang or gcc), make, autotools, cmake
#   - `uv sync --dev` already run

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG_DIR="$REPO_ROOT/packages/vibe-cardano"
LIBSODIUM_DIR="$REPO_ROOT/vendor/libsodium-iog"
cd "$REPO_ROOT"

has_vrf_native() {
    uv run python -c "from vibe.cardano.crypto.vrf import HAS_VRF_NATIVE; \
print(f'HAS_VRF_NATIVE = {HAS_VRF_NATIVE}'); raise SystemExit(0 if HAS_VRF_NATIVE else 1)"
}

# Where the project interpreter resolves the crypto package (the source tree
# for editable installs).
CRYPTO_DIR="$(uv run python -c \
    "import os, vibe.cardano.crypto as m; print(os.path.dirname(m.__file__))")"

# Early exit if an extension is already present and loads.
if [ -z "${FORCE:-}" ] && compgen -G "$CRYPTO_DIR/_vrf_native*.so" >/dev/null; then
    if has_vrf_native; then
        echo "VRF native extension already built (FORCE=1 to rebuild):"
        ls "$CRYPTO_DIR"/_vrf_native*.so
        exit 0
    fi
    echo "Existing _vrf_native*.so does not load for this interpreter; rebuilding."
fi

# Check submodule
if [ ! -f "$LIBSODIUM_DIR/configure" ]; then
    echo "Initializing libsodium-iog submodule..."
    git -C "$REPO_ROOT" submodule update --init vendor/libsodium-iog
fi

echo "=== Building VRF native extension ==="

# Build deps into the project environment, then pin CMake to that interpreter
# and its pybind11 (otherwise CMake may pick a different system Python).
uv pip install pybind11 cmake
PYBIND11_DIR="$(uv run python -c "import pybind11; print(pybind11.get_cmake_dir())")"
PYTHON_EXE="$(uv run python -c "import sys; print(sys.executable)")"
echo "Python: $("$PYTHON_EXE" --version) at $PYTHON_EXE"

cd "$PKG_DIR"
cmake -B build -DCMAKE_BUILD_TYPE=Release \
    -Dpybind11_DIR="$PYBIND11_DIR" \
    -DPYTHON_EXECUTABLE="$PYTHON_EXE" \
    -DPython_EXECUTABLE="$PYTHON_EXE"
cmake --build build -j"$(nproc 2>/dev/null || sysctl -n hw.ncpu)"

rm -f "$CRYPTO_DIR"/_vrf_native*.so
cp build/_vrf_native*.so "$CRYPTO_DIR/"
ls -la "$CRYPTO_DIR"/_vrf_native*.so

echo "=== VRF native extension built ==="
has_vrf_native || { echo "ERROR: VRF native extension not loaded" >&2; exit 1; }
