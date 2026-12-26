# syntax=docker/dockerfile:1
#
# blockfetch-client-traces (m7.7.9b): runs ouroboros-network 2.1.1.0's own
# block-fetch client (blockFetchClient and the ClientState actions) in io-sim
# against scripted servers, and ouroboros-consensus 5.5.0.0's blockMatchesHeader
# and estimateBlockSize on Cardano header/block pairs, and writes what they do
# (../README.md, "Block-fetch client traces"). Its own image, so neither the
# ledger-oracle image nor any other exporter changes. It starts from the
# oracle's cached `deps` image (the toolchain and every package ledger-oracle
# links, built from ../cabal.project and its freeze file; io-sim and
# typed-protocols are in its store) and adds only the exporter. Build from the
# repository root, natively:
#
#   docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
#     -f infra/ledger-oracle/blockfetch-client-traces/Dockerfile \
#     --output type=image,name=vibe-node/blockfetch-client-traces:11.2.4-m779b,rewrite-timestamp=true \
#     infra/ledger-oracle
#
# Stages:
#   bc-deps    the exporter's plan on top of the deps image (every package is
#              already built there, so this only configures)
#   bc-build   checks the Haskell sources whose behaviour the vectors record
#              against the vendored pins, then compiles the exporter
#   (final)    a slim image with the exporter

# The oracle's `deps` stage (../Dockerfile, `--target deps`) as built for the
# current cabal.project and freeze file; the image ID is recorded in
# ../README.md and vibe.tools.oracle.blockfetch_client_traces.
ARG DEPS_IMAGE=vibe-node/ledger-oracle-deps:11.2.4-m7010
ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
ARG DEBIAN_SNAPSHOT=20261215T000000Z

############################################################################
FROM ${DEPS_IMAGE} AS bc-deps

WORKDIR /oracle
COPY cabal.project cabal.project.freeze ledger-oracle.cabal ./
COPY blockfetch-client-traces/blockfetch-client-traces.project ./
COPY blockfetch-client-traces/blockfetch-client-traces.cabal ./blockfetch-client-traces/
RUN mkdir -p blockfetch-client-traces/app \
    && cabal build exe:blockfetch-client-traces --project-file=blockfetch-client-traces.project \
         --only-dependencies -j2

############################################################################
FROM bc-deps AS bc-build

# The library sources whose behaviour the vectors record, from the CHaP
# tarballs `cabal update` fetched (the index signatures cover their hashes)
# and the libraries are built from. Each is checked by SHA-256: the same
# hashes as vendor/ouroboros-network at f4bf3dd0 and vendor/ouroboros-consensus
# at 88ae3dbc (checked again by
# tests/conformance/network/test_blockfetch_client_vectors.py).
ARG NETWORK_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-network/2.1.1.0/ouroboros-network-2.1.1.0.tar.gz
ARG CONSENSUS_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-consensus/5.5.0.0/ouroboros-consensus-5.5.0.0.tar.gz
ARG N=ouroboros-network-2.1.1.0
ARG C=ouroboros-consensus-5.5.0.0/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus
ARG S=ouroboros-consensus-5.5.0.0/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley
RUN mkdir -p /tmp/src && cd /tmp/src \
    && tar -xzf "${NETWORK_TARBALL}" \
         "${N}/lib/Ouroboros/Network/BlockFetch/Client.hs" \
         "${N}/lib/Ouroboros/Network/BlockFetch/ClientState.hs" \
         "${N}/lib/Ouroboros/Network/BlockFetch/DeltaQ.hs" \
         "${N}/lib/Control/Concurrent/Class/MonadSTM/Strict/TMergeVar.hs" \
         "${N}/api/lib/Ouroboros/Network/ControlMessage.hs" \
    && tar -xzf "${CONSENSUS_TARBALL}" \
         "${C}/HardFork/Combinator/Block.hs" \
         "${C}/HardFork/Combinator/Serialisation/Common.hs" \
         "${C}/MiniProtocol/BlockFetch/ClientInterface.hs" \
         "${S}/Ledger/Block.hs" \
         "${S}/Node/Serialisation.hs" \
    && printf '%s\n' \
         "fbf5ae2e9936d752abe425e6949ae586866a5bd12ab638801baf1553a1f7daaa  ${N}/lib/Ouroboros/Network/BlockFetch/Client.hs" \
         "b21e39a34757392ac5cacdefd7f44af55bd037408f00496293c9184f8d323e94  ${N}/lib/Ouroboros/Network/BlockFetch/ClientState.hs" \
         "c1ba7cd4e63d87ba4b9fb77ff028e9bf742ba9a457b95524e78663ad22dc773e  ${N}/lib/Ouroboros/Network/BlockFetch/DeltaQ.hs" \
         "6acf3705b5d4321577df9ad706373e0cf78f23bf01805849aeea3312f74567e0  ${N}/lib/Control/Concurrent/Class/MonadSTM/Strict/TMergeVar.hs" \
         "6b54968d8f42ae9b7ba9e2a9789582d895a2947362b976f197288d05fdef46fe  ${N}/api/lib/Ouroboros/Network/ControlMessage.hs" \
         "a1e47024778283e4e61b19276e5985bb93a4209d78a35248afabf50e942a549e  ${C}/HardFork/Combinator/Block.hs" \
         "245e229866aac1df233a883284bfe2727a802a21ec4afdd392b12383953e9045  ${C}/HardFork/Combinator/Serialisation/Common.hs" \
         "91203183efd98c2e8ddc66a0eea55fb675a92ced46f698d72bb1243e18482acb  ${C}/MiniProtocol/BlockFetch/ClientInterface.hs" \
         "65e1e24673a02d471aa5649d03a36d0f595e1a6cefbd0e870896350fa96f551d  ${S}/Ledger/Block.hs" \
         "9e0ed1a90db380d20e2196df6d937e2d0f604b6ede27989bae816a890ec2db90  ${S}/Node/Serialisation.hs" \
       | sha256sum -c - \
    && cd / && rm -rf /tmp/src
COPY blockfetch-client-traces/app ./blockfetch-client-traces/app
RUN cabal build exe:blockfetch-client-traces --project-file=blockfetch-client-traces.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:blockfetch-client-traces --project-file=blockfetch-client-traces.project)" /out/blockfetch-client-traces \
    && strip /out/blockfetch-client-traces \
    && /out/blockfetch-client-traces --version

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
COPY --from=bc-build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=bc-build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=bc-build /out/blockfetch-client-traces /usr/local/bin/blockfetch-client-traces
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && blockfetch-client-traces --version
ENTRYPOINT ["blockfetch-client-traces"]
CMD ["--version"]
