#!/usr/bin/env bash
# rss_per_peer.sh: state-changing (it recreates vibe-relay five times). The
# M7.7.12c check "RSS per upstream peer with the app threads each"
# (docs/development/milestones.md). It measures vibe-relay's node process with
# its two upstream Haskell peers and with one, each twice, alternating, and
# judges the per-peer VmRSS and thread deltas against the harness's numbers
# (test_n2n_apps.py::test_measure_threads_and_rss_per_peer: 4 app threads since
# M7.7.11b and about 544 KiB per peer). The RSS limit is 1952 KiB per peer: those 544 KiB,
# plus the minimum in-flight high watermark 384 KiB, plus one 1 MiB pymalloc
# arena. This is not the memory gate (average RSS at or under the Haskell
# node's): that is memsoak.sh's separate check. The reading, the settle rule,
# the tolerances and the verdict are in ../rss_per_peer.py's docstring.
#
# Phases, each a fresh vibe-relay process (docker compose up -d
# --force-recreate --no-deps; the relay volume, its database, is kept):
#   two     the original topology (node3's: haskell-node-1 and -2)
#   one     node3's topology with haskell-node-2 removed, through
#           rss_per_peer.compose.yml (rss_per_peer.py one-peer)
#   two-b   the original topology again
#   one-b   the one-peer topology again
# then the restore to the original topology, not measured. Measuring each
# peer count twice gives both counts' restart-to-restart noise.
# Each phase waits until the process has settled (SETTLE_MIN_S, then a steady
# window), void after SETTLE_MAX_S, then takes SAMPLES samples INTERVAL apart.
# Every sample also counts the established TCP connections of vibe-relay's
# network namespace by remote address (/proc/<pid>/net/tcp and tcp6), against
# the Haskell containers' addresses read at the start: a one-peer phase is void
# unless it has no connection to haskell-node-2 in either direction, and every
# phase is void unless each peer it must reach has one.
#
# The files. vibe-relay is addressed through RELAY_COMPOSE_FILE when it is set
# (the files vibe-relay was started from: the battery's own COMPOSE_FILE may
# carry an override that replaces vibe-relay, such as the chaos file), else
# COMPOSE_FILE. The four measured phases recreate it from those files less
# docker-compose.relay-alias.yml: with the alias, haskell-node-2 dials
# vibe-relay as vibe-node, which no one-peer topology of vibe's can stop, so
# every phase measures only the peers vibe dials. The restore uses the files
# unchanged, the alias included.
#
# Why restart vibe-relay rather than cut haskell-node-2 off: the producers'
# own link (haskell-node-1 <-> haskell-node-2) carries the chain, and vibe-relay
# holds no keys, so recreating it leaves the Haskell chain alone; the Haskell
# nodes only redial it. Disconnecting or pausing haskell-node-2 would split
# the producers' stake (at f = 0.05 a long split halts the devnet), and an
# iptables rule inside vibe-relay needs NET_ADMIN, which it does not have.
# Every phase restarts vibe-relay, so all three compare fresh processes of
# the same age rather than a long-running one with a new one.
#
# The original topology is restored on every exit path: the normal end, every
# finish (void or fail) after the first recreate, an unexpected error (EXIT
# trap), and TERM, INT or HUP (the runner's timeout or teardown: the restore
# then stops the old container within 5 s, inside the runner's 10 s KILL
# grace). A restore that fails turns a pass into a void and is named in the
# reason. Run it with a timeout of at least 4500 s: 4 x (SETTLE_MAX_S 900 +
# SAMPLES 12 x INTERVAL 10) plus the five recreates.
#
# Side effects on other steps: every recreate stops vibe-relay (the restore on
# a signal with --timeout 5, which may SIGKILL it), so the Haskell nodes log
# BearerClosed, mux exceptions and connection shutdowns, and each recreate
# replaces vibe-relay's container, whose log `docker compose logs` then shows
# only from the new container's start. So run this step after the passive log
# checks (haskell_needles.sh, live_fetch.sh) that read from BATTERY_START, or
# start their windows after it: marks.json holds, RFC3339 UTC like STEP_START,
# RECREATE_<PHASE>_START and _END for each phase's recreate (TWO, ONE, TWO_B,
# ONE_B) and RESTORE_START and RESTORE_END for the restore. A later step that
# reads logs sets LOG_SINCE no earlier than the latest time in marks.json
# (RESTORE_END after a full run; the Haskell nodes' redials follow it). A
# _START with no _END is a recreate that failed.
# Manifest entry, after those checks:
#   [[step]]
#   name = "rss-per-peer"
#   run = "infra/devnet/scripts/battery_steps/rss_per_peer.sh"
#   kind = "state-changing"
#   timeout_s = 4800
#   needs_services = ["haskell-node-1", "haskell-node-2", "vibe-relay"]
#
# Settings (environment): INTERVAL (10), SETTLE_MIN_S (180), SETTLE_MAX_S
# (900), WINDOW (6 samples), SETTLE_RSS_KIB (1024), SAMPLES (12).
# Outputs in $DEVNET_LOG_DIR: summary.json, rss_per_peer.json (the detail),
# samples.jsonl (every sample and phase record), marks.json,
# env-node3-topology.json, one-peer/topology.json, vibe-relay-args.json,
# vibe-relay-args.one.json, vibe-relay-args.one-b.json.
# Exit 0 pass, 1 fail, 2 void.
. "$(dirname "$0")/lib.sh"
OUT="$(cd "$DEVNET_LOG_DIR" && pwd)"
DEVNET_LOG_DIR="$OUT"
cd "$(dirname "$0")/../../../.." || exit 2
HELPER="${RSS_PER_PEER_HELPER:-infra/devnet/scripts/rss_per_peer.py}"
OVERRIDE=infra/devnet/scripts/battery_steps/rss_per_peer.compose.yml
TOPOLOGY=/env/node-data/node3/topology.json
ONE_TOPOLOGY=/rss/topology.json
SUMMARY="$OUT/summary.json"
SAMPLES_FILE="$OUT/samples.jsonl"
MARKS="$OUT/marks.json"
BASE_FILES="${RELAY_COMPOSE_FILE:-$COMPOSE_FILE}"
export COMPOSE_FILE="$BASE_FILES"
# MEAS_FILES: BASE_FILES without the relay-alias file (see "The files").
MEAS_FILES=""
IFS=: read -r -a _files <<<"$BASE_FILES"
for _f in "${_files[@]}"; do
    case "$_f" in
        *docker-compose.relay-alias.yml) ;;
        *) MEAS_FILES="${MEAS_FILES:+$MEAS_FILES:}$_f" ;;
    esac
done
export PYTHONPATH="$PWD/packages/vibe-tools/src"
export COMPOSE_PROFILES="${COMPOSE_PROFILES:+$COMPOSE_PROFILES,}vibe-relay,probe"
export RSS_TOPO_DIR="$OUT/one-peer"
sample_args=(--interval "${INTERVAL:-10}" --settle-min "${SETTLE_MIN_S:-180}"
    --settle-max "${SETTLE_MAX_S:-900}" --window "${WINDOW:-6}"
    --settle-rss-kib "${SETTLE_RSS_KIB:-1024}" --samples "${SAMPLES:-12}")
: >"$SUMMARY"
rm -f "$MARKS"

# NEED_RESTORE=1 while vibe-relay may not be running its original topology:
# from just before any recreate until a recreate with BASE_FILES succeeded.
NEED_RESTORE=0
STOP_REASON=""

# mark KEY: KEY set to now in marks.json (best effort: never stops the step).
mark() { python3 "$HELPER" mark --marks "$MARKS" --key "$1" || true; }

# recreate MARK FILES [STOP_TIMEOUT_S]: vibe-relay recreated from the FILES
# set, between the marks MARK_START and (on success) MARK_END.
recreate() {
    local rc=0
    mark "$1_START"
    if [ -n "${3:-}" ]; then
        COMPOSE_FILE="$2" docker compose up -d --force-recreate --no-deps --timeout "$3" vibe-relay || rc=$?
    else
        COMPOSE_FILE="$2" docker compose up -d --force-recreate --no-deps vibe-relay || rc=$?
    fi
    [ "$rc" = 0 ] || return "$rc"
    mark "$1_END"
}

# restore [STOP_TIMEOUT_S]: vibe-relay back on its original topology, if needed.
restore() {
    [ "$NEED_RESTORE" = 1 ] || return 0
    echo "rss_per_peer: restoring vibe-relay's original topology"
    if recreate RESTORE "$BASE_FILES" "${1:-}" && running vibe-relay; then
        NEED_RESTORE=0
        return 0
    fi
    return 1
}

on_exit() {
    local rc=$? why
    trap - EXIT TERM INT HUP
    if [ ! -s "$SUMMARY" ]; then
        why="${STOP_REASON:-driver stopped (exit $rc)}"
        rc=0
        python3 "$HELPER" amend --if-empty --summary "$SUMMARY" --reason "$why" || rc=$?
    fi
    if ! restore; then
        rc=0
        python3 "$HELPER" amend --summary "$SUMMARY" \
            --reason "vibe-relay could not be restored to $TOPOLOGY" || rc=$?
    fi
    exit "$rc"
}
on_signal() {
    trap - TERM INT HUP
    STOP_REASON="battery stopped: signal $1"
    echo "rss_per_peer: $STOP_REASON"
    restore 5 || true
    exit 2
}
trap on_exit EXIT
trap 'on_signal TERM' TERM
trap 'on_signal INT' INT
trap 'on_signal HUP' HUP

# phase NAME PEERS [ABSENT-PEER]: settle and sample the running vibe-relay.
phase() {
    local cid reason rc=0 absent=()
    [ -z "${3:-}" ] || absent=(--absent "$3")
    cid="$(docker compose ps -q vibe-relay)"
    [ -n "$cid" ] || finish fail "vibe-relay has no container in phase $1"
    echo "rss_per_peer: phase $1, $2 upstream peers (container $cid)"
    reason="$(python3 "$HELPER" sample --container "$cid" --phase "$1" --peers "$2" \
        --out "$SAMPLES_FILE" "${sample_args[@]}" "${peer_args[@]}" ${absent[@]+"${absent[@]}"})" || rc=$?
    echo "rss_per_peer: $reason"
    case "$rc" in
        0) ;;
        1) finish fail "$reason" ;;
        *) finish void "$reason" ;;
    esac
}

# one_peer_phase NAME MARK: recreate on the one-peer topology, check, sample.
one_peer_phase() {
    local why
    NEED_RESTORE=1
    recreate "$2" "$MEAS_FILES:$OVERRIDE" || finish void "vibe-relay recreate failed (phase $1)"
    docker inspect -f '{{json .Args}}' "$(docker compose ps -q vibe-relay)" >"$OUT/vibe-relay-args.$1.json" \
        || finish void "cannot inspect vibe-relay (phase $1)"
    why="$(python3 "$HELPER" check-args --args "$OUT/vibe-relay-args.$1.json" --topology "$ONE_TOPOLOGY")" \
        || finish void "$why"
    phase "$1" 1 haskell-node-2
}

# two_peer_phase NAME MARK: recreate on the original topology and sample
# (from MEAS_FILES: a restore is still owed when they leave out the alias).
two_peer_phase() {
    NEED_RESTORE=1
    recreate "$2" "$MEAS_FILES" || finish void "vibe-relay recreate failed (phase $1)"
    [ "$MEAS_FILES" != "$BASE_FILES" ] || NEED_RESTORE=0
    phase "$1" 2
}

running vibe-relay || finish void "vibe-relay is not running"
# The Haskell containers' addresses, which their connections to vibe-relay
# come from (they are not recreated here).
peer_args=()
for svc in haskell-node-1 haskell-node-2; do
    hcid="$(docker compose ps -q "$svc")"
    [ -n "$hcid" ] || finish void "$svc has no container"
    ips="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{.GlobalIPv6Address}} {{end}}' "$hcid")" \
        || finish void "cannot inspect $svc"
    # Docker 29 prints an unset address as "invalid IP" (28: empty); parse_peer skips it.
    ips="$(echo $ips)" # one line, single spaces
    [ -n "$ips" ] || finish void "$svc has no network address"
    peer_args+=(--peer "$svc=$ips")
done
cid0="$(docker compose ps -q vibe-relay)"
docker inspect -f '{{json .Args}}' "$cid0" >"$OUT/vibe-relay-args.json" \
    || finish void "cannot inspect vibe-relay"
why="$(python3 "$HELPER" check-args --args "$OUT/vibe-relay-args.json" --topology "$TOPOLOGY")" \
    || finish void "$why"
docker compose run --rm -T --no-deps --entrypoint cat probe "$TOPOLOGY" \
    >"$OUT/env-node3-topology.json" || finish void "cannot read $TOPOLOGY"
mkdir -p "$RSS_TOPO_DIR"
why="$(python3 "$HELPER" one-peer --topology "$OUT/env-node3-topology.json" \
    --keep haskell-node-1 --drop haskell-node-2 --out "$RSS_TOPO_DIR/topology.json")" \
    || finish void "$why"
echo "rss_per_peer: $why"
chmod -R a+rX "$RSS_TOPO_DIR"
: >"$SAMPLES_FILE"

two_peer_phase two RECREATE_TWO
one_peer_phase one RECREATE_ONE
two_peer_phase two-b RECREATE_TWO_B
one_peer_phase one-b RECREATE_ONE_B
restore || finish void "vibe-relay could not be restored to $TOPOLOGY"

line="$(python3 "$HELPER" judge --samples "$SAMPLES_FILE" --out "$OUT/rss_per_peer.json")" || true
verdict="${line%%$'\t'*}" reason="${line#*$'\t'}"
case "$verdict" in pass | fail | void) ;; *) verdict=void reason="the judge failed: $line" ;; esac
finish "$verdict" "$reason" "$OUT/rss_per_peer.json"
