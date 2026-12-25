# syntax=docker/dockerfile:1
#
# storage-traces pass 3 (m7.6.5b): Haskell's own ChainDB state machine as
# command/response traces (../../README.md, "Storage-model traces", pass 3).
# Its own image, so neither the ledger-oracle image nor the pass 1/2
# storage-traces image changes. It starts from the oracle's cached `deps`
# image (the toolchain and every package ledger-oracle links, built from
# ../../cabal.project and its freeze file) and adds only what this exporter
# needs. Build from the repository root, natively:
#
#   docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
#     -f infra/ledger-oracle/storage-traces/chaindb-sm/Dockerfile \
#     --output type=image,name=vibe-node/chaindb-sm-traces:11.2.4-m765b,rewrite-timestamp=true \
#     infra/ledger-oracle
#
# Stages:
#   sm-deps    the exporter's extra test libraries, on top of the deps image
#   sm-build   storage-test's ChainDB StateMachine, its Model and the modules
#              they import, from the ouroboros-consensus 5.5.0.0 tarball,
#              plus the exporter; runs Haskell's own q-s-m property once
#   (final)    a slim image with the exporter

# The oracle's `deps` stage (../../Dockerfile, `--target deps`) as built for
# the current cabal.project and freeze file; the image ID is recorded in
# ../../README.md (pass 3) and vibe.tools.oracle.chaindb_sm_traces.
ARG DEPS_IMAGE=vibe-node/ledger-oracle-deps:11.2.4-m7010
ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
ARG DEBIAN_SNAPSHOT=20261215T000000Z

############################################################################
FROM ${DEPS_IMAGE} AS sm-deps

WORKDIR /oracle
# The oracle's plan files as they are in the repository (the deps image was
# built from the same cabal.project and freeze file), then this exporter's
# project and package description.
COPY cabal.project cabal.project.freeze ledger-oracle.cabal ./
COPY storage-traces/chaindb-sm/chaindb-sm-traces.project ./
COPY storage-traces/chaindb-sm/chaindb-sm-traces.cabal ./chaindb-sm-traces/
RUN mkdir -p chaindb-sm-traces/app chaindb-sm-traces/storage-test \
    && cabal build exe:chaindb-sm-traces --project-file=chaindb-sm-traces.project \
         --only-dependencies -j2

############################################################################
FROM sm-deps AS sm-build

# Haskell's own storage-test modules, from the ouroboros-consensus 5.5.0.0
# tarball that `cabal update` fetched from CHaP (the index signature covers
# its hash) and the library is built from. Each is checked by SHA-256 (the
# same hashes as vendor/ouroboros-consensus at 88ae3dbc, checked again by
# tests/conformance/storage/test_chaindb_follower_traces.py). The only edit
# drops StateMachine.hs's export list (lines 33-80) so that the exporter can
# use smUnused, genSecurityParam, lockstep, toMock, mkArgs and the Model
# record; the build fails if anything else would change. The library modules
# whose behaviour the traces record (Impl/Follower.hs, Impl/ChainSel.hs,
# Impl/Background.hs and the testlib's storage TestBlock) are checked too.
ARG CONSENSUS_TARBALL=/root/.cabal/packages/cardano-haskell-packages/ouroboros-consensus/5.5.0.0/ouroboros-consensus-5.5.0.0.tar.gz
ARG PKG=ouroboros-consensus-5.5.0.0/ouroboros-consensus
ARG T=test/storage-test/Test/Ouroboros/Storage
RUN mkdir -p /tmp/consensus \
    && tar -xzf "${CONSENSUS_TARBALL}" -C /tmp/consensus "${PKG}/test/storage-test" "${PKG}/src" \
    && cd "/tmp/consensus/${PKG}" \
    && printf '%s\n' \
         "649c62b2b6be0ced9672ef1a0a3358bf05d2339baf2458552b411247f02b3690  ${T}/ChainDB/Model.hs" \
         "1992655d3782307408c4e2dce93c19549f718ef2d52701c85857387f9b05a8d6  ${T}/ChainDB/StateMachine.hs" \
         "7f57f36a96e7a1fd73907bc4bffaf6fd4fe2f184977217de80ef38139c0c72ea  ${T}/Orphans.hs" \
         "25887e6352670c7184aded2d8f69566949788d543617aa670117da242a2b3a83  ${T}/PerasCertDB/Model.hs" \
         "5cf30a9373b297a73818d1b22b3e39826b93c1366d7460c8e37ecf00a8b7c81e  ${T}/PerasVoteDB/Model.hs" \
         "9fc0556c8ed03d10bc826dacabaa78e75eb2566108d26e520033065aadad9391  ${T}/PerasVoteDB/StateMachine.hs" \
         "377eff8c211d3e27af9d9da279fbc01d000eebf18dacd2645c2a2e4e3150c14a  src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Follower.hs" \
         "c8eeaae892a1e81b0b93b30851c3427717f178b79090565b707df8c576e6e915  src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/ChainSel.hs" \
         "7d8616901bc6df82ed1e300e83585dad2998f5055ac1e1d8adf7f8286b2478f3  src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs" \
         "7dc1e7f8fa350704f58363649ac0af5f7ba19a165f28c9e96d98be62ae0db9da  src/unstable-consensus-testlib/Test/Ouroboros/Storage/TestBlock.hs" \
       | sha256sum -c - \
    && D=/oracle/chaindb-sm-traces/storage-test/Test/Ouroboros/Storage \
    && mkdir -p "$D/ChainDB" "$D/PerasCertDB" "$D/PerasVoteDB" \
    && for f in ChainDB/Model.hs Orphans.hs PerasCertDB/Model.hs PerasVoteDB/Model.hs PerasVoteDB/StateMachine.hs; do \
         cp "${T}/$f" "$D/$f"; \
       done \
    && sed '/^module Test\.Ouroboros\.Storage\.ChainDB\.StateMachine$/,/^  ) where$/c module Test.Ouroboros.Storage.ChainDB.StateMachine where' \
         "${T}/ChainDB/StateMachine.hs" > "$D/ChainDB/StateMachine.hs" \
    && { diff "${T}/ChainDB/StateMachine.hs" "$D/ChainDB/StateMachine.hs" > /tmp/sm.diff; test $? = 1; } \
    && test "$(head -n 1 /tmp/sm.diff)" = "33,80c33" \
    && test "$(grep -c '^>' /tmp/sm.diff)" = 1 \
    && test "$(grep '^>' /tmp/sm.diff)" = "> module Test.Ouroboros.Storage.ChainDB.StateMachine where" \
    && cd /oracle && rm -rf /tmp/consensus /tmp/sm.diff
COPY storage-traces/chaindb-sm/app ./chaindb-sm-traces/app
# The last command runs Haskell's own ChainDB q-s-m property (StateMachine.hs:
# 2636-2641, prop_sequential) on a fixed seed; --quickcheck-tests 2 is 200
# tests (its adjustQuickCheckTests multiplies by 100).
RUN cabal build exe:chaindb-sm-traces --project-file=chaindb-sm-traces.project -j2 \
    && mkdir -p /out \
    && cp "$(cabal list-bin exe:chaindb-sm-traces --project-file=chaindb-sm-traces.project)" /out/chaindb-sm-traces \
    && strip /out/chaindb-sm-traces \
    && /out/chaindb-sm-traces --version \
    && /out/chaindb-sm-traces tasty --quickcheck-tests 2 --quickcheck-replay 20261224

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
COPY --from=sm-build /usr/local/lib/libsodium.so* /usr/local/lib/
COPY --from=sm-build /usr/local/lib/libsecp256k1.so* /usr/local/lib/
COPY --from=sm-build /out/chaindb-sm-traces /usr/local/bin/chaindb-sm-traces
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache && chaindb-sm-traces --version
ENTRYPOINT ["chaindb-sm-traces"]
CMD ["--version"]
