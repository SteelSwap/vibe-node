# syntax=docker/dockerfile:1
#
# genesis-traces (M7.0.16, VNODE-801): Haskell's own Genesis components and
# Genesis tests as JSON-line vectors (../README.md, "Genesis traces"). Its own
# image, so no other oracle image changes. It starts from the oracle's cached
# `deps` image (the toolchain and every package ledger-oracle links, built
# from ../cabal.project and its freeze file) and adds only what this exporter
# needs. Do not build it on a laptop: ../scripts/build_genesis_traces.sh
# builds it on the devnet host (through infra/devnet/devnet-run, twice, and
# compares the image IDs). By hand, from the repository root:
#
#   docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
#     -f infra/ledger-oracle/genesis-traces/Dockerfile \
#     --output type=image,name=vibe-node/genesis-traces:11.2.4-m7016,rewrite-timestamp=true \
#     infra/ledger-oracle
#
# Stages:
#   gt-deps    the exporter's extra test libraries (quickcheck-dynamic and the
#              diffusion test libraries), on top of the deps image
#   gt-build   the consensus-diffusion-test modules and the leaky bucket's
#              tests, from the release tarballs, plus the exporter; runs
#              Haskell's own Genesis, GSM and leaky bucket test trees on a
#              fixed seed
#   (final)    a slim image with the exporter

# The oracle's `deps` stage (../Dockerfile, `--target deps`) as built for the
# current cabal.project and freeze file; the same base as the storage-traces
# and fetch-decision-traces images.
ARG DEPS_IMAGE=vibe-node/ledger-oracle-deps:11.2.4-m7010
ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
ARG DEBIAN_SNAPSHOT=20261215T000000Z

############################################################################
FROM ${DEPS_IMAGE} AS gt-deps

WORKDIR /oracle
# The oracle's plan files as they are in the repository (the deps image was
# built from the same cabal.project and freeze file), then this exporter's
# project and package description.
COPY cabal.project cabal.project.freeze ledger-oracle.cabal ./
COPY genesis-traces/genesis-traces.project ./
COPY genesis-traces/genesis-traces.cabal ./genesis-traces/
RUN mkdir -p genesis-traces/app genesis-traces/upstream/consensus-test genesis-traces/upstream/infra-test \
    && cabal build exe:genesis-traces --project-file=genesis-traces.project \
         --only-dependencies -j2

############################################################################
FROM gt-deps AS gt-build

# Haskell's own test modules, from the release tarballs that `cabal update`
# fetched (the index signature covers their hashes) and the libraries are
# built from. vendor_upstream.sh checks every module it copies and every
# library module whose behaviour the vectors record by SHA-256 (the same
# hashes as vendor/ at the 11.2.4 pins, checked again by
# packages/vibe-tools/tests/oracle/test_genesis_traces.py), makes the five
# export-list edits it documents and checks the result by SHA-256, so the
# build fails if anything else would change.
COPY genesis-traces/vendor_upstream.sh genesis-traces/upstream-copy.sha256 \
     genesis-traces/upstream-check.sha256 genesis-traces/upstream-edited.sha256 \
     ./genesis-traces/
RUN set -eu; \
    mkdir -p /tmp/upstream; \
    for p in ouroboros-consensus-5.5.0.0 ouroboros-network-2.1.1.0 cardano-diffusion-1.4.1.0; do \
      t="$(find /root/.cabal/packages -name "$p.tar.gz")"; \
      test "$(printf '%s\n' "$t" | grep -c .)" = 1; \
      tar -xzf "$t" -C /tmp/upstream; \
    done; \
    genesis-traces/vendor_upstream.sh /tmp/upstream /oracle/genesis-traces/upstream; \
    rm -rf /tmp/upstream
COPY genesis-traces/app ./genesis-traces/app
# The last command runs Haskell's own Genesis tests (Genesis/Tests.hs:31-35),
# GSM tests (GSM.hs:70-87) and leaky bucket tests (LeakyBucket/Tests.hs:58)
# on a fixed seed with 10 base QuickCheck tests (each tree's
# adjustQuickCheckTests scales it).
RUN cabal build exe:genesis-traces --project-file=genesis-traces.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:genesis-traces --project-file=genesis-traces.project)" /out/genesis-traces \
    && strip /out/genesis-traces \
    && /out/genesis-traces --version \
    && /out/genesis-traces tasty --quickcheck-tests 10 --quickcheck-replay 20261229

############################################################################
FROM ${DEBIAN_IMAGE}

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
RUN apt-get update && apt-get install -y --no-install-recommends \
      libgmp10 libstdc++6 zlib1g \
    && rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log \
         /var/cache/debconf/*-old /var/lib/dpkg/*-old /var/cache/ldconfig/aux-cache
COPY --from=gt-build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=gt-build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=gt-build /out/genesis-traces /usr/local/bin/genesis-traces
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && genesis-traces --version
ENTRYPOINT ["genesis-traces"]
CMD ["--version"]
