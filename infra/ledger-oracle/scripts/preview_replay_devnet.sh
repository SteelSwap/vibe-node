#!/usr/bin/env bash
# preview_replay_devnet.sh: M7.0.11c's preview replay re-freeze on the devnet
# host (the held rows "Haskell digests after every preview block" and "a
# preview replay re-freeze with --nes-every", VNODE-529). Run it only through
# the devnet lock, in the long slot (it builds this commit's test image and
# runs one preview-sized oracle, about 6 GB, for about an hour per pass):
#
#   infra/devnet/devnet-run --slot long --purpose 'M7.0.11c preview replay re-freeze' \
#       --duration 3h -- infra/ledger-oracle/scripts/preview_replay_devnet.sh INPUTS
#
# INPUTS is a directory under the host user's home, given relative to it,
# holding the preview inputs, which are not in the repository (copied there
# first, never downloaded): `immutable/` with chunks 20772-20780 (`.chunk`,
# `.primary`, `.secondary`) of a Haskell-written preview ImmutableDB, and
# db-analyser 11.2.4's snapshots `89735034_db-analyser` (A) and
# `89771093_db-analyser` (B). replay_vectors checks nothing about them itself;
# the freeze records every input's SHA-256 and test_preview_replay.py checks
# them before it replays.
#
# The freeze is vibe.tools.oracle.replay_vectors with the pinned e7 image
# ($VIBE_LEDGER_ORACLE_IMAGE, default vibe-node/ledger-oracle:11.2.4-e7; the
# client refuses an unpinned one): --ext-digest (Haskell's ExtLedgerState
# digest after every block), the UTxO digests every 25th block and at the
# epoch-1039 block as before, and --nes-every 25 (the whole NewEpochState).
# Then --check recomputes everything and compares byte for byte. The frozen
# directory is printed as a base64 tar between "=== PREVIEW-REPLAY-TAR-BEGIN"
# and "=== PREVIEW-REPLAY-TAR-END".
#
# Each step runs in the devnet-tests image of the shipped commit (its venv),
# from the shipped tree mounted at its own host path, with vibe.tools from that
# tree, as oracle_checks_devnet.sh does; the oracle containers are started by
# the host's daemon through its socket. No network.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"
[ $# -eq 1 ] || { echo "usage: $0 INPUTS (relative to the host user's home)" >&2; exit 2; }
inputs="$HOME/$1"
for f in immutable/20772.chunk 89735034_db-analyser/state 89771093_db-analyser/tables; do
    [ -e "$inputs/$f" ] || { echo "preview_replay: $inputs/$f is missing" >&2; exit 2; }
done

IMAGE="${VIBE_LEDGER_ORACLE_IMAGE:-vibe-node/ledger-oracle:11.2.4-e7}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
"${C[@]}" --profile tests build devnet-tests
TESTS_IMAGE="vibe-devnet-tests:${VIBE_DEVNET_IMAGE_TAG:-local}"

dockerbin="$(readlink -f "$(command -v docker)")"
sock="$(docker context inspect --format '{{.Endpoints.docker.Host}}')"
sock="${sock#unix://}"
[ -S "$sock" ] || { echo "preview_replay: no docker socket at $sock" >&2; exit 2; }
out="$DEVNET_LOG_DIR/$PROJECT-preview-replay"
mkdir -p "$out" "$PWD/.oracle-tmp"
trap 'rm -rf "$PWD/.oracle-tmp"' EXIT
echo "preview_replay: oracle image $IMAGE = $(docker image inspect --format '{{.Id}}' "$IMAGE")"

n=0
failed=()
step() {  # step NAME ARG...: python ARG... in the test image, from this tree, logged
    local name=$1 start=$SECONDS rc=0
    shift
    n=$((n + 1))
    echo "=== step $name ($(date -u +%FT%TZ))"
    docker run --rm --name "$PROJECT-pr-$n" --network none \
        --user "$(id -u):$(id -g)" --group-add "$(stat -c %g "$sock")" \
        -v "$dockerbin:/usr/local/bin/docker:ro" -v "$sock:/var/run/docker.sock" \
        -v "$PWD:$PWD" -v "$inputs:$inputs:ro" -w "$PWD" \
        -e HOME=/tmp -e TMPDIR="$PWD/.oracle-tmp" -e PYTHONDONTWRITEBYTECODE=1 \
        -e PYTHONPATH="$PWD/packages/vibe-tools/src" -e VIBE_LEDGER_ORACLE_IMAGE="$IMAGE" \
        --entrypoint /app/.venv/bin/python "$TESTS_IMAGE" "$@" 2>&1 | tee "$out/$name.txt" || rc=$?
    echo "=== step $name: exit $rc after $((SECONDS - start)) s"
    [ "$rc" = 0 ] || failed+=("$name")
}

P=tests/conformance/vectors/block/preview-replay
args=(-m vibe.tools.oracle.replay_vectors
    --snapshot "$inputs/89735034_db-analyser" --immutable "$inputs/immutable"
    --config infra/preview-deploy/haskell-preview/config/config.json --end-slot 89771093
    --end-snapshot "$inputs/89771093_db-analyser" --digest-every 25 --digest-at 89769600
    --ext-digest --nes-every 25 --rts "-c -M5g" --progress --out "$P")
step freeze "${args[@]}"
if [ ${#failed[@]} -eq 0 ]; then
    step check "${args[@]}" --check
fi
echo "=== PREVIEW-REPLAY-TAR-BEGIN"
tar -C "$(dirname "$P")" -czf - "$(basename "$P")" | base64 -w 0
echo
echo "=== PREVIEW-REPLAY-TAR-END"

if [ ${#failed[@]} -gt 0 ]; then
    echo "preview_replay: FAILED: ${failed[*]}"
    exit 1
fi
echo "preview_replay: the freeze and its --check passed"
