# CMakeLists.txt — the _sodium (Praos VRF) extension of vibe-cardano.
#
# Builds:
#   1. libsodium from vendor/libsodium-iog (static), pinned to the commit
#      cardano-node 11.2.4 pins (input-output-hk/libsodium @ dbb48cce);
#   2. the _sodium pybind11 module (the crypto_vrf_ietfdraft03_* VRF only)
#      linked against it. Ed25519 is not here: dsign.py uses PyNaCl.
#
# scikit-build-core is vibe-cardano's build backend (pyproject.toml), so
# `uv sync` runs this file whenever it builds the package; there is no separate
# build step. If vendor/libsodium-iog is not checked out (the docs workflow only
# initialises vendor/uplc), configuration stops early and the package installs
# WITHOUT _sodium. The CMake warning is not shown by `uv sync` unless it runs
# verbosely, so the visible symptom is the ImportError that every VRF call
# raises. scripts/build-sodium.sh checks that _sodium imports and, if it does
# not (or FORCE=1), reinstalls vibe-cardano to rebuild it, then exits non-zero
# unless it imports; the tests workflow and the Docker images run that check.
#
# Prerequisites: a C/C++17 compiler and make (libsodium's `configure` is
# committed in the submodule, so autotools are not needed). pybind11 is a build
# requirement; scikit-build-core uses a system cmake >= 3.18 if one is on PATH
# and otherwise installs cmake from PyPI into the build environment.

cmake_minimum_required(VERSION 3.18)
project(vibe_cardano_sodium LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

# CMAKE_SOURCE_DIR is packages/vibe-cardano; the submodule lives at the repo root.
get_filename_component(REPO_ROOT "${CMAKE_SOURCE_DIR}/../.." ABSOLUTE)
set(LIBSODIUM_SRC "${REPO_ROOT}/vendor/libsodium-iog")
set(LIBSODIUM_PREFIX "${CMAKE_BINARY_DIR}/libsodium-install")

# Without the submodule the package is installed without _sodium. That is only
# useful for jobs that never run the VRF (the docs build): there is no fallback,
# every vrf call then raises ImportError with this same instruction, and
# scripts/build-sodium.sh (CI, Docker) fails unless _sodium imports.
if(NOT EXISTS "${LIBSODIUM_SRC}/configure")
    message(WARNING
        "vendor/libsodium-iog is not checked out: building WITHOUT the mandatory _sodium "
        "extension; the Praos VRF will not work. Run: git submodule update --init vendor/libsodium-iog "
        "&& ./scripts/build-sodium.sh")
    return()
endif()

# ---------------------------------------------------------------------------
# libsodium (static, IOG fork with crypto_vrf_ietfdraft03_*)
# ---------------------------------------------------------------------------

include(ExternalProject)
include(ProcessorCount)
ProcessorCount(NPROC)
if(NPROC EQUAL 0)
    set(NPROC 4)
endif()

ExternalProject_Add(
    libsodium_iog
    SOURCE_DIR "${LIBSODIUM_SRC}"
    CONFIGURE_COMMAND
        "${LIBSODIUM_SRC}/configure"
        "--prefix=${LIBSODIUM_PREFIX}"
        "--disable-shared"
        "--enable-static"
        "--with-pic"
        "--disable-dependency-tracking"
    BUILD_COMMAND make -j${NPROC}
    INSTALL_COMMAND make install
    BUILD_IN_SOURCE 0
    BUILD_BYPRODUCTS "${LIBSODIUM_PREFIX}/lib/libsodium.a"
)

# Imported target for the static library. The include directory is passed on
# the consumer instead of INTERFACE_INCLUDE_DIRECTORIES, because CMake checks
# that path at configure time, before ExternalProject has installed it.
add_library(sodium STATIC IMPORTED)
set_target_properties(sodium PROPERTIES
    IMPORTED_LOCATION "${LIBSODIUM_PREFIX}/lib/libsodium.a"
)
add_dependencies(sodium libsodium_iog)
file(MAKE_DIRECTORY "${LIBSODIUM_PREFIX}/include")

# ---------------------------------------------------------------------------
# The _sodium extension (Praos VRF)
# ---------------------------------------------------------------------------

find_package(pybind11 CONFIG REQUIRED)

pybind11_add_module(_sodium src/vibe/cardano/crypto/_sodium.cpp)
target_link_libraries(_sodium PRIVATE sodium)
target_include_directories(_sodium PRIVATE "${LIBSODIUM_PREFIX}/include")
add_dependencies(_sodium libsodium_iog)

install(TARGETS _sodium LIBRARY DESTINATION vibe/cardano/crypto)
