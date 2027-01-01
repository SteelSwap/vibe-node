#!/usr/bin/env bash
# killcycle.sh: the M7.2.6 acceptance (Plane VNODE-470) for the VolatileDB
# cutover. Two Haskell 11.2.4 nodes plus a keyless vibe-node relay
# (vibe-relay, compose profile vibe-relay); vibe-node is killed with SIGKILL
# CYCLES times while it syncs. After each kill every block vibe adopted must be
# in volatile/ or immutable/, and after each restart vibe must re-converge on
# the tip both Haskell nodes report, with no intervention.
#
# Invariant: every adopted block survives a process kill. Data written before
# chain selection stays in the page cache (the ChainDB writes a block to the
# VolatileDB before chain selection can adopt it, ChainSel.hs:450-457). This is
# NOT the power-loss invariant (m7.0.14): a process kill keeps the page cache.
#
# Run only through infra/devnet/devnet-run (it exports PROJECT, PROFILE,
# DEVNET_LOG_DIR and holds the devnet lock):
#
#   infra/devnet/devnet-run --purpose "m7.2.6 kill cycles" --duration 4h \
#       -- infra/devnet/scripts/killcycle.sh
#
# Each cycle: vibe syncs for the cycle's scheduled time; it must still be
# running (a node that died on its own fails the cycle: restarting it would be
# an intervention); the signal is sent and the exit code must be the signal's
# (137 for KILL); the adoption trace of the run that just ended (VIBE_TRACE_ADD_BLOCK=1:
# TraceAddBlockEvent AddedToCurrentChain / SwitchedToAFork, one line per change
# of the selected chain) is appended to adoptions.log; the checker
# (vibe.tools.devnet.killcheck, inside the vibe-node image, the stopped
# container's volume mounted read-only, on a copy) checks every adopted block;
# the container is started again and the time until vibe's tip passes its
# pre-kill tip (the higher of the trace's tip and the tip the checker restored
# from the stopped database) or equals a Haskell tip is measured. A run that
# synced but traced no adoption fails (the check would be blind), and so does a
# run with no adoption traced at all; the service must have
# VIBE_TRACE_ADD_BLOCK=1. After the last cycle, vibe's tip is compared with both
# Haskell nodes' tips (scripts/probe_tip.py, the same N2N question to all
# three), with a bounded wait, and vibe must still be running.
#
# MODE=power-loss (m7.0.14, Plane VNODE-482) cuts the power instead: the
# service's database is on LazyFS (infra/devnet/chaos/docker-compose.chaos.yml,
# infra/devnet/chaos/README.md), which writes file data to the volume only on
# fsync or at its writeback checkpoint. Each cycle draws a file class from the
# seeded schedule (vibe.tools.oracle.chaos): immutable-chunk, volatile-block
# or ledger-snapshot arms a LazyFS crash before the next write to that class
# (LazyFS logs what it holds un-fsynced and kills itself, so nothing later
# lands), timed cuts at the scheduled time; then docker kill -s KILL ends the
# container, LazyFS's un-fsynced pages with it. A targeted write that does not
# come within ARM_TIMEOUT_S is cut by the clock (timed-fallback). The checker
# reads what the volume holds: the census (no clean-shutdown marker may
# survive) and, for vibe, the node-code open of killcheck --mode power-loss.
# Blocks may be lost (nothing is fsynced, as in Haskell). The restart must
# trace LastShutdownUnclean (Recovery.hs:82, vibe's node/recovery.py) and
# resync past the pre-cut tip (the probe's, else the trace's) or onto a
# Haskell tip; the final comparison is the same. SERVICE may be vibe-relay or
# the Haskell control haskell-relay (cardano-node 11.2.4, keyless, the same
# role and schedule): run the control first; it must pass every cycle before
# a vibe result counts. Output goes to $PROJECT.powerloss-$SERVICE/.
#
# Keyless only: vibe-node must never forge on the devnet. SERVICE must be
# vibe-relay or vibe-uv-standin, or in power-loss mode vibe-relay or
# haskell-relay (exit 2 otherwise, before any docker call, dry run included). The container is created without starting it, and the harness
# aborts before its first start if its argv names a key (--shelley-*,
# --bulk-credentials-file); after the start, before the first kill, it aborts
# unless vibe's startup line is the one without the forge thread.
#
# Settings (environment, neutral defaults):
#   SERVICE=vibe-relay        the vibe service to kill: vibe-relay or
#                             vibe-uv-standin, nothing else
#   CYCLES=100                kill cycles
#   MIN_S=10 MAX_S=60         sync time before each kill, uniform, from SEED
#   SEED                      schedule seed (default: random; printed, recorded)
#   SIGNAL=KILL               the signal (docker kill --signal)
#   MODE=process-kill         process-kill or power-loss (see above)
#   WEIGHTS                   power-loss: the file-class weights,
#                             NAME=WEIGHT,... (default immutable-chunk=3,
#                             volatile-block=3,ledger-snapshot=2,timed=2)
#   ARM_TIMEOUT_S=60          power-loss: how long an armed fault may wait for
#                             its write before the cut goes by the clock
#   LAZYFS_WRITEBACK_S=30     power-loss: LazyFS's writeback checkpoint period
#                             in the service (0: never; lazyfs-run)
#   CHECK                     the checker command (default: the built-in
#                             killcheck run). Trusted operator code: it runs
#                             after the forge guard with full docker access,
#                             so it must touch no container but its own (no
#                             guard covers it). Run with bash -c; it gets
#                             KC_DATA_VOLUME, KC_ENV_VOLUME, KC_EVENTS (host
#                             file, absolute), KC_IMAGE, KC_CYCLE, KC_MODE and
#                             KC_NAME (a container name the teardown sweeps),
#                             prints one JSON object with "verdict" (and
#                             "restored_tip" if it knows it) and exits 0 on pass.
#   RESTART_TIMEOUT_S=600     bound on restart-to-resync (and the first sync)
#   FINAL_TIMEOUT_S=600       bound on the final convergence wait
#   STOP_TIMEOUT_S=60         SIGNAL other than KILL: SIGKILL after this long
#   WARMUP_BLOCKS=20          the Haskell chain length before vibe starts
#   WARMUP_TIMEOUT_S=900
#   STARTUP_TIMEOUT_S=300     bound on the wait for vibe's startup line
#   POLL_S=2                  tip poll interval
#   DRY_RUN=1                 print the parameters, the schedule and the
#                             commands, run nothing (no docker)
#   KILLCYCLE_COMPOSE_FILE    the compose files, ':'-separated as in
#                             COMPOSE_FILE (unset: infra/devnet/docker-compose.yml
#                             alone). The battery step battery_steps/killcycle_step.sh
#                             sets it to the battery's pinned set, so the
#                             service is created with the battery's overrides.
#                             The chaos override is taken out of the list and,
#                             in power-loss mode only, added back last, so a
#                             process-kill run never gets the LazyFS vibe-relay
#                             and the base image build (C0) never sees it.
#
# Output, under $DEVNET_LOG_DIR/$PROJECT.killcycle/:
#   cycles.jsonl   one line per cycle: cycle, sleep_s, kill_at (UTC), the vibe
#                  tip before the kill, the check verdict and details,
#                  restart_to_resync_s (null: no resync in RESTART_TIMEOUT_S)
#   report.json    counts, failures, seed, parameters, final tip comparison
#                  (also written, with the exit code, if the harness aborts)
#   adoptions.log  the adoption trace of every run of vibe
#   checks/        each cycle's checker output (and stderr)
#   final.json     the final tip comparison
#   vibe.log       the end of vibe's log (IPv4 addresses masked; in
#                  power-loss mode $SERVICE.log)
#   checks/cycle-NNN.lazyfs.log   power-loss: LazyFS's lines of the run the
#                  cycle's cut ended (fault armed and fired, un-fsynced report)
# Nothing written names the host; load averages are the only host figures.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
cd "$ROOT"

DRY_RUN="${DRY_RUN:-0}"
# Exactly 0 or 1: DRY_RUN=true must not mean a real run.
case "$DRY_RUN" in
    0 | 1) ;;
    *)
        echo "killcycle: DRY_RUN must be 0 or 1, not '$DRY_RUN'" >&2
        exit 2
        ;;
esac
if [ "$DRY_RUN" = 1 ]; then
    PROJECT="${PROJECT:-vibe-devnet-dryrun}" PROFILE="${PROFILE:-conway}"
    DEVNET_LOG_DIR="${DEVNET_LOG_DIR:-<log dir>}"
else
    : "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
fi
SERVICE="${SERVICE:-vibe-relay}"
MODE="${MODE:-process-kill}"
case "$MODE" in
    process-kill | power-loss) ;;
    *)
        echo "killcycle: MODE must be process-kill or power-loss, not '$MODE'" >&2
        exit 2
        ;;
esac
# The keyless relays only. vibe-node is the keyed pool-3 producer and
# haskell-node-* are the oracle's producers: killing either is never this
# harness's job. haskell-relay, the keyless Haskell control, exists only in
# the chaos override (power-loss).
case "$MODE:$SERVICE" in
    *:vibe-relay) SERVICE_PROFILE=vibe-relay IS_VIBE=1 ;;
    process-kill:vibe-uv-standin) SERVICE_PROFILE=standin IS_VIBE=1 ;;
    power-loss:haskell-relay) SERVICE_PROFILE=chaos IS_VIBE=0 ;;
    *)
        echo "killcycle: SERVICE=$SERVICE is not allowed in $MODE mode: only vibe-relay or vibe-uv-standin (process-kill), vibe-relay or haskell-relay (power-loss), all keyless, may be killed" >&2
        exit 2
        ;;
esac
CYCLES="${CYCLES:-100}"
MIN_S="${MIN_S:-10}"
MAX_S="${MAX_S:-60}"
SIGNAL="${SIGNAL:-KILL}"
CHECK="${CHECK:-}"
WEIGHTS="${WEIGHTS:-}"
ARM_TIMEOUT_S="${ARM_TIMEOUT_S:-60}"
export LAZYFS_WRITEBACK_S="${LAZYFS_WRITEBACK_S:-30}"
RESTART_TIMEOUT_S="${RESTART_TIMEOUT_S:-600}"
FINAL_TIMEOUT_S="${FINAL_TIMEOUT_S:-600}"
STOP_TIMEOUT_S="${STOP_TIMEOUT_S:-60}"
WARMUP_BLOCKS="${WARMUP_BLOCKS:-20}"
WARMUP_TIMEOUT_S="${WARMUP_TIMEOUT_S:-900}"
STARTUP_TIMEOUT_S="${STARTUP_TIMEOUT_S:-300}"
POLL_S="${POLL_S:-2}"
PYTHON="${PYTHON:-python3}"

export PYTHONPATH="$ROOT/packages/vibe-tools/src${PYTHONPATH:+:$PYTHONPATH}"
KC=("$PYTHON" -m vibe.tools.devnet.killcycle)
CH=("$PYTHON" -m vibe.tools.oracle.chaos)
"$PYTHON" -c 'import sys; assert sys.version_info >= (3, 10), sys.version'
"${KC[@]}" signum --signal "$SIGNAL" >/dev/null
SEED="${SEED:-$("${KC[@]}" new-seed)}"
echo "killcycle: seed $SEED (SEED=$SEED reproduces this kill schedule)"
echo "killcycle: $CYCLES cycles of $SERVICE, sync ${MIN_S}-${MAX_S}s, signal $SIGNAL, mode $MODE"

SLEEPS=() CLASSES=()
if [ "$MODE" = power-loss ]; then
    [ "$SIGNAL" = KILL ] || { echo "killcycle: power-loss cuts with KILL only, not SIGNAL=$SIGNAL" >&2; exit 2; }
    sched="$("${CH[@]}" schedule --seed "$SEED" --cycles "$CYCLES" --min "$MIN_S" --max "$MAX_S" \
        ${WEIGHTS:+--weights "$WEIGHTS"})" || { echo "killcycle: bad power-loss schedule" >&2; exit 2; }
    while read -r s c; do SLEEPS+=("$s") CLASSES+=("$c"); done <<<"$sched"
    [ -n "$sched" ] || SLEEPS=() CLASSES=()
else
    while IFS= read -r s; do SLEEPS+=("$s"); done < <(
        "${KC[@]}" schedule --seed "$SEED" --cycles "$CYCLES" --min "$MIN_S" --max "$MAX_S")
fi
[ "${#SLEEPS[@]}" = "$CYCLES" ] || { echo "killcycle: schedule has ${#SLEEPS[@]} entries" >&2; exit 2; }

# The profile is named, not left to compose enabling it for a service named on
# the command line; profiles only add services, so "up --no-deps" of the
# Haskell nodes still starts only them.
F=(-f infra/devnet/docker-compose.yml)
if [ -n "${KILLCYCLE_COMPOSE_FILE:-}" ]; then
    F=()
    IFS=: read -r -a kc_files <<<"$KILLCYCLE_COMPOSE_FILE"
    for f in "${kc_files[@]}"; do
        case "$f" in
            "" | */chaos/docker-compose.chaos.yml | chaos/docker-compose.chaos.yml) ;;
            *) F+=(-f "$f") ;;
        esac
    done
    [ "${#F[@]}" -gt 0 ] || { echo "killcycle: KILLCYCLE_COMPOSE_FILE names no base compose file" >&2; exit 2; }
fi
C=(docker compose "${F[@]}" -p "$PROJECT" --profile vibe-relay)
# C0: the base files alone, which build the vibe-node image the chaos vibe
# image is built FROM (power-loss).
C0=("${C[@]}")
if [ "$MODE" = power-loss ]; then
    C=(docker compose "${F[@]}" -f infra/devnet/chaos/docker-compose.chaos.yml
        -p "$PROJECT" --profile vibe-relay --profile chaos)
    OUT="$DEVNET_LOG_DIR/$PROJECT.powerloss-$SERVICE"
else
    [ "$SERVICE_PROFILE" = vibe-relay ] || C+=(--profile "$SERVICE_PROFILE")
    OUT="$DEVNET_LOG_DIR/$PROJECT.killcycle"
fi
NODES=(haskell-node-1:3001 haskell-node-2:3001 "$SERVICE:3001")
DEFAULT_CHECK=killcheck
[ "$IS_VIBE" = 1 ] || DEFAULT_CHECK=census
REPORT_PARAMS=(--param "seed=$SEED" --param "cycles=$CYCLES" --param "min_s=$MIN_S"
    --param "max_s=$MAX_S" --param "signal=$SIGNAL" --param "mode=$MODE"
    --param "service=$SERVICE" --param "restart_timeout_s=$RESTART_TIMEOUT_S"
    --param "final_timeout_s=$FINAL_TIMEOUT_S" --param "warmup_blocks=$WARMUP_BLOCKS"
    --param "profile=$PROFILE" --param "project=$PROJECT" --param "check=${CHECK:-$DEFAULT_CHECK}")
[ "$MODE" != power-loss ] || REPORT_PARAMS+=(--param "weights=${WEIGHTS:-default}"
    --param "arm_timeout_s=$ARM_TIMEOUT_S" --param "lazyfs_writeback_s=$LAZYFS_WRITEBACK_S")

# The forge guard. Credential flags (parsers.py, CliArgs.hs:445-532): any of
# them makes vibe a block producer.
KEY_FLAGS=(--shelley- --bulk-credentials-file)
# vibe's startup line, packages/vibe-cardano/src/vibe/cardano/node/run.py
# _start_node_threads: logger.info("Node started: receive, serve%s and chainsel
# threads", ", forge" if config.is_block_producer else "") at run.py:1699-1701.
# The forge form anywhere in the log aborts. The keyless form passes only as a
# whole message: the end of a text line (logging_config.py, "%(asctime)s
# %(name)s %(levelname)s %(message)s") or a JSON "message" value
# (VIBE_LOG_FORMAT=json). Neither string has a regex metacharacter.
STARTED_RELAY='Node started: receive, serve and chainsel threads'
STARTED_FORGE='Node started: receive, serve, forge and chainsel threads'
STARTED_RELAY_RE="( INFO |\"message\": \")$STARTED_RELAY(\$|\")"

# The built-in checker for cycle $1: vibe.tools.devnet.killcheck in the stopped
# container's own image, its /data volume read-only, no network, named so that
# the devnet-run sweep (vibe-devnet-*) removes it if the harness is aborted.
# The Haskell control (power-loss) has no python: its checker is the census
# (vibe.tools.oracle.chaos, standard library only) in the devnet-init image,
# the tools tree mounted read-only as the tip monitor mounts it.
set_check_argv() {
    if [ "$IS_VIBE" = 0 ]; then
        CK=(docker run --rm --network none --name "$PROJECT-killcheck-$1"
            -v "$DATA_VOL:/vol:ro" -v "$ROOT/packages/vibe-tools/src:/opt/vibe-tools:ro"
            -e PYTHONPATH=/opt/vibe-tools -e PYTHONDONTWRITEBYTECODE=1
            --entrypoint python3 vibe-devnet-init:11.2.4 -m vibe.tools.oracle.chaos
            census --db /vol/db)
        return
    fi
    CK=(docker run --rm --network none --name "$PROJECT-killcheck-$1"
        -v "$DATA_VOL:/vol:ro" -v "$ENV_VOL:/env:ro"
        --mount "type=bind,src=$OUT/adoptions.log,dst=/in/adoptions.log,readonly"
        --entrypoint /app/.venv/bin/python "$IMAGE" -m vibe.tools.devnet.killcheck
        --mode "$MODE" --db /vol/db --events /in/adoptions.log
        --config /env/configuration.yaml)
}

if [ "$DRY_RUN" = 1 ]; then
    DATA_VOL="<data volume>" ENV_VOL="<env volume>" IMAGE="<vibe image>"
    echo "killcycle: DRY_RUN=1, nothing is run"
    if [ "$MODE" = power-loss ]; then
        [ "$IS_VIBE" = 0 ] || echo "+ ${C0[*]} build devnet-init $SERVICE"
        echo "+ ${C[*]} build devnet-init $SERVICE"
    else
        echo "+ ${C[*]} build devnet-init $SERVICE"
    fi
    echo "+ ${C[*]} run --rm -T devnet-init"
    echo "+ ${C[*]} up -d --no-deps haskell-node-1 haskell-node-2"
    echo "+ wait for both Haskell tips at block >= $WARMUP_BLOCKS (probe_tip.py ${NODES[*]})"
    echo "+ ${C[*]} up --no-start --no-deps $SERVICE"
    echo "+ require no ${KEY_FLAGS[*]} in the Path, Args, Config.Entrypoint and Config.Cmd of <$SERVICE container> (not started yet)"
    echo "+ docker start <$SERVICE container>"
    if [ "$IS_VIBE" = 1 ]; then
        echo "+ require the startup line '$STARTED_RELAY', never '$STARTED_FORGE' (<= ${STARTUP_TIMEOUT_S}s)"
        echo "+ require VIBE_TRACE_ADD_BLOCK=1 in the environment of <$SERVICE container>"
    fi
    for i in $(seq 1 "$CYCLES"); do
        set_check_argv "$i"
        if [ "$MODE" = power-loss ]; then
            class="${CLASSES[$((i - 1))]}"
            echo "cycle $i sleep ${SLEEPS[$((i - 1))]} class $class"
            echo "+ sleep ${SLEEPS[$((i - 1))]}"
            echo "+ probe the tips; require <$SERVICE container> running"
            if [ "$class" != timed ]; then
                echo "+ docker exec <$SERVICE container> lazyfs-ctl crash $("${CH[@]}" fault --class "$class")"
                echo "+ wait for 'Killing LazyFS pid' in its log (<= ${ARM_TIMEOUT_S}s, else cut by the clock)"
            else
                echo "+ docker exec <$SERVICE container> lazyfs-ctl report"
            fi
            echo "+ docker kill --signal=KILL <$SERVICE container>"
            echo "+ docker logs --since <start> <$SERVICE container> | LazyFS lines > $OUT/checks/cycle-$(printf '%03d' "$i").lazyfs.log"
            echo "+ the tip at the kill: the one its adoption trace ends on (the probe if the run traced none)"
            if [ -n "$CHECK" ]; then
                echo "+ KC_CYCLE=$i KC_NAME=$PROJECT-killcheck-$i ... bash -c $(printf '%q' "$CHECK")"
            else
                echo "+ ${CK[*]}"
            fi
            echo "+ docker start <$SERVICE container>; poll probe_tip.py until past max(pre-cut tip, restored tip) or at a Haskell tip (<= ${RESTART_TIMEOUT_S}s); require LastShutdownUnclean in its log"
            echo "+ docker logs --since <restart> <$SERVICE container> | the first OpenedDB line > $OUT/checks/cycle-$(printf '%03d' "$i").opened.log"
            [ "$IS_VIBE" = 1 ] || echo "+ docker compose logs haskell-node-1 haskell-node-2 | adoption lines > $OUT/chain.log"
            continue
        fi
        echo "cycle $i sleep ${SLEEPS[$((i - 1))]}"
        echo "+ sleep ${SLEEPS[$((i - 1))]}"
        echo "+ require <$SERVICE container> running"
        echo "+ docker kill --signal=$SIGNAL <$SERVICE container>"
        echo "+ docker logs --since <start> <$SERVICE container> | grep TraceAddBlockEvent. >> $OUT/adoptions.log"
        if [ -n "$CHECK" ]; then
            echo "+ KC_CYCLE=$i KC_NAME=$PROJECT-killcheck-$i ... bash -c $(printf '%q' "$CHECK")"
        else
            echo "+ ${CK[*]}"
        fi
        echo "+ docker start <$SERVICE container>; poll probe_tip.py until past max(trace tip, restored tip) or at a Haskell tip (<= ${RESTART_TIMEOUT_S}s)"
    done
    echo "+ poll probe_tip.py until $SERVICE, haskell-node-1 and haskell-node-2 agree (<= ${FINAL_TIMEOUT_S}s); require $SERVICE running"
    echo "+ write $OUT/cycles.jsonl, $OUT/report.json"
    exit 0
fi

mkdir -p "$OUT/checks"
OUT="$(cd "$OUT" && pwd)"  # absolute: the checker bind-mounts a file under it
rm -f "$OUT/report.json" "$OUT/final.json" "$OUT/run-start.json"
: >"$OUT/cycles.jsonl"
: >"$OUT/adoptions.log"

now_s() { printf '%s' "${EPOCHREALTIME:-$(date +%s)}"; }
since_s() { awk -v a="$1" -v b="$(now_s)" 'BEGIN { printf "%.1f", b - a }'; }
utc_now() { date -u +%Y-%m-%dT%H:%M:%S.%3NZ; }

MAGIC=""
probe() {  # every node's tip, as JSON, into $1
    "${C[@]}" run --rm -T --no-deps probe /opt/devnet/probe_tip.py "$MAGIC" "${NODES[@]}" \
        >"$1" 2>/dev/null || echo '{"tips": {}}' >"$1"
}

CID="" LAST_START=""
create_vibe() {  # create vibe's container without starting it, so the argv
    # guard runs before vibe does
    "${C[@]}" up --no-start --no-deps "$SERVICE"
    CID="$("${C[@]}" ps -aq "$SERVICE")"
}
start_vibe() {  # (re)start vibe; LAST_START is the --since bound of its log.
    # A restart reuses the argv guard_argv checked: docker start keeps it.
    LAST_START="$(now_s)"
    docker start "$CID" >/dev/null
}
# The node's adoption lines since its last start: vibe's
# TraceAddBlockEvent.* and, for the Haskell control, its ChainDB adoptions
# (their newtip and newSuffixSelectView.blockNo number the tip it reopens
# with; vibe.tools.oracle.chaos.haskell_block_numbers).
ADOPTION_LINES='TraceAddBlockEvent\.|"ns":"ChainDB\.AddBlockEvent\.(AddedToCurrentChain|SwitchedToAFork)"'
run_log() {
    docker logs --since "$LAST_START" "$CID" 2>&1 | grep -E "$ADOPTION_LINES" || true
}

write_report() {  # report.json from cycles.jsonl and final.json; extra args: more --param
    local rep=("${KC[@]}")
    [ "$MODE" != power-loss ] || rep=("${CH[@]}")
    "${rep[@]}" report --cycles "$OUT/cycles.jsonl" --final "$OUT/final.json" \
        --out "$OUT/report.json" "${REPORT_PARAMS[@]}" "$@"
}

# On exit: keep the end of vibe's log, then remove its container. The
# devnet-run teardown then brings the project down (its profiles include
# vibe-relay) and sweeps every vibe-devnet-* container and volume; removing
# the container here keeps that order simple. A run that ends without its
# report (an error under set -e, a signal, abort below) still writes one,
# marked aborted, with ABORT_REASON when set, so the run is never mistaken for
# a pass.
ABORT_REASON=""
NODE_LOG=vibe.log
[ "$MODE" != power-loss ] || NODE_LOG="$SERVICE.log"
abort() {  # abort "reason": stop here, no report.json ok (the EXIT trap writes it)
    ABORT_REASON="$1"
    echo "killcycle: $1" >&2
    exit 1
}
on_exit() {
    local rc=$?
    set +e
    if [ -n "$CID" ]; then
        docker logs --tail 3000 "$CID" 2>&1 \
            | sed -E 's/[0-9]{1,3}(\.[0-9]{1,3}){3}/<ipv4>/g' >"$OUT/$NODE_LOG"
        docker rm -f "$CID" >/dev/null 2>&1
    fi
    if [ ! -s "$OUT/report.json" ]; then
        [ -s "$OUT/final.json" ] || "$PYTHON" -c 'import json, sys
print(json.dumps({"converged": False, "reason": sys.argv[1]}))' \
            "aborted (exit $rc)${ABORT_REASON:+: $ABORT_REASON}" >"$OUT/final.json"
        if [ -n "$ABORT_REASON" ]; then
            write_report --param "aborted_exit=$rc" --param "abort_reason=$ABORT_REASON" >/dev/null 2>&1
        else
            write_report --param "aborted_exit=$rc" >/dev/null 2>&1
        fi
        echo "killcycle: aborted (exit $rc); partial report in report.json" >&2
    fi
    exit "$rc"
}
trap on_exit EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

# The forge guard, in two halves. guard_argv, on the created container before
# its first start: no credential flag in its argv (the image's entrypoint and
# the service's command, as docker resolved them; vibe reads keys from its
# command line only). guard_startup, after the start and before the first
# kill: the startup line without the forge thread.
guard_argv() {
    local argv flag
    argv="$(docker inspect -f '{{json .Path}} {{json .Args}} {{json .Config.Entrypoint}} {{json .Config.Cmd}}' "$CID")" \
        || abort "cannot inspect $SERVICE's argv: cannot confirm it does not forge"
    [ -n "$argv" ] || abort "$SERVICE's argv is empty: cannot confirm it does not forge"
    for flag in "${KEY_FLAGS[@]}"; do
        if grep -qF -e "$flag" <<<"$argv"; then
            abort "$SERVICE's argv names $flag: a keyed (forging) vibe-node is never killed here"
        fi
    done
}
guard_startup() {
    local logs deadline
    deadline=$((SECONDS + STARTUP_TIMEOUT_S))
    while :; do
        logs="$(docker logs "$CID" 2>&1 || true)"
        if grep -qF -e "$STARTED_FORGE" <<<"$logs"; then
            abort "$SERVICE started the forge thread ('$STARTED_FORGE'): vibe must not forge"
        fi
        grep -qE -e "$STARTED_RELAY_RE" <<<"$logs" && return 0
        [ "$SECONDS" -lt "$deadline" ] \
            || abort "$SERVICE printed no startup line in ${STARTUP_TIMEOUT_S}s: cannot confirm it does not forge"
        sleep "$POLL_S"
    done
}

# Wait until vibe's tip passes BEFORE (the resync bar, JSON or null) or equals a
# Haskell tip. Prints the seconds it took (from T0, default now), or -1 after
# RESTART_TIMEOUT_S; the last decision is in resync.json.
wait_resync() {
    local before="$1" t0="${2:-}" deadline
    [ -n "$t0" ] || t0="$(now_s)"
    deadline=$((SECONDS + RESTART_TIMEOUT_S))
    echo '{"resynced": false, "reason": null}' >"$OUT/resync.json"
    while [ "$SECONDS" -lt "$deadline" ]; do
        probe "$OUT/probe.json"
        run_log >"$OUT/run.log"
        if "${KC[@]}" resynced --before "$before" --probe "$OUT/probe.json" \
            --events "$OUT/run.log" --vibe "$SERVICE" >"$OUT/resync.json"; then
            since_s "$t0"
            return 0
        fi
        sleep "$POLL_S"
    done
    echo -1
}

echo "killcycle: building images"
# power-loss, vibe: the chaos vibe image is built FROM the base vibe-relay image.
[ "$MODE" != power-loss ] || [ "$IS_VIBE" = 0 ] || "${C0[@]}" build devnet-init "$SERVICE"
"${C[@]}" build devnet-init "$SERVICE"
"${C[@]}" run --rm -T devnet-init
MAGIC="$("${C[@]}" run --rm --no-deps --entrypoint cat probe /env/devnet.json \
    | "$PYTHON" -c 'import json,sys; print(json.load(sys.stdin)["testnet_magic"])')"
"${C[@]}" up -d --no-deps haskell-node-1 haskell-node-2

echo "killcycle: waiting for both Haskell nodes to reach block $WARMUP_BLOCKS"
deadline=$((SECONDS + WARMUP_TIMEOUT_S))
until probe "$OUT/probe.json" && "${KC[@]}" haskell-ready --probe "$OUT/probe.json" \
    --vibe "$SERVICE" --min-block "$WARMUP_BLOCKS" >/dev/null; do
    [ "$SECONDS" -lt "$deadline" ] || { echo "killcycle: the Haskell nodes did not reach block $WARMUP_BLOCKS" >&2; exit 1; }
    sleep "$POLL_S"
done

create_vibe
guard_argv
start_vibe
t_started="$(now_s)"
# The Haskell control has no forge thread to look for: keyless by its argv
# (guard_argv), it has no credentials to forge with.
if [ "$IS_VIBE" = 1 ]; then
    guard_startup
    vibe_env="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$CID")"
    if ! grep -qx 'VIBE_TRACE_ADD_BLOCK=1' <<<"$vibe_env"; then
        echo "killcycle: $SERVICE does not set VIBE_TRACE_ADD_BLOCK=1: no adoption trace to check" >&2
        exit 1
    fi
fi
DATA_VOL="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$CID")"
ENV_VOL="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/env"}}{{.Name}}{{end}}{{end}}' "$CID")"
IMAGE="$(docker inspect -f '{{.Image}}' "$CID")"
[ -n "$DATA_VOL" ] && [ -n "$ENV_VOL" ] || { echo "killcycle: $SERVICE has no /data or /env volume" >&2; exit 1; }
initial_sync_s="$(wait_resync null "$t_started")"
if [ "$initial_sync_s" = -1 ]; then
    echo "killcycle: $SERVICE adopted no block in ${RESTART_TIMEOUT_S}s; no cycles run" >&2
    echo '{"converged": false, "reason": "vibe adopted no block before the first kill"}' >"$OUT/final.json"
    write_report --param "initial_sync_s=-1" || true
    exit 1
fi
cp "$OUT/resync.json" "$OUT/run-start.json"
echo "killcycle: $SERVICE first adopted a block after ${initial_sync_s}s"

is_running() { [ "$(docker inspect -f '{{.State.Running}}' "$CID")" = true ]; }
# log_has SINCE TEXT: the node's log since SINCE holds TEXT. Read whole, not
# piped into grep -q (under pipefail a grep that exits first fails the pipe).
log_has() {
    local l
    l="$(docker logs --since "$1" "$CID" 2>&1 || true)"
    grep -qF -e "$2" <<<"$l"
}
# LazyFS's own log lines (spdlog, "[date time] [console] ...") and the
# chaos scripts' lines, from the run since its last start.
LAZYFS_LINES='^\[[0-9-]+ [0-9:.]+\] \[console\]|^lazyfs-(run|ctl):'

# One power-loss cycle ($1): sync, cut, check what the volume holds, restart,
# resync. The cut: arm a LazyFS crash on the cycle's file class and wait for
# it to fire (LazyFS kills itself before the write, its un-fsynced pages lost),
# or, for a timed cut or a write that does not come in ARM_TIMEOUT_S, ask
# LazyFS for its un-fsynced report; then docker kill -s KILL ends the
# container (and LazyFS, if it still runs, with its un-fsynced pages).
power_loss_cycle() {
    local i="$1" sleep_s class cut running=0 kill_at t_cut op rgx deadline exit_code
    local tip_before tip_at_kill check_out rc=0 bar resync_s unclean=0 tag
    sleep_s="${SLEEPS[$((i - 1))]}" class="${CLASSES[$((i - 1))]}"
    tag="$(printf '%03d' "$i")"
    sleep "$sleep_s"
    probe "$OUT/probe.json"
    tip_before="$("${CH[@]}" node-tip --probe "$OUT/probe.json" --node "$SERVICE")"
    is_running && running=1
    kill_at="$(utc_now)" t_cut="$(now_s)"
    cut=timed
    if [ "$running" = 0 ]; then
        cut=died
    elif [ "$class" != timed ]; then
        cut=timed-fallback
        # "OP REGEX": two words (no pattern has a space); read, never
        # word-split, so the regex's brackets are not taken for a glob.
        read -r op rgx <<<"$("${CH[@]}" fault --class "$class")"
        if docker exec "$CID" lazyfs-ctl crash "$op" "$rgx" >/dev/null 2>&1; then
            deadline=$((SECONDS + ARM_TIMEOUT_S))
            while :; do
                if log_has "$t_cut" 'Killing LazyFS pid'; then
                    cut=fault
                    break
                fi
                is_running || { cut=died; break; }
                [ "$SECONDS" -lt "$deadline" ] || break
                sleep 0.2
            done
        fi
    fi
    # A node that stopped after LazyFS fired (its file system gone) was cut.
    if [ "$cut" = died ] && [ "$running" = 1 ] \
        && log_has "$t_cut" 'Killing LazyFS pid'; then
        cut=fault
    fi
    if [ "$cut" = timed ] || [ "$cut" = timed-fallback ]; then
        docker exec "$CID" lazyfs-ctl report >/dev/null 2>&1 || true
        sleep 0.5  # LazyFS writes the report from its fault thread
    fi
    docker kill --signal=KILL "$CID" >/dev/null 2>&1 || true
    while is_running; do sleep 0.2; done
    exit_code="$(docker inspect -f '{{.State.ExitCode}}' "$CID")"

    docker logs --since "$LAST_START" "$CID" 2>&1 | grep -E "$LAZYFS_LINES" \
        >"$OUT/checks/cycle-$tag.lazyfs.log" || true
    run_log >"$OUT/ended-run.log"
    cat "$OUT/ended-run.log" >>"$OUT/adoptions.log"
    # The tip at the cut (VNODE-806): the one the adoption trace ends on at the
    # kill, so blocks adopted while an armed fault waited to fire count. The
    # probe above was taken before arming; it stands in for a run that traced
    # no adoption (chaos.py cycle, behind_from).
    if [ "$IS_VIBE" = 1 ]; then
        tip_at_kill="$("${KC[@]}" log-tip --events "$OUT/adoptions.log")"
    else
        tip_at_kill="$("${CH[@]}" haskell-log-tip --lines "$OUT/ended-run.log")"
    fi
    if [ "$tip_before" = null ] && [ "$IS_VIBE" = 1 ]; then
        tip_before="$tip_at_kill"
    fi

    check_out="$OUT/checks/cycle-$tag.json"
    if [ -n "$CHECK" ]; then
        KC_DATA_VOLUME="$DATA_VOL" KC_ENV_VOLUME="$ENV_VOL" KC_EVENTS="$OUT/adoptions.log" \
            KC_IMAGE="$IMAGE" KC_CYCLE="$i" KC_MODE="$MODE" KC_NAME="$PROJECT-killcheck-$i" \
            bash -c "$CHECK" >"$check_out" 2>"${check_out%.json}.err" || rc=$?
    else
        set_check_argv "$i"
        "${CK[@]}" >"$check_out" 2>"${check_out%.json}.err" || rc=$?
    fi
    bar="$("${KC[@]}" resync-bar --before "$tip_before" --check "$check_out")"

    start_vibe
    resync_s="$(wait_resync "$bar")"
    # The restart saw the missing clean-shutdown marker: Haskell's
    # TraceLastShutdownUnclean (Recovery.hs:82; ChainDB.LastShutdownUnclean in
    # its log), vibe's "TraceLastShutdownUnclean" (node/recovery.py).
    log_has "$LAST_START" 'LastShutdownUnclean' && unclean=1
    # The chain a Haskell node reopened with: its first OpenedDB, traced once
    # initialChainSelection has run (ChainDB/Impl.hs:192, 311). vibe's comes
    # from the killcheck's open of the cut volume (restored_tip).
    docker logs --since "$LAST_START" "$CID" 2>&1 \
        | grep -F '"ns":"ChainDB.OpenEvent.OpenedDB"' >"$OUT/checks/cycle-$tag.opened.log" || true
    # The Haskell producers' adoption lines number that tip when the node's
    # own lines do not: catching up, it names only each batch's last block.
    : >"$OUT/chain.log"
    if [ "$IS_VIBE" = 0 ]; then
        "${C[@]}" logs --no-log-prefix haskell-node-1 haskell-node-2 2>&1 \
            | grep -E "$ADOPTION_LINES" >"$OUT/chain.log" || true
    fi

    "${CH[@]}" cycle --cycle "$i" --sleep "$sleep_s" --cut-class "$class" --cut "$cut" \
        --kill-at "$kill_at" --exit-code "$exit_code" --running-at-cut "$running" \
        --tip-before "$tip_before" --tip-at-kill "$tip_at_kill" --resync-bar "$bar" \
        --lazyfs-log "$OUT/checks/cycle-$tag.lazyfs.log" \
        --check "$check_out" --check-rc "$rc" --unclean-traced "$unclean" \
        --resync-s "$resync_s" --resync "$OUT/resync.json" \
        --opened "$OUT/checks/cycle-$tag.opened.log" --adoptions "$OUT/adoptions.log" \
        --chain-lines "$OUT/chain.log" >>"$OUT/cycles.jsonl"
    cp "$OUT/resync.json" "$OUT/run-start.json"
    echo "killcycle: cycle $i/$CYCLES slept ${sleep_s}s, class $class, cut $cut, exit $exit_code, check rc $rc, unclean traced $unclean, resync ${resync_s}s"
}

for i in $(seq 1 "$CYCLES"); do
    if [ "$MODE" = power-loss ]; then
        power_loss_cycle "$i"
        continue
    fi
    sleep_s="${SLEEPS[$((i - 1))]}"
    sleep "$sleep_s"

    running=0
    [ "$(docker inspect -f '{{.State.Running}}' "$CID")" = true ] && running=1
    kill_at="$(utc_now)"
    docker kill --signal="$SIGNAL" "$CID" >/dev/null 2>&1 || true
    forced=0
    stop_deadline=$((SECONDS + STOP_TIMEOUT_S))
    while [ "$(docker inspect -f '{{.State.Running}}' "$CID")" = true ]; do
        if [ "$SECONDS" -ge "$stop_deadline" ]; then
            docker kill --signal=KILL "$CID" >/dev/null || true
            forced=1
        fi
        sleep 0.2
    done
    exit_code="$(docker inspect -f '{{.State.ExitCode}}' "$CID")"

    # The trace of the run that just ended: every line it wrote before the kill.
    run_log >"$OUT/ended-run.log"
    cat "$OUT/ended-run.log" >>"$OUT/adoptions.log"
    tip_before="$("${KC[@]}" log-tip --events "$OUT/adoptions.log")"

    check_out="$OUT/checks/cycle-$(printf '%03d' "$i").json"
    rc=0
    if [ -n "$CHECK" ]; then
        KC_DATA_VOLUME="$DATA_VOL" KC_ENV_VOLUME="$ENV_VOL" KC_EVENTS="$OUT/adoptions.log" \
            KC_IMAGE="$IMAGE" KC_CYCLE="$i" KC_MODE="$MODE" KC_NAME="$PROJECT-killcheck-$i" \
            bash -c "$CHECK" >"$check_out" 2>"${check_out%.json}.err" || rc=$?
    else
        set_check_argv "$i"
        "${CK[@]}" >"$check_out" 2>"${check_out%.json}.err" || rc=$?
    fi
    # The restart must pass the restored tip too, not only the trace's.
    bar="$("${KC[@]}" resync-bar --before "$tip_before" --check "$check_out")"

    start_vibe
    resync_s="$(wait_resync "$bar")"

    "${KC[@]}" cycle --cycle "$i" --sleep "$sleep_s" --signal "$SIGNAL" --kill-at "$kill_at" \
        --exit-code "$exit_code" --forced-kill "$forced" --running-at-kill "$running" \
        --run-log "$OUT/ended-run.log" --run-start "$OUT/run-start.json" \
        --tip-before "$tip_before" --resync-bar "$bar" \
        --check "$check_out" --check-rc "$rc" --resync-s "$resync_s" --resync "$OUT/resync.json" \
        >>"$OUT/cycles.jsonl"
    cp "$OUT/resync.json" "$OUT/run-start.json"
    echo "killcycle: cycle $i/$CYCLES slept ${sleep_s}s, running $running, exit $exit_code, check rc $rc, resync ${resync_s}s"
done

echo "killcycle: waiting up to ${FINAL_TIMEOUT_S}s for $SERVICE to agree with both Haskell nodes"
deadline=$((SECONDS + FINAL_TIMEOUT_S))
while :; do
    probe "$OUT/probe.json"
    cat "$OUT/adoptions.log" >"$OUT/current.log"
    run_log >>"$OUT/current.log"
    running=0
    [ "$(docker inspect -f '{{.State.Running}}' "$CID")" = true ] && running=1
    if "${KC[@]}" converged --probe "$OUT/probe.json" --events "$OUT/current.log" \
        --vibe "$SERVICE" --running "$running" >"$OUT/final.json"; then
        break
    fi
    [ "$SECONDS" -lt "$deadline" ] || break
    sleep "$POLL_S"
done
cat "$OUT/final.json"
rm -f "$OUT/probe.json" "$OUT/run.log" "$OUT/current.log" "$OUT/resync.json" \
    "$OUT/run-start.json" "$OUT/ended-run.log"

write_report --param "initial_sync_s=$initial_sync_s"
