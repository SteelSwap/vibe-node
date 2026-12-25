# syntax=docker/dockerfile:1.7
#
# The power-loss chaos lane (m7.0.14, Plane VNODE-482): LazyFS, a FUSE file
# system with its own page cache that writes file data to the backing
# directory only on fsync (or an explicit checkpoint), under a node's
# database. Killing LazyFS loses every un-fsynced write, which is what a
# power cut does to the kernel's page cache. See infra/devnet/chaos/README.md
# for what LazyFS drops and what it keeps.
#
# Inputs, all pinned:
#   LazyFS          dsrhaslab/lazyfs commit 3edad01aa936b81fed9bd64e47e725fc5ef6c977
#                   (2026-11-12, main: release 0.3.1 plus five fixes, among them
#                   "keep file sizes intact when listing a directory" and
#                   statfs reporting the backing file system)
#   toml11          ToruNiina/toml11 v3.7.1 = dcfe39a783a94e8d52c885e5883a6fbb21529019
#   spdlog          gabime/spdlog v1.10.0  = 76fb40d95455f249bd70824ecfcae7a8f0930fa3
#                   (LazyFS's libpcache fetches these two by tag and URL at
#                   configure time; here they are cloned at their commits and
#                   handed to CMake with FETCHCONTENT_SOURCE_DIR_*, so the
#                   configure step downloads nothing)
#   build base      debian:trixie-slim, the digest infra/haskell-oracle pins
#                   (the Haskell image is that base; the vibe-node image's
#                   python:3.14-slim base is Debian 13 too, so one build runs on both)
#   fuse3           Debian 13's fuse3 / libfuse3-4 packages (apt, as the other
#                   devnet images install their packages)
#
# Targets (infra/devnet/chaos/docker-compose.chaos.yml builds them):
#   haskell  FROM ${HASKELL_IMAGE} (cardano-node 11.2.4, static binaries)
#   vibe     FROM ${VIBE_IMAGE}    (the devnet vibe-node image, built first)
# Both add /usr/local/bin/lazyfs, libpcache, fuse3 and the two scripts
# lazyfs-run (the entrypoint: mount, then exec the node) and lazyfs-ctl (a
# command to LazyFS's fault FIFO). Running either needs /dev/fuse, CAP_SYS_ADMIN
# and, on a host with AppArmor, an unconfined profile (docker-default denies
# mount(2)); the compose override sets all three.

ARG BASE=debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
ARG HASKELL_IMAGE=vibe-node/haskell-oracle:11.2.4
ARG VIBE_IMAGE=vibe-devnet-vibe-node:local

FROM ${BASE} AS lazyfs-build
ARG LAZYFS_COMMIT=3edad01aa936b81fed9bd64e47e725fc5ef6c977
ARG TOML11_COMMIT=dcfe39a783a94e8d52c885e5883a6fbb21529019
ARG SPDLOG_COMMIT=76fb40d95455f249bd70824ecfcae7a8f0930fa3
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        ca-certificates cmake g++ git libfuse3-dev make pkg-config \
 && rm -rf /var/lib/apt/lists/*
# fetch REPO COMMIT DIR: the commit's tree, verified by its ID.
# toml11 and spdlog go where libpcache's FetchContent would put them
# (lazyfs/CMakeLists.txt includes libs/libpcache/build/_deps/spdlog-src).
ENV DEPS=/src/lazyfs/libs/libpcache/build/_deps
RUN fetch() { \
        git init -q "$3" && git -C "$3" fetch -q --depth 1 "$1" "$2" \
        && git -C "$3" checkout -q FETCH_HEAD \
        && test "$(git -C "$3" rev-parse HEAD)" = "$2"; \
    } \
 && fetch https://github.com/dsrhaslab/lazyfs "$LAZYFS_COMMIT" /src/lazyfs \
 && fetch https://github.com/ToruNiina/toml11 "$TOML11_COMMIT" "$DEPS/toml-src" \
 && fetch https://github.com/gabime/spdlog "$SPDLOG_COMMIT" "$DEPS/spdlog-src"
WORKDIR /src/lazyfs
RUN cmake -S libs/libpcache -B libs/libpcache/build -DCMAKE_BUILD_TYPE=Release \
        -DFETCHCONTENT_FULLY_DISCONNECTED=ON \
        -DFETCHCONTENT_SOURCE_DIR_TOML="$DEPS/toml-src" \
        -DFETCHCONTENT_SOURCE_DIR_SPDLOG="$DEPS/spdlog-src" \
 && cmake --build libs/libpcache/build -j"$(nproc)" \
 && cmake -S lazyfs -B lazyfs/build -DCMAKE_BUILD_TYPE=Release -DLAZYFS_BUILD_TESTS=OFF \
 && cmake --build lazyfs/build -j"$(nproc)" \
 && mkdir -p /out/bin /out/lib \
 && cp lazyfs/build/lazyfs /out/bin/lazyfs \
 && cp libs/libpcache/build/libpcache.so /out/lib/libpcache.so \
 && cp LICENSE /out/LICENSE.lazyfs \
 && printf 'lazyfs %s\ntoml11 %s\nspdlog %s\n' "$LAZYFS_COMMIT" "$TOML11_COMMIT" "$SPDLOG_COMMIT" \
        >/out/SOURCES

# The parts both targets add. A shell function in each target's RUN would
# repeat this; a stage keeps it in one place.
FROM scratch AS lazyfs-files
COPY --from=lazyfs-build /out/bin/lazyfs /usr/local/bin/lazyfs
COPY --from=lazyfs-build /out/lib/libpcache.so /usr/local/lib/libpcache.so
COPY --from=lazyfs-build /out/LICENSE.lazyfs /usr/local/share/lazyfs/LICENSE
COPY --from=lazyfs-build /out/SOURCES /usr/local/share/lazyfs/SOURCES
COPY lazyfs.toml /usr/local/share/lazyfs/lazyfs.toml
COPY --chmod=0755 lazyfs-run lazyfs-ctl /usr/local/bin/

FROM ${HASKELL_IMAGE} AS haskell
RUN apt-get update \
 && apt-get install -y --no-install-recommends fuse3 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=lazyfs-files / /
RUN ldconfig && ! ldd /usr/local/bin/lazyfs | grep 'not found' && test -x /usr/bin/fusermount3
ENTRYPOINT ["/usr/local/bin/lazyfs-run"]

FROM ${VIBE_IMAGE} AS vibe
RUN apt-get update \
 && apt-get install -y --no-install-recommends fuse3 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=lazyfs-files / /
RUN ldconfig && ! ldd /usr/local/bin/lazyfs | grep 'not found' && test -x /usr/bin/fusermount3
ENTRYPOINT ["/usr/local/bin/lazyfs-run"]
