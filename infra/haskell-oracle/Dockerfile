# syntax=docker/dockerfile:1.7
#
# Haskell oracle toolbox: the official cardano-node 11.2.4 release binaries.
#
# Haskell counterpart: cardano-node 11.2.4 `releaseBins`
# (vendor/cardano-node/flake.nix:353-368). The tarballs are the GitHub release
# assets of IntersectMBO/cardano-node tag 11.2.4 (git rev 206291115de9), pinned
# by URL and sha256 (BuildKit `ADD --checksum` refuses any other bytes). The
# binaries are statically linked, so the slim base only supplies a shell.
#
# Build (see README.md for the pinned image IDs and docker save/load):
#   docker build --build-arg SOURCE_DATE_EPOCH=1797288911 \
#     -t vibe-node/haskell-oracle:11.2.4 infra/haskell-oracle

ARG BASE=debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979

FROM ${BASE} AS fetch-amd64
ADD --checksum=sha256:fb69ec27ecf7ccaa9b44cdc0d4b3cc1e1a97898947b649a451faa9cd48ed5540 \
    https://github.com/IntersectMBO/cardano-node/releases/download/11.2.4/cardano-node-11.2.4-linux-amd64.tar.gz \
    /tmp/cardano-node.tar.gz

FROM ${BASE} AS fetch-arm64
ADD --checksum=sha256:f0bb8b864ec1e44f2b28effe051f17479672dfc50ad46e66d44cf0db6e51032b \
    https://github.com/IntersectMBO/cardano-node/releases/download/11.2.4/cardano-node-11.2.4-linux-arm64.tar.gz \
    /tmp/cardano-node.tar.gz

# TARGETARCH is set by BuildKit (amd64 or arm64); only one fetch stage runs.
FROM fetch-${TARGETARCH} AS fetch
RUN mkdir -p /opt/cardano-node \
 && tar -xzf /tmp/cardano-node.tar.gz -C /opt/cardano-node --no-same-owner \
 && /opt/cardano-node/bin/cardano-node --version

FROM ${BASE}
COPY --from=fetch /opt/cardano-node /opt/cardano-node
ENV PATH=/opt/cardano-node/bin:${PATH}
LABEL org.opencontainers.image.title="vibe-node haskell-oracle" \
      org.opencontainers.image.version="11.2.4" \
      org.opencontainers.image.revision="206291115de9cc2c6661827e60748468062f421b" \
      org.opencontainers.image.source="https://github.com/IntersectMBO/cardano-node/releases/tag/11.2.4"
WORKDIR /work
ENTRYPOINT []
CMD ["cardano-node", "--version"]
