#!/usr/bin/env bash
# n2c_bad_prefix.sh: the N2C bad-prefix differential (M7.8.2b, M7.8.10
# protocol 6, VNODE-729). infra/ledger-oracle/scripts/n2c_bad_prefix.py sends
# each malformed head (LocalTxSubmission, LocalTxMonitor and LocalStateQuery
# in StIdle, LocalTxMonitor in StAcquired, the protocol-6 heads 82 05, 83 00,
# 81 00, 82 03 and the flat frame) on a fresh V23 connection and records
# closed, open or reply. Two halves, run under devnet-run (by hand or as a
# battery step):
#
#   HALF=haskell  the freeze. Default: network-less, a forged chain and a
#                 peerless 11.2.4 node in one devnet-init container (the short
#                 slot). SERVICE=haskell-node-1 uses that running node's socket
#                 instead (a 2-node network). Copy n2c_bad_prefix.jsonl to
#                 tests/conformance/vectors/network/ to freeze it.
#   HALF=vibe     (default) the running SERVICE (default vibe-relay) over its
#                 socket, compared with FROZEN (default the committed vector).
#                 FROZEN_STEP=<step> takes it from an earlier battery step's
#                 output instead, $BATTERY_DIR/NN-<step>/n2c_bad_prefix.jsonl
#                 (a HALF=haskell SERVICE=haskell-node-1 step), because a
#                 manifest cannot name a path inside the battery's folder.
#
# Writes into $DEVNET_LOG_DIR: n2c_bad_prefix.jsonl (one row per case),
# summary.json ({"verdict": "pass|fail|void", "reason": ...}), and in service
# mode <service>.log and the container's state before and after. Exit 0 pass,
# 1 fail, 2 void. A vibe crash (the container exits or restarts, or stops
# answering a fresh handshake) is a fail with the reason, never a driver error.
# Knobs: WAIT_S (3, seconds to wait for a close), SOCKET (/data/node.socket),
# IMAGE (vibe-devnet-init:11.2.4, never built here), PYTHON (python3, the
# host's, for the summary). No compose up, no build: COMPOSE_FILE and
# COMPOSE_PROJECT_NAME as exported (a battery), else infra/devnet/docker-compose.yml
# and PROJECT, so a hand run under devnet-run (which exports neither file nor
# cds to infra/devnet) finds vibe-relay instead of the repository root's file.
set -uo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

HALF=${HALF:-vibe}
case "$HALF" in
    vibe) SERVICE=${SERVICE:-vibe-relay} ;;
    haskell) SERVICE=${SERVICE:-} ;;
    *) echo "n2c_bad_prefix: HALF must be haskell or vibe" >&2; exit 2 ;;
esac
WAIT_S=${WAIT_S:-3}
SOCKET=${SOCKET:-/data/node.socket}
IMAGE=${IMAGE:-vibe-devnet-init:11.2.4}
PYTHON=${PYTHON:-python3}
repo=$(cd "$(dirname "$0")/../../.." && pwd)
: "${COMPOSE_FILE:=$repo/infra/devnet/docker-compose.yml}" "${COMPOSE_PROJECT_NAME:=$PROJECT}"
# vibe-relay is in the compose profile vibe-relay, which the battery runner
# does not export: enable it for the ps and logs calls below.
: "${COMPOSE_PROFILES:=vibe-relay}"
export COMPOSE_FILE COMPOSE_PROJECT_NAME COMPOSE_PROFILES
FROZEN=${FROZEN:-$repo/tests/conformance/vectors/network/n2c_bad_prefix.jsonl}
scripts="$repo/infra/ledger-oracle/scripts"
out=$DEVNET_LOG_DIR
rows="$out/n2c_bad_prefix.jsonl"
mkdir -p "$out"

summary() {
    "$PYTHON" "$scripts/n2c_bad_prefix.py" summarize --half "$HALF" \
        --summary "$out/summary.json" "$@"
}
void() { summary --void "$1"; exit 2; }

if [ "$HALF" = vibe ] && [ -n "${FROZEN_STEP:-}" ]; then
    case "$FROZEN_STEP" in *[!a-z0-9-]*) void "FROZEN_STEP must be a step name ([a-z0-9-]+)" ;; esac
    [ -d "${BATTERY_DIR:-}" ] || void "FROZEN_STEP needs BATTERY_DIR (a battery run)"
    FROZEN="$BATTERY_DIR/NN-$FROZEN_STEP/n2c_bad_prefix.jsonl"  # missing: summarize voids
    for d in "$BATTERY_DIR"/[0-9]*-"$FROZEN_STEP"; do
        [[ "${d##*/}" =~ ^[0-9]+-${FROZEN_STEP}$ ]] && FROZEN="$d/n2c_bad_prefix.jsonl"
    done
fi

docker image inspect "$IMAGE" >/dev/null 2>&1 || void "image $IMAGE is not on the host"

if [ -z "$SERVICE" ]; then
    work="$out/observer-work"
    mkdir -p "$work"
    # The keys and databases go, on success or failure; the node log stays.
    cleanup() {
        rm -rf "$work/chain-db" "$work/obs-db" "$work/observer/db" \
            "$work/observer/node.socket" "$work/snapshot" "$work/tmp" "$work/bulk-creds.json"
        [ -d "$work/env" ] && find "$work/env" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
        return 0
    }
    trap cleanup EXIT
    docker run --rm --name "$PROJECT-bad-prefix" --network none \
        --user "$(id -u):$(id -g)" -e HOME=/tmp \
        -v "$scripts:/scripts:ro" -v "$work:/out" "$IMAGE" \
        python3 /scripts/n2c_bad_prefix.py run --observer /out --wait "$WAIT_S" \
        --out /out/n2c_bad_prefix.jsonl
    rc=$?
    [ "$rc" -eq 0 ] || void "observer run failed (exit $rc)"
    cp "$work/n2c_bad_prefix.jsonl" "$rows"
    summary --rows "$rows"
    exit $?
fi

cid=$(docker compose ps -q "$SERVICE" 2>/dev/null)
[ -n "$cid" ] || void "$SERVICE is not running"
state() { docker inspect -f '{{.State.Running}} {{.State.StartedAt}} {{.State.ExitCode}}' "$cid"; }
before=$(state) || void "cannot inspect $SERVICE"
case "$before" in true\ *) ;; *) void "$SERVICE is not running ($before)" ;; esac
echo "$before" >"$out/$SERVICE.state-before"

# --volumes-from: the service's own /data (its socket) and /env (the magic), read-only.
docker run --rm --name "$PROJECT-bad-prefix" --network none --user 0 \
    --volumes-from "$cid:ro" -v "$scripts:/scripts:ro" "$IMAGE" \
    python3 /scripts/n2c_bad_prefix.py run --socket "$SOCKET" --wait "$WAIT_S" --out - \
    >"$rows"
rc=$?

after=$(state 2>&1) || after="gone"
echo "$after" >"$out/$SERVICE.state-after"
if [ -n "${STEP_START:-}" ]; then
    docker compose logs --no-color --since "$STEP_START" "$SERVICE" >"$out/$SERVICE.log" 2>&1 || true
fi
crash=()
if [ "$after" != "$before" ]; then
    crash=(--crash "$SERVICE exited or restarted during the step (before: $before; after: $after)")
fi
if [ "$rc" -ne 0 ]; then
    why="the run container failed (exit $rc)"
    [ "$rc" -eq 3 ] && why="$SERVICE gave no V23 handshake before any case"
    # A crash turns the void into a fail (the finding); otherwise it is a setup error.
    summary --void "$why" ${crash[@]+"${crash[@]}"}
    exit $?
fi
args=(--rows "$rows")
[ "$HALF" = vibe ] && args+=(--frozen "$FROZEN")
summary "${args[@]}" ${crash[@]+"${crash[@]}"}
exit $?
