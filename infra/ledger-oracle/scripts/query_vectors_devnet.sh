#!/usr/bin/env bash
# query_vectors_devnet.sh: write the state-query vectors on the devnet host
# (README.md, "State-query vectors"; M7.4.20b). Run it only through the devnet
# lock, in the long slot (it may build the oracle's deps stage and builds this
# commit's devnet-tests image):
#
#   infra/devnet/devnet-run --slot long --purpose 'M7.4.20b query vectors' \
#       --duration 1h30m -- infra/ledger-oracle/scripts/query_vectors_devnet.sh
#
# 1. The oracle's deps stage, tagged $DEPS_IMAGE (default
#    vibe-node/ledger-oracle-deps:11.2.4), is built from infra/ledger-oracle
#    only if no image has that tag.
# 2. The cases module (packages/vibe-cardano/tests/ledger/api/query_vector_cases.py)
#    writes the requests in the shipped commit's devnet-tests image (its venv),
#    from the shipped tree, with no network.
# 3. scripts/gen-query-vectors.sh (REQUESTS_DIR set, PYTHON=python3) compiles
#    and runs the exporter in the deps image and writes query.json and
#    query.meta.json into the shipped tree.
#
# Prints the two files' SHA-256 and the files themselves as a base64 tar.gz
# between "=== QUERY-VECTORS-TAR-BEGIN" and "=== QUERY-VECTORS-TAR-END", for
# the caller to unpack into its own tree. Nothing is pushed or committed here.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}"

DEPS_IMAGE="${DEPS_IMAGE:-vibe-node/ledger-oracle-deps:11.2.4}"
[ -f infra/ledger-oracle/Dockerfile ] || { echo "query_vectors: run from the repository root" >&2; exit 2; }

if docker image inspect "$DEPS_IMAGE" >/dev/null 2>&1; then
    echo "query_vectors: $DEPS_IMAGE exists, not rebuilt"
else
    echo "query_vectors: building the deps stage as $DEPS_IMAGE ($(date -u +%FT%TZ))"
    docker buildx build --target deps --load -t "$DEPS_IMAGE" infra/ledger-oracle
fi
echo "query_vectors: $DEPS_IMAGE = $(docker image inspect --format '{{.Id}} {{.Architecture}}' "$DEPS_IMAGE")"

docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" --profile tests build devnet-tests
TESTS_IMAGE="vibe-devnet-tests:${VIBE_DEVNET_IMAGE_TAG:-local}"
echo "query_vectors: tests image $TESTS_IMAGE = $(docker image inspect --format '{{.Id}}' "$TESTS_IMAGE")"

req="$PWD/.query-requests"
mkdir -p "$req"
trap 'rm -rf "$req"' EXIT
docker run --rm --name "$PROJECT-qv" --network none --user "$(id -u):$(id -g)" \
    -v "$PWD:$PWD" -w "$PWD/packages/vibe-cardano" -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
    --entrypoint /app/.venv/bin/python "$TESTS_IMAGE" -m tests.ledger.api.query_vector_cases "$req"
echo "query_vectors: requests $(wc -l <"$req/requests.txt") lines, sha256 $(sha256sum "$req/requests.txt" | cut -c1-64)"

REQUESTS_DIR="$req" PYTHON=python3 DEPS_IMAGE="$DEPS_IMAGE" infra/ledger-oracle/scripts/gen-query-vectors.sh

out=tests/conformance/vectors/ledger/state_query
sha256sum "$out/query.json" "$out/query.meta.json"
echo "=== QUERY-VECTORS-TAR-BEGIN"
tar -C "$out" -czf - query.json query.meta.json | base64 -w 0
echo
echo "=== QUERY-VECTORS-TAR-END"
