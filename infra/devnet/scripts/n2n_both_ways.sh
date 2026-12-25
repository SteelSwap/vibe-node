#!/usr/bin/env bash
# n2n_both_ways.sh: the M7.7.4b (VNODE-691) live checks of the N2N handshake on
# the bearer, on a devnet with two Haskell 11.2.4 nodes and a keyless vibe-node.
# Run through infra/devnet/devnet-run (it exports PROJECT, PROFILE and
# DEVNET_LOG_DIR), on the long slot:
#   infra/devnet/devnet-run --purpose "m7.7.4b N2N both ways" --duration 80m \
#       -- infra/devnet/scripts/n2n_both_ways.sh
#
# vibe-node runs as the keyless relay (compose profile vibe-relay: no key flag,
# no key mount, so it never forges). A runtime compose override gives it the
# network alias vibe-node, the name the Haskell nodes' topologies give pool 3
# (scripts/init_env.py), so the Haskell nodes dial it as well as it dialling
# them: both directions run vibe's N2N handshake (outbound
# run_n2n_handshake_client_on_bearer, inbound run_n2n_handshake_server).
#
# 1. Captures against haskell-node-1, before vibe starts (the devnet-tests
#    image, repo at the shipped commit):
#    - tests/conformance/network_oracle/capture_n2n_handshake.py ->
#      n2n_handshake.json (31 proposals: Haskell's replies, byte for byte);
#    - tests/conformance/network_oracle/capture_mux_teardown.py ->
#      mux_teardown.json (includes the handshake-after-handshake script);
#    - tests/conformance/network_oracle/test_mux_teardown.py, live
#      (VIBE_HASKELL_N2N, VIBE_HASKELL_MAGIC).
# 2. DURATION seconds (default 3600) with vibe-relay and both Haskell nodes
#    up. Then it enforces: vibe-relay still running; its startup line is the
#    keyless one (the forge guard of scripts/killcycle.sh); vibe dialled both
#    Haskell nodes and both dialled vibe; no handshake failure on either side
#    (vibe: "handshake outcome", "N2N handshake refused", "N2N handshake
#    failed"; Haskell: a Handshake trace naming an error or a refusal, from
#    vibe's start on, since the captures' bad proposals come first); no
#    Python traceback. Reconnects per peer are reported, not enforced.
# 3. Reported, not enforced (M7.8.1b, VNODE-668, the optional C1 check):
#    cardano-cli conway query tip on vibe-relay's N2C socket, and vibe's
#    "N2C handshake accepted" line. Whether the tip itself is right depends on
#    the local-state-query port (M7.8.12).
#
# Everything goes to $DEVNET_LOG_DIR/$PROJECT.n2n/: the two capture files,
# the logs, and summary.txt.
set -euo pipefail
: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
DURATION="${DURATION:-3600}"
OUT="$DEVNET_LOG_DIR/$PROJECT.n2n"
mkdir -p "$OUT"

# The alias override: vibe-relay answers as vibe-node on the devnet network.
OVR="$OUT/compose.relay-alias.yml"
cat >"$OVR" <<'EOF'
services:
  vibe-relay:
    networks:
      default:
        aliases: [vibe-node]
  vibe-cli:
    profiles: [vibe-cli]
    image: vibe-devnet-init:11.2.4
    restart: "no"
    volumes:
      - relay:/vibe:ro
    entrypoint: ["cardano-cli"]
EOF
C=(docker compose -f infra/devnet/docker-compose.yml -f "$OVR" -p "$PROJECT")

"${C[@]}" build devnet-init
"${C[@]}" --profile tests build devnet-tests
"${C[@]}" --profile vibe-relay build vibe-relay
"${C[@]}" run --rm -T devnet-init
MAGIC="$("${C[@]}" --profile probe run --rm --no-deps --entrypoint cat probe /env/devnet.json \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["testnet_magic"])')"
"${C[@]}" up -d haskell-node-1 haskell-node-2

echo "waiting for haskell-node-1's socket"
deadline=$((SECONDS + 600))
until "${C[@]}" exec -T haskell-node-1 cardano-cli query tip --testnet-magic "$MAGIC" \
    --socket-path /data/node.socket >/dev/null 2>&1; do
    [ $SECONDS -lt $deadline ] || { echo "haskell-node-1 never answered"; exit 1; }
    sleep 5
done
NODE_VERSION="$("${C[@]}" exec -T haskell-node-1 cardano-node --version | head -1)"
echo "haskell: $NODE_VERSION"

status=0
T=("${C[@]}" --profile tests run --rm -T --no-deps --user "$(id -u):$(id -g)" -v "$OUT:/out")
"${T[@]}" --entrypoint /app/.venv/bin/python devnet-tests \
    tests/conformance/network_oracle/capture_n2n_handshake.py \
    --target haskell-node-1:3001 --magic "$MAGIC" --node-version "$NODE_VERSION" \
    --out /out/n2n_handshake.json || status=1
"${T[@]}" --entrypoint /app/.venv/bin/python devnet-tests \
    tests/conformance/network_oracle/capture_mux_teardown.py \
    --target haskell-node-1:3001 --magic "$MAGIC" --node-version "$NODE_VERSION" \
    --out /out/mux_teardown.json || status=1
"${T[@]}" -e VIBE_HASKELL_N2N=haskell-node-1:3001 -e VIBE_HASKELL_MAGIC="$MAGIC" devnet-tests \
    tests/conformance/network_oracle/test_mux_teardown.py -p no:cacheprovider -raP \
    | tee "$OUT/test_mux_teardown.txt" || status=1

# Haskell trace lines from here on are vibe's: the captures above send
# deliberately bad proposals, which Haskell rightly refuses.
VIBE_START="$(date -u +%Y-%m-%dT%H:%M:%S)"
"${C[@]}" --profile vibe-relay up -d vibe-relay
echo "running both ways for ${DURATION}s"
deadline=$((SECONDS + DURATION))
while [ $SECONDS -lt $deadline ]; do
    sleep 60
    cid="$("${C[@]}" --profile vibe-relay ps -aq vibe-relay)"
    [ "$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null || echo false)" = true ] \
        || { echo "vibe-relay stopped early"; break; }
done

"${C[@]}" --profile vibe-cli run --rm -T --no-deps vibe-cli conway query tip \
    --testnet-magic "$MAGIC" --socket-path /vibe/node.socket >"$OUT/vibe-query-tip.txt" 2>&1 \
    && echo "query tip on vibe: exit 0" || echo "query tip on vibe: exit $? (reported only)"

cid="$("${C[@]}" --profile vibe-relay ps -aq vibe-relay)"
running="$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null || echo false)"
VLOG="$OUT/vibe-relay.log"
HLOG="$OUT/haskell-nodes.log"
"${C[@]}" --profile vibe-relay logs --no-color --no-log-prefix vibe-relay >"$VLOG" 2>&1 || true
"${C[@]}" logs --no-color haskell-node-1 haskell-node-2 >"$HLOG" 2>&1 || true
ips=()
for s in haskell-node-1 haskell-node-2; do
    ips+=("$s=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' \
        "$("${C[@]}" ps -q "$s")" 2>/dev/null | tr -s ' ' ',')")
done

python3 - "$VLOG" "$HLOG" "$running" "$VIBE_START" "${ips[@]}" <<'EOF' | tee "$OUT/summary.txt" || status=1
import re, sys
vlog = open(sys.argv[1], errors="replace").read()
hlines = open(sys.argv[2], errors="replace").read().splitlines()
running = sys.argv[3] == "true"
vibe_start = sys.argv[4]
hosts = {}
for item in sys.argv[5:]:
    name, _, addrs = item.partition("=")
    hosts[name] = [a for a in addrs.split(",") if a]
outbound = {n: len(re.findall(rf"Peer {re.escape(n)}:3001 connecting", vlog)) for n in hosts}
inbound = {
    n: sum(len(re.findall(rf"Peer \('{re.escape(a)}', \d+\) connected \(inbound\)", vlog)) for a in addrs)
    for n, addrs in hosts.items()
}
vibe_hs_fail = sum(vlog.count(x) for x in ("handshake outcome", "N2N handshake refused", "N2N handshake failed"))
def _at(line):
    m = re.search(r'"at":"([0-9T:-]{19})', line)
    return m.group(1) if m else ""
haskell_hs_fail = sum(
    1 for line in hlines
    if _at(line) >= vibe_start
    and "Handshake" in line and re.search(r"Error|Refuse|VersionMismatch|DecodeError", line)
)
# Reported only: why vibe closed a connection it had dialled.
closes = re.findall(r"Responder [^:]+:\d+: ([a-z-]+) error, closing the connection: (\w+)", vlog)
forged_start = "Node started: receive, serve, forge and chainsel threads" in vlog
keyless_start = "Node started: receive, serve and chainsel threads" in vlog
tracebacks = vlog.count("Traceback (most recent call last)")
print(f"vibe-relay running at the end: {running}")
print(f"startup line: keyless={keyless_start} forge={forged_start}")
print(f"outbound dials per Haskell node (1 = no reconnect): {outbound}")
print(f"inbound connections per Haskell node: {inbound}")
print(f"handshake failures: vibe={vibe_hs_fail} haskell={haskell_hs_fail} (Haskell counted from {vibe_start})")
print(f"responder closes (reported only): {closes}")
print(f"tracebacks: {tracebacks}")
n2c = re.findall(r"N2C handshake accepted[^\n]*", vlog)
print(f"N2C handshake accepted lines (reported only): {len(n2c)} {n2c[:1]}")
ok = (
    running and keyless_start and not forged_start
    and all(v >= 1 for v in outbound.values()) and all(v >= 1 for v in inbound.values())
    and vibe_hs_fail == 0 and haskell_hs_fail == 0 and tracebacks == 0
)
print("n2n both-ways check:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
EOF
exit "$status"
