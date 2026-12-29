#!/usr/bin/env bash
# rss_per_peer.sh: state-changing (it recreates vibe-relay three times). The
# M7.7.12c check "RSS per upstream peer with the 3 app threads each, against
# the memory gate" (docs/development/milestones.md). It measures vibe-relay's
# node process with its two upstream Haskell peers, then with one, then with
# two again, and judges the per-peer VmRSS and thread deltas against the
# harness's numbers (test_n2n_apps.py::test_measure_threads_and_rss_per_peer:
# 3 app threads and about 290 KiB per peer). The reading, the settle rule,
# the tolerances and the verdict are in ../rss_per_peer.py's docstring.
#
# Phases, each a fresh vibe-relay process (docker compose up -d
# --force-recreate --no-deps; the relay volume, its database, is kept):
#   two        the original topology (node3's: haskell-node-1 and -2)
#   one        node3's topology with haskell-node-2 removed, through
#              rss_per_peer.compose.yml (rss_per_peer.py one-peer)
#   two-again  the original topology again: the restore, and the bracket that
#              measures the restart-to-restart noise
# Each phase waits until the process has settled (SETTLE_MIN_S, then a steady
# window), void after SETTLE_MAX_S, then takes SAMPLES samples INTERVAL apart.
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
# reason. Run it with a timeout of at least 3600 s: 3 x (SETTLE_MAX_S 900 +
# SAMPLES 12 x INTERVAL 10) plus the recreates. Manifest entry:
#   [[step]]
#   name = "rss-per-peer"
#   run = "infra/devnet/scripts/battery_steps/rss_per_peer.sh"
#   kind = "state-changing"
#   timeout_s = 3600
#   needs_services = ["haskell-node-1", "haskell-node-2", "vibe-relay"]
#
# Settings (environment): INTERVAL (10), SETTLE_MIN_S (180), SETTLE_MAX_S
# (900), WINDOW (6 samples), SETTLE_RSS_KIB (1024), SAMPLES (12).
# Outputs in $DEVNET_LOG_DIR: summary.json, rss_per_peer.json (the detail),
# samples.jsonl (every sample and phase record), env-node3-topology.json,
# one-peer/topology.json, vibe-relay-args.json.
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
BASE_FILES="$COMPOSE_FILE"
export PYTHONPATH="$PWD/packages/vibe-tools/src"
export COMPOSE_PROFILES="${COMPOSE_PROFILES:+$COMPOSE_PROFILES,}vibe-relay,probe"
export RSS_TOPO_DIR="$OUT/one-peer"
sample_args=(--interval "${INTERVAL:-10}" --settle-min "${SETTLE_MIN_S:-180}"
    --settle-max "${SETTLE_MAX_S:-900}" --window "${WINDOW:-6}"
    --settle-rss-kib "${SETTLE_RSS_KIB:-1024}" --samples "${SAMPLES:-12}")
: >"$SUMMARY"

# NEED_RESTORE=1 while vibe-relay may not be running its original topology:
# from just before any recreate until a recreate with BASE_FILES succeeded.
NEED_RESTORE=0
STOP_REASON=""

# recreate FILES [STOP_TIMEOUT_S]: vibe-relay recreated from the FILES set.
recreate() {
    if [ -n "${2:-}" ]; then
        COMPOSE_FILE="$1" docker compose up -d --force-recreate --no-deps --timeout "$2" vibe-relay
    else
        COMPOSE_FILE="$1" docker compose up -d --force-recreate --no-deps vibe-relay
    fi
}

# restore [STOP_TIMEOUT_S]: vibe-relay back on its original topology, if needed.
restore() {
    [ "$NEED_RESTORE" = 1 ] || return 0
    echo "rss_per_peer: restoring vibe-relay's original topology"
    if recreate "$BASE_FILES" "${1:-}" && running vibe-relay; then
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

# phase NAME PEERS: settle and sample the running vibe-relay.
phase() {
    local cid reason rc=0
    cid="$(docker compose ps -q vibe-relay)"
    [ -n "$cid" ] || finish fail "vibe-relay has no container in phase $1"
    echo "rss_per_peer: phase $1, $2 upstream peers (container $cid)"
    reason="$(python3 "$HELPER" sample --container "$cid" --phase "$1" --peers "$2" \
        --out "$SAMPLES_FILE" "${sample_args[@]}")" || rc=$?
    echo "rss_per_peer: $reason"
    case "$rc" in
        0) ;;
        1) finish fail "$reason" ;;
        *) finish void "$reason" ;;
    esac
}

running vibe-relay || finish void "vibe-relay is not running"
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

NEED_RESTORE=1
recreate "$BASE_FILES" || finish void "vibe-relay recreate failed (phase two)"
NEED_RESTORE=0
phase two 2

NEED_RESTORE=1
recreate "$BASE_FILES:$OVERRIDE" || finish void "vibe-relay recreate failed (phase one)"
docker inspect -f '{{json .Args}}' "$(docker compose ps -q vibe-relay)" >"$OUT/vibe-relay-args.one.json" \
    || finish void "cannot inspect vibe-relay (phase one)"
why="$(python3 "$HELPER" check-args --args "$OUT/vibe-relay-args.one.json" --topology "$ONE_TOPOLOGY")" \
    || finish void "$why"
phase one 1

restore || finish void "vibe-relay could not be restored to $TOPOLOGY"
phase two-again 2

line="$(python3 "$HELPER" judge --samples "$SAMPLES_FILE" --out "$OUT/rss_per_peer.json")" || true
verdict="${line%%$'\t'*}" reason="${line#*$'\t'}"
case "$verdict" in pass | fail | void) ;; *) verdict=void reason="the judge failed: $line" ;; esac
finish "$verdict" "$reason" "$OUT/rss_per_peer.json"
