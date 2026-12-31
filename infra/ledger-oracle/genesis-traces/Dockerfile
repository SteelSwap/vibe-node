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
#     --output type=image,name=vibe-node/genesis-traces:11.2.4-m7016c,rewrite-timestamp=true \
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

# Haskell's own test modules, from the CHaP release tarballs the libraries
# are built from. `cabal update` fetches only the package index, not the
# tarballs, and the deps stage builds against a BuildKit cache mount that may
# already hold the built store, in which case cabal never downloads them: the
# tarballs may be missing from /root/.cabal/packages (the first devnet build
# failed that way). So this stage gets them itself. For each package it reads
# the tarball's SHA-256 from CHaP's signed index (01-index.tar, whose TUF
# signatures `cabal update` verified against the root keys in
# ../cabal.project), requires it to equal the pin below, uses the tarball
# cabal kept if there is one or downloads it from CHaP if not, and checks the
# bytes against that SHA-256. Any failure stops the build with a message that
# names the package. vendor_upstream.sh then checks every module it copies
# and every library module whose behaviour the vectors record by SHA-256 (the
# same hashes as vendor/ at the 11.2.4 pins, checked again by
# packages/vibe-tools/tests/oracle/test_genesis_traces.py), makes the five
# export-list edits it documents and checks the result by SHA-256, so the
# build fails if anything else would change.
ARG CHAP=/root/.cabal/packages/cardano-haskell-packages
ARG CONSENSUS_TARBALL_SHA256=d0cfbdb5e4ba5608e93d0e54810609be39b0bbaf6a9f4a21fefe9506a1fa3a92
ARG NETWORK_TARBALL_SHA256=b3b048ba492f5522c7bafc473bf8e491018d4e6c5ea70d4649ecf7a5cc4c3649
ARG DIFFUSION_TARBALL_SHA256=891571c311cd540dd91d8646855b3ed87e6d0ff88db3bb511b4a3d830d778744
COPY genesis-traces/vendor_upstream.sh genesis-traces/upstream-copy.sha256 \
     genesis-traces/upstream-check.sha256 genesis-traces/upstream-edited.sha256 \
     ./genesis-traces/
RUN set -eu; \
    mkdir -p /tmp/upstream /tmp/tarballs; \
    printf '%s\n' \
      "ouroboros-consensus 5.5.0.0 ${CONSENSUS_TARBALL_SHA256}" \
      "ouroboros-network 2.1.1.0 ${NETWORK_TARBALL_SHA256}" \
      "cardano-diffusion 1.4.1.0 ${DIFFUSION_TARBALL_SHA256}" \
    | while read -r name ver pin; do \
      p="$name-$ver"; \
      idx="$(tar -xOf "${CHAP}/01-index.tar" "$name/$ver/package.json" \
               | jq -r ".signed.targets[\"<repo>/package/$p.tar.gz\"].hashes.sha256")"; \
      if [ -z "$idx" ] || [ "$idx" = null ]; then \
        echo "gt-build: $p: no tarball entry in the CHaP index ${CHAP}/01-index.tar" >&2; exit 1; \
      fi; \
      if [ "$idx" != "$pin" ]; then \
        echo "gt-build: $p: the CHaP index gives SHA-256 '$idx', the Dockerfile pins $pin" >&2; exit 1; \
      fi; \
      t="${CHAP}/$name/$ver/$p.tar.gz"; \
      if [ -f "$t" ]; then \
        echo "gt-build: $p: using the tarball cabal kept"; \
      else \
        t="/tmp/tarballs/$p.tar.gz"; \
        echo "gt-build: $p: not in ${CHAP}; downloading it from CHaP"; \
        curl --proto '=https' --tlsv1.2 -fsSL "https://chap.intersectmbo.org/package/$p.tar.gz" -o "$t" \
          || { echo "gt-build: $p: download from https://chap.intersectmbo.org failed" >&2; exit 1; }; \
      fi; \
      echo "$pin  $t" | sha256sum -c --quiet - \
        || { echo "gt-build: $p: $t does not have the CHaP index SHA-256 $pin" >&2; exit 1; }; \
      tar -xzf "$t" -C /tmp/upstream \
        || { echo "gt-build: $p: cannot unpack $t" >&2; exit 1; }; \
    done; \
    genesis-traces/vendor_upstream.sh /tmp/upstream /oracle/genesis-traces/upstream; \
    rm -rf /tmp/upstream /tmp/tarballs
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
