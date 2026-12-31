#!/usr/bin/env bash
# build_genesis_traces.sh: the genesis-traces image (M7.0.16, VNODE-801),
# built twice on the devnet host, the second time with the exporter stages
# uncached, and the two image IDs compared. Heavy (it compiles the
# consensus-diffusion test modules and runs Haskell's own Genesis, GSM and
# leaky bucket test trees), so it runs only through the devnet lock, in the
# long slot, never on a laptop:
#
#   infra/devnet/devnet-run --slot long --purpose 'M7.0.16 genesis-traces image build' \
#       --duration 4h -- infra/ledger-oracle/scripts/build_genesis_traces.sh
#
# Steps:
#  1. check that the deps image (vibe-node/ledger-oracle-deps:11.2.4-m7010,
#     the base of every exporter image) is on the host; if it is not, build
#     it from infra/ledger-oracle (`--target deps`). Print its ID, and warn
#     (without failing) when it is not the ID ../README.md records for that
#     tag (RECORDED_DEPS_ID below): the exporter still builds on another deps
#     image, but the record then has to name the one it was built on;
#  2. build 1: the README's build ("Genesis traces", ../README.md), named
#     vibe-node/genesis-traces:11.2.4-m7016c (M7.0.16c; 11.2.4-m7016 names the
#     first build, which is not rebuilt under that tag);
#  3. build 2: the same with the gt-build stage (the exporter's compile and
#     the upstream test run) uncached (--no-cache-filter), named
#     ...-m7016-rebuild;
#  4. print both image IDs and `genesis-traces --version` of build 1; exit 1
#     if the IDs differ (both images are kept for the comparison).
# As for the other exporter images, the containerd store may end a build
# with a rewrite-timestamp/unpack error after the image is named: the image
# is complete, so the script compares the IDs and does not trust the exit
# status. No prune, no daemon change, no push.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}"

DEPS=vibe-node/ledger-oracle-deps:11.2.4-m7010
# The ID ../README.md records for $DEPS ("Mempool traces": the build used
# DEPS_IMAGE=...-m7010, image ID ...); also in
# vibe.tools.conformance.provenance. Keep the three in step.
RECORDED_DEPS_ID=sha256:3989755b0321da8c9115f2f9ec4d9fa3be1d61b1fe63786b504c568bf392a15a
NAME=vibe-node/genesis-traces:11.2.4-m7016c
EPOCH=1797288911
DOCKERFILE=infra/ledger-oracle/genesis-traces/Dockerfile

[ -f "$DOCKERFILE" ] || { echo "build_genesis_traces: run from the repository root" >&2; exit 2; }
echo "build_genesis_traces: docker $(docker version --format '{{.Server.Version}}'), $(docker buildx version)"

if ! docker image inspect "$DEPS" >/dev/null 2>&1; then
    echo "build_genesis_traces: $DEPS is not on this host; building it (--target deps)"
    docker buildx build --provenance=false --target deps --load -t "$DEPS" infra/ledger-oracle
fi
deps_id="$(docker image inspect --format '{{.Id}}' "$DEPS")"
echo "build_genesis_traces: deps image $DEPS $deps_id"
if [ "$deps_id" != "$RECORDED_DEPS_ID" ]; then
    echo "build_genesis_traces: WARNING: $DEPS is $deps_id, not the $RECORDED_DEPS_ID" \
         "that infra/ledger-oracle/README.md records; record the ID above with the image" >&2
fi

build() {  # build TAG ARG...: one build, named TAG; logs to stderr, the image ID to stdout
    local tag=$1 start=$SECONDS rc=0
    shift
    echo "build_genesis_traces: building $tag" >&2
    docker buildx build --progress=plain --provenance=false \
        --build-arg SOURCE_DATE_EPOCH="$EPOCH" "$@" \
        -f "$DOCKERFILE" \
        --output "type=image,name=$tag,rewrite-timestamp=true" \
        infra/ledger-oracle >&2 || rc=$?
    [ "$rc" = 0 ] || echo "build_genesis_traces: buildx exited $rc (the image ID decides)" >&2
    echo "build_genesis_traces: $tag took $((SECONDS - start)) s" >&2
    docker image inspect --format '{{.Id}}' "$tag"
}

id1="$(build "$NAME")"
id2="$(build "$NAME-rebuild" --no-cache-filter gt-build)"
echo "build_genesis_traces: build 1 $id1"
echo "build_genesis_traces: build 2 $id2"
docker run --rm --network none "$NAME" --version
if [ "$id1" != "$id2" ]; then
    echo "build_genesis_traces: the two builds differ; both images kept" >&2
    exit 1
fi
docker rmi "$NAME-rebuild" >/dev/null
echo "build_genesis_traces: reproducible; record $id1 in genesis_traces.PINNED_IMAGES and ../README.md"
