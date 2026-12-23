# syntax=docker/dockerfile:1
#
# Ledger oracle: a small Haskell program that links the exact cardano-node
# 11.2.4 library set (cardano-ledger-*, cardano-protocol, ouroboros-consensus)
# and answers decode questions over JSON lines. It is a test oracle, not node
# code. See README.md in this directory.
#
# Build (from the repository root; build natively, never under emulation).
# The build is reproducible: the same sources give the same image ID, which
# vibe.tools.oracle.ledger.PINNED_IMAGES records and the Python client checks
# (README.md, "Pinned image"):
#
#   docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
#     --output type=image,name=vibe-node/ledger-oracle:11.2.4,rewrite-timestamp=true \
#     infra/ledger-oracle
#
# Stages:
#   toolchain  GHC + cabal-install + the three C libraries the node links
#   deps       `cabal build --only-dependencies` (the slow, cached layer)
#   build      compiles the oracle itself
#   runtime    a slim image with the binary and its shared libraries
#
# Three more stages build the storage-traces exporter (README.md,
# "Storage-model traces"); they are only built with --target storage-traces
# and do not change the runtime image:
#   storage-traces-deps   the exporter's extra test libraries, on top of deps
#   storage-traces-build  Haskell's storage-test Paths module + the exporter
#   storage-traces        a slim image with the exporter
#
# Where each pin comes from (vendor/cardano-node is cardano-node 11.2.4):
#   GHC 9.6.7        vendor/cardano-node/nix/haskell.nix:26 (compiler-nix-name
#                    "ghc967", the compiler of the release binaries) and
#                    .github/workflows/haskell.yml:44 (ghc-stable "9.6.7")
#   cabal 3.16.1.0   vendor/cardano-node/.github/workflows/haskell.yml:45
#   libsodium        IOG fork, rev dbb48cce: vendor/cardano-node/flake.lock
#                    node "sodium_2" (input of the root iohkNix pin)
#   secp256k1        v0.3.2, rev acf5c55a: flake.lock node "secp256k1_2"
#   blst             v0.3.15, rev 6d960cd0: flake.lock node "blst_2"
#
# What makes it reproducible: the base image is pinned by digest, every apt
# package comes from one snapshot.debian.org timestamp (DEBIAN_SNAPSHOT), the
# C libraries and the Haskell packages are pinned by revision / freeze file
# and index-state, apt and ldconfig logs and caches are removed, and file
# times are clamped to SOURCE_DATE_EPOCH (rewrite-timestamp).

ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
ARG DEBIAN_SNAPSHOT=20261215T000000Z

############################################################################
FROM ${DEBIAN_IMAGE} AS toolchain

ARG DEBIAN_SNAPSHOT

ARG GHC_VERSION=9.6.7
ARG CABAL_VERSION=3.16.1.0
ARG LIBSODIUM_REV=dbb48cce5429cb6585c9034f002568964f1ce567
ARG SECP256K1_REV=acf5c55ae6a94e5ca847e07def40427547876101
ARG BLST_REV=6d960cd05d6fe2b5bc9ba161edf0c1a131b87c4c
ARG BLST_VERSION=0.3.15

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    CABAL_DIR=/root/.cabal \
    PATH=/root/.ghcup/bin:/root/.cabal/bin:/root/.local/bin:${PATH} \
    PKG_CONFIG_PATH=/usr/local/lib/pkgconfig \
    LD_LIBRARY_PATH=/usr/local/lib

# Every apt package from one snapshot.debian.org timestamp.
RUN printf '%s\n' \
      'Types: deb' \
      "URIs: http://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}" \
      'Suites: bookworm bookworm-updates' 'Components: main' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
      'Check-Valid-Until: no' '' \
      'Types: deb' \
      "URIs: http://snapshot.debian.org/archive/debian-security/${DEBIAN_SNAPSHOT}" \
      'Suites: bookworm-security' 'Components: main' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
      'Check-Valid-Until: no' \
      > /etc/apt/sources.list.d/debian.sources
RUN apt-get update && apt-get install -y --no-install-recommends \
      autoconf automake autotools-dev build-essential ca-certificates curl git jq \
      libffi-dev libgmp-dev libncurses-dev libnuma-dev libssl-dev \
      libsystemd-dev libtinfo-dev libtool pkg-config xz-utils \
      zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

# libsodium with the VRF extension (IOG fork), as the node links it.
RUN git clone https://github.com/IntersectMBO/libsodium /src/libsodium \
    && cd /src/libsodium && git checkout ${LIBSODIUM_REV} \
    && DO_NOT_UPDATE_CONFIG_SCRIPTS=1 ./autogen.sh \
    && cp /usr/share/misc/config.guess /usr/share/misc/config.sub build-aux/ \
    && ./configure --prefix=/usr/local \
    && make -j4 && make install && rm -rf /src/libsodium

# secp256k1 with the Schnorr and extrakeys modules (cardano-crypto-class).
RUN git clone https://github.com/bitcoin-core/secp256k1 /src/secp256k1 \
    && cd /src/secp256k1 && git checkout ${SECP256K1_REV} \
    && ./autogen.sh \
    && ./configure --prefix=/usr/local --enable-module-schnorrsig \
         --enable-module-extrakeys --enable-experimental \
    && make -j4 && make install && rm -rf /src/secp256k1

# blst (BLS12-381); upstream ships no pkg-config file, so write one.
RUN git clone https://github.com/supranational/blst /src/blst \
    && cd /src/blst && git checkout ${BLST_REV} && ./build.sh \
    && install -m 644 libblst.a /usr/local/lib/ \
    && install -m 644 bindings/blst.h bindings/blst_aux.h bindings/blst.hpp \
         /usr/local/include/ \
    && printf '%s\n' \
         'prefix=/usr/local' 'exec_prefix=${prefix}' \
         'libdir=${exec_prefix}/lib' 'includedir=${prefix}/include' '' \
         'Name: libblst' 'Description: Multilingual BLS12-381 signature library' \
         'URL: https://github.com/supranational/blst' \
         "Version: ${BLST_VERSION}" \
         'Cflags: -I${includedir}' 'Libs: -L${libdir} -lblst' \
         > /usr/local/lib/pkgconfig/libblst.pc \
    && rm -rf /src/blst && ldconfig

# GHC and cabal-install through ghcup (native aarch64 or x86_64 bindists).
RUN arch="$(uname -m)" \
    && curl --proto '=https' --tlsv1.2 -fsSL \
         "https://downloads.haskell.org/~ghcup/${arch}-linux-ghcup" \
         -o /usr/local/bin/ghcup \
    && chmod +x /usr/local/bin/ghcup \
    && ghcup install ghc ${GHC_VERSION} --set \
    && ghcup install cabal ${CABAL_VERSION} --set \
    && ghcup gc --profiling-libs --share-dir --hls-no-ghc --cache --tmpdirs \
    && ghc --version && cabal --version

# liburing: blockio (an ouroboros-consensus dependency) selects its io_uring
# backend when liburing is present, as on the node's own CI runners
# (input-output-hk/actions base installs liburing-dev). The oracle does not
# link it, but the solver must see it to reproduce the node's build plan.
RUN apt-get update && apt-get install -y --no-install-recommends liburing-dev \
    && rm -rf /var/lib/apt/lists/*

############################################################################
FROM toolchain AS deps

WORKDIR /oracle
# Only the files that decide the build plan: editing the oracle's source
# does not invalidate this layer.
COPY cabal.project cabal.project.freeze ledger-oracle.cabal ./
RUN cabal update
# The dependency build runs against a BuildKit cache mount, so a failed or
# interrupted build keeps every package it finished; the store is then
# snapshotted into the image layer (same absolute path, so the package
# database stays valid). -j4 needs about 8 GB of memory; more parallel GHCs
# run out of memory on the ledger packages.
RUN --mount=type=cache,id=ledger-oracle-cabal-store,target=/root/.cabal/store \
    cabal build lib:ledger-oracle --only-dependencies -j4 \
    && cp -a /root/.cabal/store /root/.cabal/store.snapshot
RUN rmdir /root/.cabal/store 2>/dev/null || rm -rf /root/.cabal/store; \
    mv /root/.cabal/store.snapshot /root/.cabal/store

############################################################################
FROM deps AS build

COPY app ./app
COPY src ./src
RUN cabal build exe:ledger-oracle -j4 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:ledger-oracle)" /out/ledger-oracle \
    && strip /out/ledger-oracle \
    && /out/ledger-oracle --version

############################################################################
# Storage-model traces (m7.0.10b, README.md "Storage-model traces"). Not part
# of the default (runtime) image: build with --target storage-traces. These
# stages come before `runtime` so the default target and its image ID stay
# as pinned.
FROM deps AS storage-traces-deps

# The exporter's plan is the oracle's (storage-traces.project imports
# cabal.project and the freeze file) plus the test libraries storage-test
# links: unstable-consensus-testlib, QuickCheck, tasty. -j2: the testlib is
# large and the oracle's packages are already in the store.
COPY storage-traces.project ./
COPY storage-traces/storage-traces.cabal ./storage-traces/
RUN mkdir -p storage-traces/app storage-traces/storage-test \
    && cabal build exe:storage-traces --project-file=storage-traces.project \
         --only-dependencies -j2

############################################################################
FROM storage-traces-deps AS storage-traces-build

# Haskell's own storage-test module, from the ouroboros-consensus 5.5.0.0
# tarball that `cabal update` / the deps stage fetched from CHaP (the index
# signature covers its hash) and the library is built from. It is
# byte-identical to vendor/ouroboros-consensus at 88ae3dbc; the SHA-256 is
# checked here and, against the vendored file, by
# tests/conformance/storage/test_chaindb_paths_vectors.py. The only edit
# drops the export list `(tests)` so the exporter can import ReachableSetup
# and its generators; the build fails if anything else would change.
ARG CONSENSUS_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-consensus/5.5.0.0/ouroboros-consensus-5.5.0.0.tar.gz
ARG PATHS_TEST=ouroboros-consensus-5.5.0.0/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/Paths.hs
ARG PATHS_TEST_SHA256=8bfcbe0084953c5e357e077eddfd96407f47b0ba0f0b5a6ff6593cc528763393
RUN mkdir -p /tmp/consensus storage-traces/storage-test/Test/Ouroboros/Storage/ChainDB \
    && tar -xzf "${CONSENSUS_TARBALL}" -C /tmp/consensus "${PATHS_TEST}" \
    && echo "${PATHS_TEST_SHA256}  /tmp/consensus/${PATHS_TEST}" | sha256sum -c - \
    && sed 's/^module Test\.Ouroboros\.Storage\.ChainDB\.Paths (tests) where$/module Test.Ouroboros.Storage.ChainDB.Paths where/' \
         "/tmp/consensus/${PATHS_TEST}" \
         > storage-traces/storage-test/Test/Ouroboros/Storage/ChainDB/Paths.hs \
    && test "$(diff "/tmp/consensus/${PATHS_TEST}" storage-traces/storage-test/Test/Ouroboros/Storage/ChainDB/Paths.hs | grep -c '^[<>]')" = 2 \
    && rm -rf /tmp/consensus
COPY storage-traces/app ./storage-traces/app
RUN cabal build exe:storage-traces --project-file=storage-traces.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:storage-traces --project-file=storage-traces.project)" /out/storage-traces \
    && strip /out/storage-traces \
    && /out/storage-traces --version \
    && /out/storage-traces tasty --quickcheck-tests 1000 --quickcheck-replay 20261222

############################################################################
FROM ${DEBIAN_IMAGE} AS storage-traces

ARG DEBIAN_SNAPSHOT
# Every apt package from one snapshot.debian.org timestamp.
RUN printf '%s\n' \
      'Types: deb' \
      "URIs: http://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}" \
      'Suites: bookworm bookworm-updates' 'Components: main' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
      'Check-Valid-Until: no' '' \
      'Types: deb' \
      "URIs: http://snapshot.debian.org/archive/debian-security/${DEBIAN_SNAPSHOT}" \
      'Suites: bookworm-security' 'Components: main' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
      'Check-Valid-Until: no' \
      > /etc/apt/sources.list.d/debian.sources
# What `ldd storage-traces` lists beyond libc (libsodium and secp256k1 are
# copied from the build stage below).
RUN apt-get update && apt-get install -y --no-install-recommends \
      libgmp10 libstdc++6 zlib1g \
    && rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log \
         /var/cache/debconf/*-old /var/lib/dpkg/*-old /var/cache/ldconfig/aux-cache
COPY --from=storage-traces-build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=storage-traces-build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=storage-traces-build /out/storage-traces /usr/local/bin/storage-traces
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && storage-traces --version

LABEL org.opencontainers.image.title="vibe-node storage-traces" \
      org.opencontainers.image.description="Exports ouroboros-consensus 5.5.0.0 storage-test models (cardano-node 11.2.4) as JSONL vectors" \
      org.opencontainers.image.version="11.2.4"

ENTRYPOINT ["storage-traces"]
CMD ["--version"]

############################################################################
# HFC history vectors (m7.3.4, README.md "HFC history vectors"). Not part of
# the default (runtime) image: build with --target hfc-history. Like the
# storage-traces stages, these come before `runtime`, so the default target
# and its pinned image ID stay as they are.
FROM deps AS hfc-history-deps

# The exporter's plan is the oracle's (hfc-history.project imports
# cabal.project and the freeze file) plus QuickCheck, which the 11.2.4 plan
# pins (2.18.0.0) and Infra.hs needs.
COPY hfc-history.project ./
COPY hfc-history/hfc-history.cabal ./hfc-history/
RUN mkdir -p hfc-history/app hfc-history/consensus-test \
    && cabal build exe:hfc-history --project-file=hfc-history.project \
         --only-dependencies -j2

############################################################################
FROM hfc-history-deps AS hfc-history-build

# Haskell's own hard-fork history test generators, from the
# ouroboros-consensus 5.5.0.0 tarball the library is built from. The deps
# stage's store already holds the library, so cabal may not have kept the
# tarball: it is fetched from CHaP when missing and checked against the
# SHA-256 in CHaP's signed index (01-index.tar, which `cabal update`
# verified) and against the pin below. Infra.hs is compiled unchanged; its
# SHA-256 is checked here and, against the vendored file, by
# tests/conformance/consensus/test_hfc_history_vectors.py.
ARG CONSENSUS_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-consensus/5.5.0.0/ouroboros-consensus-5.5.0.0.tar.gz
ARG CONSENSUS_TARBALL_SHA256=d0cfbdb5e4ba5608e93d0e54810609be39b0bbaf6a9f4a21fefe9506a1fa3a92
ARG INFRA_TEST=ouroboros-consensus-5.5.0.0/ouroboros-consensus/test/consensus-test/Test/Consensus/HardFork/Infra.hs
ARG INFRA_TEST_SHA256=51924c36a4a5a2ef5681768b5b33d917f7eae48e33a221703522140ab37b3785
RUN index_sha="$(tar -xOf /root/.cabal/packages/cardano-haskell-packages/01-index.tar \
         ouroboros-consensus/5.5.0.0/package.json \
       | jq -r '.signed.targets["<repo>/package/ouroboros-consensus-5.5.0.0.tar.gz"].hashes.sha256')" \
    && test "${index_sha}" = "${CONSENSUS_TARBALL_SHA256}" \
    && if [ ! -f "${CONSENSUS_TARBALL}" ]; then \
         mkdir -p "$(dirname "${CONSENSUS_TARBALL}")" \
         && curl --proto '=https' --tlsv1.2 -fsSL \
              https://chap.intersectmbo.org/package/ouroboros-consensus-5.5.0.0.tar.gz \
              -o "${CONSENSUS_TARBALL}"; \
       fi \
    && echo "${CONSENSUS_TARBALL_SHA256}  ${CONSENSUS_TARBALL}" | sha256sum -c - \
    && mkdir -p /tmp/consensus hfc-history/consensus-test/Test/Consensus/HardFork \
    && tar -xzf "${CONSENSUS_TARBALL}" -C /tmp/consensus "${INFRA_TEST}" \
    && echo "${INFRA_TEST_SHA256}  /tmp/consensus/${INFRA_TEST}" | sha256sum -c - \
    && cp "/tmp/consensus/${INFRA_TEST}" hfc-history/consensus-test/Test/Consensus/HardFork/Infra.hs \
    && rm -rf /tmp/consensus
COPY hfc-history/app ./hfc-history/app
RUN cabal build exe:hfc-history --project-file=hfc-history.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:hfc-history --project-file=hfc-history.project)" /out/hfc-history \
    && strip /out/hfc-history \
    && /out/hfc-history --version

############################################################################
FROM ${DEBIAN_IMAGE} AS hfc-history

ARG DEBIAN_SNAPSHOT
# Every apt package from one snapshot.debian.org timestamp.
RUN printf '%s\n' \
      'Types: deb' \
      "URIs: http://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}" \
      'Suites: bookworm bookworm-updates' 'Components: main' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
      'Check-Valid-Until: no' '' \
      'Types: deb' \
      "URIs: http://snapshot.debian.org/archive/debian-security/${DEBIAN_SNAPSHOT}" \
      'Suites: bookworm-security' 'Components: main' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
      'Check-Valid-Until: no' \
      > /etc/apt/sources.list.d/debian.sources
# What `ldd hfc-history` lists beyond libc (libsodium and secp256k1 are
# copied from the build stage below).
RUN apt-get update && apt-get install -y --no-install-recommends \
      libgmp10 libstdc++6 zlib1g \
    && rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log \
         /var/cache/debconf/*-old /var/lib/dpkg/*-old /var/cache/ldconfig/aux-cache
COPY --from=hfc-history-build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=hfc-history-build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=hfc-history-build /out/hfc-history /usr/local/bin/hfc-history
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && hfc-history --version

LABEL org.opencontainers.image.title="vibe-node hfc-history" \
      org.opencontainers.image.description="Exports ouroboros-consensus 5.5.0.0 hard-fork history answers (cardano-node 11.2.4) as JSONL vectors" \
      org.opencontainers.image.version="11.2.4"

ENTRYPOINT ["hfc-history"]
CMD ["--version"]

############################################################################
FROM ${DEBIAN_IMAGE} AS runtime

ARG DEBIAN_SNAPSHOT
# Every apt package from one snapshot.debian.org timestamp.
RUN printf '%s\n' \
      'Types: deb' \
      "URIs: http://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}" \
      'Suites: bookworm bookworm-updates' 'Components: main' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
      'Check-Valid-Until: no' '' \
      'Types: deb' \
      "URIs: http://snapshot.debian.org/archive/debian-security/${DEBIAN_SNAPSHOT}" \
      'Suites: bookworm-security' 'Components: main' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
      'Check-Valid-Until: no' \
      > /etc/apt/sources.list.d/debian.sources

# liburing2: blockio-uring, linked through ouroboros-consensus's lsm
# sublibrary (a dependency of unstable-cardano-tools, which reads the node
# configuration for load_snapshot). libstdc++6: the lsm-tree C++ bits.
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates libffi8 libgmp10 libnuma1 libsystemd0 libtinfo6 \
      liburing2 libstdc++6 zlib1g \
    && rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log \
         /var/cache/debconf/*-old /var/lib/dpkg/*-old /var/cache/ldconfig/aux-cache
COPY --from=build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=build /out/ledger-oracle /usr/local/bin/ledger-oracle
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && ledger-oracle --version

LABEL org.opencontainers.image.title="vibe-node ledger-oracle" \
      org.opencontainers.image.description="Decode and ledger-state oracle linking the cardano-node 11.2.4 ledger and consensus libraries" \
      org.opencontainers.image.version="11.2.4"

ENTRYPOINT ["ledger-oracle"]
CMD ["serve"]
