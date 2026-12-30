#!/usr/bin/env bash
# build_e7_native.sh: the e7 ledger-oracle image (m7.0.11c), built twice on the
# machine that runs it, natively, as the README's e7 commands build it
# (infra/ledger-oracle/README.md, "Build (reproducible)" and the e7 paragraph
# of "Pinned image"). For a second architecture's pin. Run it only through the
# devnet lock, in the long slot (it builds images):
#
#   infra/devnet/devnet-run --slot long --purpose 'M7.0.11c amd64 ledger-oracle e7 build' \
#       --duration 3h -- infra/ledger-oracle/scripts/build_e7_native.sh
#
# The two builds: the plain one, tagged vibe-node/ledger-oracle:11.2.4-e7, and
# one with the build, gen-header-deps, gen-header-build and runtime stages
# uncached, tagged 11.2.4-e7-c. Both with --provenance=false,
# SOURCE_DATE_EPOCH=1797288911 and rewrite-timestamp=true. The containerd image
# store can end a build with `exporter option "rewrite-timestamp" conflicts
# with "unpack"` after the image is named (README), so the exit status of a
# build is reported, not trusted: the image IDs decide.
#
# Prints both image IDs and the config digest (`docker save | tar -xO
# manifest.json`) and exits 1 if the two IDs differ: a build that does not
# reproduce is not pinned. Refuses (exit 3) when either tag already exists,
# unless E7_REBUILD=1 (a re-run of this script's own build).
#
# ORACLE_TAG (default 11.2.4-e7) and NO_CACHE_STAGES (default
# build,gen-header-deps,gen-header-build,runtime) build a later image of the
# same Dockerfile the same way (tags $ORACLE_TAG and $ORACLE_TAG-c), as in
# build_e7_oci.sh; with neither set it is the e7 build. devnet-run does not
# forward the local environment: `-- env ORACLE_TAG=11.2.4-e8 infra/...`.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}"

ORACLE_TAG="${ORACLE_TAG:-11.2.4-e7}"
NO_CACHE_STAGES="${NO_CACHE_STAGES:-build,gen-header-deps,gen-header-build,runtime}"
TAG=vibe-node/ledger-oracle:$ORACLE_TAG
TAG_C=vibe-node/ledger-oracle:$ORACLE_TAG-c
EPOCH=1797288911

[ -f infra/ledger-oracle/Dockerfile ] || { echo "build_e7_native: run from the repository root" >&2; exit 2; }
for t in "$TAG" "$TAG_C"; do
    if docker image inspect "$t" >/dev/null 2>&1 && [ "${E7_REBUILD:-0}" != 1 ]; then
        echo "build_e7_native: $t already exists ($(docker image inspect --format '{{.Id}}' "$t")); E7_REBUILD=1 to rebuild it" >&2
        exit 3
    fi
done

echo "build_e7_native: machine $(uname -m), docker $(docker version --format '{{.Server.Version}}'), $(docker buildx version)"
echo "build_e7_native: storage driver $(docker info --format '{{.Driver}}')"

build() {
    local start=$SECONDS rc=0
    docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH="$EPOCH" "$@" \
        infra/ledger-oracle || rc=$?
    echo "build_e7_native: build exited $rc after $((SECONDS - start)) s (the image ID decides)"
}

# config_digest IMAGE: the config blob of IMAGE's manifest, as docker save lists it.
config_digest() {
    docker save "$1" | tar -xO manifest.json | python3 -c '
import json, sys
cfg = json.load(sys.stdin)[0]["Config"]
name = cfg.rsplit("/", 1)[-1].removesuffix(".json")
print("sha256:" + name)'
}

echo "build_e7_native: build 1, $TAG"
build --output "type=image,name=$TAG,rewrite-timestamp=true"
echo "build_e7_native: build 2, $TAG_C ($NO_CACHE_STAGES uncached)"
build --no-cache-filter "$NO_CACHE_STAGES" \
    --output "type=image,name=$TAG_C,rewrite-timestamp=true"

id1="$(docker image inspect --format '{{.Id}}' "$TAG")"
id2="$(docker image inspect --format '{{.Id}}' "$TAG_C")"
cfg1="$(config_digest "$TAG")"
cfg2="$(config_digest "$TAG_C")"
echo "build_e7_native: $TAG id $id1 config $cfg1"
echo "build_e7_native: $TAG_C id $id2 config $cfg2"
docker run --rm --network none "$id1" --version
if [ "$id1" != "$id2" ] || [ "$cfg1" != "$cfg2" ]; then
    echo "build_e7_native: FAIL: the two builds differ; not reproducible, do not pin" >&2
    exit 1
fi
echo "build_e7_native: OK: both builds are $id1 (config $cfg1)"
