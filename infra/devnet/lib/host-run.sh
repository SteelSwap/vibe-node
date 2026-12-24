#!/usr/bin/env bash
# host-run.sh: the devnet-host half of infra/devnet/devnet-run. Do not call it
# directly; devnet-run ships the tree and starts it over SSH.
#
#   host-run.sh DIR PROJECT PROFILE SESSION BRANCH PURPOSE DURATION NOWAIT COMMAND...
#
# Settings from the environment (devnet-run passes them; all optional):
#   VIBE_DEVNET_SLOT         long (default) or short
#   VIBE_DEVNET_EXCLUSIVE    1: a long run that also holds the short slot
#   VIBE_DEVNET_SHORT_MAX    the short slot's limit in seconds (default and
#                            ceiling 900); it can only be lowered
#   VIBE_DEVNET_SHORT_GRACE  seconds between TERM and KILL at the limit
#                            (default and ceiling 30); it can only be lowered
#   VIBE_DEVNET_PREFLIGHT    a command run on the host once the lock is held;
#                            a non-zero exit refuses the run. Its output is
#                            shown only when it refuses
#
# Two slots (m7.0.6b), each with its own lock directory SD: the long slot uses
# DIR itself (as before the short slot existed), the short slot DIR/short.
# Lock protocol, per slot (rework plan §1):
# * exclusive flock on SD/LOCK, held by this process's own file descriptor,
#   so a crashed run releases it automatically;
# * while held, SD/HOLDER names the run (session, branch, purpose, start UTC,
#   expected duration, project);
# * if the lock is held, the run prints the holder, appends itself to SD/QUEUE
#   and waits (or exits 75 with NOWAIT=1);
# * on acquiring the lock, the slot's stale containers, volumes and networks
#   are removed (safe: nobody else can be running one in this slot);
# * a trap on EXIT/INT/TERM/HUP saves the logs, tears down this run's compose
#   project and removes the slot's leftover resources, on success and failure.
# Long-slot projects are named vibe-devnet-*, short-slot ones vibe-devshort-*.
# Neither prefix matches the other's names, and the short slot's LOCK, HOLDER,
# QUEUE, run directories and logs live under DIR/short only, so a slot's
# sweep, and the sweep and teardown of a long run shipped from a ref older
# than the short slot (which removes every '^vibe-devnet-' name and every
# DIR/runs/vibe-devnet-* directory), never touch the other slot. An
# exclusive run takes the long lock, then the short lock, always in that
# order, and sweeps both. The short slot runs its command under a hard
# timeout and never builds or pulls an image (lib/short-slot-bin/docker).
# Neither the preflight nor a short-slot command inherits a lock descriptor,
# so a process that outlives a short run (one that left the command's process
# group) cannot keep the short slot locked. A long-slot command keeps its
# run's descriptors, as in m7.0.6.
# Never touches anything not named with the slot's prefix; never prunes; no sudo.
set -euo pipefail

D="$1" PROJECT="$2" PROFILE="$3" SESSION="$4" BRANCH="$5" PURPOSE="$6" DURATION="$7" NOWAIT="$8"
shift 8
SLOT="${VIBE_DEVNET_SLOT:-long}"
EXCLUSIVE="${VIBE_DEVNET_EXCLUSIVE:-0}"
PREFLIGHT="${VIBE_DEVNET_PREFLIGHT:-}"
SHORT_CEILING=900
GRACE_CEILING=30
LONG_PREFIX="vibe-devnet-"
SHORT_PREFIX="vibe-devshort-"
LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

slot_dir() { if [ "$1" = short ]; then echo "$D/short"; else echo "$D"; fi; }
case "$SLOT" in long | short) ;; *) echo "devnet-run: bad slot '$SLOT' (long or short)" >&2; exit 2 ;; esac
case "$EXCLUSIVE" in 0 | 1) ;; *) echo "devnet-run: VIBE_DEVNET_EXCLUSIVE must be 0 or 1" >&2; exit 2 ;; esac
SD="$(slot_dir "$SLOT")"
RUN_DIR="$SD/runs/$PROJECT"
LOG_DIR="$SD/logs"

# Refuse before touching any lock: the run directory goes, nothing else.
refuse() {
    echo "devnet-run: $*" >&2
    rm -rf "$RUN_DIR"
    exit 2
}
# Seconds in a duration such as 900, 900s, 15m, 1h or 1h30m; empty if malformed.
seconds() {
    local s="$1" n total=0
    [ -n "$s" ] || return 0
    while [ -n "$s" ]; do
        n="${s%%[!0-9]*}"
        [ -n "$n" ] || return 0
        s="${s#"$n"}"
        case "$s" in
            h*) total=$((total + 10#$n * 3600)); s="${s#h}" ;;
            m*) total=$((total + 10#$n * 60)); s="${s#m}" ;;
            s*) total=$((total + 10#$n)); s="${s#s}" ;;
            "") total=$((total + 10#$n)) ;;
            *) return 0 ;;
        esac
    done
    echo "$total"
}
is_count() { case "$1" in "" | *[!0-9]*) return 1 ;; *) [ "$((10#$1))" -gt 0 ] ;; esac; }

if [ "$SLOT" = short ]; then
    [ "$EXCLUSIVE" = 0 ] || refuse "--exclusive is a long-slot run; it cannot use --slot short"
    case "$PROJECT" in "$SHORT_PREFIX"*) ;; *) refuse "short-slot project $PROJECT must start with $SHORT_PREFIX" ;; esac
    SHORT_MAX="${VIBE_DEVNET_SHORT_MAX:-$SHORT_CEILING}"
    SHORT_GRACE="${VIBE_DEVNET_SHORT_GRACE:-$GRACE_CEILING}"
    is_count "$SHORT_MAX" && [ "$SHORT_MAX" -le "$SHORT_CEILING" ] \
        || refuse "VIBE_DEVNET_SHORT_MAX=$SHORT_MAX: give whole seconds, at most $SHORT_CEILING (it can only lower the limit)"
    is_count "$SHORT_GRACE" && [ "$SHORT_GRACE" -le "$GRACE_CEILING" ] \
        || refuse "VIBE_DEVNET_SHORT_GRACE=$SHORT_GRACE: give whole seconds, at most $GRACE_CEILING (it can only lower the grace)"
    want="$(seconds "$DURATION")"
    [ -n "$want" ] || refuse "--duration '$DURATION' is not a duration (e.g. 10m, 600s)"
    [ "$want" -le "$SHORT_MAX" ] \
        || refuse "--duration $DURATION is over the short slot's limit of ${SHORT_MAX}s; use the long slot"
    command -v timeout >/dev/null || refuse "timeout(1) is not installed on this host; the short slot needs it"
else
    case "$PROJECT" in "$LONG_PREFIX"*) ;; *) refuse "project $PROJECT must start with $LONG_PREFIX" ;; esac
fi

# The slots this run locks: its own, and the short one too when exclusive.
SLOTS="$SLOT"
[ "$EXCLUSIVE" = 0 ] || SLOTS="long short"
for s in $SLOTS; do
    mkdir -p "$(slot_dir "$s")"
    touch "$(slot_dir "$s")/QUEUE"
done
mkdir -p "$LOG_DIR"

entry() {
    local slot=""
    if [ "$EXCLUSIVE" = 1 ]; then slot=" slot=exclusive"; elif [ "$SLOT" = short ]; then slot=" slot=short"; fi
    printf 'session=%s branch=%s purpose="%s" start=%s duration=%s%s project=%s\n' \
        "$SESSION" "$BRANCH" "$PURPOSE" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$DURATION" "$slot" "$PROJECT"
}
queue_edit() { local sd="$1"; shift; (flock 8; "$@") 8>"$sd/QUEUE.lock"; }
drop_line() {
    { grep -v " project=$PROJECT\$" "$1/QUEUE" || true; } >"$1/QUEUE.new"
    mv "$1/QUEUE.new" "$1/QUEUE"
}
dequeue() { queue_edit "$1" drop_line "$1"; }

HELD=""     # the slots whose lock this run holds, in the order taken
WAITING=""  # the slot directory whose QUEUE names this run
release_holders() {
    local s
    for s in $HELD; do : >"$(slot_dir "$s")/HOLDER"; done
}
# A signal while queued: leave the queue, stop the waiting flock (by job, as
# the signal may have come before its PID was known), free what is held. A
# signal to the whole process group may have killed the flock already, and a
# job that is dead but not yet reported is still listed: its kill fails, which
# under set -e would end the run here, before it frees anything.
leave_queue() {
    local j
    dequeue "$WAITING"
    for j in $(jobs -p); do kill "$j" 2>/dev/null || true; done
    release_holders
    rm -rf "$RUN_DIR"
    exit 130
}
# acquire SLOT FD WHAT: take the slot's lock on FD, queueing while it is held.
acquire() {
    local slot="$1" fd="$2" what="$3" sd
    sd="$(slot_dir "$slot")"
    if ! flock -n "$fd"; then
        echo "$what is held by:"
        sed 's/^/  /' "$sd/HOLDER" 2>/dev/null || true
        if [ "$NOWAIT" = 1 ]; then
            release_holders
            rm -rf "$RUN_DIR"
            echo "--no-wait: giving up"
            exit 75
        fi
        # The trap is set before the QUEUE line is written, and the wait for
        # the lock is a waited-on background job: bash runs a trap only once
        # a foreground child exits, so a signal during a foreground flock
        # would be acted on only after the lock came. As it is, a signal at
        # any point of the wait leaves the queue at once.
        WAITING="$sd"
        trap 'leave_queue' INT TERM HUP
        entry | queue_edit "$sd" tee -a "$sd/QUEUE" >/dev/null
        echo "queued; waiting for the lock (Ctrl-C to leave the queue)"
        # The waiting flock must not hold the long lock's descriptor too: if
        # this run were killed, it would keep the long slot locked.
        if [ "$fd" = 7 ]; then flock 7 9>&- & else flock "$fd" & fi
        wait $!
        trap - INT TERM HUP
        dequeue "$sd"
        WAITING=""
    fi
    entry >"$sd/HOLDER"
    HELD="$HELD $slot"
    echo "$what acquired: $(cat "$sd/HOLDER")"
}

# Always the long lock before the short lock. No run waits for the long lock
# while it holds the short one, so two runs never wait on each other.
if [ "$SLOT" = long ]; then
    exec 9>>"$D/LOCK"
    acquire long 9 "devnet lock"
fi
if [ "$SLOT" = short ] || [ "$EXCLUSIVE" = 1 ]; then
    exec 7>>"$D/short/LOCK"
    acquire short 7 "devnet short-slot lock"
fi

# slot_names SLOT: the names on stdin that belong to SLOT.
slot_names() {
    if [ "$1" = short ]; then grep "^$SHORT_PREFIX" || true; else grep "^$LONG_PREFIX" || true; fi
}
# sweep SLOT: remove the slot's stale resources (only while holding its lock).
sweep() {
    local slot="$1" sd c v n r
    sd="$(slot_dir "$slot")"
    c="$(docker ps -a --format '{{.Names}}' | slot_names "$slot" || true)"
    # shellcheck disable=SC2086  # one name per word
    [ -z "$c" ] || docker rm -f $c >/dev/null
    v="$(docker volume ls --format '{{.Name}}' | slot_names "$slot" || true)"
    # shellcheck disable=SC2086
    [ -z "$v" ] || docker volume rm $v >/dev/null
    n="$(docker network ls --format '{{.Name}}' | slot_names "$slot" || true)"
    # shellcheck disable=SC2086
    [ -z "$n" ] || docker network rm $n >/dev/null
    # Run directories of dead runs: the slot's own, not ours, not queued, older
    # than 10 minutes.
    for r in "$sd"/runs/*; do
        [ -d "$r" ] && [ "$r" != "$RUN_DIR" ] || continue
        [ -n "$(echo "${r##*/}" | slot_names "$slot")" ] || continue
        grep -q " project=${r##*/}\$" "$sd/QUEUE" && continue
        [ -n "$(find "$r" -maxdepth 0 -mmin +10)" ] && rm -rf "$r"
    done
    return 0
}
sweep_all() {
    local s
    for s in $SLOTS; do sweep "$s"; done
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
    sweep_all
    rm -rf "$RUN_DIR"
    release_holders
    echo "devnet-run: released the lock; logs in $LOG_DIR/$PROJECT.log"
    exit "$rc"
}
HUNGUP=0
trap teardown EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'HUNGUP=1; exit 129' HUP

sweep_all

# The optional pre-run hook. VIBE_DEVNET_PREFLIGHT is set only in the private
# host config; the repo ships no preflight command. It holds no lock
# descriptor, and in the short slot it runs under the slot's limit. Its output
# is shown only when it refuses the run: a run's console is what results files
# are excerpted from, and a host check may print host details.
if [ -n "$PREFLIGHT" ]; then
    pre=(bash -c "$PREFLIGHT")
    [ "$SLOT" = long ] || pre=(timeout -k "$SHORT_GRACE" "$SHORT_MAX" "${pre[@]}")
    prc=0
    out="$(cd "$RUN_DIR" && VIBE_DEVNET_SLOT="$SLOT" "${pre[@]}" 2>&1 </dev/null 7>&- 9>&-)" || prc=$?
    if [ "$prc" != 0 ]; then
        case "$SLOT:$prc" in
            short:124 | short:137) out="${out:+$out; }no answer within the short slot's limit of ${SHORT_MAX}s" ;;
        esac
        echo "devnet-run: preflight refused the run: ${out:-(no output)}" >&2
        exit 1
    fi
    echo "devnet-run: preflight ok"
fi

# The Haskell toolbox image must be one of the image IDs pinned in
# vibe.tools.oracle.toolbox.PINNED_IMAGES (infra/haskell-oracle/README.md). The
# image travels by image ID, never through a registry: load it on the host with
# `docker save | ssh <host> docker load` from a machine that reproduces the pin.
# If the tagged image is not pinned, a long-slot run tries the README's
# reproducible build; BuildKit versions differ in their output, so on an older
# BuildKit that can miss the pin, and then the run stops and says how to load
# the image. A short-slot run never builds: it stops at once.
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
if [ "$SLOT" = short ] && ! pinned; then
    echo "devnet-run: $HASKELL_IMAGE is missing or not a pinned image ID, and the short slot" \
         "never builds. Run a long-slot run first (it builds the pinned image), or load the" \
         "image (infra/haskell-oracle/README.md, Distribution)." >&2
    exit 1
fi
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
if [ "$SLOT" = long ]; then
    set -m
    "$@" </dev/null &
    CHILD=$!
    set +m
    wait "$CHILD"
    exit 0
fi

# The short slot. The command sees docker through lib/short-slot-bin/docker,
# which refuses builds and pulls, and runs under a hard limit: timeout(1)
# leads the command's process group, sends TERM to the group at the limit and
# KILL after the grace. The trap then tears down as after any other exit.
# The teardown itself uses the real docker.
VIBE_DEVNET_REAL_DOCKER="$(command -v docker)"
export VIBE_DEVNET_SLOT="$SLOT" VIBE_DEVNET_REAL_DOCKER
echo "devnet-run: short slot: limit ${SHORT_MAX}s (KILL ${SHORT_GRACE}s after TERM); images already on the host only"
started=$SECONDS
set -m
PATH="$LIB/short-slot-bin:$PATH" timeout -k "$SHORT_GRACE" "$SHORT_MAX" "$@" </dev/null 7>&- &
CHILD=$!
set +m
rc=0
wait "$CHILD" || rc=$?
if [ "$rc" != 0 ] && [ $((SECONDS - started)) -ge "$SHORT_MAX" ]; then
    echo "devnet-run: the short slot's limit of ${SHORT_MAX}s was reached; the command was stopped (exit $rc)" >&2
fi
exit "$rc"
