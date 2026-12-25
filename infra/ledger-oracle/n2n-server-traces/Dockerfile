# syntax=docker/dockerfile:1
#
# n2n-server-traces (m7.7.7b, m7.7.7c): Haskell's own node-to-node
# chain-sync and block-fetch servers over an ImmutableDB, as test oracles for
# vibe-node's ports (../README.md, "N2N server traces"). The image carries
# three of ouroboros-consensus 5.5.0.0's executables, compiled unchanged from
# the released tarball against the cardano-node 11.2.4 plan:
#
#   db-synthesizer   forges a chain from a node configuration and bulk
#                    credentials (Cardano.Tools.DBSynthesizer)
#   db-immutaliser   copies the VolatileDB's chain into the ImmutableDB
#                    (Cardano.Tools.DBImmutaliser)
#   immdb-server     serves an ImmutableDB over node-to-node chain-sync and
#                    block-fetch with consensus's chainSyncServerForFollower,
#                    blockFetchServer' and the node's own codecs
#                    (Cardano.Tools.ImmDBServer)
#
# plus python3 (bookworm's 3.11) to run the stdlib-only capture script next to
# immdb-server, which listens on 127.0.0.1 only (immdb-server.hs:23-25).
#
# Its own image, so neither the ledger-oracle image nor any other exporter
# changes. It starts from the oracle's cached `deps` image (the toolchain and
# every package ledger-oracle links, which include unstable-cardano-tools)
# and adds only the executables. Build from the repository root, natively:
#
#   docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
#     -f infra/ledger-oracle/n2n-server-traces/Dockerfile \
#     --output type=image,name=vibe-node/n2n-server-traces:11.2.4-m777b,rewrite-timestamp=true \
#     infra/ledger-oracle
#
# The containerd image store ends the build with `ERROR: exporter option
# "rewrite-timestamp" conflicts with "unpack"` after `naming to ... done`;
# the image is complete: compare the image ID with the README's pin.
#
# Stages:
#   n2n-deps    the executables' plan on top of the deps image (only
#               optparse-applicative and with-utf8 are new)
#   n2n-build   checks the Haskell sources against the vendored pins, then
#               compiles the three executables
#   (final)     a slim image with the executables and python3

ARG DEPS_IMAGE=vibe-node/ledger-oracle-deps:11.2.4-m7010
ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
ARG DEBIAN_SNAPSHOT=20261215T000000Z

############################################################################
FROM ${DEPS_IMAGE} AS n2n-deps

WORKDIR /oracle
# The oracle's plan files as they are in the repository (the deps image was
# built from the same cabal.project and freeze file), then this image's
# project and package description.
COPY cabal.project cabal.project.freeze ledger-oracle.cabal ./
COPY n2n-server-traces/n2n-server-traces.project ./
COPY n2n-server-traces/n2n-server-traces.cabal ./n2n-server-traces/
RUN mkdir -p n2n-server-traces/consensus-app \
    && cabal build exe:immdb-server exe:db-synthesizer exe:db-immutaliser \
         --project-file=n2n-server-traces.project --only-dependencies -j2

############################################################################
FROM n2n-deps AS n2n-build

# The executables' sources, from the ouroboros-consensus 5.5.0.0 tarball the
# library is built from (fetched from CHaP when cabal did not keep it, and
# checked against the SHA-256 in CHaP's signed index, as in the oracle's
# gen-header-build stage). They are compiled unchanged. The library modules
# whose behaviour the vectors record are checked too, in both tarballs:
# consensus's ImmDBServer (MiniProtocols, Diffusion) and the ChainSync and
# BlockFetch servers, network's ChainSync and BlockFetch codecs and server
# peers. Every hash equals the vendored file's at ouroboros-consensus
# 88ae3dbc and ouroboros-network f4bf3dd0; the replay tests
# (tests/conformance/network/test_chainsync_server_vectors.py) check the same
# list against vendor/.
ARG CHAP=/root/.cabal/packages/cardano-haskell-packages
ARG CONSENSUS_TARBALL=${CHAP}/ouroboros-consensus/5.5.0.0/ouroboros-consensus-5.5.0.0.tar.gz
ARG CONSENSUS_TARBALL_SHA256=d0cfbdb5e4ba5608e93d0e54810609be39b0bbaf6a9f4a21fefe9506a1fa3a92
ARG NETWORK_TARBALL=${CHAP}/ouroboros-network/2.1.1.0/ouroboros-network-2.1.1.0.tar.gz
RUN set -e \
    && index_sha() { tar -xOf "${CHAP}/01-index.tar" "$1/$2/package.json" \
         | jq -r ".signed.targets[\"<repo>/package/$1-$2.tar.gz\"].hashes.sha256"; } \
    && fetch() { if [ ! -f "$3" ]; then \
         mkdir -p "$(dirname "$3")" \
         && curl --proto '=https' --tlsv1.2 -fsSL \
              "https://chap.intersectmbo.org/package/$1-$2.tar.gz" -o "$3"; fi; } \
    && c_sha="$(index_sha ouroboros-consensus 5.5.0.0)" \
    && test "${c_sha}" = "${CONSENSUS_TARBALL_SHA256}" \
    && fetch ouroboros-consensus 5.5.0.0 "${CONSENSUS_TARBALL}" \
    && echo "${c_sha}  ${CONSENSUS_TARBALL}" | sha256sum -c - \
    && n_sha="$(index_sha ouroboros-network 2.1.1.0)" \
    && fetch ouroboros-network 2.1.1.0 "${NETWORK_TARBALL}" \
    && echo "${n_sha}  ${NETWORK_TARBALL}" | sha256sum -c - \
    && mkdir -p /tmp/src && cd /tmp/src \
    && tar -xzf "${CONSENSUS_TARBALL}" && tar -xzf "${NETWORK_TARBALL}" \
    && printf '%s\n' \
         'c2d5f75f4900555e38858c7135249130ec0518188ae91b1eb1e6679789104c7b  ouroboros-consensus-5.5.0.0/ouroboros-consensus-cardano/app/immdb-server.hs' \
         '6658069ceeb951dbedc0fb29f0a93826ee00fe4f2d4b48c4d2d417ddb6bed3c6  ouroboros-consensus-5.5.0.0/ouroboros-consensus-cardano/app/db-synthesizer.hs' \
         '1a80b0469a7ed06838dffd6f44e56baa6c884a30ac879d7f6e67a474f0e83526  ouroboros-consensus-5.5.0.0/ouroboros-consensus-cardano/app/DBSynthesizer/Parsers.hs' \
         '7773060244bc9f77ac3896905bca472563c377582cbaa883fe121bd6ecaa92cb  ouroboros-consensus-5.5.0.0/ouroboros-consensus-cardano/app/db-immutaliser.hs' \
         '346ad7e2faacc40cf8b6d08cba3ea60e74a2d14aae25ad2103075aad8bfc9737  ouroboros-consensus-5.5.0.0/ouroboros-consensus-cardano/src/unstable-cardano-tools/Cardano/Tools/ImmDBServer/MiniProtocols.hs' \
         '29df604f5ad714909c9332e9a1878e82a7a0d5f921cf04a80bf7f06020c2cdf4  ouroboros-consensus-5.5.0.0/ouroboros-consensus-cardano/src/unstable-cardano-tools/Cardano/Tools/ImmDBServer/Diffusion.hs' \
         '474be47c56a4210744cc3b55ecf1e49cc08ba0bb64020cde3982499a4734d0ef  ouroboros-consensus-5.5.0.0/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs' \
         'd8dc5172c88fc68ca8113f5a1857b4519a74088eaa9424f7182a30534ddeea36  ouroboros-consensus-5.5.0.0/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/Server.hs' \
         'ba2c582fa0e4ae02f26c0e9f412da8a6ce3384599a76f55c671f7a916a8c3fb1  ouroboros-network-2.1.1.0/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs' \
         '3d760e12acc98589601b55e02bd94150ac3ef9e5634d6e97f47278c56b19100a  ouroboros-network-2.1.1.0/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Server.hs' \
         '812427f9cd4a8204b2f479c5aa5a1ff019f324d1a99a1709616d482a46f9d39c  ouroboros-network-2.1.1.0/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs' \
         '1d460557dfe01d8c56b758458b0144aad9f5f57b585309dda161fb01ca1d62ff  ouroboros-network-2.1.1.0/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Server.hs' \
       | sha256sum -c - \
    && mkdir -p /oracle/n2n-server-traces/consensus-app/DBSynthesizer \
    && app=ouroboros-consensus-5.5.0.0/ouroboros-consensus-cardano/app \
    && cp "${app}/immdb-server.hs" "${app}/db-synthesizer.hs" "${app}/db-immutaliser.hs" \
          /oracle/n2n-server-traces/consensus-app/ \
    && cp "${app}/DBSynthesizer/Parsers.hs" /oracle/n2n-server-traces/consensus-app/DBSynthesizer/ \
    && cd / && rm -rf /tmp/src
# versions.json records the versions the plan resolved (the capture script
# copies it into the vectors' meta file).
RUN cabal build exe:immdb-server exe:db-synthesizer exe:db-immutaliser \
         --project-file=n2n-server-traces.project -j2 \
    && mkdir -p /out \
    && for exe in immdb-server db-synthesizer db-immutaliser; do \
         cp "$(cabal list-bin "exe:${exe}" --project-file=n2n-server-traces.project)" "/out/${exe}" \
         && strip "/out/${exe}"; \
       done \
    && /out/immdb-server --help | grep -q 'Serve an ImmutableDB via ChainSync and BlockFetch' \
    && /out/db-immutaliser --help | grep -q 'Copy a specific chain out of a VolatileDB' \
    && jq -S '{compiler: ."compiler-id", \
               packages: ([."install-plan"[] \
                           | select(."pkg-name" == ("ouroboros-consensus", "ouroboros-network", \
                                    "cardano-diffusion", "network-mux", "typed-protocols", \
                                    "cardano-ledger-core", "cardano-protocol", "cborg", \
                                    "cardano-config", "optparse-applicative", "with-utf8")) \
                           | {(."pkg-name"): ."pkg-version"}] | add)}' \
         dist-newstyle/cache/plan.json > /out/versions.json \
    && cat /out/versions.json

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
# The ledger-oracle runtime's libraries (the executables link
# unstable-cardano-tools, as ledger-oracle does: liburing2 for blockio-uring,
# libstdc++6 for lsm-tree), and python3 for the capture script.
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates libffi8 libgmp10 libnuma1 libsystemd0 libtinfo6 \
      liburing2 libstdc++6 zlib1g python3 \
    && rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log \
         /var/cache/debconf/*-old /var/lib/dpkg/*-old /var/cache/ldconfig/aux-cache
COPY --from=n2n-build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=n2n-build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=n2n-build /out/immdb-server /out/db-synthesizer /out/db-immutaliser /usr/local/bin/
COPY --from=n2n-build /out/versions.json /usr/local/share/n2n-server-traces/versions.json
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache \
    && immdb-server --help | grep -q 'Serve an ImmutableDB' \
    && python3 -c 'import asyncio, json, struct'

LABEL org.opencontainers.image.title="vibe-node n2n-server-traces" \
      org.opencontainers.image.description="ouroboros-consensus 5.5.0.0's immdb-server, db-synthesizer and db-immutaliser (cardano-node 11.2.4) for the node-to-node server vectors" \
      org.opencontainers.image.version="11.2.4"

ENTRYPOINT ["immdb-server"]
CMD ["--help"]
