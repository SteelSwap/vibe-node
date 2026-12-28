#!/usr/bin/env bash
# load_step.sh: the N1 tx-load battery step (M7.8.7c, pre-C2 half). Passive in
# the battery runner's sense (it starts, stops and restarts no compose service),
# so a capture step can run beside it in one group.
#
#   [[step]] run = "infra/devnet/scripts/load_step.sh"  kind = "passive"
#            needs_services = ["haskell-node-1", "vibe-relay"]
#            timeout_s = LOAD_SECONDS + DRAIN_SECONDS + 300
#
# 1. A helper container from the devnet-init image (python3 and the pinned
#    cardano-cli; no network, haskell-node-1's data volume read-only for its
#    socket, the env read-only) runs `chaindb_capture.py load` once per payer
#    key in LOAD_PAYERS (default "2 3": utxo1 is kept for the s2 cases), all
#    against haskell-node-1. Its tx-submission offers then reach vibe on the
#    haskell-node-1 link, the one the capture step records.
# 2. After LOAD_SECONDS (default 3600) the load stops; the mempool drains for up
#    to DRAIN_SECONDS (default 300), until haskell-node-1's mempool is empty.
# 3. haskell-node-1's and vibe-relay's logs, windowed to [LOAD_START,
#    DRAIN_END], go to load_step_judge.py, which writes summary.json.
#
# Marks (marks.json): LOAD_START, LOAD_END (the load stops), DRAIN_END.
# Exit: 0 pass, 1 fail, 2 void (the battery step interface).
set -euo pipefail
: "${DEVNET_LOG_DIR:?run as a battery step (battery.sh)}" "${COMPOSE_FILE:?}" "${COMPOSE_PROJECT_NAME:?}"
LOAD_SECONDS="${LOAD_SECONDS:-3600}"
DRAIN_SECONDS="${DRAIN_SECONDS:-300}"
LOAD_PAYERS="${LOAD_PAYERS:-2 3}"
INIT_IMAGE="${INIT_IMAGE:-vibe-devnet-init:11.2.4}"
HERE="$(cd "$(dirname "$0")" && pwd)"
INFRA="$(cd "$HERE/../.." && pwd)"
OUT="$DEVNET_LOG_DIR"
HELPER="$COMPOSE_PROJECT_NAME-loadstep"
log() { echo "load_step: $(date -u +%H:%M:%S) $*"; }
now() { python3 -c 'import datetime as d; print(d.datetime.now(d.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"))'; }
void() {
    python3 -c 'import json, sys; print(json.dumps({"verdict": "void", "reason": sys.argv[1]}))' "$1" \
        >"$OUT/summary.json"
    log "void: $1"
    exit 2
}
# vibe-relay sits behind the vibe-relay compose profile: name it on every call.
dc() { docker compose --profile vibe-relay "$@"; }
running() { [ -n "$(dc ps -q --status running "$1" 2>/dev/null)" ]; }
cleanup() {
    set +e
    docker exec "$HELPER" sh -c "touch /out/stop-load; chown -R $(id -u):$(id -g) /out" >/dev/null 2>&1
    docker rm -f "$HELPER" >/dev/null 2>&1
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

for s in haskell-node-1 vibe-relay; do running "$s" || void "$s is not running"; done
CID="$(dc ps -q haskell-node-1)"
vol() { docker inspect -f "{{range .Mounts}}{{if eq .Destination \"$2\"}}{{.Name}}{{end}}{{end}}" "$1"; }
DATA_VOL="$(vol "$CID" /data)" ENV_VOL="$(vol "$CID" /env)"
[ -n "$DATA_VOL" ] && [ -n "$ENV_VOL" ] || void "cannot find haskell-node-1's volumes"
docker image inspect "$INIT_IMAGE" >/dev/null 2>&1 || void "$INIT_IMAGE is not on the host"
docker rm -f "$HELPER" >/dev/null 2>&1 || true
docker run -d --name "$HELPER" --network none -e HOME=/tmp \
    -v "$DATA_VOL:/n1:ro" -v "$ENV_VOL:/env:ro" -v "$INFRA:/infra:ro" -v "$OUT:/out" \
    --entrypoint sleep "$INIT_IMAGE" infinity >/dev/null || void "the load helper did not start"
MAGIC="$(docker exec "$HELPER" python3 -c 'import json; print(json.load(open("/env/devnet.json"))["testnet_magic"])')" \
    || void "cannot read /env/devnet.json"
mempool() {
    dc exec -T haskell-node-1 cardano-cli conway query tx-mempool info \
        --socket-path /data/node.socket --testnet-magic "$MAGIC" 2>/dev/null
}

LOAD_START="$(now)"
printf '{"LOAD_START": "%s"}\n' "$LOAD_START" >"$OUT/marks.json"
for p in $LOAD_PAYERS; do
    docker exec -d "$HELPER" python3 /infra/devnet/scripts/chaindb_capture.py load \
        --node "n1p$p" --socket /n1/node.socket --payer "$p" --magic "$MAGIC" \
        --stop /out/stop-load --out /out
done
log "load on haskell-node-1 with payers $LOAD_PAYERS for ${LOAD_SECONDS}s"
vibe_up=true
end=$((SECONDS + LOAD_SECONDS))
while [ "$SECONDS" -lt "$end" ]; do
    running vibe-relay || { vibe_up=false; log "vibe-relay stopped"; break; }
    sleep 10
done
docker exec "$HELPER" touch /out/stop-load
LOAD_END="$(now)"
for _ in $(seq 60); do
    docker exec "$HELPER" pgrep -f 'chaindb_capture.py load' >/dev/null 2>&1 || break
    sleep 1
done
log "load stopped; draining for up to ${DRAIN_SECONDS}s"
end=$((SECONDS + DRAIN_SECONDS))
pool=""
while [ "$SECONDS" -lt "$end" ]; do
    pool="$(mempool || true)"
    python3 -c 'import json, sys; sys.exit(0 if json.loads(sys.argv[1]).get("numberOfTxs") == 0 else 1)' \
        "$pool" 2>/dev/null && break
    sleep 5
done
running vibe-relay || vibe_up=false
DRAIN_END="$(now)"
printf '{"LOAD_START": "%s", "LOAD_END": "%s", "DRAIN_END": "%s"}\n' \
    "$LOAD_START" "$LOAD_END" "$DRAIN_END" >"$OUT/marks.json"

W=(--since "$LOAD_START" --until "$DRAIN_END")
dc logs --no-color --no-log-prefix "${W[@]}" vibe-relay >"$OUT/vibe-relay.log" 2>&1 || true
dc logs --no-color --no-log-prefix "${W[@]}" haskell-node-1 >"$OUT/haskell-node-1.log" 2>&1 || true
ips=()
for s in haskell-node-1 haskell-node-2; do
    ips+=("$s=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' \
        "$(dc ps -q "$s")" 2>/dev/null | tr -s ' ' ',')")
done
python3 - "$OUT/load-meta.json" "$vibe_up" "$pool" "$LOAD_PAYERS" "$OUT/marks.json" "${ips[@]}" <<'PY'
import json, sys
path, up, pool, payers, marks = sys.argv[1:6]
try:
    pool = json.loads(pool)
except ValueError:
    pool = None
hosts = {}
for item in sys.argv[6:]:
    name, _, addrs = item.partition("=")
    hosts[name] = [a for a in addrs.split(",") if a]
json.dump({"marks": json.load(open(marks)), "vibe_relay_running": up == "true",
           "mempool_after_drain": pool, "payers": payers.split(), "haskell_ips": hosts},
          open(path, "w"), sort_keys=True)
PY
docker exec "$HELPER" chown -R "$(id -u):$(id -g)" /out >/dev/null 2>&1 || true
rc=0
python3 "$HERE/load_step_judge.py" "$OUT" || rc=$?
exit "$rc"
