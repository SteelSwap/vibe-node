#!/usr/bin/env bash
# host-run.sh: the devnet-host half of infra/devnet/devnet-run. Do not call it
# directly; devnet-run ships the tree and starts it over SSH.
#
#   host-run.sh DIR PROJECT PROFILE SESSION BRANCH PURPOSE DURATION NOWAIT COMMAND...
#
# Lock protocol (rework plan §1):
# * exclusive flock on DIR/LOCK, held by this process's own file descriptor,
#   so a crashed run releases it automatically;
# * while held, DIR/HOLDER names the run (session, branch, purpose, start UTC,
#   expected duration, project);
# * if the lock is held, the run prints the holder, appends itself to DIR/QUEUE
#   and waits (or exits 75 with NOWAIT=1);
# * on acquiring the lock, stale vibe-devnet-* containers, volumes and networks
#   are removed (safe: nobody else can be running one);
# * a trap on EXIT/INT/TERM/HUP saves the logs, tears down this run's compose
#   project and removes leftover vibe-devnet-* resources, on success and failure.
# Never touches anything not named vibe-devnet-*; never prunes; no sudo.
set -euo pipefail

D="$1" PROJECT="$2" PROFILE="$3" SESSION="$4" BRANCH="$5" PURPOSE="$6" DURATION="$7" NOWAIT="$8"
shift 8
RUN_DIR="$D/runs/$PROJECT"
LOG_DIR="$D/logs"
mkdir -p "$LOG_DIR"
touch "$D/QUEUE"

entry() {
    printf 'session=%s branch=%s purpose="%s" start=%s duration=%s project=%s\n' \
        "$SESSION" "$BRANCH" "$PURPOSE" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$DURATION" "$PROJECT"
}
queue_edit() { (flock 8; "$@") 8>"$D/QUEUE.lock"; }
dequeue() { queue_edit sed -i "/ project=$PROJECT\$/d" "$D/QUEUE"; }

exec 9>>"$D/LOCK"
if ! flock -n 9; then
    echo "devnet lock is held by:"
    sed 's/^/  /' "$D/HOLDER" 2>/dev/null || true
    if [ "$NOWAIT" = 1 ]; then
        rm -rf "$RUN_DIR"
        echo "--no-wait: giving up"
        exit 75
    fi
    entry | queue_edit tee -a "$D/QUEUE" >/dev/null
    echo "queued; waiting for the lock (Ctrl-C to leave the queue)"
    trap 'dequeue; rm -rf "$RUN_DIR"; exit 130' INT TERM HUP
    flock 9
    trap - INT TERM HUP
    dequeue
fi

entry > "$D/HOLDER"
echo "devnet lock acquired: $(cat "$D/HOLDER")"

sweep() {
    local c v n r
    c="$(docker ps -a --format '{{.Names}}' | grep '^vibe-devnet-' || true)"
    [ -z "$c" ] || docker rm -f $c >/dev/null
    v="$(docker volume ls --format '{{.Name}}' | grep '^vibe-devnet-' || true)"
    [ -z "$v" ] || docker volume rm $v >/dev/null
    n="$(docker network ls --format '{{.Name}}' | grep '^vibe-devnet-' || true)"
    [ -z "$n" ] || docker network rm $n >/dev/null
    # Run directories of dead runs: not ours, not queued, older than 10 minutes.
    for r in "$D"/runs/vibe-devnet-*; do
        [ -d "$r" ] && [ "$r" != "$RUN_DIR" ] || continue
        grep -q " project=${r##*/}\$" "$D/QUEUE" && continue
        [ -n "$(find "$r" -maxdepth 0 -mmin +10)" ] && rm -rf "$r"
    done
    return 0
}

CHILD=""
teardown() {
    local rc=$?
    trap '' INT TERM HUP PIPE
    set +e
    # After a hang-up the terminal is gone: report to a file instead.
    [ "$HUNGUP" = 1 ] && exec >>"$LOG_DIR/$PROJECT.teardown.log" 2>&1
    [ -n "$CHILD" ] && kill -TERM -- "-$CHILD" "$CHILD" 2>/dev/null
    echo "devnet-run: tearing down $PROJECT (exit $rc)"
    if [ -f "$RUN_DIR/infra/devnet/docker-compose.yml" ]; then
        (cd "$RUN_DIR" && docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" \
            --profile vibe --profile standin --profile monitor --profile vibe-relay \
            logs --no-color --timestamps >"$LOG_DIR/$PROJECT.log" 2>&1
         docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" \
            --profile vibe --profile probe --profile tests --profile standin --profile monitor \
            --profile vibe-relay down -v --remove-orphans >/dev/null 2>&1)
    fi
    sweep
    rm -rf "$RUN_DIR"
    : > "$D/HOLDER"
    echo "devnet-run: released the lock; logs in $LOG_DIR/$PROJECT.log"
    exit "$rc"
}
HUNGUP=0
trap teardown EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'HUNGUP=1; exit 129' HUP

sweep

# The Haskell toolbox image must be one of the image IDs pinned in
# vibe.tools.oracle.toolbox.PINNED_IMAGES (infra/haskell-oracle/README.md). The
# image travels by image ID, never through a registry: load it on the host with
# `docker save | ssh <host> docker load` from a machine that reproduces the pin.
# If the tagged image is not pinned, the run tries the README's reproducible
# build; BuildKit versions differ in their output, so on an older BuildKit that
# can miss the pin, and then the run stops and says how to load the image.
HASKELL_IMAGE="vibe-node/haskell-oracle:11.2.4"
ORACLE_DIR="$RUN_DIR/infra/haskell-oracle"
PINS="$RUN_DIR/packages/vibe-tools/src/vibe/tools/oracle/toolbox.py"
[ -f "$ORACLE_DIR/Dockerfile" ] && [ -f "$PINS" ] || {
    echo "devnet-run: the shipped tree has no infra/haskell-oracle or toolbox pins (needs m7.0.2)" >&2
    exit 1
}
pinned() {
    local id
    id="$(docker image inspect -f '{{.Id}}' "$HASKELL_IMAGE" 2>/dev/null)" || return 1
    grep -q "${id#sha256:}" "$PINS"
}
if ! pinned; then
    epoch="$(sed -n 's/.*SOURCE_DATE_EPOCH=\([0-9][0-9]*\).*/\1/p' "$ORACLE_DIR/README.md" | head -1)"
    # The README explains why the exit status is not used: with the containerd
    # image store the exporter reports an error after the image is complete.
    docker buildx build -q --provenance=false --build-arg SOURCE_DATE_EPOCH="$epoch" \
        --output "type=image,name=$HASKELL_IMAGE,rewrite-timestamp=true" "$ORACLE_DIR" \
        >/dev/null 2>&1 || true
fi
if ! pinned; then
    echo "devnet-run: $HASKELL_IMAGE is not one of the pinned image IDs, and this host's build" \
         "does not reproduce them. Load the pinned image (infra/haskell-oracle/README.md," \
         "Distribution): docker save $HASKELL_IMAGE | ssh <devnet host> docker load" >&2
    exit 1
fi
echo "devnet-run: $HASKELL_IMAGE = $(docker image inspect -f '{{.Id}}' "$HASKELL_IMAGE") (pinned)"

export PROJECT PROFILE HASKELL_IMAGE DEVNET_LOG_DIR="$LOG_DIR" COMPOSE_PROJECT_NAME="$PROJECT" COMPOSE_PROGRESS=plain
cd "$RUN_DIR"
# The command runs in its own process group as a waited-on job, so a signal
# reaches the trap at once (bash defers traps while a foreground child runs)
# and the teardown can stop the whole command.
set -m
"$@" </dev/null &
CHILD=$!
set +m
wait "$CHILD"
