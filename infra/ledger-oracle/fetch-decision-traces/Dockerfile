# syntax=docker/dockerfile:1
#
# fetch-decision-traces (m7.7.10): runs ouroboros-network 2.1.1.0's own Praos
# block-fetch decision (fetchDecisions and its stages) on JSON inputs and
# writes what it decides (../README.md, "Fetch-decision traces"). Its own
# image, so neither the ledger-oracle image nor any other exporter changes.
# It starts from the oracle's cached `deps` image (the toolchain and every
# package ledger-oracle links, built from ../cabal.project and its freeze
# file, which already include ouroboros-network's main library) and adds
# only the exporter. Build from the repository root, natively:
#
#   docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
#     -f infra/ledger-oracle/fetch-decision-traces/Dockerfile \
#     --output type=image,name=vibe-node/fetch-decision-traces:11.2.4-m7710,rewrite-timestamp=true \
#     infra/ledger-oracle
#
# Stages:
#   fd-deps    the exporter's plan on top of the deps image (every package is
#              already built there, so this only configures)
#   fd-build   checks the Haskell sources whose behaviour the vectors record
#              against the vendored pins, then compiles the exporter
#   (final)    a slim image with the exporter

# The oracle's `deps` stage (../Dockerfile, `--target deps`) as built for the
# current cabal.project and freeze file; the image ID is recorded in
# ../README.md and vibe.tools.oracle.fetch_decision_traces.
ARG DEPS_IMAGE=vibe-node/ledger-oracle-deps:11.2.4-m7010
ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
ARG DEBIAN_SNAPSHOT=20261215T000000Z

############################################################################
FROM ${DEPS_IMAGE} AS fd-deps

WORKDIR /oracle
# The oracle's plan files as they are in the repository (the deps image was
# built from the same cabal.project and freeze file), then this exporter's
# project and package description.
COPY cabal.project cabal.project.freeze ledger-oracle.cabal ./
COPY fetch-decision-traces/fetch-decision-traces.project ./
COPY fetch-decision-traces/fetch-decision-traces.cabal ./fetch-decision-traces/
RUN mkdir -p fetch-decision-traces/app \
    && cabal build exe:fetch-decision-traces --project-file=fetch-decision-traces.project \
         --only-dependencies -j2

############################################################################
FROM fd-deps AS fd-build

# The library sources whose behaviour the vectors record, from the CHaP and
# Hackage tarballs `cabal update` fetched (the index signatures cover their
# hashes) and the libraries are built from. Each is checked by SHA-256: the
# same hashes as vendor/ouroboros-network at f4bf3dd0 and
# vendor/ouroboros-consensus at 88ae3dbc (checked again by
# tests/conformance/network/test_fetch_decision_vectors.py). The build log
# also prints hashable 1.5.1.0's Int hashWithSalt (LowLevel.hs, Class.hs),
# which the peer tiebreak uses and vibe's hash_with_salt ports; the vectors
# record its answers, so the print is informational and may be skipped.
ARG NETWORK_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-network/2.1.1.0/ouroboros-network-2.1.1.0.tar.gz
ARG CONSENSUS_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-consensus/5.5.0.0/ouroboros-consensus-5.5.0.0.tar.gz
ARG N=ouroboros-network-2.1.1.0
ARG C=ouroboros-consensus-5.5.0.0/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus
RUN mkdir -p /tmp/src && cd /tmp/src \
    && tar -xzf "${NETWORK_TARBALL}" \
         "${N}/lib/Ouroboros/Network/BlockFetch/Decision.hs" \
         "${N}/lib/Ouroboros/Network/BlockFetch/DeltaQ.hs" \
         "${N}/lib/Ouroboros/Network/BlockFetch/ClientState.hs" \
         "${N}/lib/Ouroboros/Network/DeltaQ.hs" \
         "${N}/framework/lib/Ouroboros/Network/Hashable.hs" \
         "${N}/api/lib/Ouroboros/Network/BlockFetch/ConsensusInterface.hs" \
         "${N}/api/lib/Ouroboros/Network/AnchoredSeq.hs" \
         "${N}/api/lib/Ouroboros/Network/AnchoredFragment.hs" \
    && tar -xzf "${CONSENSUS_TARBALL}" \
         "${C}/Util/AnchoredFragment.hs" \
         "${C}/MiniProtocol/BlockFetch/ClientInterface.hs" \
    && printf '%s\n' \
         "1fb7a99478c86e72edbbd60f597dc6aa5288987d9e7f1ddc0e41742f90a848de  ${N}/lib/Ouroboros/Network/BlockFetch/Decision.hs" \
         "c1ba7cd4e63d87ba4b9fb77ff028e9bf742ba9a457b95524e78663ad22dc773e  ${N}/lib/Ouroboros/Network/BlockFetch/DeltaQ.hs" \
         "b21e39a34757392ac5cacdefd7f44af55bd037408f00496293c9184f8d323e94  ${N}/lib/Ouroboros/Network/BlockFetch/ClientState.hs" \
         "ba0a6d659c2f086a3706a178296cfc40ffcc3e5afe46fbe8c2d9d915e713f1a3  ${N}/lib/Ouroboros/Network/DeltaQ.hs" \
         "5a2331719be6263c93d3e43413be29cb62597060ce50a05cad881c0f7bfe1b54  ${N}/framework/lib/Ouroboros/Network/Hashable.hs" \
         "396f794b8d905c4828728b38ed7c48ac5676f57c14cbddb5b80de981ac83c0b1  ${N}/api/lib/Ouroboros/Network/BlockFetch/ConsensusInterface.hs" \
         "5836b1269ac408e9356bb5fd85746f188f23b4472297a9913795864582cd04e6  ${N}/api/lib/Ouroboros/Network/AnchoredSeq.hs" \
         "6f748601705b69b7016d136637426f57e0992a2f0754b11d417f146d752c1195  ${N}/api/lib/Ouroboros/Network/AnchoredFragment.hs" \
         "15441f4201ad3285133e52cfd302959eda88815ac3617ed744d5dd8493409d15  ${C}/Util/AnchoredFragment.hs" \
         "91203183efd98c2e8ddc66a0eea55fb675a92ced46f698d72bb1243e18482acb  ${C}/MiniProtocol/BlockFetch/ClientInterface.hs" \
       | sha256sum -c - \
    && { cabal get hashable-1.5.1.0 -d /tmp/src >/dev/null \
         && sha256sum hashable-1.5.1.0/src/Data/Hashable/LowLevel.hs hashable-1.5.1.0/src/Data/Hashable/Class.hs \
         && grep -n -A3 '^hashInt\|^defaultHashWithSalt\|^instance Hashable Int where' \
              hashable-1.5.1.0/src/Data/Hashable/LowLevel.hs hashable-1.5.1.0/src/Data/Hashable/Class.hs \
         && sha256sum hashable-1.5.1.0/src/Data/Hashable/Mix.hs \
         && grep -v '^ *--' hashable-1.5.1.0/src/Data/Hashable/Mix.hs \
         || echo "hashable source not printed"; } \
    && cd / && rm -rf /tmp/src
COPY fetch-decision-traces/app ./fetch-decision-traces/app
RUN cabal build exe:fetch-decision-traces --project-file=fetch-decision-traces.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:fetch-decision-traces --project-file=fetch-decision-traces.project)" /out/fetch-decision-traces \
    && strip /out/fetch-decision-traces \
    && /out/fetch-decision-traces --version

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
COPY --from=fd-build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=fd-build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=fd-build /out/fetch-decision-traces /usr/local/bin/fetch-decision-traces
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && fetch-decision-traces --version
ENTRYPOINT ["fetch-decision-traces"]
CMD ["--version"]
