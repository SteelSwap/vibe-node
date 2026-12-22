# CMakeLists.txt — the mandatory _sodium extension of vibe-cardano.
#
# Builds:
#   1. libsodium from vendor/libsodium-iog (static), pinned to the commit
#      cardano-node 11.2.4 pins (input-output-hk/libsodium @ dbb48cce);
#   2. the _sodium pybind11 module (Ed25519 DSIGN + Praos VRF) linked against it.
#
# scikit-build-core runs this from `uv sync` (packages/vibe-cardano/pyproject.toml
# sets it as the build backend), so there is no separate build step. If the
# vendor/libsodium-iog submodule is not checked out (the docs job, for example),
# the build warns and installs the package WITHOUT _sodium (see below); every
# crypto call then raises ImportError. scripts/build-sodium.sh forces a rebuild
# and fails unless _sodium imports, so CI and the Docker images cannot ship
# without it.
#
# Prerequisites: a C/C++17 compiler and make (libsodium's `configure` is
# committed in the submodule, so autotools are not needed). pybind11 and cmake
# come from the build requirements.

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
# useful for jobs that never run crypto (the docs build): there is no fallback,
# every dsign/kes/vrf call then raises ImportError with this same instruction,
# and scripts/build-sodium.sh (CI, Docker) fails unless _sodium imports.
if(NOT EXISTS "${LIBSODIUM_SRC}/configure")
    message(WARNING
        "vendor/libsodium-iog is not checked out: building WITHOUT the mandatory _sodium "
        "extension; crypto will not work. Run: git submodule update --init vendor/libsodium-iog "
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
# The _sodium extension
# ---------------------------------------------------------------------------

find_package(pybind11 CONFIG REQUIRED)

pybind11_add_module(_sodium src/vibe/cardano/crypto/_sodium.cpp)
target_link_libraries(_sodium PRIVATE sodium)
target_include_directories(_sodium PRIVATE "${LIBSODIUM_PREFIX}/include")
add_dependencies(_sodium libsodium_iog)

install(TARGETS _sodium LIBRARY DESTINATION vibe/cardano/crypto)
