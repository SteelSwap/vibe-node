#!/usr/bin/env bash
# applytx_timing.sh: M7.4.21's applyTx timing on the devnet host, Haskell and
# vibe on the same corpus (the M7.4.21 held-off row "applyTx timing on the
# devnet host", docs/development/milestones.md). A CPU timing: run it only
# through the devnet lock, alone on the host, in the long slot (it builds this
# commit's test image):
#
#   infra/devnet/devnet-run --exclusive --purpose 'M7.4.21 applyTx timing' \
#       --duration 45m -- infra/devnet/scripts/applytx_timing.sh
#
# The harness, infra/devnet/scripts/applytx_timing.py (its docstring says what
# is timed), runs in the devnet-tests image of the shipped commit with
# vibe.tools from the shipped tree, mounted at its host path, as
# infra/ledger-oracle/scripts/oracle_checks_devnet.sh runs its steps: the
# oracle client starts the oracle with `docker run -v PATH:PATH` through the
# host's docker socket and client, mounted read-only. No network.
#
# The oracle is $VIBE_LEDGER_ORACLE_IMAGE (default vibe-node/ledger-oracle:11.2.4-e7);
# the client runs it by ID and refuses an ID that is not pinned
# (vibe.tools.oracle.ledger.PINNED_IMAGES). The summary JSON goes to the console
# between "=== APPLYTX-TIMING-JSON-BEGIN" and "-END", and the per-case timings
# (gzipped JSON lines) as base64 between "=== APPLYTX-PER-CASE-BEGIN" and "-END";
# both are also left in $DEVNET_LOG_DIR/$PROJECT-applytx-timing/.
#
# Exit status: the harness's (0; 2 if a timed case's verdict differs from the
# frozen Haskell verdict on either side). EVERY=K times every K-th case only.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

IMAGE="${VIBE_LEDGER_ORACLE_IMAGE:-vibe-node/ledger-oracle:11.2.4-e7}"
EVERY="${EVERY:-1}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
"${C[@]}" --profile tests build devnet-tests
TESTS_IMAGE="vibe-devnet-tests:${VIBE_DEVNET_IMAGE_TAG:-local}"
tests_id="$(docker image inspect --format '{{.Id}}' "$TESTS_IMAGE")"
echo "applytx_timing: tests image $TESTS_IMAGE id $tests_id revision $(docker image inspect \
    --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$tests_id")"
echo "applytx_timing: oracle image $IMAGE id $(docker image inspect --format '{{.Id}}' "$IMAGE")"

dockerbin="$(readlink -f "$(command -v docker)")"
sock="$(docker context inspect --format '{{.Endpoints.docker.Host}}')"
sock="${sock#unix://}"
[ -S "$sock" ] || { echo "applytx_timing: no docker socket at $sock" >&2; exit 2; }
out="$DEVNET_LOG_DIR/$PROJECT-applytx-timing"
mkdir -p "$out" "$PWD/.oracle-tmp"
trap 'rm -rf "$PWD/.oracle-tmp"' EXIT

rc=0
docker run --rm --name "$PROJECT-applytx-timing" --network none \
    --user "$(id -u):$(id -g)" --group-add "$(stat -c %g "$sock")" \
    -v "$dockerbin:/usr/local/bin/docker:ro" -v "$sock:/var/run/docker.sock" \
    -v "$PWD:$PWD" -v "$out:$out" -w "$PWD" -e HOME=/tmp -e TMPDIR="$PWD/.oracle-tmp" \
    -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH="$PWD/packages/vibe-tools/src" \
    -e VIBE_LEDGER_ORACLE_IMAGE="$IMAGE" -e VIBE_DEVNET_REVISION="${VIBE_DEVNET_REVISION:-}" \
    -e TESTS_IMAGE_ID="$tests_id" \
    --entrypoint /app/.venv/bin/python "$tests_id" \
    infra/devnet/scripts/applytx_timing.py --every "$EVERY" \
    --per-case "$out/applytx-timing.per-case.jsonl.gz" | tee "$out/console.txt" || rc=$?
echo "=== APPLYTX-PER-CASE-BEGIN"
base64 -w 0 "$out/applytx-timing.per-case.jsonl.gz" || true
echo
echo "=== APPLYTX-PER-CASE-END"
echo "applytx_timing: exit $rc"
exit "$rc"
