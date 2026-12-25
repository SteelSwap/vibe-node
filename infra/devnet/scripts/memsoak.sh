#!/usr/bin/env bash
# memsoak.sh: memory soak of the devnet nodes with the m7.0.13 sampler.
# Run through infra/devnet/devnet-run (it exports PROJECT, PROFILE, DEVNET_LOG_DIR):
#
#   infra/devnet/devnet-run --purpose "memory soak" --duration 1h \
#       -- env SOAK_SECONDS=2700 infra/devnet/scripts/memsoak.sh
#
# The sampler (vibe.tools.oracle.memsampler) runs on the devnet host with the
# host's python3, outside the containers, and reads /proc and the cgroup files
# of each node's real process. It writes, under $DEVNET_LOG_DIR/$PROJECT.mem/:
#   samples.jsonl      one row per node every INTERVAL seconds (VmRSS, the
#                      Haskell-style stat RSS, cgroup, docker stats)
#   snapshot-start/    /proc + cgroup files of every process of every node
#   snapshot-end/      container, plus `ps -o rss=` around the sampler's read
#   <node>.resources.log  the Haskell nodes' own Resources traces (from stdout)
#   vibe-*.log         the last 2000 lines of the vibe-node log
#   report.json        mean/p50/p95/max per node and metric, the Haskell
#                      Resources check (within 1%), the ps check, and the tip
#                      agreement of the same run (tip_agreement)
#   tipmon/            the tip monitor's samples.jsonl and summary.json
#                      (the `tipmon` service, following every node's chain
#                      for the whole soak, m7.0.7b;
#                      with STANDIN=0 it is a declared Haskell-only control,
#                      --haskell-control)
#
# Settings (environment): SOAK_SECONDS (default 1800), INTERVAL (10),
# STANDIN=1 adds vibe-uv-standin (`uv run python -m vibe.cardano.node`, the
# LIVE-7 shape) until vibe-node joins as pool 3 (m7.2.9), RESOURCES_TRACE=1
# turns on cardano-node's Resources trace at Info (the control; it is
# silenced in the node's default trace configuration).
set -euo pipefail

: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
SOAK_SECONDS="${SOAK_SECONDS:-1800}"
INTERVAL="${INTERVAL:-10}"
STANDIN="${STANDIN:-1}"
RESOURCES_TRACE="${RESOURCES_TRACE:-1}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
OUT="$DEVNET_LOG_DIR/$PROJECT.mem"
mkdir -p "$OUT"
export PYTHONPATH="$PWD/packages/vibe-tools/src"
MS=(python3 -m vibe.tools.oracle.memsampler)
python3 -c 'import sys; assert sys.version_info >= (3, 10), sys.version'
echo "memsoak: host python $(python3 -c 'import platform; print(platform.python_version())'), cgroup fs $(stat -fc %T /sys/fs/cgroup)"

"${C[@]}" build devnet-init
"${C[@]}" run --rm -T devnet-init
if [ "$RESOURCES_TRACE" = 1 ]; then
    # Haskell's default trace configuration silences Resources
    # (cardano-node/src/Cardano/Node/Tracing/DefaultTraceConfig.hs:53-54);
    # set it to Info so the node prints its own RSS every second.
    "${C[@]}" run --rm -T --no-deps --entrypoint python3 devnet-init -c '
import json
p = "/env/configuration.yaml"
cfg = json.load(open(p))
def find(o):
    if isinstance(o, dict):
        if isinstance(o.get("TraceOptions"), dict):
            return o["TraceOptions"]
        for v in o.values():
            r = find(v)
            if r is not None:
                return r
opts = find(cfg)
assert opts is not None, "no TraceOptions in configuration.yaml"
opts["Resources"] = {"severity": "Info"}
json.dump(cfg, open(p, "w"), indent=4)
print("TraceOptions.Resources =", opts["Resources"])
'
fi

services=(haskell-node-1 haskell-node-2)
"${C[@]}" up -d --no-deps "${services[@]}"
if [ "$STANDIN" = 1 ]; then
    "${C[@]}" build vibe-uv-standin
    "${C[@]}" up -d --no-deps vibe-uv-standin
    services+=(vibe-uv-standin)
fi

# The tip monitor (m7.0.7, m7.0.7b) follows the same nodes' chains for the
# whole soak, over each node's tipmon-* network (docker-compose.yml).
tip_nodes="haskell-node-1=haskell:n2n:tipmon-haskell-node-1:3001,haskell-node-2=haskell:n2n:tipmon-haskell-node-2:3001"
[ "$STANDIN" = 1 ] && tip_nodes="$tip_nodes,vibe-uv-standin=vibe:n2n:tipmon-vibe-uv-standin:3001"
# Without the stand-in no vibe node runs: the soak is a Haskell-only control,
# and the tip monitor judges it as one (its verdict is labelled
# "run": "haskell-control"); with vibe absent a normal verdict fails closed.
tip_args="${TIPMON_ARGS:-}"
[ "$STANDIN" = 1 ] || tip_args="$tip_args --haskell-control"
TIPMON_ARGS="$tip_args" TIPMON_NODES="$tip_nodes" TIPMON_DURATION=$((SOAK_SECONDS + 90)) \
    "${C[@]}" up -d --no-deps tipmon

nodes=()
for s in "${services[@]}"; do
    kind=haskell
    case "$s" in vibe*) kind=vibe ;; esac
    nodes+=(--node "$s=$kind:$("${C[@]}" ps -q "$s")")
done

sleep 60  # let the nodes start before the first snapshot
"${MS[@]}" snapshot "${nodes[@]}" --out "$OUT/snapshot-start" || echo "memsoak: start snapshot reported an error"
"${MS[@]}" sample "${nodes[@]}" --interval "$INTERVAL" --duration "$SOAK_SECONDS" --docker-stats --out "$OUT/samples.jsonl"
"${MS[@]}" snapshot "${nodes[@]}" --out "$OUT/snapshot-end" || echo "memsoak: end snapshot reported an error"

# Keep only what the report needs: the Haskell nodes' Resources traces (a
# 48-hour run of full node logs would be gigabytes) and the end of vibe's log.
resources=()
for s in "${services[@]}"; do
    cid="$("${C[@]}" ps -aq "$s")"
    case "$s" in
        haskell*)
            docker logs "$cid" 2>&1 | grep '"ResourceStats"' >"$OUT/$s.resources.log" || true
            resources+=(--resources "$s=$OUT/$s.resources.log") ;;
        *) docker logs --tail 2000 "$cid" >"$OUT/$s.log" 2>&1 || true ;;
    esac
done
tipmon_cid="$("${C[@]}" ps -aq tipmon)"
docker wait "$tipmon_cid" >/dev/null || true
mkdir -p "$OUT/tipmon"
docker cp "$tipmon_cid:/out/." "$OUT/tipmon/" || echo "memsoak: no tip monitor output"
"${C[@]}" ps -a >"$OUT/compose-ps.txt"

tip=()
[ -f "$OUT/tipmon/summary.json" ] && tip=(--tip-summary "$OUT/tipmon/summary.json")
"${MS[@]}" report --samples "$OUT/samples.jsonl" "${resources[@]}" "${tip[@]}" \
    --snapshot "$OUT/snapshot-start" --snapshot "$OUT/snapshot-end" --out "$OUT/report.json"
