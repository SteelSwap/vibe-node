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
# Two stages build Haskell's own gen-header (README.md, "Header generator
# (gen-header)") and our seeded exporter of its generator; the runtime image
# carries both next to ledger-oracle, run with --entrypoint gen-header or
# --entrypoint gen-header-seeded:
#   gen-header-deps   gen-header's two extra libraries, on top of deps
#   gen-header-build  ouroboros-consensus 5.5.0.0's gen-header sources,
#                     compiled unchanged, and gen-header/seeded/Main.hs
#
# Three more stages build the storage-traces exporter (README.md,
# "Storage-model traces"); they are only built with --target storage-traces
# and do not change the runtime image:
#   storage-traces-deps   the exporter's extra test libraries, on top of deps
#   storage-traces-build  Haskell's storage-test Paths, LedgerDB StateMachine
#                         and GcSchedule modules + the exporter
#   storage-traces        a slim image with the exporter
#
# Three more build the consensus-traces exporter (README.md, "Consensus
# traces", m7.3.5); they are only built with --target consensus-traces and
# change neither image above:
#   consensus-traces-deps   the exporter's extra test libraries, on top of deps
#   consensus-traces-build  Haskell's protocol-test SelectView module + the exporter
#   consensus-traces        a slim image with the exporter
#
# Three more build the hfc-history exporter (README.md, "HFC history
# vectors", m7.3.4); they are only built with --target hfc-history:
#   hfc-history-deps        the exporter's extra test libraries, on top of deps
#   hfc-history-build       Haskell's consensus-test HardFork Infra module + the exporter
#   hfc-history             a slim image with the exporter
#
# Where each pin comes from (vendor/cardano-node is cardano-node 11.2.4):
#   GHC 9.6.7        vendor/cardano-node/nix/haskell.nix:26 (compiler-nix-name
#                    "ghc967", the compiler of the release binaries) and
#                    .github/workflows/haskell.yml:44 (ghc-stable "9.6.7")
#   cabal 3.16.1.0   vendor/cardano-node/.github/workflows/haskell.yml:45
#   ghcup 0.2.7.1    the installer only (not a node pin): the release the
#                    unversioned download served for the earlier builds,
#                    pinned by URL and SHA-256 since m7.5.7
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
ARG GHCUP_VERSION=0.2.7.1
ARG GHCUP_SHA256_AARCH64=0b0645c5b5008e1ee86b1f4cf416b4439521694ab79dd80e871b7fc7affd9c76
ARG GHCUP_SHA256_X86_64=d083ff040b5113d65189f2ee1e86d71ce6561c12d270cddb225a4d788a79d0cc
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
# ghcup itself is pinned: the versioned download and its SHA-256, from
# https://downloads.haskell.org/~ghcup/${GHCUP_VERSION}/SHA256SUMS.
RUN arch="$(uname -m)" \
    && case "${arch}" in \
         aarch64) ghcup_sha256="${GHCUP_SHA256_AARCH64}" ;; \
         x86_64) ghcup_sha256="${GHCUP_SHA256_X86_64}" ;; \
         *) echo "no pinned ghcup for ${arch}" >&2; exit 1 ;; \
       esac \
    && curl --proto '=https' --tlsv1.2 -fsSL \
         "https://downloads.haskell.org/~ghcup/${GHCUP_VERSION}/${arch}-linux-ghcup-${GHCUP_VERSION}" \
         -o /usr/local/bin/ghcup \
    && echo "${ghcup_sha256}  /usr/local/bin/ghcup" | sha256sum -c - \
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
# links: unstable-consensus-testlib, QuickCheck, tasty, fs-sim and (pass 2,
# not in the freeze; pinned in storage-traces.project) quickcheck-dynamic.
# -j2: the testlib is large and the oracle's packages are already in the
# store.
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
# Pass 2: storage-test's LedgerDB state machine and its TestBlock, from the
# same tarball, checked by SHA-256 (and against vendor/ouroboros-consensus by
# tests/conformance/storage/test_ledger_db_v2_vectors.py). The only edits
# drop the export lists, `(tests)` and the five-line `( TestBlock ... )`, so
# that the exporter can import the Model, its Action constructors, perform's
# environment and the block generator; the build fails if anything else
# would change. The library modules the traces exercise (the V2 LedgerDB,
# its forker and in-memory backend, the LedgerDB API and the testlib
# TestBlock) are checked too: they are the sources the library was built from.
ARG LDB_SM_TEST=ouroboros-consensus-5.5.0.0/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/LedgerDB/StateMachine.hs
ARG LDB_SM_TEST_SHA256=2adfb89e2aa8863b007a21a944f97606fe81ee69c8c76d93f8467cc662ba91d3
ARG LDB_TB_TEST=ouroboros-consensus-5.5.0.0/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/LedgerDB/StateMachine/TestBlock.hs
ARG LDB_TB_TEST_SHA256=6b1a1ccd2cc87df9112d120c01693149d09b66da7587c5ef44ad906fb0c8059e
ARG LDB_LIB=ouroboros-consensus-5.5.0.0/ouroboros-consensus/src
RUN mkdir -p /tmp/consensus storage-traces/storage-test/Test/Ouroboros/Storage/LedgerDB/StateMachine \
    && tar -xzf "${CONSENSUS_TARBALL}" -C /tmp/consensus "${LDB_SM_TEST}" "${LDB_TB_TEST}" "${LDB_LIB}" \
    && echo "${LDB_SM_TEST_SHA256}  /tmp/consensus/${LDB_SM_TEST}" | sha256sum -c - \
    && echo "${LDB_TB_TEST_SHA256}  /tmp/consensus/${LDB_TB_TEST}" | sha256sum -c - \
    && cd "/tmp/consensus/${LDB_LIB}" \
    && printf '%s\n' \
         '6f53489865ca71208ea4026ab9616cf239730bbd4c08ba9fd56e3f2346268566  ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2.hs' \
         'e6af651976528029385a352ce9da4abcba10dd9903e54afaaf8064d82ca0a03a  ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs' \
         '143e89b36c91007bc7f802f70992f60739f5d8792b25a7baa7696302cf600319  ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs' \
         '5dd051f1a35694df26b121faa12b9949726372880f2df0a29963b08b51b13b99  ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs' \
         '6ab6fd3554b06c7632f739aeee8a8b8db7f234c78c498ba3e02285eea6eda253  ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs' \
         '562fb49a78c8ff7309369487cbe53c3ea02a562e149fa05a40ab6ff73c051c6d  ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Forker.hs' \
         '757eb5ee20402606e696adbf8f548b85533664c51edd875fed0b266dc1637d74  unstable-consensus-testlib/Test/Util/TestBlock.hs' \
       | sha256sum -c - \
    && cd /oracle \
    && sed 's/^module Test\.Ouroboros\.Storage\.LedgerDB\.StateMachine (tests) where$/module Test.Ouroboros.Storage.LedgerDB.StateMachine where/' \
         "/tmp/consensus/${LDB_SM_TEST}" \
         > storage-traces/storage-test/Test/Ouroboros/Storage/LedgerDB/StateMachine.hs \
    && test "$(diff "/tmp/consensus/${LDB_SM_TEST}" storage-traces/storage-test/Test/Ouroboros/Storage/LedgerDB/StateMachine.hs | grep -c '^[<>]')" = 2 \
    && sed '/^module Test\.Ouroboros\.Storage\.LedgerDB\.StateMachine\.TestBlock$/,/^  ) where$/c module Test.Ouroboros.Storage.LedgerDB.StateMachine.TestBlock where' \
         "/tmp/consensus/${LDB_TB_TEST}" \
         > storage-traces/storage-test/Test/Ouroboros/Storage/LedgerDB/StateMachine/TestBlock.hs \
    && { diff "/tmp/consensus/${LDB_TB_TEST}" storage-traces/storage-test/Test/Ouroboros/Storage/LedgerDB/StateMachine/TestBlock.hs \
           > /tmp/tb.diff; test $? = 1; } \
    && printf '%s\n' '17,22c17' \
         '< module Test.Ouroboros.Storage.LedgerDB.StateMachine.TestBlock' \
         '<   ( TestBlock' '<   , extLedgerDbConfig' '<   , genBlocks' '<   , genesis' '<   ) where' \
         '---' '> module Test.Ouroboros.Storage.LedgerDB.StateMachine.TestBlock where' \
       | cmp - /tmp/tb.diff \
    && rm -rf /tmp/consensus /tmp/tb.diff
# Pass 4 (m7.6.7a): storage-test's GcSchedule test (its model of the
# VolatileDB GC schedule and runGcSchedule, which runs the library's real
# GcSchedule in io-sim), from the same tarball, checked by SHA-256 together
# with the library module it runs (Impl/Background.hs), and again against
# vendor/ouroboros-consensus by
# packages/vibe-cardano/tests/storage/chain_db/test_gc_schedule.py. The only
# edit drops the export list `( example, tests )` so that the exporter can
# use TestSetup, the model and runGcSchedule; the build fails if anything
# else would change.
ARG GC_TEST=ouroboros-consensus-5.5.0.0/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/GcSchedule.hs
ARG GC_TEST_SHA256=ff18518c71cf31b76755a64605e1e16bfa4e7d6c0c230f6c63f365816e0e78f3
ARG GC_LIB=ouroboros-consensus-5.5.0.0/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs
ARG GC_LIB_SHA256=7d8616901bc6df82ed1e300e83585dad2998f5055ac1e1d8adf7f8286b2478f3
RUN mkdir -p /tmp/consensus \
    && tar -xzf "${CONSENSUS_TARBALL}" -C /tmp/consensus "${GC_TEST}" "${GC_LIB}" \
    && echo "${GC_TEST_SHA256}  /tmp/consensus/${GC_TEST}" | sha256sum -c - \
    && echo "${GC_LIB_SHA256}  /tmp/consensus/${GC_LIB}" | sha256sum -c - \
    && sed '/^module Test\.Ouroboros\.Storage\.ChainDB\.GcSchedule$/,/^  ) where$/c module Test.Ouroboros.Storage.ChainDB.GcSchedule where' \
         "/tmp/consensus/${GC_TEST}" \
         > storage-traces/storage-test/Test/Ouroboros/Storage/ChainDB/GcSchedule.hs \
    && { diff "/tmp/consensus/${GC_TEST}" storage-traces/storage-test/Test/Ouroboros/Storage/ChainDB/GcSchedule.hs \
           > /tmp/gc.diff; test $? = 1; } \
    && printf '%s\n' '18,21c18' \
         '< module Test.Ouroboros.Storage.ChainDB.GcSchedule' \
         '<   ( example' '<   , tests' '<   ) where' \
         '---' '> module Test.Ouroboros.Storage.ChainDB.GcSchedule where' \
       | cmp - /tmp/gc.diff \
    && rm -rf /tmp/consensus /tmp/gc.diff
COPY storage-traces/app ./storage-traces/app
# The last commands run Haskell's own InMemV2 property (StateMachine.hs:88-89:
# 100,000 tests, its withNumTests overrides tasty's count) and its GcSchedule
# tree (GcSchedule.hs:49-57: queueLength, overlap, unnecessaryOverlap,
# model vs impl; 1,000 tests each) on fixed seeds.
RUN cabal build exe:storage-traces --project-file=storage-traces.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:storage-traces --project-file=storage-traces.project)" /out/storage-traces \
    && strip /out/storage-traces \
    && /out/storage-traces --version \
    && /out/storage-traces tasty --quickcheck-tests 1000 --quickcheck-replay 20261222 \
    && /out/storage-traces tasty-ledgerdb -p InMemV2 --quickcheck-replay 20261222 \
    && /out/storage-traces tasty-gc-schedule --quickcheck-tests 1000 --quickcheck-replay 20261225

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
# copied from the build stage below). liburing2: pass 2's LedgerDB
# StateMachine module imports the LSM backend, which links blockio-uring;
# the exporter never runs that backend.
RUN apt-get update && apt-get install -y --no-install-recommends \
      libgmp10 libstdc++6 liburing2 zlib1g \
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
# Consensus traces (m7.3.5, README.md "Consensus traces"). Not part of the
# default (runtime) image: build with --target consensus-traces. Like the
# storage-traces stages, these come before `runtime` so the default target
# and its image ID stay as pinned.
FROM deps AS consensus-traces-deps

# The exporter's plan is the oracle's (consensus-traces.project imports
# cabal.project and the freeze file) plus the test libraries protocol-test's
# SelectView module needs: unstable-consensus-testlib, the testlibs of
# cardano-crypto-class and cardano-slotting (the Arbitrary instances of the
# issuer keys and of SlotNo), QuickCheck, tasty.
COPY consensus-traces.project ./
COPY consensus-traces/consensus-traces.cabal ./consensus-traces/
RUN mkdir -p consensus-traces/app consensus-traces/protocol-test \
    && cabal build exe:consensus-traces --project-file=consensus-traces.project \
         --only-dependencies -j2

############################################################################
FROM consensus-traces-deps AS consensus-traces-build

# Haskell's own protocol-test module, from the ouroboros-consensus 5.5.0.0
# tarball that `cabal update` / the deps stage fetched from CHaP (the index
# signature covers its hash) and the library is built from. It is compiled
# unchanged: the SHA-256 is checked here and, against the vendored file, by
# tests/conformance/consensus/test_chain_order_vectors.py. The exporter only
# imports its `tests` tree and its Arbitrary instances.
ARG CONSENSUS_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-consensus/5.5.0.0/ouroboros-consensus-5.5.0.0.tar.gz
ARG SELECT_VIEW_TEST=ouroboros-consensus-5.5.0.0/ouroboros-consensus-protocol/test/protocol-test/Test/Consensus/Protocol/Praos/SelectView.hs
ARG SELECT_VIEW_TEST_SHA256=c0ca2a939198f556eb813e874155f74f4d20d3e46f837e17d2ccf49af75f235f
RUN mkdir -p /tmp/consensus consensus-traces/protocol-test/Test/Consensus/Protocol/Praos \
    && tar -xzf "${CONSENSUS_TARBALL}" -C /tmp/consensus "${SELECT_VIEW_TEST}" \
    && echo "${SELECT_VIEW_TEST_SHA256}  /tmp/consensus/${SELECT_VIEW_TEST}" | sha256sum -c - \
    && cp "/tmp/consensus/${SELECT_VIEW_TEST}" consensus-traces/protocol-test/Test/Consensus/Protocol/Praos/SelectView.hs \
    && rm -rf /tmp/consensus
COPY consensus-traces/app ./consensus-traces/app
RUN cabal build exe:consensus-traces --project-file=consensus-traces.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:consensus-traces --project-file=consensus-traces.project)" /out/consensus-traces \
    && strip /out/consensus-traces \
    && /out/consensus-traces --version \
    && /out/consensus-traces tasty --quickcheck-tests 1000 --quickcheck-replay 20261222

############################################################################
FROM ${DEBIAN_IMAGE} AS consensus-traces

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
# What `ldd consensus-traces` lists beyond libc (libsodium and secp256k1 are
# copied from the build stage below).
RUN apt-get update && apt-get install -y --no-install-recommends \
      libgmp10 libstdc++6 zlib1g \
    && rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log \
         /var/cache/debconf/*-old /var/lib/dpkg/*-old /var/cache/ldconfig/aux-cache
COPY --from=consensus-traces-build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=consensus-traces-build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=consensus-traces-build /out/consensus-traces /usr/local/bin/consensus-traces
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && consensus-traces --version

LABEL org.opencontainers.image.title="vibe-node consensus-traces" \
      org.opencontainers.image.description="Exports ouroboros-consensus 5.5.0.0 Praos chain-order answers (cardano-node 11.2.4) as JSONL vectors" \
      org.opencontainers.image.version="11.2.4"

ENTRYPOINT ["consensus-traces"]
CMD ["--version"]

############################################################################
# Header generator (m7.0.10c, README.md "Header generator (gen-header)").
# Haskell's own `executable gen-header` (ouroboros-consensus.cabal:2216-2232),
# built against this plan and copied into the runtime image below.
FROM deps AS gen-header-deps

# gen-header's plan is the oracle's (gen-header.project imports cabal.project
# and the freeze file) plus its two extra libraries, optparse-applicative
# 0.19.0.0 and with-utf8 1.1.0.0, both pinned by the 11.2.4 freeze file.
COPY gen-header.project ./
COPY gen-header/gen-header.cabal ./gen-header/
RUN mkdir -p gen-header/app gen-header/consensus-app gen-header/seeded \
    && cabal build exe:gen-header exe:gen-header-seeded --project-file=gen-header.project \
         --only-dependencies -j2

############################################################################
FROM gen-header-deps AS gen-header-build

# gen-header's two source files, from the ouroboros-consensus 5.5.0.0 tarball
# the library is built from (fetched from CHaP when cabal did not keep it,
# and checked against the SHA-256 in CHaP's signed index, as in
# hfc-history-build). They are compiled unchanged; their SHA-256 is checked
# here and, against the vendored files, by
# tests/conformance/consensus/test_genheader_client.py. The library modules
# whose code answers (Cardano.Tools.Headers: run and validate; the Praos
# header generators, Mutation and expectedError; Praos's
# doValidateKESSignature and doValidateVRFSignature) are checked too: they
# are the sources the library in the store was built from.
ARG CONSENSUS_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-consensus/5.5.0.0/ouroboros-consensus-5.5.0.0.tar.gz
ARG CONSENSUS_TARBALL_SHA256=d0cfbdb5e4ba5608e93d0e54810609be39b0bbaf6a9f4a21fefe9506a1fa3a92
ARG GEN_HEADER_APP=ouroboros-consensus-5.5.0.0/ouroboros-consensus-cardano/app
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
    && mkdir -p /tmp/consensus gen-header/consensus-app/GenHeader \
    && tar -xzf "${CONSENSUS_TARBALL}" -C /tmp/consensus ouroboros-consensus-5.5.0.0 \
    && cd /tmp/consensus/ouroboros-consensus-5.5.0.0 \
    && printf '%s\n' \
         'b3c99ee113a65291396d859d7d6c9741b512245cbbdb8123f43f737a7fe5939c  ouroboros-consensus-cardano/app/gen-header.hs' \
         '8445e3368e1f377e0922f9b19fa9cfa5ab69588822a72908b601dc887e19f4ee  ouroboros-consensus-cardano/app/GenHeader/Parsers.hs' \
         '21187f3b0dc09ed7b68a23ad1ddaaef168859093667a81acb43e57d0c1caf93a  ouroboros-consensus-cardano/src/unstable-cardano-tools/Cardano/Tools/Headers.hs' \
         '2fbc765f87da316cb5d5a8508da13307a2fca66208995fc11bb39c04ebcef3aa  ouroboros-consensus-protocol/src/unstable-protocol-testlib/Test/Ouroboros/Consensus/Protocol/Praos/Header.hs' \
         '762e9bf1525402c759ad57f498dda8347b89d88ff5e7c14a9989042c0b908e6f  ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs' \
       | sha256sum -c - \
    && cd /oracle \
    && cp /tmp/consensus/${GEN_HEADER_APP}/gen-header.hs gen-header/consensus-app/gen-header.hs \
    && cp /tmp/consensus/${GEN_HEADER_APP}/GenHeader/Parsers.hs gen-header/consensus-app/GenHeader/Parsers.hs \
    && rm -rf /tmp/consensus
COPY gen-header/app ./gen-header/app
COPY gen-header/seeded ./gen-header/seeded
# --help prints Haskell's progDesc with the linked ouroboros-consensus
# version (optparse-applicative reflows it, hence the tr); gen-header.versions.json records the versions the plan resolved
# (the Python client reads it, vibe.tools.oracle.genheader.version).
# gen-header-seeded must print the same bytes for the same seed, different
# bytes for another seed, and output Haskell's validate calls Valid.
RUN cabal build exe:gen-header exe:gen-header-seeded --project-file=gen-header.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:gen-header --project-file=gen-header.project)" /out/gen-header \
    && cp "$(cabal list-bin exe:gen-header-seeded --project-file=gen-header.project)" /out/gen-header-seeded \
    && strip /out/gen-header /out/gen-header-seeded \
    && /out/gen-header --help | tr -s ' \n' '  ' | grep -q 'version: 5\.5\.0\.0' \
    && jq -S '{compiler: ."compiler-id", \
               packages: ([."install-plan"[] \
                           | select(."pkg-name" == ("ouroboros-consensus", "cardano-protocol", \
                                    "cardano-protocol-tpraos", "cardano-ledger-core", \
                                    "cardano-ledger-binary", "cardano-crypto-class", \
                                    "cardano-crypto-praos", "QuickCheck", \
                                    "optparse-applicative", "with-utf8")) \
                           | {(."pkg-name"): ."pkg-version"}] | add)}' \
         dist-newstyle/cache/plan.json > /out/gen-header.versions.json \
    && cat /out/gen-header.versions.json \
    && test "$(/out/gen-header generate --count 12 | /out/gen-header validate | wc -l)" = 12 \
    && /out/gen-header-seeded --seed 1 --count 12 > /tmp/seed1a.json \
    && /out/gen-header-seeded --seed 1 --count 12 > /tmp/seed1b.json \
    && /out/gen-header-seeded --seed 2 --count 12 > /tmp/seed2.json \
    && cmp /tmp/seed1a.json /tmp/seed1b.json \
    && ! cmp -s /tmp/seed1a.json /tmp/seed2.json \
    && test "$(/out/gen-header validate < /tmp/seed1a.json | grep -c '^Valid ')" = 12 \
    && rm /tmp/seed1a.json /tmp/seed1b.json /tmp/seed2.json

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
COPY --from=gen-header-build /out/gen-header /usr/local/bin/gen-header
COPY --from=gen-header-build /out/gen-header-seeded /usr/local/bin/gen-header-seeded
COPY --from=gen-header-build /out/gen-header.versions.json /usr/local/share/gen-header/versions.json
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && ledger-oracle --version \
    && gen-header --help | tr -s ' \n' '  ' | grep -q 'version: 5\.5\.0\.0' \
    && gen-header-seeded --seed 0 --count 1 | gen-header validate | grep -q '^Valid '

LABEL org.opencontainers.image.title="vibe-node ledger-oracle" \
      org.opencontainers.image.description="Decode and ledger-state oracle linking the cardano-node 11.2.4 ledger and consensus libraries" \
      org.opencontainers.image.version="11.2.4"

ENTRYPOINT ["ledger-oracle"]
CMD ["serve"]
