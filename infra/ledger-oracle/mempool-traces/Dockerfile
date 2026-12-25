# syntax=docker/dockerfile:1
#
# mempool-traces: Haskell's own mempool (ouroboros-consensus 5.5.0.0, the
# release cardano-node 11.2.4 links) over the unstable-mock-block UTxO
# ledger, driven by JSON scripts. A test oracle for vibe-node, not node code.
# See ../README.md, "Mempool traces (m7.8.7a)".
#
# Its own Dockerfile and image, built FROM the oracle's cached `deps` stage
# (../Dockerfile, `--target deps`): the ledger-oracle image and the other
# exporters are unchanged by it. Build from the repository root, natively:
#
#   docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
#     -f infra/ledger-oracle/mempool-traces/Dockerfile \
#     --output type=image,name=vibe-node/mempool-traces:11.2.4-m787a,rewrite-timestamp=true \
#     infra/ledger-oracle
#
# DEPS_IMAGE is a local tag of the deps stage built from ../cabal.project and
# ../cabal.project.freeze (the README records the deps image ID this build
# used). The containerd image store ends the build with
# `ERROR: exporter option "rewrite-timestamp" conflicts with "unpack"` after
# `naming to ... done`; the image is complete: compare the image ID.
#
# Stages:
#   mempool-traces-deps   the exporter's extra libraries (the mock block, the
#                         consensus testlib, io-sim, QuickCheck), on top of deps
#   mempool-traces-build  consensus-test's Test.Consensus.Mempool.Util from the
#                         5.5.0.0 tarball (SHA-256 checked) + the exporter
#   mempool-traces        a slim image with the exporter

ARG DEPS_IMAGE=vibe-node/ledger-oracle-deps:11.2.4-m7010
ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
ARG DEBIAN_SNAPSHOT=20261215T000000Z

############################################################################
FROM ${DEPS_IMAGE} AS mempool-traces-deps

WORKDIR /oracle
# The plan is the oracle's (mempool-traces.project imports cabal.project and
# the freeze file, copied again here so the build reads the repository's
# bytes) plus the libraries consensus-test's Mempool tests link.
COPY cabal.project cabal.project.freeze mempool-traces.project ./
COPY mempool-traces/mempool-traces.cabal ./mempool-traces/
RUN mkdir -p mempool-traces/app mempool-traces/consensus-test \
    && cabal build exe:mempool-traces --project-file=mempool-traces.project \
         --only-dependencies -j2

############################################################################
FROM mempool-traces-deps AS mempool-traces-build

# consensus-test's Test.Consensus.Mempool.Util, from the ouroboros-consensus
# 5.5.0.0 tarball that `cabal update` / the deps stage fetched from CHaP (the
# index signature covers its hash) and the library is built from. It is
# byte-identical to vendor/ouroboros-consensus at 88ae3dbc and compiled
# unchanged; tests/conformance/test_mempool_traces.py checks the same SHA-256
# against the vendored file. The library modules the traces exercise (the
# Mempool modules, SupportsMempool and the mock ledger) are checked too: they
# are the sources the library was built from.
ARG CONSENSUS_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-consensus/5.5.0.0/ouroboros-consensus-5.5.0.0.tar.gz
ARG UTIL_TEST=ouroboros-consensus-5.5.0.0/ouroboros-consensus/test/consensus-test/Test/Consensus/Mempool/Util.hs
ARG UTIL_TEST_SHA256=b91ce9f8fbf699f3c302f4e08505836f6ead48dbde63d12bf2a9e681f8556d43
ARG CONSENSUS_SRC=ouroboros-consensus-5.5.0.0/ouroboros-consensus/src
RUN mkdir -p /tmp/consensus mempool-traces/consensus-test/Test/Consensus/Mempool \
    && tar -xzf "${CONSENSUS_TARBALL}" -C /tmp/consensus "${UTIL_TEST}" "${CONSENSUS_SRC}" \
    && echo "${UTIL_TEST_SHA256}  /tmp/consensus/${UTIL_TEST}" | sha256sum -c - \
    && cd "/tmp/consensus/${CONSENSUS_SRC}" \
    && printf '%s\n' \
         'd19d931a360389946dd2e77d75ad21d665c579b926ecb140e07ed141a52e0396  ouroboros-consensus/Ouroboros/Consensus/Mempool/API.hs' \
         'c56b841ca4fa690fde1c64c99e6185df74df71d643bb716b3f58a26cb3ed6d4a  ouroboros-consensus/Ouroboros/Consensus/Mempool/Capacity.hs' \
         'ab6f1166dd53f55fcdc3fda6eded60241a4133109a5b87bfc447054fbe831970  ouroboros-consensus/Ouroboros/Consensus/Mempool/Init.hs' \
         '5f9ecf8ae5ff019915e05f1f514a7512c263d4ce2c4fb6db5e0699ffc5d37122  ouroboros-consensus/Ouroboros/Consensus/Mempool/Query.hs' \
         'a851fca23723e93fa6c648afa8191363feecb0e1d816b71cf909226c07e291f4  ouroboros-consensus/Ouroboros/Consensus/Mempool/TxSeq.hs' \
         '978c9a055971ce42aceb2eb407f232c7b952b74d6f67fc394faccedc3bf5996d  ouroboros-consensus/Ouroboros/Consensus/Mempool/Update.hs' \
         'df7fcdcad0f301d99c1cdd3a28fb43848b06e2dfbed385925a06e0d4679cd570  ouroboros-consensus/Ouroboros/Consensus/Mempool/Impl/Common.hs' \
         '01027df5e1853c47f6a8d2f88ccb3164842cf50f76a5fa746bb761a07a7889ff  ouroboros-consensus/Ouroboros/Consensus/Ledger/SupportsMempool.hs' \
         'c55cf66b73e68cab059470118861bc7b8407643a12f745df69edf67ec803929d  unstable-mock-block/Ouroboros/Consensus/Mock/Ledger/Block.hs' \
         'dbed602b992e4d1822c674a491f92e9e2225fcd5064857dd5d101dbeba2e6bdc  unstable-mock-block/Ouroboros/Consensus/Mock/Ledger/State.hs' \
         '233729e956e8af11ba02b32bb91bb6d64db6cce7cf4e0903a3d6d04e2441ce89  unstable-mock-block/Ouroboros/Consensus/Mock/Ledger/UTxO.hs' \
         '354b1ab1e827071e062163653dc20f56a25fb25ed94b5703efa5cf06119d8b90  unstable-mock-block/Ouroboros/Consensus/Mock/Ledger/Address.hs' \
       | sha256sum -c - \
    && cd /oracle \
    && cp "/tmp/consensus/${UTIL_TEST}" mempool-traces/consensus-test/Test/Consensus/Mempool/Util.hs \
    && rm -rf /tmp/consensus
COPY mempool-traces/app ./mempool-traces/app
RUN cabal build exe:mempool-traces --project-file=mempool-traces.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:mempool-traces --project-file=mempool-traces.project)" /out/mempool-traces \
    && strip /out/mempool-traces \
    && /out/mempool-traces --version

############################################################################
FROM ${DEBIAN_IMAGE} AS mempool-traces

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
# What `ldd mempool-traces` lists beyond libc (libsodium and secp256k1 are
# copied from the build stage below).
RUN apt-get update && apt-get install -y --no-install-recommends \
      libgmp10 libstdc++6 zlib1g \
    && rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log \
         /var/cache/debconf/*-old /var/lib/dpkg/*-old /var/cache/ldconfig/aux-cache
COPY --from=mempool-traces-build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=mempool-traces-build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=mempool-traces-build /out/mempool-traces /usr/local/bin/mempool-traces
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && mempool-traces --version

LABEL org.opencontainers.image.title="vibe-node mempool-traces" \
      org.opencontainers.image.description="Runs scripts against ouroboros-consensus 5.5.0.0's mempool (cardano-node 11.2.4) and exports its answers as JSONL" \
      org.opencontainers.image.version="11.2.4"

ENTRYPOINT ["mempool-traces"]
CMD ["--version"]
