#!/usr/bin/env bash
# build_e8.sh: the ledger oracle's e8 image (M7.0.16c, VNODE-807: e7 plus the
# LoE ChainDB sessions), built twice on the devnet host on top of the pinned
# deps image, the second time with the `build` stage (the oracle's own
# compile) uncached, and the two image IDs compared. amd64 only: there is no arm64 e8 pin. Run it only
# through the devnet lock, in the long slot:
#
#   infra/devnet/devnet-run --slot long --purpose 'M7.0.16c amd64 ledger-oracle e8 build' \
#       --duration 3h -- infra/ledger-oracle/scripts/build_e8.sh
#
# As genesis-traces is pinned (build_genesis_traces.sh, ../README.md "Genesis
# traces"), the build starts from the deps image, not from the toolchain: it
# never builds the deps image and never downloads GHC or the dependency set.
# So e8's reproducibility is shown on top of that deps image only
# (../README.md, "Pinned image", e8; the toolchain-level gap is VNODE-813).
#
# Steps:
#  1. refuse (exit 3) unless the deps image $DEPS is on the host; print its ID
#     and warn (without failing) when it is not $PINNED_DEPS_ID, the base
#     genesis-traces is pinned on;
#  2. refuse (exit 3) unless the deps image's build-plan files
#     (/oracle/cabal.project, cabal.project.freeze, ledger-oracle.cabal, which
#     the `build` stage compiles against) are this tree's: the deps stage is
#     replaced by the image, so the tree's copies are not used;
#  3. build 1: the runtime target with the deps stage taken from the image
#     (--build-context deps=docker-image://...), named $NAME;
#  4. build 2: the same with the `build` stage uncached, named $NAME-rebuild.
#     `build` compiles the oracle's source, the only source e8 changes; the
#     runtime image's layers that copy from it are rebuilt because their input
#     is new. The gen-header stages (gen-header's source and dependencies are
#     e7's) and the runtime's apt layer stay cached, as build_genesis_traces.sh
#     uncaches only its gt-build stage: uncaching them would re-download their
#     package tarballs and apt packages on every build;
#  5. print both image IDs and `ledger-oracle --version` of build 1; exit 1 if
#     the IDs differ (both images are kept for the comparison).
# The gen-header stages fetch a package tarball from CHaP only when the deps
# image's cabal cache did not keep it (../README.md "Known limits"), and the
# runtime stage installs apt packages; on a host whose build cache holds those
# layers nothing is fetched. OFFLINE=1 builds with --network none, so a layer
# that is not cached fails instead of downloading. As for the other images, the containerd store may end a
# build with a rewrite-timestamp/unpack error after the image is named: the
# image is complete, so the script compares the IDs and does not trust the
# exit status. No prune, no daemon change, no push.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}"

DEPS=vibe-node/ledger-oracle-deps:11.2.4-m7010
# The deps image genesis-traces is pinned on (../README.md "Genesis traces",
# "Pinned build"; vibe.tools.oracle.ledger.LOE_SESSION_BASE_DEPS_IMAGE_ID).
PINNED_DEPS_ID=sha256:414a83719408ee94749e869bd8e2edb9ffd9ca98a10aca147c995b9e52423592
NAME=vibe-node/ledger-oracle:11.2.4-e8
EPOCH=1797288911
DIR=infra/ledger-oracle

[ -f "$DIR/Dockerfile" ] || { echo "build_e8: run from the repository root" >&2; exit 2; }
echo "build_e8: docker $(docker version --format '{{.Server.Version}}'), $(docker buildx version)"

if ! docker image inspect "$DEPS" >/dev/null 2>&1; then
    echo "build_e8: $DEPS is not on this host; refusing (this script never builds it)" >&2
    exit 3
fi
deps_id="$(docker image inspect --format '{{.Id}}' "$DEPS")"
echo "build_e8: deps image $DEPS $deps_id"
if [ "$deps_id" != "$PINNED_DEPS_ID" ]; then
    echo "build_e8: WARNING: $DEPS is $deps_id, not the $PINNED_DEPS_ID" \
         "genesis-traces is pinned on; record the ID above as e8's base" >&2
fi

plan_files=(cabal.project cabal.project.freeze ledger-oracle.cabal)
in_image="$(docker run --rm --network none --entrypoint sha256sum -w /oracle "$DEPS" "${plan_files[@]}")"
in_tree="$(cd "$DIR" && sha256sum "${plan_files[@]}")"
echo "build_e8: build-plan files in $DEPS:"
echo "$in_image"
if [ "$in_image" != "$in_tree" ]; then
    echo "build_e8: the deps image's build-plan files are not this tree's; refusing" >&2
    echo "$in_tree" >&2
    exit 3
fi

net=()
[ "${OFFLINE:-0}" = 1 ] && net=(--network none)

build() {  # build TAG ARG...: one build, named TAG; logs to stderr, the image ID to stdout
    local tag=$1 start=$SECONDS rc=0
    shift
    echo "build_e8: building $tag" >&2
    docker buildx build --progress=plain --provenance=false \
        --build-arg SOURCE_DATE_EPOCH="$EPOCH" "${net[@]}" "$@" \
        --target runtime \
        --build-context deps=docker-image://"$DEPS" \
        --output "type=image,name=$tag,rewrite-timestamp=true" \
        "$DIR" >&2 || rc=$?
    [ "$rc" = 0 ] || echo "build_e8: buildx exited $rc (the image ID decides)" >&2
    echo "build_e8: $tag took $((SECONDS - start)) s" >&2
    docker image inspect --format '{{.Id}}' "$tag"
}

id1="$(build "$NAME")"
id2="$(build "$NAME-rebuild" --no-cache-filter build)"
echo "build_e8: build 1 $id1"
echo "build_e8: build 2 $id2"
docker run --rm --network none "$NAME" --version
if [ "$id1" != "$id2" ]; then
    echo "build_e8: the two builds differ; both images kept" >&2
    exit 1
fi
docker rmi "$NAME-rebuild" >/dev/null
echo "build_e8: reproducible on $DEPS $deps_id; record $id1 (amd64, classic store)" \
     "in vibe.tools.oracle.ledger.PINNED_IMAGES and ../README.md with that base"
