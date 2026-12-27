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
#   VIBE_DEVNET_REVISION     the full commit ID devnet-run shipped. A long run
#                            labels the images it builds with it and tags them
#                            <repo>:<first 12 digits>
#   VIBE_DEVNET_REQUIRE_IMAGE_COMMIT
#                            1: a short run that uses only the repo-built
#                            images of that commit (<repo>:<commit12> labelled
#                            with it), and refuses at once without them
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
# For that docker it exports the run's project as VIBE_SHORT_SLOT_PROJECT
# and the slot's DOCKER_HOST, DOCKER_CONTEXT and DOCKER_CONFIG, as they are
# when the slot starts, as VIBE_SHORT_SLOT_DOCKER_* ("set:VALUE" or "unset");
# a volume or network a short run creates carries the run's prefix, so the
# sweep below removes it (follow-ups part 4). The teardown, in both slots,
# also removes the containers, networks and volumes that carry the run's own
# compose project label (or a sub-project's), whatever their names (follow-ups
# part 4, last item: own_objects, below).
#
# Lock descriptors (m7.0.6b follow-ups): fd 9 holds the long lock, fd 7 the
# short lock, and fd 8 a slot's QUEUE.lock while a queue edit runs. Only this
# script's own shell keeps them. No program it starts inherits one: not the
# command (long, exclusive or short), the preflight, a docker client or any
# helper (nofd, below); flock gets only the descriptor it locks. So a process
# that outlives a run (one that left the command's process group, or a
# client of a killed run) cannot keep a slot locked. Until part 2 of the
# follow-ups a long-slot command inherited fd 9, as in m7.0.6; the
# host-run.sh of a ref older than that still passes it on.
#
# Images built from the tree (m7.0.6b follow-ups): vibe-devnet-vibe-node and
# vibe-devnet-tests (tag :local), and vibe-devnet-init (its one tag :11.2.4,
# which every caller uses). A long run's builds label them
# org.opencontainers.image.revision=<shipped commit> (the compose file's
# build.labels); its teardown tags each that carries the shipped commit as
# <repo>:<commit12> too and keeps the 5 newest such tags per repository.
# A long run's teardown also prints how many untagged (dangling) images built
# from the tree are on the host (follow-ups part 3), read-only: it never
# prunes or removes one (count_dangling, below).
# The power-loss lane's two LazyFS chaos images (m7.0.14,
# infra/devnet/chaos/docker-compose.chaos.yml) are built from the tree too:
# vibe-devnet-chaos-vibe (tag :local, or VIBE_DEVNET_IMAGE_TAG; built FROM
# the vibe-node image) and vibe-devnet-chaos-haskell (its one tag :11.2.4,
# FROM the pinned oracle image). A long run tags and trims them as it does
# the init image, and counts their untagged builds. Their builds carry the
# repository label (REPO_LABEL), because the chaos vibe image's compose
# service is vibe-relay, which also builds vibe-devnet-vibe-node. Every
# run's teardown records each chaos image on the host by its full ID and
# revision (show_chaos_images), so a power-loss run's console names exactly
# the images it ran.
# Every run prints the revision of the vibe-node and test images it uses. A
# short run with VIBE_DEVNET_REQUIRE_IMAGE_COMMIT=1 runs <repo>:<commit12> of
# those two (compose reads VIBE_DEVNET_IMAGE_TAG) and refuses unless both
# carry the shipped commit; the init image is not part of that check.
# Never touches anything not named with the slot's prefix or labelled with the
# run's own compose project (or a sub-project of it); never prunes; no sudo.
set -euo pipefail

D="$1" PROJECT="$2" PROFILE="$3" SESSION="$4" BRANCH="$5" PURPOSE="$6" DURATION="$7" NOWAIT="$8"
shift 8
SLOT="${VIBE_DEVNET_SLOT:-long}"
EXCLUSIVE="${VIBE_DEVNET_EXCLUSIVE:-0}"
PREFLIGHT="${VIBE_DEVNET_PREFLIGHT:-}"
REVISION="${VIBE_DEVNET_REVISION:-}"
REQUIRE="${VIBE_DEVNET_REQUIRE_IMAGE_COMMIT:-0}"
# The images built from the repo's own tree that --require-image-commit
# checks; their :local tag is what every compose file before this one names.
REPO_IMAGES="vibe-devnet-vibe-node vibe-devnet-tests"
# Every image built from the tree, under the tag its build gives it: those
# two, the init image, which keeps its one name for every caller, and the
# two LazyFS chaos images (CHAOS_IMAGES). A long run tags each
# <repo>:<commit12> and trims those tags.
CHAOS_IMAGES="vibe-devnet-chaos-vibe:local vibe-devnet-chaos-haskell:11.2.4"
BUILT_IMAGES="vibe-devnet-vibe-node:local vibe-devnet-tests:local vibe-devnet-init:11.2.4 $CHAOS_IMAGES"
REVISION_LABEL="org.opencontainers.image.revision"
# The repository a build tags, where the compose service alone does not say
# it (the chaos override's build.labels).
REPO_LABEL="dev.vibe-node.devnet.repository"
# The compose services whose builds make those images, with the repository
# each builds (docker-compose.yml), for the dangling count. haskell-relay
# exists only in the chaos override. The chaos override's vibe-relay builds
# vibe-devnet-chaos-vibe; its builds say so with REPO_LABEL, which wins.
BUILT_SERVICES="vibe-node:vibe-devnet-vibe-node vibe-relay:vibe-devnet-vibe-node"
BUILT_SERVICES="$BUILT_SERVICES devnet-tests:vibe-devnet-tests vibe-uv-standin:vibe-devnet-tests"
BUILT_SERVICES="$BUILT_SERVICES devnet-init:vibe-devnet-init haskell-relay:vibe-devnet-chaos-haskell"
KEEP_TAGS=5
SHORT_CEILING=900
GRACE_CEILING=30
LONG_PREFIX="vibe-devnet-"
SHORT_PREFIX="vibe-devshort-"
LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

slot_dir() { if [ "$1" = short ]; then echo "$D/short"; else echo "$D"; fi; }
# shown PATH: PATH under the lock directory as $VIBE_DEVNET_DIR/..., for the
# console. The expanded directory is on a home path of the host, and a pasted
# console must not carry it.
shown() { case "$1" in "$D" | "$D"/*) echo "\$VIBE_DEVNET_DIR${1#"$D"}" ;; *) echo "$1" ;; esac; }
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

# nofd PROGRAM ARG...: PROGRAM without fd 7 (the short lock), fd 8 (a
# QUEUE.lock, held while the image checks and retention run) or fd 9 (the
# long lock). Every program this script starts once it opened a lock
# descriptor runs through it, or closes them itself (the command, the
# preflight, flock): one left behind by a killed run must not keep a slot
# locked, or stop every short run from queueing. The locks stay with the
# shell that took them. Only for programs: on a shell function, some bash
# versions leave open copies of the descriptors in what the function starts.
nofd() { "$@" 7>&- 8>&- 9>&-; }
dk() { nofd docker "$@"; }
# A bare {{index . "label"}} prints "<no value>" for a missing label; inside
# {{with}} an absent or empty label prints nothing.
# The dangling count's read: ID, compose project and service, and the
# repository label (each empty if absent).
DANGLING_FMT="{{.Id}} p={{with .Config}}{{with .Labels}}{{with index . \"com.docker.compose.project\"}}{{.}}{{end}}{{end}}{{end}}"
DANGLING_FMT="$DANGLING_FMT s={{with .Config}}{{with .Labels}}{{with index . \"com.docker.compose.service\"}}{{.}}{{end}}{{end}}{{end}}"
DANGLING_FMT="$DANGLING_FMT r={{with .Config}}{{with .Labels}}{{with index . \"$REPO_LABEL\"}}{{.}}{{end}}{{end}}{{end}}"
IMAGE_FMT="{{.Id}} {{.Created}} {{json .Metadata.LastTagTime}} {{with .Config}}{{with .Labels}}{{with index . \"$REVISION_LABEL\"}}{{.}}{{end}}{{end}}{{end}}"
# image_info IMAGE: "ID CREATED "LAST-TAG-TIME" REVISION" (REVISION empty if
# unlabelled); fails if absent.
image_info() { dk image inspect -f "$IMAGE_FMT" "$1" 2>/dev/null; }

case "$REVISION" in
    "") ;;
    *[!0-9a-f]*) refuse "VIBE_DEVNET_REVISION=$REVISION is not a commit ID" ;;
    *) [ "${#REVISION}" = 40 ] || [ "${#REVISION}" = 64 ] || refuse "VIBE_DEVNET_REVISION=$REVISION is not a commit ID" ;;
esac
C12="${REVISION:0:12}"
case "$REQUIRE" in 0 | 1) ;; *) refuse "VIBE_DEVNET_REQUIRE_IMAGE_COMMIT must be 0 or 1" ;; esac
# The tag compose gives the repo-built images (VIBE_DEVNET_IMAGE_TAG in the
# compose file): :local, except in a short run that requires its commit's
# images. That run points compose at <repo>:<commit12>, a tag only a long run
# of that commit makes, instead of checking :local, which a long run in the
# other slot may rebuild while the short run uses it.
IMAGE_TAG=local
if [ "$REQUIRE" = 1 ]; then
    [ "$SLOT" = short ] || refuse "VIBE_DEVNET_REQUIRE_IMAGE_COMMIT is for short runs only (a long run builds its images)"
    [ -n "$REVISION" ] || refuse "VIBE_DEVNET_REQUIRE_IMAGE_COMMIT needs the shipped commit (VIBE_DEVNET_REVISION; devnet-run passes it)"
    IMAGE_TAG="$C12"
fi

# check_images: each repo-built image this run uses carries the shipped commit.
check_images() {
    local repo img info id created tagged rev bad=""
    for repo in $REPO_IMAGES; do
        img="$repo:$IMAGE_TAG"
        if ! info="$(image_info "$img")"; then
            bad="$bad; $img is not on the host"
            continue
        fi
        read -r id created tagged rev <<<"$info"
        [ "$rev" = "$REVISION" ] || bad="$bad; $img carries revision ${rev:-unlabelled}"
    done
    [ -n "$bad" ] || return 0
    echo "devnet-run: --require-image-commit: ${bad#; }. A short run with it uses only the images built from" \
         "its own commit: run a long-slot build of commit $C12 first (a long run of that commit whose command" \
         "builds vibe-node and devnet-tests, for example run_f_one.sh), then retry." >&2
    return 1
}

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
    # The short-slot docker's own variables (follow-ups part 4): the run's
    # project, which it never takes from PROJECT or COMPOSE_PROJECT_NAME (a
    # script may change those, as tipmon-check.sh does), and the docker
    # client settings as the slot starts, "set:VALUE" or "unset", which it
    # holds every docker call of the command to. Read-only here; bash cannot
    # pass that on, so no script in the repo sets a VIBE_SHORT_SLOT_* name.
    recorded() { if [ -n "$1" ]; then echo "$1"; else echo unset; fi; }
    readonly VIBE_SHORT_SLOT_PROJECT="$PROJECT"
    VIBE_SHORT_SLOT_DOCKER_HOST="$(recorded "${DOCKER_HOST+set:$DOCKER_HOST}")"
    readonly VIBE_SHORT_SLOT_DOCKER_HOST
    VIBE_SHORT_SLOT_DOCKER_CONTEXT="$(recorded "${DOCKER_CONTEXT+set:$DOCKER_CONTEXT}")"
    readonly VIBE_SHORT_SLOT_DOCKER_CONTEXT
    VIBE_SHORT_SLOT_DOCKER_CONFIG="$(recorded "${DOCKER_CONFIG+set:$DOCKER_CONFIG}")"
    readonly VIBE_SHORT_SLOT_DOCKER_CONFIG
else
    case "$PROJECT" in "$LONG_PREFIX"*) ;; *) refuse "project $PROJECT must start with $LONG_PREFIX" ;; esac
fi

# Refused at once, before any lock: a run that cannot pass never queues.
if [ "$REQUIRE" = 1 ] && ! check_images; then
    rm -rf "$RUN_DIR"
    exit 2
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
    # image=TAG: the per-commit tag the run uses, which retention spares.
    [ "$REQUIRE" = 0 ] || slot="$slot image=$IMAGE_TAG"
    printf 'session=%s branch=%s purpose="%s" start=%s duration=%s%s project=%s\n' \
        "$SESSION" "$BRANCH" "$PURPOSE" "$(nofd date -u +%Y-%m-%dT%H:%M:%SZ)" "$DURATION" "$slot" "$PROJECT"
}
# The subshell of a queue edit holds the QUEUE.lock only (fd 8), not the
# slot locks.
queue_edit() { local sd="$1"; shift; (flock 8; "$@") 7>&- 9>&- 8>"$sd/QUEUE.lock"; }
drop_line() {
    { nofd grep -v " project=$PROJECT\$" "$1/QUEUE" || true; } >"$1/QUEUE.new"
    nofd mv "$1/QUEUE.new" "$1/QUEUE"
}
dequeue() { queue_edit "$1" drop_line "$1"; }
write_holder() { entry >"$1/HOLDER"; }
# A queued short run leaves the queue and becomes HOLDER in one edit, so
# retention (which reads both under the same lock) always sees its tag.
queue_to_holder() { drop_line "$1"; write_holder "$1"; }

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
    nofd rm -rf "$RUN_DIR"
    exit 130
}
# try_lock FD: flock -n on FD, the only lock descriptor flock gets.
try_lock() { if [ "$1" = 7 ]; then flock -n 7 8>&- 9>&-; else flock -n 9 7>&- 8>&-; fi; }
# acquire SLOT FD WHAT: take the slot's lock on FD, queueing while it is held.
acquire() {
    local slot="$1" fd="$2" what="$3" sd queued=0
    sd="$(slot_dir "$slot")"
    if ! try_lock "$fd"; then
        echo "$what is held by:"
        nofd sed 's/^/  /' "$sd/HOLDER" 2>/dev/null || true
        if [ "$NOWAIT" = 1 ]; then
            release_holders
            nofd rm -rf "$RUN_DIR"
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
        entry | queue_edit "$sd" nofd tee -a "$sd/QUEUE" >/dev/null
        echo "queued; waiting for the lock (Ctrl-C to leave the queue)"
        # The waiting flock holds only the descriptor it waits on: if this run
        # were killed while it waits for the short lock, a flock with the long
        # lock's descriptor too would keep the long slot locked. A plain
        # background flock, not a function: a background subshell would hold
        # every descriptor while it waits.
        if [ "$fd" = 7 ]; then flock 7 8>&- 9>&- & else flock 9 7>&- 8>&- & fi
        wait $!
        trap - INT TERM HUP
        if [ "$slot" = short ]; then queue_edit "$sd" queue_to_holder "$sd"; else dequeue "$sd"; fi
        WAITING="" queued=1
    fi
    # The short HOLDER is written under the short QUEUE.lock, which the
    # retention of per-commit tags holds while it reads which tags are in use
    # (a queued run's was written as it left the queue, above).
    if [ "$slot" = long ]; then
        entry >"$sd/HOLDER"
    elif [ "$queued" = 0 ]; then
        queue_edit "$sd" write_holder "$sd"
    fi
    HELD="$HELD $slot"
    echo "$what acquired: $(nofd cat "$sd/HOLDER")"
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
    if [ "$1" = short ]; then nofd grep "^$SHORT_PREFIX" || true; else nofd grep "^$LONG_PREFIX" || true; fi
}
# sweep_containers SLOT, sweep_rest SLOT: remove the slot's stale resources by
# name (only while holding its lock): its containers, then its volumes,
# networks and the run directories of dead runs. One name per line, never
# split into words (adversarial review of follow-ups part 4: a network called
# "<prefix>a b" made this remove a network "b"). Containers go with their
# anonymous volumes (-v), whose random names no name sweep would find
# afterwards.
sweep_containers() {
    local l c=()
    while IFS= read -r l; do c+=("$l"); done < <(dk ps -a --format '{{.Names}}' | slot_names "$1")
    [ ${#c[@]} -eq 0 ] || dk rm -f -v "${c[@]}" >/dev/null
    return 0
}
sweep_rest() {
    local slot="$1" sd r l v=() n=()
    sd="$(slot_dir "$slot")"
    while IFS= read -r l; do v+=("$l"); done < <(dk volume ls --format '{{.Name}}' | slot_names "$slot")
    [ ${#v[@]} -eq 0 ] || dk volume rm "${v[@]}" >/dev/null
    while IFS= read -r l; do n+=("$l"); done < <(dk network ls --format '{{.Name}}' | slot_names "$slot")
    [ ${#n[@]} -eq 0 ] || dk network rm "${n[@]}" >/dev/null
    # Run directories of dead runs: the slot's own, not ours, not queued, older
    # than 10 minutes.
    for r in "$sd"/runs/*; do
        [ -d "$r" ] && [ "$r" != "$RUN_DIR" ] || continue
        [ -n "$(echo "${r##*/}" | slot_names "$slot")" ] || continue
        nofd grep -q " project=${r##*/}\$" "$sd/QUEUE" && continue
        [ -n "$(nofd find "$r" -maxdepth 0 -mmin +10)" ] && nofd rm -rf "$r"
    done
    return 0
}

# The sweep by compose project label (follow-ups part 4, last item; Elder,
# 2026-12-24). A name sweep misses what a run makes under a name without its
# prefix but with its compose project label: a compose file's name: (volumes,
# networks) and container_name:, and objects a command stamped with the label
# through the real docker. So the teardown, in both slots, also removes the
# containers (with -v), networks and volumes whose com.docker.compose.project
# label is the run's own project or a sub-project "$PROJECT-<suffix>" (as
# tipmon-check.sh's TIPMON_SUFFIX makes; the short-slot docker's is_own). The
# label is read by docker's own label filter and format, never from a name: a
# list filtered to objects that carry the label, each line the object's ID (a
# volume's name: volumes have no ID, and docker allows no space in one) and
# the label as JSON, so a label value with a newline or a space stays on its
# line and is compared whole. Never another project's object or one without
# the label; never --force on a network or a volume; never a prune. Only the
# run's own project: the long and short prefixes never match each other's
# projects, and each slot runs one run at a time.
LABEL_PROJECT="com.docker.compose.project"
OWN_FMT="{{json (.Label \"$LABEL_PROJECT\")}}"
# own_objects KIND: the objects of KIND (container, network or volume) with
# the run's own project label, one ID (a volume: its name) per line.
own_objects() {
    local line
    case "$1" in
        container) set -- ps -a --no-trunc --filter "label=$LABEL_PROJECT" --format "{{.ID}} $OWN_FMT" ;;
        network) set -- network ls --no-trunc --filter "label=$LABEL_PROJECT" --format "{{.ID}} $OWN_FMT" ;;
        volume) set -- volume ls --filter "label=$LABEL_PROJECT" --format "{{.Name}} $OWN_FMT" ;;
    esac
    while IFS= read -r line; do
        case "${line#* }" in
            "\"$PROJECT\"" | "\"$PROJECT-"?*\") printf '%s\n' "${line%% *}" ;;
        esac
    done < <(dk "$@" 2>/dev/null || true)
    return 0
}
# own_remove KIND: remove KIND's objects with the run's own label. An object
# gone since the list (another client removed it) or one docker will not
# remove (a volume another project's container uses) is no error: docker
# removes the others, and own_report counts what is left. Docker's messages
# are dropped: they name objects, which own_report does not.
OWN_FOUND=0
own_remove() {
    local l o=()
    while IFS= read -r l; do o+=("$l"); done < <(own_objects "$1")
    [ ${#o[@]} -gt 0 ] || return 0
    OWN_FOUND=$((OWN_FOUND + ${#o[@]}))
    case "$1" in
        container) dk rm -f -v "${o[@]}" >/dev/null 2>&1 ;;
        *) dk "$1" rm "${o[@]}" >/dev/null 2>&1 ;;
    esac
    return 0
}
# own_report: what the label sweep removed and what docker left, as counts.
own_report() {
    local k l left=0
    [ "$OWN_FOUND" -gt 0 ] || return 0
    for k in container network volume; do
        while IFS= read -r l; do left=$((left + 1)); done < <(own_objects "$k")
    done
    if [ "$left" -lt "$OWN_FOUND" ]; then
        echo "devnet-run: removed by the run's compose project label: $((OWN_FOUND - left)) object(s) (containers, networks, volumes)"
    fi
    case "$left" in
        0) ;;
        1) echo "devnet-run: 1 object with the run's compose project label is left: docker would not remove it (not forced)" ;;
        *) echo "devnet-run: $left objects with the run's compose project label are left: docker would not remove them (not forced)" ;;
    esac
    return 0
}

# sweep_all [teardown]: the name sweep of each slot this run holds:
# containers, then volumes and networks. At the teardown the label sweep joins
# in, once for the run's project: its containers after the name sweep's (a
# labelled container may use a volume named with the slot's prefix, which the
# name sweep can remove only once the container is gone), then its networks
# and volumes after the name sweep's.
sweep_all() {
    local s
    for s in $SLOTS; do sweep_containers "$s"; done
    [ "${1:-}" != teardown ] || own_remove container
    for s in $SLOTS; do sweep_rest "$s"; done
    if [ "${1:-}" = teardown ]; then
        own_remove network
        own_remove volume
        own_report
    fi
}

# sortable TIME: an RFC 3339 time as docker prints .Created (UTC "Z" or a
# local offset such as +02:00, with or without a fraction) as a string that
# sorts in time order: zero-padded UTC epoch seconds, then nanoseconds. Fails
# on any other form.
RFC3339='^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(\.([0-9]+))?(Z|([+-])([0-9]{2}):([0-9]{2}))$'
sortable() {
    local y mo d h mi sec frac off=0 yy era yoe doy days
    [[ "$1" =~ $RFC3339 ]] || return 1
    y=$((10#${BASH_REMATCH[1]})) mo=$((10#${BASH_REMATCH[2]})) d=$((10#${BASH_REMATCH[3]}))
    h=$((10#${BASH_REMATCH[4]})) mi=$((10#${BASH_REMATCH[5]})) sec=$((10#${BASH_REMATCH[6]}))
    frac="${BASH_REMATCH[8]}000000000"
    if [ "${BASH_REMATCH[9]}" != Z ]; then
        off=$((10#${BASH_REMATCH[11]} * 3600 + 10#${BASH_REMATCH[12]} * 60))
        [ "${BASH_REMATCH[10]}" = + ] || off=$((-off))
    fi
    # Days since 1970-01-01 of the civil date (proleptic Gregorian).
    yy=$((mo <= 2 ? y - 1 : y))
    era=$((yy / 400))
    yoe=$((yy - era * 400))
    doy=$(((153 * (mo > 2 ? mo - 3 : mo + 9) + 2) / 5 + d - 1))
    days=$((era * 146097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719468))
    printf '%012d.%s\n' "$((days * 86400 + h * 3600 + mi * 60 + sec - off))" "${frac:0:9}"
}
# The per-commit tags named by a HOLDER or QUEUE line of either slot.
in_use_tags() {
    nofd cat "$D/HOLDER" "$D/QUEUE" "$D/short/HOLDER" "$D/short/QUEUE" 2>/dev/null \
        | nofd sed -n 's/.* image=\([0-9a-f]\{12\}\) .*/\1/p' | nofd sort -u
}
# retain REPO: keep the KEEP_TAGS newest <commit12> tags of REPO and untag the
# older ones with a plain `docker image rm REPO:TAG`, except the tag just made
# and any tag a queued or running run uses. Only the exact repository; never
# :local or another tag; never --force; never prune. Run under the short
# QUEUE.lock (see acquire). Newest is by the image's last tag time (docker's
# Metadata.LastTagTime: when a build tagged it :local, or this script tagged
# it), else by its creation time. Not by creation time alone: an image whose
# layers all came from the build cache keeps the creation time of the cached
# build, so two commits' images can have the same one (seen live).
retain() {
    local repo="$1" used r t info id created tagged rev when list="" old e
    used=" $(in_use_tags | nofd tr '\n' ' ') "
    while read -r r t; do
        [ "$r" = "$repo" ] || continue
        case "$t" in [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) ;; *) continue ;; esac
        info="$(image_info "$repo:$t")" || continue
        read -r id created tagged rev <<<"$info"
        tagged="${tagged//\"/}"
        case "$tagged" in "" | 0001-01-01T00:00:00Z | null) tagged="$created" ;; esac
        if ! when="$(sortable "$tagged")"; then
            echo "devnet-run: retention skipped for $repo: cannot order $repo:$t by its time '$tagged'"
            return 0
        fi
        list="$list$when $t"$'\n'
    done < <(dk image ls --format '{{.Repository}} {{.Tag}}' "$repo" 2>/dev/null)
    old="$(printf '%s' "$list" | nofd sort -r | nofd sed -n "$((KEEP_TAGS + 1)),\$p" | nofd cut -d' ' -f2)"
    for t in $old; do
        [ "$t" != "$C12" ] || continue
        case "$used" in
            *" $t "*) echo "devnet-run: kept $repo:$t (in use by a queued or running run)"; continue ;;
        esac
        if e="$(dk image rm "$repo:$t" 2>&1 >/dev/null)"; then
            echo "devnet-run: untagged $repo:$t (only the $KEEP_TAGS newest per-commit tags are kept)"
        else
            echo "devnet-run: kept $repo:$t (docker image rm refused: ${e%%$'\n'*})"
        fi
    done
}
# A long run's teardown: each image built from the tree that carries the
# shipped commit under its build's tag (:local, or :11.2.4 for the init
# image; built by this run, or by an earlier run of the same commit) is
# tagged <repo>:<commit12> too, then the repository's per-commit tags are
# trimmed. The build's own tag stays.
tag_images() {
    local img repo info id created tagged rev
    [ "$SLOT" = long ] && [ -n "$REVISION" ] && [ -n "$CHILD" ] || return 0
    for img in $BUILT_IMAGES; do
        repo="${img%:*}"
        info="$(image_info "$img")" || continue
        read -r id created tagged rev <<<"$info"
        [ "$rev" = "$REVISION" ] || continue
        if ! dk tag "$img" "$repo:$C12"; then
            echo "devnet-run: could not tag $repo:$C12"
            continue
        fi
        echo "devnet-run: tagged $repo:$C12 (revision $REVISION)"
        nofd mkdir -p "$D/short"
        queue_edit "$D/short" retain "$repo"
    done
}
# count_dangling: in a long run's teardown, print how many untagged images
# whose last tag was one of BUILT_IMAGES' repositories are on the host, per
# repository. Read-only: never prunes, never removes. docker keeps no record
# of an untagged image's old name (no RepoTags, and a local build has no
# RepoDigests), so the count goes by the labels compose itself puts on every
# image it builds: com.docker.compose.project, a long run's vibe-devnet-*
# (only long runs build, and only under that prefix), and
# com.docker.compose.service, one of BUILT_SERVICES, which names the
# repository the build tagged, unless the build's REPO_LABEL names one of
# BUILT_IMAGES' repositories (the chaos images), which wins. Not by the
# revision label: the init image inherits the toolbox image's, and other
# images carry one too. An image built outside compose, or by another
# project, is not counted.
count_dangling() {
    local ids info id p s rl svc img repo r c known found="" total=0 line=""
    [ "$SLOT" = long ] || return 0
    if ! ids="$(dk image ls -q --no-trunc --filter dangling=true 2>/dev/null)"; then
        echo "devnet-run: could not count untagged images (docker image ls failed)"
        return 0
    fi
    ids="$(printf '%s\n' "$ids" | nofd sort -u | nofd grep . || true)"
    if [ -n "$ids" ]; then
        # An image removed meanwhile is left out (its error is dropped).
        # shellcheck disable=SC2086  # one image ID per word
        info="$(dk image inspect -f "$DANGLING_FMT" $ids 2>/dev/null || true)"
        while read -r id p s rl; do
            case "$p" in "p=$LONG_PREFIX"?*) ;; *) continue ;; esac
            known=""
            for img in $BUILT_IMAGES; do [ "r=${img%:*}" != "$rl" ] || known="${img%:*}"; done
            if [ -n "$known" ]; then
                found="$found $known"
                continue
            fi
            for svc in $BUILT_SERVICES; do
                [ "s=${svc%%:*}" = "$s" ] && found="$found ${svc#*:}"
            done
        done <<<"$info"
    fi
    for img in $BUILT_IMAGES; do
        repo="${img%:*}" c=0
        for r in $found; do [ "$r" != "$repo" ] || c=$((c + 1)); done
        total=$((total + c)) line="$line, $repo $c"
    done
    if [ "$total" = 0 ]; then
        echo "devnet-run: 0 untagged vibe-devnet-* images on the host (not pruned)"
    else
        echo "devnet-run: $total untagged vibe-devnet-* images on the host (not pruned): ${line#, }"
    fi
}
# show_images: the revision of each repo-built image this run uses.
show_images() {
    local repo img info id created tagged rev note
    for repo in $REPO_IMAGES; do
        img="$repo:$IMAGE_TAG"
        if ! info="$(image_info "$img")"; then
            echo "devnet-run: $img is not on the host"
            continue
        fi
        read -r id created tagged rev <<<"$info"
        note=""
        if [ -n "$REVISION" ]; then
            if [ "$rev" = "$REVISION" ]; then note=" (the shipped commit)"; else note=" (not the shipped commit $C12)"; fi
        fi
        echo "devnet-run: $img = ${id:0:19} revision ${rev:-unlabelled}$note"
    done
}
# show_chaos_images: the full ID and revision of each LazyFS chaos image on
# the host, under the tag this run's compose names (the vibe one under
# IMAGE_TAG), in the teardown of either slot. Silent for an image that is not
# on the host, so a run that never built one prints nothing. A power-loss
# run builds both (killcycle.sh) before its first cut, so in a long run this
# names exactly the images it ran; a short run never builds, so it ran the
# ones named here.
show_chaos_images() {
    local img info id created tagged rev note
    for img in $CHAOS_IMAGES; do
        case "$img" in *:local) img="${img%:local}:$IMAGE_TAG" ;; esac
        info="$(image_info "$img")" || continue
        read -r id created tagged rev <<<"$info"
        note=""
        if [ -n "$REVISION" ]; then
            if [ "$rev" = "$REVISION" ]; then note=" (the shipped commit)"; else note=" (not the shipped commit $C12)"; fi
        fi
        echo "devnet-run: chaos image $img = $id revision ${rev:-unlabelled}$note"
    done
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
        (cd "$RUN_DIR" && dk compose -f infra/devnet/docker-compose.yml -p "$PROJECT" \
            --profile vibe --profile standin --profile monitor --profile vibe-relay \
            logs --no-color --timestamps >"$LOG_DIR/$PROJECT.log" 2>&1
         dk compose -f infra/devnet/docker-compose.yml -p "$PROJECT" \
            --profile vibe --profile probe --profile tests --profile standin --profile monitor \
            --profile vibe-relay down -v --remove-orphans >/dev/null 2>&1)
    fi
    show_chaos_images
    tag_images
    sweep_all teardown
    count_dangling
    nofd rm -rf "$RUN_DIR"
    release_holders
    echo "devnet-run: released the lock; logs in $(shown "$LOG_DIR/$PROJECT.log")"
    exit "$rc"
}
HUNGUP=0
trap teardown EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'HUNGUP=1; exit 129' HUP

# The run's own image check again, now that HOLDER names its tag: from here
# on retention spares the tag, and before, the check sees it gone.
if [ "$REQUIRE" = 1 ] && ! queue_edit "$D/short" check_images; then
    exit 1
fi

sweep_all

# The optional pre-run hook. VIBE_DEVNET_PREFLIGHT is set only in the private
# host config; the repo ships no preflight command. It holds no lock
# descriptor (fds 7, 8 and 9 closed), and in the short slot it runs under the
# slot's limit. Its output
# is shown only when it refuses the run: a run's console is what results files
# are excerpted from, and a host check may print host details.
if [ -n "$PREFLIGHT" ]; then
    pre=(bash -c "$PREFLIGHT")
    [ "$SLOT" = long ] || pre=(timeout -k "$SHORT_GRACE" "$SHORT_MAX" "${pre[@]}")
    prc=0
    out="$(cd "$RUN_DIR" && VIBE_DEVNET_SLOT="$SLOT" "${pre[@]}" 2>&1 </dev/null 7>&- 8>&- 9>&-)" || prc=$?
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
    id="$(dk image inspect -f '{{.Id}}' "$HASKELL_IMAGE" 2>/dev/null)" || return 1
    nofd grep -q "${id#sha256:}" "$PINS"
}
if [ "$SLOT" = short ] && ! pinned; then
    echo "devnet-run: $HASKELL_IMAGE is missing or not a pinned image ID, and the short slot" \
         "never builds. Run a long-slot run first (it builds the pinned image), or load the" \
         "image (infra/haskell-oracle/README.md, Distribution)." >&2
    exit 1
fi
if ! pinned; then
    epoch="$(nofd sed -n 's/.*SOURCE_DATE_EPOCH=\([0-9][0-9]*\).*/\1/p' "$ORACLE_DIR/README.md" | nofd head -1)"
    # The README explains why the exit status is not used: with the containerd
    # image store the exporter reports an error after the image is complete.
    dk buildx build -q --provenance=false --build-arg SOURCE_DATE_EPOCH="$epoch" \
        --output "type=image,name=$HASKELL_IMAGE,rewrite-timestamp=true" "$ORACLE_DIR" \
        >/dev/null 2>&1 || true
fi
if ! pinned; then
    echo "devnet-run: $HASKELL_IMAGE is not one of the pinned image IDs, and this host's build" \
         "does not reproduce them. Load the pinned image (infra/haskell-oracle/README.md," \
         "Distribution): docker save $HASKELL_IMAGE | ssh <devnet host> docker load" >&2
    exit 1
fi
echo "devnet-run: $HASKELL_IMAGE = $(dk image inspect -f '{{.Id}}' "$HASKELL_IMAGE") (pinned)"
show_images

# VIBE_DEVNET_REVISION labels what a long run builds; VIBE_DEVNET_IMAGE_TAG is
# the tag compose uses for the repo-built images.
export PROJECT PROFILE HASKELL_IMAGE DEVNET_LOG_DIR="$LOG_DIR" COMPOSE_PROJECT_NAME="$PROJECT" COMPOSE_PROGRESS=plain
export VIBE_DEVNET_REVISION="$REVISION" VIBE_DEVNET_IMAGE_TAG="$IMAGE_TAG"
cd "$RUN_DIR"
# The command runs in its own process group as a waited-on job, so a signal
# reaches the trap at once (bash defers traps while a foreground child runs)
# and the teardown can stop the whole command.
# The command gets no lock descriptor (7, 8 or 9): a process it leaves behind
# must not keep either slot locked after the run.
if [ "$SLOT" = long ]; then
    set -m
    "$@" </dev/null 7>&- 8>&- 9>&- &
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
VIBE_DEVNET_REPO_IMAGES="$REPO_IMAGES"
export VIBE_DEVNET_SLOT="$SLOT" VIBE_DEVNET_REAL_DOCKER VIBE_DEVNET_REQUIRE_IMAGE_COMMIT="$REQUIRE" VIBE_DEVNET_REPO_IMAGES
export VIBE_SHORT_SLOT_PROJECT VIBE_SHORT_SLOT_DOCKER_HOST VIBE_SHORT_SLOT_DOCKER_CONTEXT VIBE_SHORT_SLOT_DOCKER_CONFIG
echo "devnet-run: short slot: limit ${SHORT_MAX}s (KILL ${SHORT_GRACE}s after TERM); images already on the host only"
started=$SECONDS
set -m
PATH="$LIB/short-slot-bin:$PATH" timeout -k "$SHORT_GRACE" "$SHORT_MAX" "$@" </dev/null 7>&- 8>&- 9>&- &
CHILD=$!
set +m
rc=0
wait "$CHILD" || rc=$?
if [ "$rc" != 0 ] && [ $((SECONDS - started)) -ge "$SHORT_MAX" ]; then
    echo "devnet-run: the short slot's limit of ${SHORT_MAX}s was reached; the command was stopped (exit $rc)" >&2
fi
exit "$rc"
