# syntax=docker/dockerfile:1
#
# peer-hash-traces (m7.7.12d): writes hashable 1.5.1.0's hashWithSalt and the
# Ord of the node's N2N peer type, ConnectionId SockAddr, as cardano-node
# 11.2.4 links them (../README.md, "Peer-hash traces"). Its own image, so
# neither the ledger-oracle image nor any other exporter changes. It starts
# from the oracle's cached `deps` image (every package ledger-oracle links,
# built from ../cabal.project and its freeze file, which include
# ouroboros-network's framework library, network and hashable) and adds only
# the exporter. Build from the repository root, natively:
#
#   docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
#     -f infra/ledger-oracle/peer-hash-traces/Dockerfile \
#     --output type=image,name=vibe-node/peer-hash-traces:11.2.4-m77712d,rewrite-timestamp=true \
#     infra/ledger-oracle
#
# Stages:
#   ph-deps    the exporter's plan on top of the deps image (every package is
#              already built there, so this only configures)
#   ph-build   checks the Haskell sources whose behaviour the vectors record,
#              then compiles the exporter
#   (final)    a slim image with the exporter

ARG DEPS_IMAGE=vibe-node/ledger-oracle-deps:11.2.4-m7010
ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
ARG DEBIAN_SNAPSHOT=20261215T000000Z

############################################################################
FROM ${DEPS_IMAGE} AS ph-deps

WORKDIR /oracle
COPY cabal.project cabal.project.freeze ledger-oracle.cabal ./
COPY peer-hash-traces/peer-hash-traces.project ./
COPY peer-hash-traces/peer-hash-traces.cabal ./peer-hash-traces/
RUN mkdir -p peer-hash-traces/app \
    && cabal build exe:peer-hash-traces --project-file=peer-hash-traces.project \
         --only-dependencies -j2

############################################################################
FROM ph-deps AS ph-build

# The sources whose behaviour the vectors record, checked by SHA-256:
# ouroboros-network 2.1.1.0's ConnectionId.hs (the generic Hashable and the
# Ord instance) and Socket.hs (the Hashable SockAddr instance) from the CHaP
# tarball, the same hashes as vendor/ouroboros-network at f4bf3dd0 (checked
# again by tests/conformance/network/test_peer_hash_vectors.py); hashable
# 1.5.1.0's Class.hs and Generic/Instances.hs and network 3.2.9.0's
# Types.hsc (tupleToHostAddress, the derived Ord SockAddr), fetched with
# `cabal get` (the Hackage index signature covers their tarballs).
ARG NETWORK_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-network/2.1.1.0/ouroboros-network-2.1.1.0.tar.gz
ARG N=ouroboros-network-2.1.1.0
RUN mkdir -p /tmp/src && cd /tmp/src \
    && tar -xzf "${NETWORK_TARBALL}" \
         "${N}/framework/lib/Ouroboros/Network/ConnectionId.hs" \
         "${N}/framework/lib/Ouroboros/Network/Socket.hs" \
    && cabal get hashable-1.5.1.0 network-3.2.9.0 -d /tmp/src >/dev/null \
    && printf '%s\n' \
         "eb92bf53a2d0c7e6a6787f2bdd36a6837295e5f7a1582b6b9b674578e56215aa  ${N}/framework/lib/Ouroboros/Network/ConnectionId.hs" \
         "500ae50c89b7a26eca84358ca502a225e49bd5bda583a2d6f8297130c503470a  ${N}/framework/lib/Ouroboros/Network/Socket.hs" \
         "00b27734d2fa5c2b57b67860ca08a38a1c5638510e49f9508277b9c9009af880  hashable-1.5.1.0/src/Data/Hashable/Class.hs" \
         "2394265db2352dfde2180a0f1172917427e9204be9d7a5477fb17fe4ce983116  hashable-1.5.1.0/src/Data/Hashable/Generic/Instances.hs" \
         "24148fec49adc476a2d5f62d4f6edee14deb696d3aed59fb29bdc7ad5e858fec  network-3.2.9.0/Network/Socket/Types.hsc" \
       | sha256sum -c - \
    && cd / && rm -rf /tmp/src
COPY peer-hash-traces/app ./peer-hash-traces/app
RUN cabal build exe:peer-hash-traces --project-file=peer-hash-traces.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:peer-hash-traces --project-file=peer-hash-traces.project)" /out/peer-hash-traces \
    && strip /out/peer-hash-traces \
    && /out/peer-hash-traces --version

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
COPY --from=ph-build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=ph-build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=ph-build /out/peer-hash-traces /usr/local/bin/peer-hash-traces
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && peer-hash-traces --version
ENTRYPOINT ["peer-hash-traces"]
CMD ["--version"]
