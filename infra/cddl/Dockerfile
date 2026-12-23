# syntax=docker/dockerfile:1.7
#
# CDDL sidecar: the CDDL tools the Haskell test suites call, at the versions
# they pin, behind a small HTTP API (Dependency Sidecar pattern, CLAUDE.md).
# A verification tool: it never runs in CI. Built locally; no registry push.
#
#   docker compose -f infra/cddl/compose.yml up -d --build
#
# Tools and where each pin comes from (cardano-node 11.2.4 package set,
# vendor/pins.toml):
#
#   cddl 0.12.9       Ruby CDDL validator/generator. cardano-diffusion's
#   (Ruby 3.3)        protocols-cddl suite calls `cddl <spec> validate -` and
#                     `cddl <spec> generate N`
#                     (vendor/ouroboros-network/cardano-diffusion/protocols/cddl/Main.hs:405-419,790-806).
#                     Its build tools are nixpkgs' cddl, cbor-diag and cddlc
#                     (vendor/ouroboros-network/nix/ouroboros-network.nix:105);
#                     nixpkgs is haskellNix/nixpkgs-unstable rev 13043924aaa7
#                     (vendor/ouroboros-network/flake.nix:21, flake.lock), where
#                     cddl is 0.12.9 and cbor-diag 0.10.2, and the flake pins
#                     cddl to Ruby 3.3 (flake.nix:47-54); nixpkgs ruby_3_3 is 3.3.10.
#   cbor-diag 0.10.2  `diag2cbor.rb -` turns each generated diagnostic line
#                     into CBOR (Main.hs:801-806).
#   cddlc 0.4.2       `cddlc -u -2 -t cddl` resolves `;# include`/`;# import`
#                     before validation (Main.hs:265-271; consensus
#                     GenCDDLs.hs:130-149); gem pinned in
#                     vendor/ouroboros-network/nix/cddlc/Gemfile.lock.
#   cuddle 1.8.0.0    `cuddle validate-cbor RULE FILE SPEC -f binary`
#                     (vendor/ouroboros-consensus/ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/Serialisation/CDDL.hs:46-64),
#                     haskell.nix tool "cuddle" "1.8.0.0" built with ghc914
#                     (= GHC 9.14.1) at index-state 2026-06-18T04:19:00Z with
#                     allow-newer cborg:base
#                     (vendor/ouroboros-consensus/nix/tools.nix:5-10,33-37).
#
# The gem bytes are pinned by the SHA-256 of the nix gemsets (gems/*.sha256);
# base images by digest; apt packages by one snapshot.debian.org timestamp.
#
# Build context: this directory, plus the named context
# `ouroboros-network-api` = vendor/ouroboros-network/ouroboros-network/api/lib
# (compose.yml passes it), for the peer-sharing vector program (haskell/).

ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
# ruby:3.3.10-slim-bookworm (multi-arch index)
ARG RUBY_IMAGE=ruby:3.3.10-slim-bookworm@sha256:5e91410f3dd304de860361dbb7f1eb0347b9675dc4e21036c1d36a309da25b82
ARG DEBIAN_SNAPSHOT=20261215T000000Z

############################################################################
# cuddle 1.8.0.0 and the peer-sharing vector program (GHC 9.14.1)
FROM ${DEBIAN_IMAGE} AS haskell

ARG DEBIAN_SNAPSHOT
ARG GHC_VERSION=9.14.1
ARG CABAL_VERSION=3.16.1.0
ARG INDEX_STATE=2026-06-18T04:19:00Z

ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8 \
    PATH=/root/.ghcup/bin:/root/.cabal/bin:${PATH}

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
      > /etc/apt/sources.list.d/debian.sources \
 && apt-get update && apt-get install -y --no-install-recommends \
      build-essential ca-certificates curl libffi-dev libgmp-dev \
      libncurses-dev libnuma-dev xz-utils zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*

RUN arch="$(uname -m)" \
 && curl --proto '=https' --tlsv1.2 -fsSL \
      "https://downloads.haskell.org/~ghcup/${arch}-linux-ghcup" -o /usr/local/bin/ghcup \
 && chmod +x /usr/local/bin/ghcup \
 && ghcup install ghc ${GHC_VERSION} --set \
 && ghcup install cabal ${CABAL_VERSION} --set \
 && ghcup gc --profiling-libs --share-dir --hls-no-ghc --cache --tmpdirs \
 && ghc --version && cabal --version \
 && cabal update "hackage.haskell.org,${INDEX_STATE}"

RUN --mount=type=cache,id=cddl-cabal-store,target=/root/.local/state/cabal/store \
    cabal install "cuddle-1.8.0.0" --allow-newer=cborg:base --ignore-project \
      --index-state="${INDEX_STATE}" --install-method=copy --installdir=/out -j4 \
 && /out/cuddle --help >/dev/null

WORKDIR /src/peersharing
COPY haskell/ ./
COPY --from=ouroboros-network-api \
     Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs \
     ./src/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs
RUN --mount=type=cache,id=cddl-cabal-store,target=/root/.local/state/cabal/store \
    cabal install exe:peersharing-vectors --install-method=copy --installdir=/out -j4 \
 && /out/peersharing-vectors > /out/peer-sharing-haskell.jsonl \
 && cat /out/peer-sharing-haskell.jsonl

############################################################################
# Runtime: Ruby 3.3.10 with the three gem bundles, cuddle, and the API
FROM ${RUBY_IMAGE}

ARG DEBIAN_SNAPSHOT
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
      > /etc/apt/sources.list.d/debian.sources \
 && apt-get update && apt-get install -y --no-install-recommends \
      libffi8 libgmp10 libnuma1 python3 sed \
 && rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log

COPY gems/ /tmp/gems/
RUN for b in cddl cbor-diag cddlc; do \
      ruby /tmp/gems/install.rb /tmp/gems/$b.sha256 /opt/gems/$b || exit 1; \
    done \
 && rm -rf /tmp/gems \
 && printf '%s\n' '#!/bin/sh' \
      'export GEM_HOME=/opt/gems/cddl GEM_PATH=/opt/gems/cddl RUBY_THREAD_VM_STACK_SIZE=5000000' \
      'exec ruby /opt/gems/cddl/bin/cddl "$@"' > /usr/local/bin/cddl \
 && printf '%s\n' '#!/bin/sh' \
      'export GEM_HOME=/opt/gems/cbor-diag GEM_PATH=/opt/gems/cbor-diag' \
      'exec ruby /opt/gems/cbor-diag/bin/diag2cbor.rb "$@"' > /usr/local/bin/diag2cbor.rb \
 && printf '%s\n' '#!/bin/sh' \
      'export GEM_HOME=/opt/gems/cddlc GEM_PATH=/opt/gems/cddlc' \
      'exec ruby /opt/gems/cddlc/bin/cddlc "$@"' > /usr/local/bin/cddlc \
 && chmod 0755 /usr/local/bin/cddl /usr/local/bin/diag2cbor.rb /usr/local/bin/cddlc

COPY --from=haskell /out/cuddle /usr/local/bin/cuddle
COPY --from=haskell /out/peer-sharing-haskell.jsonl /opt/vectors/peer-sharing-haskell.jsonl
RUN cuddle --help >/dev/null \
 && useradd --system --home /app oracle

COPY app.py /app/app.py
WORKDIR /app
USER oracle
ENV VENDOR_DIR=/vendor PORT=8091
EXPOSE 8091
HEALTHCHECK --interval=10s --timeout=5s --retries=12 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8091/health')"
LABEL org.opencontainers.image.title="vibe-node cddl sidecar" \
      org.opencontainers.image.description="cddl 0.12.9, cbor-diag 0.10.2, cddlc 0.4.2 (Ruby 3.3.10) and cuddle 1.8.0.0 (GHC 9.14.1)"
CMD ["python3", "/app/app.py"]
