#!/usr/bin/env bash
# tipmon-capture.sh: record the chain-sync follower's node-to-node exchanges
# with the devnet's nodes, then smoke the monitor on them (m7.0.7b, VNODE-643).
# Run through infra/devnet/devnet-run (it exports PROJECT, PROFILE,
# DEVNET_LOG_DIR); one short hold:
#
#   infra/devnet/devnet-run --purpose "m7.0.7b capture" --duration 15m \
#       -- infra/devnet/scripts/tipmon-capture.sh
#
# It brings up the two Haskell nodes and vibe-uv-standin (vibe-node as a
# keyless relay), waits WARMUP_SECONDS (60), then:
#
#   capture  `tipmon follow --record` follows every node for CAPTURE_SECONDS
#            (120) and writes each node's SDU transcript (handshake,
#            chain-sync, keep-alive; both directions, no addresses);
#   check    cardano-cli query tip on haskell-node-1, for comparison with the
#            followed head;
#   smoke    the tipmon service (`tipmon run`, the ancestry rule) for
#            SMOKE_SECONDS (180).
#
# Results, in $DEVNET_LOG_DIR/$PROJECT.tipmon-capture/: transcripts/<node>.jsonl,
# follow.jsonl (the follower states, one line a second), query-tip.json, and
# smoke/ (samples.jsonl, summary.json, tipmon.log).
set -euo pipefail

: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
WARMUP_SECONDS="${WARMUP_SECONDS:-60}"
CAPTURE_SECONDS="${CAPTURE_SECONDS:-120}"
SMOKE_SECONDS="${SMOKE_SECONDS:-180}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" --profile standin --profile monitor)
OUT="$DEVNET_LOG_DIR/$PROJECT.tipmon-capture"
mkdir -p "$OUT/smoke"

"${C[@]}" build devnet-init
"${C[@]}" run --rm -T devnet-init
"${C[@]}" up -d --no-deps haskell-node-1 haskell-node-2
"${C[@]}" build vibe-uv-standin
"${C[@]}" up -d --no-deps vibe-uv-standin
echo "tipmon-capture: warm-up ${WARMUP_SECONDS} s"
sleep "$WARMUP_SECONDS"

cap="$PROJECT-capture"
echo "tipmon-capture: following every node for ${CAPTURE_SECONDS} s"
"${C[@]}" run -T --no-deps --name "$cap" --entrypoint python3 tipmon \
    -m vibe.tools.oracle.tipmon follow --duration "$CAPTURE_SECONDS" --record /out/transcripts \
    >"$OUT/follow.jsonl" 2>"$OUT/follow.stderr" || echo "tipmon-capture: follow exited $?"
"${C[@]}" run --rm -T --no-deps --entrypoint cardano-cli tipmon \
    query tip --socket-path /sockets/haskell-node-1/node.socket --testnet-magic "${DEVNET_MAGIC:-42}" \
    >"$OUT/query-tip.json" 2>"$OUT/query-tip.stderr" || true
docker cp "$cap:/out/transcripts" "$OUT/" || echo "tipmon-capture: no transcripts"
docker rm -f "$cap" >/dev/null 2>&1 || true

echo "tipmon-capture: monitor smoke for ${SMOKE_SECONDS} s"
TIPMON_DURATION="$SMOKE_SECONDS" "${C[@]}" up -d --no-deps tipmon
tipmon_cid="$("${C[@]}" ps -aq tipmon)"
docker wait "$tipmon_cid" >/dev/null || true
docker cp "$tipmon_cid:/out/." "$OUT/smoke/" || true
docker logs "$tipmon_cid" >"$OUT/smoke/tipmon.log" 2>&1 || true
docker logs --tail 400 "$("${C[@]}" ps -aq vibe-uv-standin)" >"$OUT/vibe-uv-standin.log" 2>&1 || true

python3 - "$OUT" <<'EOF' || true
import json, sys
from pathlib import Path
out = Path(sys.argv[1])
end = [json.loads(x) for x in (out / "follow.jsonl").read_text().splitlines() if '"follow": "end"' in x]
print("tipmon-capture: followers", json.dumps(end[-1] if end else None)[:2000])
s = json.loads((out / "smoke" / "summary.json").read_text())
print("tipmon-capture: smoke verdict", json.dumps(s["verdict"]))
for c, t in s["classes"].items():
    print(f"  {c}: {t['agreed']}/{t['rounds']} agreed, failures {t['failures']}")
for p, t in s["pairs"].items():
    print(f"  {p}: {t['agreed']}/{t['rounds']} agreed, match {t['match']}")
for n, d in s["nodes"].items():
    print(f"  {n}: {d['ok']}/{d['samples']} ok, failures {d['failures']}, last {d['last_tip']}, moves {d.get('head_moves')}")
EOF
echo "tipmon-capture: results in $OUT"
