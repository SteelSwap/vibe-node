#!/usr/bin/env bash
# build_e7_oci.sh: the e7 ledger-oracle image (m7.0.11c) built twice by a
# BuildKit builder of its own, each build exported as an OCI archive with
# rewrite-timestamp=true and then loaded into the daemon. For a Docker daemon
# with the classic image store, whose own exporter ignores rewrite-timestamp
# (build_e7_native.sh: two native builds there differ only in file times).
# Each build writes two archives from the same solve: the OCI one (type=oci),
# whose digests are compared, and a Docker one (type=docker, the same exporter
# plus the manifest.json the classic store's `docker load` needs: it cannot
# load an OCI layout alone, "open .../blobs/json: no such file"), which is
# loaded. Two --output flags in one build need buildx 0.13 or later. Run it
# only through the devnet lock, in the long slot (it builds images):
#
#   infra/devnet/devnet-run --slot long --purpose 'M7.0.11c amd64 ledger-oracle e7 OCI build' \
#       --duration 4h -- infra/ledger-oracle/scripts/build_e7_oci.sh
#
# A later image of the same Dockerfile is built the same way under its own tag
# (devnet-run does not forward the local environment, so set it in the command):
#
#   infra/devnet/devnet-run --slot long --purpose 'M7.0.16c amd64 ledger-oracle e8 OCI build' \
#       --duration 4h -- env ORACLE_TAG=11.2.4-e8 infra/ledger-oracle/scripts/build_e7_oci.sh
#
# ORACLE_TAG (default 11.2.4-e7) is the tag; its last part (e7, e8) names the
# builder and the work directory. NO_CACHE_STAGES (default
# build,gen-header-deps,gen-header-build,runtime) are the stages build 2
# leaves uncached. With neither set the script is the e7 build it always was.
#
# Steps:
#  1. create a docker-container builder of its own (BuildKit $BUILDKIT_IMAGE,
#     the version the arm64 pins were built with), refusing to reuse one;
#  2. build 1, the README's plain e7 build, and build 2, with the build,
#     gen-header-deps, gen-header-build and runtime stages uncached, both with
#     --provenance=false, SOURCE_DATE_EPOCH=1797288911 and
#     --output type=oci,dest=...,rewrite-timestamp=true and
#     --output type=docker,dest=...,rewrite-timestamp=true;
#  3. remove the builder (build 2 reused build 1's layers in it);
#  4. read each OCI archive's manifest digest (index.json) and config digest
#     (the manifest's config), and each Docker archive's config digest
#     (manifest.json); docker load each Docker archive, read the loaded image ID;
#  5. if both builds agree on all of them, each Docker archive's config is its
#     OCI archive's, and the loaded ID is the config digest (as the classic
#     store's IDs are), tag the image
#     vibe-node/ledger-oracle:11.2.4-e7, drop the load tags, and remove the
#     image the tag named before only when no tag and no container uses it.
#     If they differ, exit 1 and keep both loaded images (tags -oci1, -oci2).
# The builder (container, state volume and cache) is removed on every exit, the
# archives too; the BuildKit image is removed if this run pulled it and nothing
# uses it. No prune, no daemon change.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}"

REPO=vibe-node/ledger-oracle
ORACLE_TAG="${ORACLE_TAG:-11.2.4-e7}"
NO_CACHE_STAGES="${NO_CACHE_STAGES:-build,gen-header-deps,gen-header-build,runtime}"
TAG=$REPO:$ORACLE_TAG
label="${ORACLE_TAG##*-}"
EPOCH=1797288911
BUILDKIT_IMAGE="${BUILDKIT_IMAGE:-moby/buildkit:v0.23.2}"
BUILDER="vibe-$label-repro-${PROJECT#vibe-devnet-}"
work="$PWD/.$label-oci"

[ -f infra/ledger-oracle/Dockerfile ] || { echo "build_e7_oci: run from the repository root" >&2; exit 2; }
if docker buildx inspect "$BUILDER" >/dev/null 2>&1; then
    echo "build_e7_oci: builder $BUILDER already exists; not reusing it" >&2
    exit 3
fi
had_buildkit=0
docker image inspect "$BUILDKIT_IMAGE" >/dev/null 2>&1 && had_buildkit=1

cleanup() {
    docker buildx rm "$BUILDER" >/dev/null 2>&1 && echo "build_e7_oci: builder $BUILDER removed" || true
    rm -rf "$work"
    if [ "$had_buildkit" = 0 ] && docker image inspect "$BUILDKIT_IMAGE" >/dev/null 2>&1 \
        && [ -z "$(docker ps -a -q --filter ancestor="$BUILDKIT_IMAGE")" ]; then
        docker rmi "$BUILDKIT_IMAGE" >/dev/null && echo "build_e7_oci: $BUILDKIT_IMAGE removed (this run pulled it)"
    fi
}
trap cleanup EXIT
mkdir -p "$work"

echo "build_e7_oci: $TAG (build 2 uncached: $NO_CACHE_STAGES)"
echo "build_e7_oci: docker $(docker version --format '{{.Server.Version}}'), $(docker buildx version)"
docker buildx create --name "$BUILDER" --driver docker-container \
    --driver-opt "image=$BUILDKIT_IMAGE" >/dev/null
docker buildx inspect --bootstrap "$BUILDER" | grep -E '^(Name|Driver|BuildKit version|Platforms):' || true

build() {  # build N ARG...: one build into $work/eN.tar (OCI) and $work/eN.docker.tar
    local n=$1 start=$SECONDS
    shift
    echo "build_e7_oci: build $n"
    docker buildx build --builder "$BUILDER" --progress=plain --provenance=false \
        --build-arg SOURCE_DATE_EPOCH="$EPOCH" "$@" \
        --output "type=oci,dest=$work/e$n.tar,name=$TAG-oci$n,rewrite-timestamp=true" \
        --output "type=docker,dest=$work/e$n.docker.tar,name=$TAG-oci$n,rewrite-timestamp=true" \
        infra/ledger-oracle
    echo "build_e7_oci: build $n done after $((SECONDS - start)) s"
}

# digests FILE: "<manifest digest> <config digest>" of an OCI archive with one image.
digests() {
    python3 - "$1" <<'EOF'
import json, sys, tarfile
with tarfile.open(sys.argv[1]) as t:
    read = lambda name: t.extractfile(name).read()
    (m,) = json.loads(read("index.json"))["manifests"]
    manifest = json.loads(read("blobs/" + m["digest"].replace(":", "/")))
    print(m["digest"], manifest["config"]["digest"])
EOF
}

# docker_config FILE: the config digest a Docker archive's manifest.json names.
docker_config() {
    python3 - "$1" <<'EOF'
import json, sys, tarfile
with tarfile.open(sys.argv[1]) as t:
    (m,) = json.loads(t.extractfile("manifest.json").read())
    print("sha256:" + m["Config"].rsplit("/", 1)[-1].removesuffix(".json"))
EOF
}

# load N: docker load the Docker archive of build N, print the loaded image ID.
load() {
    local out
    out="$(docker load -i "$work/e$1.docker.tar")"
    echo "$out" >&2
    case "$out" in
        *"Loaded image ID: "*) echo "${out##*Loaded image ID: }" ;;
        *) docker image inspect --format '{{.Id}}' "$TAG-oci$1" ;;
    esac
}

build 1
build 2 --no-cache-filter "$NO_CACHE_STAGES"
docker buildx rm "$BUILDER" >/dev/null && echo "build_e7_oci: builder $BUILDER removed (both builds done)"

read -r man1 cfg1 < <(digests "$work/e1.tar")
read -r man2 cfg2 < <(digests "$work/e2.tar")
dcfg1="$(docker_config "$work/e1.docker.tar")"
dcfg2="$(docker_config "$work/e2.docker.tar")"
for d in "$man1" "$cfg1" "$man2" "$cfg2" "$dcfg1" "$dcfg2"; do
    [[ "$d" == sha256:* ]] || { echo "build_e7_oci: could not read an archive's digests" >&2; exit 2; }
done
id1="$(load 1)"
id2="$(load 2)"
echo "build_e7_oci: build 1 manifest $man1 config $cfg1 docker config $dcfg1 loaded id $id1"
echo "build_e7_oci: build 2 manifest $man2 config $cfg2 docker config $dcfg2 loaded id $id2"
if [ "$man1" != "$man2" ] || [ "$cfg1" != "$cfg2" ] || [ "$id1" != "$id2" ] \
    || [ "$dcfg1" != "$cfg1" ] || [ "$dcfg2" != "$cfg2" ]; then
    echo "build_e7_oci: FAIL: the two builds differ; not reproducible, do not pin" >&2
    for n in 1 2; do
        echo "build_e7_oci: build $n manifest:"
        python3 - "$work/e$n.tar" <<'EOF'
import json, sys, tarfile
with tarfile.open(sys.argv[1]) as t:
    (m,) = json.loads(t.extractfile("index.json").read())["manifests"]
    print(t.extractfile("blobs/" + m["digest"].replace(":", "/")).read().decode())
EOF
    done
    exit 1
fi
[ "$id1" = "$cfg1" ] || { echo "build_e7_oci: FAIL: loaded ID $id1 is not the config digest $cfg1" >&2; exit 1; }
echo "build_e7_oci: OK: both builds are manifest $man1, config $cfg1"

old="$(docker image inspect --format '{{.Id}}' "$TAG" 2>/dev/null || true)"
docker tag "$id1" "$TAG"
docker rmi "$TAG-oci1" "$TAG-oci2" >/dev/null
echo "build_e7_oci: $TAG = $(docker image inspect --format '{{.Id}}' "$TAG")"
if [ -n "$old" ] && [ "$old" != "$id1" ]; then
    tags="$(docker image inspect --format '{{join .RepoTags " "}}' "$old")"
    users="$(docker ps -a -q --filter ancestor="$old")"
    if [ -z "$tags" ] && [ -z "$users" ]; then
        docker rmi "$old" >/dev/null && echo "build_e7_oci: the earlier $TAG image $old removed"
    else
        echo "build_e7_oci: the earlier $TAG image $old kept (tags: ${tags:-none}; containers: ${users:-none})"
    fi
fi
docker run --rm --network none "$id1" --version
