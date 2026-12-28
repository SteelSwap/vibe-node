#!/usr/bin/env bash
# sdu_pcap.sh: the M7.7.2 part 1 (NET-2) SDU check of vibe-node's egress to a
# Haskell 11.2.4 node, as a passive battery step beside the N2N soak
# (scripts/n2n_both_ways.sh). The tcpdump sidecar is chainsync_pcap.sh's
# (image vibe-devnet-tcpdump:local, --rm, NET_RAW and NET_ADMIN only, in
# haskell-node-1's network namespace), without its haskell-node-2 stop: this
# step never starts, stops, restarts or recreates a service.
#
#   sdu_pcap.sh                 capture, then judge (the battery step)
#   sdu_pcap.sh --capture-only  capture, summary "pass" once the pcap is written
#   sdu_pcap.sh --judge         judge the pcap already in DEVNET_LOG_DIR again
#                               (or, with FROM_STEP=<step>, the pcap of that
#                               earlier battery step's folder)
#   sdu_pcap.sh --build-image   build the sidecar image if missing (a setup step)
#
# The capture holds haskell-node-1's port PEER_PORT (3001) traffic except
# SKIP_SERVICE's (haskell-node-2), for CAPTURE_S seconds (default 4800, the
# soak's DURATION 4500 plus its setup) or until the battery step UNTIL_STEP
# (e.g. the soak's name) has written its summary.json, whichever comes first.
# VIBE_SERVICE's (vibe-relay) address is read while it runs. The judge is
# tests/conformance/network_oracle/pcap_sdus.py --src-host vibe --dst-host
# haskell-node-1 --dst-port PEER_PORT: per vibe-to-haskell-node-1 connection
# whose SYN is in the capture (vibe's dials and haskell-node-1's, both to port
# 3001), no malformed SDU (zero length) and none over 12,288 bytes (fail), at
# least one SDU (else void) and, with REQUIRE_FULL_SDU=1 (default), at least
# one SDU of exactly 12,288 bytes, which only a message over the SDU size makes
# (else void; REQUIRE_FULL_SDU=0 reports the count only). Exit 0 pass, 1 fail,
# 2 void or setup error.
#
# DEVNET_LOG_DIR gets: sdu.pcap (raw, with the containers' addresses: it stays
# on the devnet host), sdu_hosts.env (the two addresses), sdus.json (the
# judge's report), summary.json and marks.json (CAPTURE_START, CAPTURE_END).
#
# JUDGE=mp4 (M7.7.6, NET-18; the default is JUDGE=sdu, the above) is the same
# capture beside N1's tx-load step (UNTIL_STEP = the load's name), judged by
# tests/conformance/network_oracle/pcap_mp4.py instead: the mini-protocol 4
# (TxSubmission2) messages of every vibe-relay/haskell-node-1 connection, per
# direction, decoded with vibe's codec; fail on a message that does not decode
# or a 44- or 84-byte one from haskell-node-1 that is not a MsgReplyTxIds with
# one or two Conway GenTxIds; void with no such reply or no 44-byte message.
# The judge runs in TESTS_IMAGE (vibe-devnet-tests:${VIBE_DEVNET_IMAGE_TAG:-local},
# --network none, as the calling user), so --judge also calls docker in this
# mode; its report is mp4.json.
#
# Whatever ends the run before a verdict (a failed image build or docker run,
# a judge crash, a signal) stops the sidecar and leaves a void summary "setup
# error: exit N before a verdict" with exit 2, as the battery interface wants.
set -euo pipefail
: "${PROJECT:?run through infra/devnet/devnet-run or scripts/battery.sh}" "${DEVNET_LOG_DIR:?}"
PROJ="${COMPOSE_PROJECT_NAME:-$PROJECT}"
CAPTURE_S="${CAPTURE_S:-4800}" UNTIL_STEP="${UNTIL_STEP:-}" PEER_PORT="${PEER_PORT:-3001}"
VIBE_SERVICE="${VIBE_SERVICE:-vibe-relay}" HS_SERVICE="${HS_SERVICE:-haskell-node-1}"
SKIP_SERVICE="${SKIP_SERVICE:-haskell-node-2}" REQUIRE_FULL_SDU="${REQUIRE_FULL_SDU:-1}"
JOIN_MID_STREAM="${JOIN_MID_STREAM:-0}"
SIDECAR="$PROJ-sdupcap" IMAGE=vibe-devnet-tcpdump:local JUDGE="${JUDGE:-sdu}"
TESTS_IMAGE="${TESTS_IMAGE:-vibe-devnet-tests:${VIBE_DEVNET_IMAGE_TAG:-local}}"
case "$JUDGE" in sdu | mp4) ;; *) echo "JUDGE must be sdu or mp4" >&2; exit 2 ;; esac
case "$PROJ" in vibe-devnet-*) ;; *) echo "PROJECT must start with vibe-devnet-" >&2; exit 2 ;; esac
mkdir -p "$DEVNET_LOG_DIR"
LOG="$(cd "$DEVNET_LOG_DIR" && pwd)"
PCAP="$LOG/sdu.pcap" HOSTS="$LOG/sdu_hosts.env" SIDECAR_UP=""
# FROM_STEP=<step> (with --judge only): judge the capture an earlier battery
# step took, e.g. M7.7.2 part 1 on the tx-load capture that the JUDGE=mp4
# step wrote, instead of a capture of this step's own.
FROM_STEP="${FROM_STEP:-}"
if [ -n "$FROM_STEP" ]; then
    if [ "${1:-}" != --judge ]; then
        python3 -c 'import json,sys; json.dump({"verdict": "void", "reason": "FROM_STEP needs --judge"}, open(sys.argv[1], "w"))' \
            "$LOG/summary.json"
        echo "FROM_STEP needs --judge" >&2
        exit 2
    fi
    from="$(compgen -G "${BATTERY_DIR:-/nonexistent}/[0-9]*-$FROM_STEP" | head -n 1 || true)"
    if [ -z "$from" ]; then echo "no battery step folder for FROM_STEP=$FROM_STEP" >&2; fi
    PCAP="${from:-/nonexistent}/sdu.pcap" HOSTS="${from:-/nonexistent}/sdu_hosts.env"
fi
cd "$(dirname "$0")/../../.."
# A summary from an earlier run of this folder (e.g. --capture-only before
# --judge) must not stand in for this run's verdict.
rm -f -- "$LOG/summary.json"

on_exit() {  # stop the sidecar; no summary yet means a setup error: void, exit 2
    local rc=$?
    trap - EXIT
    [ -z "$SIDECAR_UP" ] || docker stop -t 2 "$SIDECAR" >/dev/null 2>&1 || true
    if [ ! -s "$LOG/summary.json" ]; then
        python3 -c 'import json,sys; json.dump({"verdict": "void", "reason": sys.argv[2]}, open(sys.argv[1], "w"))' \
            "$LOG/summary.json" "setup error: exit $rc before a verdict" || true
        echo "void: setup error: exit $rc before a verdict"
        exit 2
    fi
    exit "$rc"
}
trap on_exit EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

summary() {  # verdict reason exit
    python3 -c 'import json,sys; json.dump({"verdict": sys.argv[2], "reason": sys.argv[3]}, open(sys.argv[1], "w"))' \
        "$LOG/summary.json" "$1" "$2"
    echo "$1: $2"
    exit "$3"
}
mark() {
    python3 - "$LOG/marks.json" "$1" <<'EOF'
import datetime, json, os, sys
m = json.load(open(sys.argv[1])) if os.path.exists(sys.argv[1]) else {}
m[sys.argv[2]] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
json.dump(m, open(sys.argv[1], "w"))
EOF
}
cid_of() {
    docker ps -q --filter "label=com.docker.compose.project=$PROJ" \
        --filter "label=com.docker.compose.service=$1" | head -1
}
addr_of() {  # the service's address on the project's default network, "" if it is not running
    local cid
    cid="$(cid_of "$1")"
    [ -n "$cid" ] || return 0
    docker inspect -f "{{with index .NetworkSettings.Networks \"${PROJ}_default\"}}{{.IPAddress}}{{end}}" "$cid"
}
build_image() {
    docker image inspect "$IMAGE" >/dev/null 2>&1 || docker build -q -t "$IMAGE" - <<'EOF' >/dev/null
FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends tcpdump \
 && rm -rf /var/lib/apt/lists/*
EOF
}

capture() {
    local cid hs skip vibe="" filter="tcp port $PEER_PORT" deadline
    cid="$(cid_of "$HS_SERVICE")"
    [ -n "$cid" ] || summary void "$HS_SERVICE is not running" 2
    case "$(docker inspect -f '{{.Name}}' "$cid")" in
        /vibe-devnet-*) ;;
        *) summary void "refusing to join a container outside this project" 2 ;;
    esac
    hs="$(addr_of "$HS_SERVICE")" skip="$(addr_of "$SKIP_SERVICE")"
    [ -n "$hs" ] || summary void "$HS_SERVICE has no address on the default network" 2
    [ -z "$skip" ] || filter="$filter and not host $skip"
    build_image
    SIDECAR_UP=1
    docker run -d --rm --name "$SIDECAR" --network "container:$cid" \
        --cap-add NET_RAW --cap-add NET_ADMIN -v "$LOG:/out" "$IMAGE" \
        tcpdump -Z root -i any -U -w /out/sdu.pcap "$filter" >/dev/null
    mark CAPTURE_START
    echo "capturing for up to ${CAPTURE_S}s${UNTIL_STEP:+, until step $UNTIL_STEP ends}"
    deadline=$((SECONDS + CAPTURE_S))
    while [ $SECONDS -lt "$deadline" ]; do
        [ -n "$vibe" ] || vibe="$(addr_of "$VIBE_SERVICE")"
        if [ -n "$UNTIL_STEP" ] && compgen -G "${BATTERY_DIR:-/nonexistent}/[0-9]*-$UNTIL_STEP/summary.json" >/dev/null; then
            echo "step $UNTIL_STEP ended"
            break
        fi
        [ "$(docker inspect -f '{{.State.Running}}' "$SIDECAR" 2>/dev/null)" = true ] \
            || summary void "the tcpdump sidecar exited early" 2
        sleep "${POLL_S:-10}"
    done
    # --rm: a sidecar that exited during the last sleep is already gone.
    docker stop -t 2 "$SIDECAR" >/dev/null 2>&1 || true
    SIDECAR_UP=""
    mark CAPTURE_END
    [ -n "$vibe" ] || vibe="$(addr_of "$VIBE_SERVICE")"
    [ -n "$vibe" ] || summary void "$VIBE_SERVICE never ran during the capture" 2
    printf 'VIBE_ADDR=%s\nHS_ADDR=%s\n' "$vibe" "$hs" >"$HOSTS"
}

judge() {
    local vibe hs flag=()
    [ -s "$PCAP" ] && [ -s "$HOSTS" ] || summary void "no capture (sdu.pcap, sdu_hosts.env) in the step folder" 2
    vibe="$(sed -n 's/^VIBE_ADDR=//p' "$HOSTS")" hs="$(sed -n 's/^HS_ADDR=//p' "$HOSTS")"
    [ "$JUDGE" = sdu ] || judge_mp4 "$vibe" "$hs"
    [ "$REQUIRE_FULL_SDU" = 1 ] || flag=(--no-require-full-sdu)
    [ "$JOIN_MID_STREAM" != 1 ] || flag+=(--join-mid-stream)
    # Not exec: a judge crash (no summary.json) must still reach on_exit.
    local rc=0
    python3 tests/conformance/network_oracle/pcap_sdus.py "$PCAP" --dst-port "$PEER_PORT" \
        --src-host "$vibe" --dst-host "$hs" ${flag[@]+"${flag[@]}"} --summary "$LOG/summary.json" \
        >"$LOG/sdus.json" || rc=$?
    exit "$rc"
}

judge_mp4() {  # vibe hs
    local rc=0
    docker image inspect "$TESTS_IMAGE" >/dev/null 2>&1 \
        || summary void "no $TESTS_IMAGE image for the mini-protocol 4 judge" 2
    : >"$LOG/summary.json"
    docker run --rm --network none --user "$(id -u):$(id -g)" -v "$LOG:/out" \
        --entrypoint /app/.venv/bin/python "$TESTS_IMAGE" \
        tests/conformance/network_oracle/pcap_mp4.py /out/sdu.pcap --port "$PEER_PORT" \
        --vibe-host "$1" --haskell-host "$2" --summary /out/summary.json \
        >"$LOG/mp4.json" || rc=$?
    [ -s "$LOG/summary.json" ] || summary void "the mini-protocol 4 judge wrote no summary (exit $rc)" 2
    exit "$rc"
}

case "${1:-}" in
    "") capture; judge ;;
    --capture-only)
        capture
        [ -s "$PCAP" ] || summary void "tcpdump wrote no sdu.pcap" 2
        summary pass "captured $(wc -c <"$PCAP" | tr -d ' ') bytes" 0 ;;
    --judge) judge ;;
    --build-image) build_image; summary pass "$IMAGE present" 0 ;;
    *) echo "usage: $0 [--capture-only | --judge | --build-image]" >&2; exit 2 ;;
esac
