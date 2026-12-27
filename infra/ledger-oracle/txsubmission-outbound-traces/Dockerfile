# syntax=docker/dockerfile:1
#
# txsubmission-outbound-traces (m7.7.11a): runs ouroboros-network 2.1.1.0's
# own tx-submission outbound side (txSubmissionOutbound over
# Mempool.Simple) in io-sim on scripted request sequences and writes what it
# answers (../README.md, "Tx-submission outbound traces"). Its own image, so
# neither the ledger-oracle image nor any other exporter changes. It starts
# from the oracle's cached `deps` image (the toolchain and every package
# ledger-oracle links, built from ../cabal.project and its freeze file;
# ouroboros-network 2.1.1.0 and io-sim 1.8.0.1 are in its store) and adds
# only the exporter. Build from the repository root, natively:
#
#   docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
#     -f infra/ledger-oracle/txsubmission-outbound-traces/Dockerfile \
#     --output type=image,name=vibe-node/txsubmission-outbound-traces:11.2.4-m7711a,rewrite-timestamp=true \
#     infra/ledger-oracle
#
# Stages:
#   to-deps    the exporter's plan on top of the deps image (every package is
#              already built there, so this only configures)
#   to-build   checks the Haskell sources whose behaviour the vectors record
#              against the vendored pins, then compiles the exporter
#   (final)    a slim image with the exporter

# The oracle's `deps` stage (../Dockerfile, `--target deps`) as built for the
# current cabal.project and freeze file; the image ID is recorded in
# ../README.md and vibe.tools.oracle.txsubmission_outbound_traces.
ARG DEPS_IMAGE=vibe-node/ledger-oracle-deps:11.2.4-m7010
ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
ARG DEBIAN_SNAPSHOT=20261215T000000Z

############################################################################
FROM ${DEPS_IMAGE} AS to-deps

WORKDIR /oracle
COPY cabal.project cabal.project.freeze ledger-oracle.cabal ./
COPY txsubmission-outbound-traces/txsubmission-outbound-traces.project ./
COPY txsubmission-outbound-traces/txsubmission-outbound-traces.cabal ./txsubmission-outbound-traces/
RUN mkdir -p txsubmission-outbound-traces/app \
    && cabal build exe:txsubmission-outbound-traces --project-file=txsubmission-outbound-traces.project \
         --only-dependencies -j2

############################################################################
FROM to-deps AS to-build

# The library sources whose behaviour the vectors record, from the CHaP
# tarball `cabal update` fetched (the index signatures cover its hash) and
# the library is built from. Each is checked by SHA-256: the same hashes as
# vendor/ouroboros-network at f4bf3dd0 (checked again by
# tests/conformance/network/test_txsubmission_outbound_vectors.py).
ARG NETWORK_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-network/2.1.1.0/ouroboros-network-2.1.1.0.tar.gz
ARG N=ouroboros-network-2.1.1.0
RUN mkdir -p /tmp/src && cd /tmp/src \
    && tar -xzf "${NETWORK_TARBALL}" \
         "${N}/lib/Ouroboros/Network/TxSubmission/Outbound.hs" \
         "${N}/lib/Ouroboros/Network/TxSubmission/Mempool/Simple.hs" \
         "${N}/lib/Ouroboros/Network/TxSubmission/Mempool/Reader.hs" \
         "${N}/api/lib/Ouroboros/Network/ControlMessage.hs" \
         "${N}/protocols/lib/Ouroboros/Network/Protocol/TxSubmission2/Client.hs" \
         "${N}/protocols/lib/Ouroboros/Network/Protocol/TxSubmission2/Type.hs" \
    && printf '%s\n' \
         "ac5951b768a05f4bdb576cf1f93c08998c321b0d1317c44867f77244ad4d6890  ${N}/lib/Ouroboros/Network/TxSubmission/Outbound.hs" \
         "1607a49c2c054bacafc64559a42cac443bbc4b00bca2ec96a13d173594478ea5  ${N}/lib/Ouroboros/Network/TxSubmission/Mempool/Simple.hs" \
         "91827366784cecbdc97b78099f8fd092f7d626fa83dbdef9e78595dc90f6fa89  ${N}/lib/Ouroboros/Network/TxSubmission/Mempool/Reader.hs" \
         "6b54968d8f42ae9b7ba9e2a9789582d895a2947362b976f197288d05fdef46fe  ${N}/api/lib/Ouroboros/Network/ControlMessage.hs" \
         "62cde9e54785f901026587062b646303f1f95cdffdcc866beeaeadfc4b6c60ba  ${N}/protocols/lib/Ouroboros/Network/Protocol/TxSubmission2/Client.hs" \
         "f64cf37640cef9f87dfe1ca1c21a6885366a3cfb3277cbab33b85e50453a17a1  ${N}/protocols/lib/Ouroboros/Network/Protocol/TxSubmission2/Type.hs" \
       | sha256sum -c - \
    && cd / && rm -rf /tmp/src
COPY txsubmission-outbound-traces/app ./txsubmission-outbound-traces/app
RUN cabal build exe:txsubmission-outbound-traces --project-file=txsubmission-outbound-traces.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:txsubmission-outbound-traces --project-file=txsubmission-outbound-traces.project)" /out/txsubmission-outbound-traces \
    && strip /out/txsubmission-outbound-traces \
    && /out/txsubmission-outbound-traces --version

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
COPY --from=to-build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=to-build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=to-build /out/txsubmission-outbound-traces /usr/local/bin/txsubmission-outbound-traces
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && txsubmission-outbound-traces --version
ENTRYPOINT ["txsubmission-outbound-traces"]
CMD ["--version"]
