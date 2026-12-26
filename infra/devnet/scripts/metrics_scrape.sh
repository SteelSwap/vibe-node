#!/usr/bin/env bash
# metrics_scrape.sh: the M7.2.11b devnet check of the PrometheusSimple endpoint.
# Run through infra/devnet/devnet-run, e.g.
#   infra/devnet/devnet-run --purpose "M7.2.11b metrics scrape" --duration 20m \
#       -- infra/devnet/scripts/metrics_scrape.sh
#
# It adds the official configuration's backend, "PrometheusSimple suffix
# 127.0.0.1 12798" (and EKGBackend if absent), to the root namespace of the
# devnet configuration that every node reads. Both nodes then serve their
# metrics inside their own containers: haskell-node-1 (cardano-node 11.2.4) and
# vibe-node (pool 3). For each node it takes SAMPLES rounds, PERIOD seconds
# apart. Each round reads the node process's RSS from /proc/<pid>/stat (the
# field the resource tracer reads, in pages, times the page size) and its
# VmRSS, scrapes /metrics, then reads both again. The Mem.resident value must
# fall within the RSS seen around it, give or take what one resource period
# (TraceOptionResourceFrequency, 1000 ms) of growth can explain. It also checks
# that both nodes name the metric with the same `# TYPE` line.
#
# Output, under $DEVNET_LOG_DIR/$PROJECT.metrics/ (numbers and metric lines
# only, no addresses):
#   <node>.jsonl  one row per round: rss bytes before and after (stat and
#                 VmRSS) and the scraped Mem.resident
#   <node>.mem.txt  the exposition lines that name Mem_resident, last round
#   summary.txt   the verdict
set -euo pipefail
: "${PROJECT:?run through infra/devnet/devnet-run}"
SAMPLES="${SAMPLES:-40}"
PERIOD="${PERIOD:-3}"
WARMUP="${WARMUP:-120}"
PORT=12798
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
OUT="$DEVNET_LOG_DIR/$PROJECT.metrics"
mkdir -p "$OUT"

"${C[@]}" build devnet-init
"${C[@]}" --profile vibe build vibe-node
"${C[@]}" run --rm -T devnet-init
"${C[@]}" run --rm -T --no-deps --entrypoint python3 devnet-init -c '
import json
p = "/env/configuration.yaml"
cfg = json.load(open(p))
def find(o):
    if isinstance(o, dict):
        if isinstance(o.get("TraceOptions"), dict):
            return o
        for v in o.values():
            r = find(v)
            if r is not None:
                return r
tracing = find(cfg)
assert tracing is not None, "no TraceOptions in configuration.yaml"
root = tracing["TraceOptions"].setdefault("", {"severity": "Notice"})
backends = [b for b in root.get("backends", []) if not b.startswith("PrometheusSimple")]
if "EKGBackend" not in backends:
    backends.insert(0, "EKGBackend")
root["backends"] = backends + ["PrometheusSimple suffix 127.0.0.1 '"$PORT"'"]
json.dump(cfg, open(p, "w"), indent=4)
print("root backends:", root["backends"])
print("prefix:", tracing.get("TraceOptionMetricsPrefix"), "resource frequency:", tracing.get("TraceOptionResourceFrequency"))
'
"${C[@]}" up -d --no-deps haskell-node-1 haskell-node-2
"${C[@]}" --profile vibe up -d --no-deps vibe-node
echo "warming up ${WARMUP}s"
sleep "$WARMUP"

# One round inside the haskell-node-1 container (bash only: /dev/tcp, /proc).
HS_ROUND='
pid=""
for p in /proc/[0-9]*; do
    [ "$(cat "$p/comm" 2>/dev/null)" = cardano-node ] && { pid=${p#/proc/}; break; }
done
[ -n "$pid" ] || { echo "{\"error\": \"no cardano-node process\"}"; exit 0; }
pg=$(getconf PAGESIZE 2>/dev/null || echo 4096)
rss() { read -r -a f < "/proc/$pid/stat"; s=${f[23]}; v=$(awk "/^VmRSS:/{print \$2}" "/proc/$pid/status"); echo "$((s * pg)) $((v * 1024))"; }
read -r s0 v0 <<<"$(rss)"
exec 3<>/dev/tcp/127.0.0.1/'"$PORT"' || { echo "{\"error\": \"no listener\"}"; exit 0; }
printf "GET /metrics HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n" >&3
body=$(timeout 3 cat <&3 || true)
read -r s1 v1 <<<"$(rss)"
m=$(printf "%s\n" "$body" | tr -d "\r" | awk "/^[a-zA-Z_:]*Mem_resident[a-zA-Z_]* /{print \$2; exit}")
printf "%s\n" "$body" | tr -d "\r" | grep "Mem_resident" > /tmp/mem.txt || true
echo "{\"stat0\": $s0, \"vm0\": $v0, \"mem\": ${m:-null}, \"stat1\": $s1, \"vm1\": $v1}"
'
# The same round inside the vibe-node container (python: the node is a python process).
VIBE_ROUND='
import json, os, socket
pid = None
for d in os.listdir("/proc"):
    if d.isdigit():
        try:
            cmd = open(f"/proc/{d}/cmdline", "rb").read().split(b"\0")
        except OSError:
            continue
        if b"vibe.cardano.node" in cmd and os.path.basename(cmd[0]).startswith(b"python"):
            pid = d
            break
if pid is None:
    print(json.dumps({"error": "no vibe-node python process"}))
    raise SystemExit(0)
pg = os.sysconf("SC_PAGE_SIZE")
def rss():
    s = int(open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[21]) * pg
    v = next(int(l.split()[1]) for l in open(f"/proc/{pid}/status") if l.startswith("VmRSS:")) * 1024
    return s, v
s0, v0 = rss()
try:
    sk = socket.create_connection(("127.0.0.1", PORT), timeout=5)
except OSError:
    print(json.dumps({"error": "no listener"}))
    raise SystemExit(0)
sk.sendall(b"GET /metrics HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
buf = b""
try:
    while chunk := sk.recv(65536):
        buf += chunk
except TimeoutError:
    pass
s1, v1 = rss()
lines = [l for l in buf.decode(errors="replace").replace("\r", "").split("\n") if "Mem_resident" in l]
open("/tmp/mem.txt", "w").write("\n".join(lines) + "\n")
mem = next((int(l.split()[1]) for l in lines if not l.startswith("#")), None)
print(json.dumps({"stat0": s0, "vm0": v0, "mem": mem, "stat1": s1, "vm1": v1}))
'
VIBE_ROUND="${VIBE_ROUND//PORT/$PORT}"

: >"$OUT/haskell-node-1.jsonl"
: >"$OUT/vibe-node.jsonl"
for _ in $(seq "$SAMPLES"); do
    "${C[@]}" exec -T haskell-node-1 bash -c "$HS_ROUND" >>"$OUT/haskell-node-1.jsonl" || echo '{"error": "exec failed"}' >>"$OUT/haskell-node-1.jsonl"
    "${C[@]}" --profile vibe exec -T vibe-node python3 -c "$VIBE_ROUND" >>"$OUT/vibe-node.jsonl" || echo '{"error": "exec failed"}' >>"$OUT/vibe-node.jsonl"
    sleep "$PERIOD"
done
"${C[@]}" exec -T haskell-node-1 cat /tmp/mem.txt >"$OUT/haskell-node-1.mem.txt" || true
"${C[@]}" --profile vibe exec -T vibe-node cat /tmp/mem.txt >"$OUT/vibe-node.mem.txt" || true

python3 - "$OUT" <<'EOF' | tee "$OUT/summary.txt"
import json, sys
from pathlib import Path
out = Path(sys.argv[1])
ok = True
types = {}
for node in ("haskell-node-1", "vibe-node"):
    rows = [json.loads(l) for l in (out / f"{node}.jsonl").read_text().splitlines() if l.strip()]
    errs = [r for r in rows if "error" in r or r.get("mem") is None]
    good = [r for r in rows if r not in errs]
    # The metric is set once per resource period, so it can trail the
    # bracket by up to one period of growth: allow the largest change seen
    # between consecutive rounds' brackets.
    lo = [min(r["stat0"], r["stat1"]) for r in good]
    hi = [max(r["stat0"], r["stat1"]) for r in good]
    step = max((abs(b - a) for a, b in zip(hi, hi[1:])), default=0)
    inside = [l - step <= r["mem"] <= h + step for r, l, h in zip(good, lo, hi)]
    rel = [abs(r["mem"] - (r["stat0"] + r["stat1"]) / 2) / r["mem"] for r in good if r["mem"]]
    vm_vs_stat = [abs(r["vm0"] - r["stat0"]) for r in good]
    lines = (out / f"{node}.mem.txt").read_text().splitlines()
    types[node] = [l for l in lines if l.startswith("# TYPE")]
    node_ok = bool(good) and not errs and all(inside)
    ok &= node_ok
    print(
        f"{node}: rounds={len(rows)} errors={len(errs)} inside_bracket={sum(inside)}/{len(good)}"
        f" max_rel_diff={max(rel, default=0):.5f} max_step_bytes={step}"
        f" max_vmrss_minus_stat_bytes={max(vm_vs_stat, default=0)} type={types[node]}"
    )
same = types.get("haskell-node-1") == types.get("vibe-node") and bool(types.get("vibe-node"))
print("same # TYPE line:", same)
ok &= same
print("metrics scrape check:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
EOF
