#!/usr/bin/env bash
# peer_sharing_capture.sh: the M7.7.5 devnet check (NET-16, LIVE-5). A keyless
# Haskell 11.2.4 relay with PeerSharing: true, warm to vibe-node for over
# 300 s (policyPeerShareActivationDelay, ouroboros-network
# Diffusion/Policies.hs:169), learns from vibe the addresses vibe shares, with
# the right octets (not byte-reversed). State-changing: it recreates
# vibe-relay. N1's last battery step; by hand:
#   infra/devnet/devnet-run --purpose "M7.7.5 peer sharing" --duration 30m \
#       -- infra/devnet/scripts/peer_sharing_capture.sh
#
# 1. By hand (no BATTERY_DIR, SKIP_SETUP unset) it builds devnet-init and
#    vibe-relay, generates the environment and starts haskell-node-1/2. In a
#    battery the network is already up and COMPOSE_FILE is the pinned set.
# 2. Resolves haskell-node-1/2's addresses on the project's default network
#    (docker inspect) and writes, into $DEVNET_LOG_DIR/ps (scripts/
#    peer_sharing_devnet.py prepare): the configuration with PeerSharing:
#    true and node3's topology with those IP literals.
# 3. Recreates vibe-relay with peer-sharing/docker-compose.peer-sharing.yml
#    appended to COMPOSE_FILE (up -d --force-recreate --no-deps; alias
#    vibe-node kept), resolves its new address, and starts haskell-psrelay,
#    whose one local root is vibe-relay and which uses no ledger peers.
#    With CONTROL=1 (the default) steps 3-4 run twice. First the control:
#    vibe's local roots with "advertise": false, so vibe must share neither
#    Haskell node (getPeerSharingResponsePeers wants DoAdvertisePeer,
#    ouroboros-network State/KnownPeers.hs:580-592), judged on vibe's own
#    answers in the relay's PeerShareResults traces (peer_sharing_devnet.py
#    check-control; files in control/). A control that does not pass is the
#    step's verdict. Then the main phase with "advertise": true. Both phases
#    add a local root vibe never connects to (haskell-node-1's address at
#    NEVER_PORT, default 3999, which refuses), advertised: Haskell shares only
#    peers it has connected to, so it must never be shared.
# 4. After WARM_S (default 420) runs infra/ledger-oracle/scripts/
#    n2n_peer_sharing_capture.py against haskell-psrelay from the probe image,
#    with the M7.7.5 --raw-request-hex rows (81000a; 8002,82000a), then the
#    octet check (peer_sharing_devnet.py check). A failed attempt is retried
#    TRIES times (default 3), RETRY_S (60) apart.
#
# Outputs in $DEVNET_LOG_DIR: summary.json (verdict pass|fail|void), marks.json
# (VIBE_RECREATE, PSRELAY_START, CAPTURE_START), n2n_peer_sharing.jsonl (the
# last attempt's capture, to freeze into tests/conformance/vectors/network/),
# n2n_peer_sharing.<k>.jsonl, vibe-relay.log, haskell-psrelay.log, ps/.
# Exit 0 pass, 1 fail, 2 void or setup error. The services stay up; the
# devnet-run teardown removes them.
set -euo pipefail
: "${PROJECT:?run through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"
cd "$(dirname "$0")/../../.."
WARM_S="${WARM_S:-420}" TRIES="${TRIES:-3}" RETRY_S="${RETRY_S:-60}"
CONTROL="${CONTROL:-1}" NEVER_PORT="${NEVER_PORT:-3999}"
OUT="$(cd "$DEVNET_LOG_DIR" && pwd)"
export PS_DIR="$OUT/ps"
mkdir -p "$PS_DIR"
SUMMARY="$OUT/summary.json" MARKS="$OUT/marks.json"
HELPER=infra/devnet/scripts/peer_sharing_devnet.py
: >"$SUMMARY"
: >"$MARKS"

on_exit() {
    local rc=$?
    if [ ! -s "$SUMMARY" ]; then
        python3 "$HELPER" void --out "$SUMMARY" --reason "driver stopped (exit $rc)" || true
        exit 2
    fi
    exit "$rc"
}
trap on_exit EXIT
void() { python3 "$HELPER" void --out "$SUMMARY" --reason "$1"; exit 2; }
mark() { python3 "$HELPER" mark --out "$MARKS" "$1"; }

if [ -z "${COMPOSE_FILE:-}" ]; then
    export COMPOSE_FILE=infra/devnet/docker-compose.yml COMPOSE_PROJECT_NAME="$PROJECT"
fi
export COMPOSE_FILE="$COMPOSE_FILE:infra/devnet/peer-sharing/docker-compose.peer-sharing.yml"
NET="${COMPOSE_PROJECT_NAME:-$PROJECT}_default"
C=(docker compose --profile vibe-relay --profile psrelay --profile probe)

if [ -z "${BATTERY_DIR:-}" ] && [ "${SKIP_SETUP:-0}" != 1 ]; then
    "${C[@]}" build devnet-init vibe-relay
    "${C[@]}" run --rm -T devnet-init
    "${C[@]}" up -d haskell-node-1 haskell-node-2
fi

envcat() { "${C[@]}" run --rm -T --no-deps --entrypoint cat probe "$1"; }
ip_of() {
    local cid
    cid="$("${C[@]}" ps -q "$1")"
    [ -n "$cid" ] || return 1
    docker inspect -f "{{with index .NetworkSettings.Networks \"$NET\"}}{{.IPAddress}}{{end}}" "$cid"
}
running() {
    local cid
    cid="$("${C[@]}" ps -aq "$1")"
    [ -n "$cid" ] && [ "$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null)" = true ] \
        && echo true || echo false
}

envcat /env/configuration.yaml >"$OUT/env-configuration.yaml" || void "cannot read /env/configuration.yaml"
envcat /env/node-data/node3/topology.json >"$OUT/env-node3-topology.json" || void "cannot read node3's topology"
MAGIC="$(envcat /env/devnet.json | python3 -c 'import json,sys; print(json.load(sys.stdin)["testnet_magic"])')" \
    || void "cannot read /env/devnet.json"
H1="$(ip_of haskell-node-1)" && [ -n "$H1" ] || void "haskell-node-1 has no address on $NET"
H2="$(ip_of haskell-node-2)" && [ -n "$H2" ] || void "haskell-node-2 has no address on $NET"
NEVER="$H1:$NEVER_PORT"  # haskell-node-1's address, a port nothing listens on: refused

# One phase: vibe-relay recreated with node3's local roots at ADVERTISE (and the
# never-connected root), a fresh haskell-psrelay warmed to it for WARM_S. Its
# files go to $OUT/$1 (ps/ for the main phase, as before).
phase_up() {
    local name=$1 advertise=$2 sfx=""
    [ "$name" = ps ] || sfx="_$name"  # the main phase keeps the marks' old names
    export PS_DIR="$OUT/$name"
    mkdir -p "$PS_DIR"
    python3 "$HELPER" prepare --config "$OUT/env-configuration.yaml" \
        --topology "$OUT/env-node3-topology.json" --ip "haskell-node-1=$H1" \
        --ip "haskell-node-2=$H2" --advertise "$advertise" --never "$NEVER" --out "$PS_DIR" \
        || void "prepare failed ($name)"
    chmod -R a+rX "$PS_DIR"
    mark "VIBE_RECREATE$sfx"
    "${C[@]}" up -d --force-recreate --no-deps vibe-relay || void "vibe-relay recreate failed ($name)"
    V="$(ip_of vibe-relay)" && [ -n "$V" ] || void "vibe-relay has no address on $NET"
    python3 "$HELPER" psrelay --vibe "$V" --out "$PS_DIR" || void "the relay's topology failed"
    chmod -R a+rX "$PS_DIR"
    mark "PSRELAY_START$sfx"
    "${C[@]}" up -d --force-recreate --no-deps haskell-psrelay || void "haskell-psrelay start failed"
    echo "haskell-psrelay warming to vibe-relay ($V, advertise $advertise) for ${WARM_S}s"
    sleep "$WARM_S"
}
logs() {
    "${C[@]}" logs --no-color --no-log-prefix vibe-relay >"$1/vibe-relay.log" 2>&1 || true
    "${C[@]}" logs --no-color --no-log-prefix haskell-psrelay >"$1/haskell-psrelay.log" 2>&1 || true
}

# The control: with advertise false vibe must share neither Haskell node
# (getPeerSharingResponsePeers wants DoAdvertisePeer). Judged on vibe's own
# answers in the relay's PeerShareResults traces. A pass goes on to the main
# phase; anything else is the step's verdict.
if [ "$CONTROL" = 1 ]; then
    phase_up control false
    k=0 rc=2
    while [ "$k" -lt "$TRIES" ]; do
        k=$((k + 1))
        [ "$(running haskell-psrelay)" = true ] || void "haskell-psrelay stopped (control)"
        logs "$OUT/control"
        rc=0
        python3 "$HELPER" check-control --expect "$H1:3001" --expect "$H2:3001" --never "$NEVER" \
            --vibe "$V:3001" --vibe-log "$OUT/control/vibe-relay.log" \
            --vibe-running "$(running vibe-relay)" --psrelay-log "$OUT/control/haskell-psrelay.log" \
            --out "$OUT/control/summary.json" || rc=$?
        [ "$rc" -eq 2 ] || break
        [ "$k" -ge "$TRIES" ] || sleep "$RETRY_S"
    done
    if [ "$rc" -ne 0 ]; then
        cp "$OUT/control/summary.json" "$SUMMARY"
        exit "$rc"
    fi
fi

phase_up ps true
mark CAPTURE_START
k=0 rc=2
while [ "$k" -lt "$TRIES" ]; do
    k=$((k + 1))
    [ "$(running haskell-psrelay)" = true ] || void "haskell-psrelay stopped"
    "${C[@]}" run --rm -T --no-deps --user "$(id -u):$(id -g)" \
        -v "$PWD/infra/ledger-oracle/scripts:/scripts:ro" -v "$OUT:/out" probe \
        /scripts/n2n_peer_sharing_capture.py --host haskell-psrelay --port 3001 --magic "$MAGIC" \
        --expect "$H1:3001" --expect "$H2:3001" \
        --raw-request-hex 81000a --raw-request-hex 8002,82000a \
        --out "/out/n2n_peer_sharing.$k.jsonl" || echo "capture $k: exit $? (judged by the check)"
    logs "$OUT"
    rc=0
    python3 "$HELPER" check --capture "$OUT/n2n_peer_sharing.$k.jsonl" --attempt "$k" \
        --expect "$H1:3001" --expect "$H2:3001" --never "$NEVER" --vibe "$V:3001" \
        --vibe-log "$OUT/vibe-relay.log" \
        --vibe-running "$(running vibe-relay)" --psrelay-log "$OUT/haskell-psrelay.log" \
        --out "$SUMMARY" || rc=$?
    [ "$rc" -ne 0 ] || break
    [ "$k" -ge "$TRIES" ] || sleep "$RETRY_S"
done
[ ! -f "$OUT/n2n_peer_sharing.$k.jsonl" ] || cp "$OUT/n2n_peer_sharing.$k.jsonl" "$OUT/n2n_peer_sharing.jsonl"
exit "$rc"
