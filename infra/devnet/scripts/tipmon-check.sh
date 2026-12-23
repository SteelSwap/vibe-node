#!/usr/bin/env bash
# tipmon-check.sh: the tip monitor (m7.0.7, vibe.tools.oracle.tipmon) on the
# devnet, through a sequence of phases. Run through infra/devnet/devnet-run (it
# exports PROJECT, PROFILE, DEVNET_LOG_DIR):
#
#   infra/devnet/devnet-run --purpose "tipmon control, stop vibe, freeze" --duration 2h20m \
#       -- infra/devnet/scripts/tipmon-check.sh control stop-vibe freeze
#   infra/devnet/devnet-run --purpose "tipmon partition" --duration 20m \
#       -- env PARTITION_SECONDS=25 infra/devnet/scripts/tipmon-check.sh partition
#
# Both in one hold, each on a fresh devnet: TIPMON_SUFFIX=<s> runs on the
# compose project $PROJECT-<s> and takes it down (volumes too) at the end, so
# a second invocation starts from a new genesis:
#
#   infra/devnet/devnet-run --purpose "tipmon partition, then control, stop vibe, freeze" \
#       --duration 2h40m -- sh -c 'TIPMON_SUFFIX=p infra/devnet/scripts/tipmon-check.sh partition; \
#           infra/devnet/scripts/tipmon-check.sh control stop-vibe freeze'
#
# It brings up the two Haskell nodes and vibe-uv-standin (vibe-node as a
# keyless relay), starts the `tipmon` service, waits WARMUP_SECONDS, then runs
# the phases in the order given while the one monitor samples throughout:
#
#   control     CONTROL_SECONDS (default 7200) of normal running
#   partition   haskell-node-2 leaves the compose network for PARTITION_SECONDS
#               (180), then RECOVER_SECONDS (300) after it rejoins. An
#               approximation of the m7.0.12 netem partition
#   stop-vibe   docker stop of vibe-uv-standin, then AFTER_SECONDS (300)
#   freeze      docker pause of both Haskell nodes (no block can be forged),
#               for the genesis' ChainWatchdog stall timeout plus
#               FREEZE_MARGIN_SECONDS (120); then unpause. A chain frozen for
#               longer than the forecast horizon never forges again
#               (ChainWatchdog.hs:4-9), so freeze must be the last phase
#
# Results, in $DEVNET_LOG_DIR/$PROJECT.tipmon/: samples.jsonl and summary.json
# (the whole run), events.json (phase boundaries, epoch seconds),
# horizon.json, and phase-<name>.summary.json (`tipmon replay` over each phase).
# While the run lasts, samples.jsonl and summary.json are copied out of the
# monitor every SNAPSHOT_SECONDS (60) and events.tsv gets each phase boundary
# as it happens, so a run cut short (a lost SSH session ends it through
# devnet-run's teardown) still leaves its data up to the last copy.
set -euo pipefail

: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
WARMUP_SECONDS="${WARMUP_SECONDS:-120}"
CONTROL_SECONDS="${CONTROL_SECONDS:-7200}"
PARTITION_SECONDS="${PARTITION_SECONDS:-180}"
RECOVER_SECONDS="${RECOVER_SECONDS:-300}"
AFTER_SECONDS="${AFTER_SECONDS:-300}"
FREEZE_MARGIN_SECONDS="${FREEZE_MARGIN_SECONDS:-120}"
SNAPSHOT_SECONDS="${SNAPSHOT_SECONDS:-60}"
PROJECT="${PROJECT}${TIPMON_SUFFIX:+-$TIPMON_SUFFIX}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
OUT="$DEVNET_LOG_DIR/$PROJECT.tipmon"
mkdir -p "$OUT"
snapshot_pid=""
cleanup() {
    [ -z "$snapshot_pid" ] || kill "$snapshot_pid" 2>/dev/null || true
    if [ -n "${TIPMON_SUFFIX:-}" ]; then
        # A sub-project: devnet-run's teardown saves and removes only its own
        # $PROJECT, so this one keeps its node logs and goes down here, on
        # success and failure alike.
        "${C[@]}" --profile standin --profile monitor logs --no-color --timestamps >"$OUT/compose.log" 2>&1 || true
        "${C[@]}" --profile standin --profile monitor down -v --remove-orphans >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT
export PYTHONPATH="$PWD/packages/vibe-tools/src"
TM=(python3 -m vibe.tools.oracle.tipmon)
python3 -c 'import sys; assert sys.version_info >= (3, 10), sys.version'

[ $# -gt 0 ] || set -- control
for p in "$@"; do
    case "$p" in control|partition|stop-vibe|freeze) ;; *) echo "tipmon-check: unknown phase $p" >&2; exit 2 ;; esac
done

"${C[@]}" build devnet-init
"${C[@]}" run --rm -T devnet-init
"${C[@]}" up -d --no-deps haskell-node-1 haskell-node-2
"${C[@]}" build vibe-uv-standin
"${C[@]}" up -d --no-deps vibe-uv-standin

"${C[@]}" run --rm -T --no-deps --entrypoint python3 tipmon \
    -m vibe.tools.oracle.tipmon horizon --genesis /env/shelley-genesis.json >"$OUT/horizon.json"
stall="$(python3 -c 'import json,sys; print(int(json.load(open(sys.argv[1]))["stall_timeout_s"]) + 1)' "$OUT/horizon.json")"
echo "tipmon-check: horizon $(tr -d ' \n' <"$OUT/horizon.json")"

total="$WARMUP_SECONDS"
for p in "$@"; do
    case "$p" in
        control) total=$((total + CONTROL_SECONDS)) ;;
        partition) total=$((total + PARTITION_SECONDS + RECOVER_SECONDS)) ;;
        stop-vibe) total=$((total + AFTER_SECONDS)) ;;
        freeze) total=$((total + stall + FREEZE_MARGIN_SECONDS)) ;;
    esac
done
# A little slack so the monitor outlasts the last phase.
TIPMON_DURATION=$((total + 30)) "${C[@]}" up -d --no-deps tipmon
tipmon_cid="$("${C[@]}" ps -aq tipmon)"
NODES="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$tipmon_cid" | sed -n 's/^TIPMON_NODES=//p')"
export TIPMON_NODES="$NODES"

now() { date -u +%s.%N; }
: >"$OUT/events.tsv"
event() { printf '%s\t%s\n' "$1" "$(now)" >>"$OUT/events.tsv"; echo "tipmon-check: $1 at $(date -u +%H:%M:%S)"; }
snapshot() { docker cp "$tipmon_cid:/out/." "$OUT/" >/dev/null 2>&1 || true; }
(while sleep "$SNAPSHOT_SECONDS"; do snapshot; done) &
snapshot_pid=$!
cid() { "${C[@]}" ps -aq "$1"; }
net="${PROJECT}_default"

event start
sleep "$WARMUP_SECONDS"
for p in "$@"; do
    event "$p.start"
    case "$p" in
        control)
            sleep "$CONTROL_SECONDS" ;;
        partition)
            docker network disconnect "$net" "$(cid haskell-node-2)"
            event partition.disconnected
            sleep "$PARTITION_SECONDS"
            docker network connect --alias haskell-node-2 "$net" "$(cid haskell-node-2)"
            event partition.reconnected
            sleep "$RECOVER_SECONDS" ;;
        stop-vibe)
            docker stop "$(cid vibe-uv-standin)" >/dev/null
            event stop-vibe.stopped
            sleep "$AFTER_SECONDS" ;;
        freeze)
            docker pause "$(cid haskell-node-1)" "$(cid haskell-node-2)" >/dev/null
            event freeze.paused
            sleep "$((stall + FREEZE_MARGIN_SECONDS))"
            docker unpause "$(cid haskell-node-1)" "$(cid haskell-node-2)" >/dev/null
            event freeze.unpaused ;;
    esac
    event "$p.end"
done

docker wait "$tipmon_cid" >/dev/null || true
kill "$snapshot_pid" 2>/dev/null || true
wait "$snapshot_pid" 2>/dev/null || true
snapshot_pid=""
docker cp "$tipmon_cid:/out/." "$OUT/"
docker cp "$tipmon_cid:/env/shelley-genesis.json" "$OUT/shelley-genesis.json"
docker logs "$tipmon_cid" >"$OUT/tipmon.log" 2>&1 || true
docker logs --tail 3000 "$(cid vibe-uv-standin)" >"$OUT/vibe-uv-standin.log" 2>&1 || true
"${C[@]}" ps -a >"$OUT/compose-ps.txt"

python3 - "$OUT/events.tsv" "$OUT/events.json" <<'EOF'
import json, sys
rows = (line.split("\t") for line in open(sys.argv[1]).read().splitlines() if line)
json.dump({k: float(v) for k, v in rows}, open(sys.argv[2], "w"), indent=2)
EOF

for p in "$@"; do
    read -r since until < <(python3 -c 'import json,sys; e=json.load(open(sys.argv[1])); print(e[sys.argv[2]+".start"], e[sys.argv[2]+".end"])' "$OUT/events.json" "$p")
    "${TM[@]}" replay --samples "$OUT/samples.jsonl" --genesis "$OUT/shelley-genesis.json" \
        --since "$since" --until "$until" --out "$OUT/phase-$p.summary.json" >/dev/null || true
    python3 - "$OUT/phase-$p.summary.json" "$p" <<'EOF' || echo "tipmon-check: phase $p: no summary"
import json, sys
s = json.load(open(sys.argv[1]))
c = s["classes"]
print(f"tipmon-check: phase {sys.argv[2]}: verdict {json.dumps(s['verdict'])}")
for k, t in c.items():
    print(f"  {k}: {t['agreed']}/{t['rounds']} agreed, max slot distance {t['max_slot_distance']}, failures {t['failures']}")
print(f"  watchdog trips: {[(t['node'], t['elapsed_s']) for t in s['watchdog']['trips']]}")
EOF
done
echo "tipmon-check: results in $OUT"
