#!/usr/bin/env bash
# n2n_both_ways.sh: the M7.7.4b (VNODE-691) live checks of the N2N handshake on
# the bearer, on a devnet with two Haskell 11.2.4 nodes and a keyless vibe-node,
# and since M7.7.4e the soak judge of M7.7.4c, the M7.7.5 keep-alive half and
# M7.7.7d. Run through infra/devnet/devnet-run (it exports PROJECT and
# DEVNET_LOG_DIR), on the long slot:
#   infra/devnet/devnet-run --purpose "m7.7.4b N2N both ways" --duration 95m \
#       -- infra/devnet/scripts/n2n_both_ways.sh
# or as battery steps (battery.sh exports COMPOSE_FILE, BATTERY_DIR and a
# per-step DEVNET_LOG_DIR; the pinned compose set must hold
# infra/devnet/docker-compose.relay-alias.yml after docker-compose.yml):
#   PRECAPTURE_ONLY=1   the pre-captures alone (N1 step 1);
#   SKIP_PRECAPTURE=1   the soak alone (N1 step 2).
# SKIP_SETUP=1: no build, no devnet-init, no Haskell start (the runner owns
# them). It is the default in a battery (BATTERY_DIR set), where SKIP_SETUP=0
# is void, because setup would run `up` on the running Haskell nodes; by hand
# the default stays 0. SKIP_PRECAPTURE=1: no pre-captures. vibe-relay is always started by
# this script (up --no-deps), after the SOAK_START mark; a vibe-relay already
# running makes the run void. POLL_S (default 60) is the liveness poll.
#
# vibe-node runs as the keyless relay (compose profile vibe-relay: no key flag,
# no key mount, so it never forges). The override docker-compose.relay-alias.yml
# gives it the network alias vibe-node, the name the Haskell nodes' topologies
# give pool 3 (scripts/init_env.py), so the Haskell nodes dial it as well as it
# dialling them: both directions run vibe's N2N handshake (outbound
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
# 2. SOAK_START, then DURATION seconds (default 4500, past the 3373 s
#    chain-sync idle limit) with vibe-relay and both Haskell nodes up, then
#    SOAK_END. Both logs are taken over [SOAK_START, SOAK_END] only. Enforced:
#    vibe-relay still running; its startup line is the keyless one (the forge
#    guard of scripts/killcycle.sh); vibe dialled each Haskell node exactly
#    once (a second "Peer haskell-node-N:3001 connecting" is a redial) and
#    both dialled vibe; no handshake failure on either side (vibe outbound:
#    "handshake outcome", peer_manager's refusal; vibe inbound: "N2N inbound
#    <peer>: handshake failed", inbound_server's; Haskell: a Handshake trace
#    naming an error or a refusal); no Python traceback;
#    M7.7.4c: no time-limit failure in StIdle in vibe's log; M7.7.5: none in
#    keep-alive's StClient and no DecoderFailure in either log; the follower
#    checks: at least one ChainSync.Server.RollBack per inbound connection,
#    no ChainFollower.FollowerNoLongerInMem, ImmutableTipNotOnMemChain or
#    MsgNoBlocks; M7.7.7d: no RolledBackPastIntersection, InvalidRollForward
#    or StMustReply time-out in the Haskell logs. A time-limit failure is a
#    line naming ExceededTimeLimit or ProtocolLimitFailure (Haskell's JSON);
#    states match vibe's St* and Haskell's Sing* tokens.
# 3. Reported, not enforced (M7.8.1b, VNODE-668, the optional C1 check):
#    cardano-cli conway query tip on vibe-relay's N2C socket, inside the
#    window, and vibe's "N2C handshake accepted" line.
#
# Output: $DEVNET_LOG_DIR/$PROJECT.n2n/ by hand, $DEVNET_LOG_DIR itself in a
# battery: the capture files, the windowed logs, summary.txt, marks.json
# (SOAK_START, SOAK_END) and summary.json ({"verdict", "reason", the marks and
# the counts}). Exit 0 pass, 1 fail, 2 void or setup error.
set -euo pipefail
: "${PROJECT:?run through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"
DURATION="${DURATION:-4500}"
SKIP_SETUP="${SKIP_SETUP:-$([ -n "${BATTERY_DIR:-}" ] && echo 1 || echo 0)}" SKIP_PRECAPTURE="${SKIP_PRECAPTURE:-0}" PRECAPTURE_ONLY="${PRECAPTURE_ONLY:-0}"
if [ -n "${BATTERY_DIR:-}" ]; then
    OUT="$DEVNET_LOG_DIR"
    C=(docker compose) # COMPOSE_FILE and COMPOSE_PROJECT_NAME come from the runner
else
    OUT="$DEVNET_LOG_DIR/$PROJECT.n2n"
    C=(docker compose -f infra/devnet/docker-compose.yml -f infra/devnet/docker-compose.relay-alias.yml -p "$PROJECT")
fi
mkdir -p "$OUT"
rm -f "$OUT/summary.json" "$OUT/marks.json"
now() { python3 -c 'import datetime as d; print(d.datetime.now(d.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"))'; }
json_out() { # file key=value...
    python3 -c 'import json, sys; json.dump(dict(a.split("=", 1) for a in sys.argv[2:]), open(sys.argv[1], "w"))' "$@"
}
summary() { json_out "$OUT/summary.json" verdict="$1" reason="$2" SOAK_START="${SOAK_START:-}" SOAK_END="${SOAK_END:-}"; }
void() { echo "void: $1"; summary void "$1"; exit 2; }
on_exit() {
    local rc=$?
    [ -s "$OUT/summary.json" ] || { summary void "setup error: exit $rc before a verdict"; exit 2; }
}
trap on_exit EXIT
[ -z "${BATTERY_DIR:-}" ] || [ "$SKIP_SETUP" = 1 ] \
    || void "SKIP_SETUP=$SKIP_SETUP in a battery: the runner owns the build, devnet-init and the Haskell nodes"
[ "$PRECAPTURE_ONLY$SKIP_PRECAPTURE" != 11 ] || void "PRECAPTURE_ONLY=1 with SKIP_PRECAPTURE=1 runs nothing"

if [ "$SKIP_SETUP" != 1 ]; then
    "${C[@]}" build devnet-init
    "${C[@]}" --profile tests build devnet-tests
    "${C[@]}" --profile vibe-relay build vibe-relay
    "${C[@]}" run --rm -T devnet-init
fi
MAGIC="$("${C[@]}" --profile probe run --rm --no-deps --entrypoint cat probe /env/devnet.json \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["testnet_magic"])')"
[ "$SKIP_SETUP" = 1 ] || "${C[@]}" up -d haskell-node-1 haskell-node-2

echo "waiting for haskell-node-1's socket"
deadline=$((SECONDS + 600))
until "${C[@]}" exec -T haskell-node-1 cardano-cli query tip --testnet-magic "$MAGIC" \
    --socket-path /data/node.socket >/dev/null 2>&1; do
    [ $SECONDS -lt $deadline ] || void "haskell-node-1 never answered"
    sleep 5
done
NODE_VERSION="$("${C[@]}" exec -T haskell-node-1 cardano-node --version | head -1)"
echo "haskell: $NODE_VERSION"

status=0
if [ "$SKIP_PRECAPTURE" != 1 ]; then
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
fi
if [ "$PRECAPTURE_ONLY" = 1 ]; then
    if [ "$status" = 0 ]; then summary pass "pre-captures written"; else summary fail "a pre-capture failed"; fi
    exit "$status"
fi

"${C[@]}" --profile vibe-relay --profile vibe-cli config --format json | python3 -c '
import json, sys
s = json.load(sys.stdin)["services"]
nets = s.get("vibe-relay", {}).get("networks") or {}
sys.exit(0 if "vibe-node" in ((nets.get("default") or {}).get("aliases") or []) and "vibe-cli" in s else 1)
' || void "the compose files lack infra/devnet/docker-compose.relay-alias.yml"
[ -z "$("${C[@]}" --profile vibe-relay ps -q vibe-relay)" ] || void "vibe-relay already running: the soak must start it"

# The window: the captures above send deliberately bad proposals, which
# Haskell rightly refuses, so both logs are judged from SOAK_START on.
SOAK_START="$(now)"
json_out "$OUT/marks.json" SOAK_START="$SOAK_START"
"${C[@]}" --profile vibe-relay up -d --no-deps vibe-relay
echo "running both ways for ${DURATION}s from $SOAK_START"
deadline=$((SECONDS + DURATION))
while [ $SECONDS -lt $deadline ]; do
    sleep "${POLL_S:-60}"
    cid="$("${C[@]}" --profile vibe-relay ps -aq vibe-relay)"
    [ "$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null || echo false)" = true ] \
        || { echo "vibe-relay stopped early"; break; }
done

"${C[@]}" --profile vibe-cli run --rm -T --no-deps vibe-cli conway query tip \
    --testnet-magic "$MAGIC" --socket-path /vibe/node.socket >"$OUT/vibe-query-tip.txt" 2>&1 \
    && echo "query tip on vibe: exit 0" || echo "query tip on vibe: exit $? (reported only)"
SOAK_END="$(now)"
json_out "$OUT/marks.json" SOAK_START="$SOAK_START" SOAK_END="$SOAK_END"

cid="$("${C[@]}" --profile vibe-relay ps -aq vibe-relay)"
running="$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null || echo false)"
VLOG="$OUT/vibe-relay.log"
HLOG="$OUT/haskell-nodes.log"
W=(--since "$SOAK_START" --until "$SOAK_END")
"${C[@]}" --profile vibe-relay logs --no-color --no-log-prefix "${W[@]}" vibe-relay >"$VLOG" 2>&1 || true
"${C[@]}" logs --no-color "${W[@]}" haskell-node-1 haskell-node-2 >"$HLOG" 2>&1 || true
ips=()
for s in haskell-node-1 haskell-node-2; do
    ips+=("$s=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' \
        "$("${C[@]}" ps -q "$s")" 2>/dev/null | tr -s ' ' ',')")
done

python3 - "$VLOG" "$HLOG" "$running" "$SOAK_START" "$SOAK_END" "$status" "$OUT/summary.json" "${ips[@]}" <<'EOF' | tee "$OUT/summary.txt" || status=1
import json, re, sys
vlog = open(sys.argv[1], errors="replace").read()
hlines = open(sys.argv[2], errors="replace").read().splitlines()
running = sys.argv[3] == "true"
soak_start, soak_end = sys.argv[4], sys.argv[5]
captures_ok = sys.argv[6] == "0"
hosts = {}
for item in sys.argv[8:]:
    name, _, addrs = item.partition("=")
    hosts[name] = [a for a in addrs.split(",") if a]
def _at(line):
    m = re.search(r'"at":"([0-9T:-]{19})', line)
    return m.group(1) if m else ""
# docker logs --since/--until windowed both logs; Haskell's own "at" too.
hlines = [l for l in hlines if not _at(l) or soak_start[:19] <= _at(l) <= soak_end[:19]]
vlines = vlog.splitlines()
outbound = {n: len(re.findall(rf"Peer {re.escape(n)}:3001 connecting", vlog)) for n in hosts}
inbound = {
    n: sum(len(re.findall(rf"Peer \('{re.escape(a)}', \d+\) connected \(inbound\)", vlog)) for a in addrs)
    for n, addrs in hosts.items()
}
# vibe's outbound refusal (peer_manager: "handshake outcome ...") and its inbound
# failure (inbound_server: "N2N inbound <peer>: handshake failed: ...").
vibe_hs_fail = vlog.count("handshake outcome") + len(re.findall(r"N2N inbound .*: handshake failed", vlog))
haskell_hs_fail = sum(
    1 for line in hlines if "Handshake" in line and re.search(r"Error|Refuse|VersionMismatch|DecodeError", line)
)
def limit(lines, state):
    """Time-limit failures in a state: vibe's St<state>, Haskell's Sing<state>."""
    return sum(1 for l in lines if re.search(r"ExceededTimeLimit|ProtocolLimitFailure", l)
               and re.search(rf"\b(St|Sing){state}\b", l))
c = {
    "outbound": outbound, "inbound": inbound,
    "redials": sum(max(v - 1, 0) for v in outbound.values()),
    "handshake_fail_vibe": vibe_hs_fail, "handshake_fail_haskell": haskell_hs_fail,
    "tracebacks": vlog.count("Traceback (most recent call last)"),
    "vibe_stidle_limit": limit(vlines, "Idle"),
    "stclient_limit": limit(vlines, "Client") + limit(hlines, "Client"),
    "decoder_failure": vlog.count("DecoderFailure") + sum(l.count("DecoderFailure") for l in hlines),
    "chainsync_server_rollbacks": vlog.count("ChainSync.Server.RollBack"),
    "follower_faults": sum(vlog.count(x) for x in (
        "ChainFollower.FollowerNoLongerInMem", "ImmutableTipNotOnMemChain", "MsgNoBlocks")),
    "haskell_rolled_back_past_intersection": sum(l.count("RolledBackPastIntersection") for l in hlines),
    "haskell_invalid_roll_forward": sum(l.count("InvalidRollForward") for l in hlines),
    "haskell_stmustreply_limit": limit(hlines, "MustReply"),
}
forged_start = "Node started: receive, serve, forge and chainsel threads" in vlog
keyless_start = "Node started: receive, serve and chainsel threads" in vlog
closes = re.findall(r"Responder [^:]+:\d+: ([a-z-]+) error, closing the connection: (\w+)", vlog)
print(f"soak window: {soak_start} .. {soak_end}")
print(f"vibe-relay running at the end: {running}")
print(f"startup line: keyless={keyless_start} forge={forged_start}")
print(f"outbound dials per Haskell node (1 = no redial): {outbound}")
print(f"inbound connections per Haskell node: {inbound}")
print(f"handshake failures: vibe={vibe_hs_fail} haskell={haskell_hs_fail}")
print(f"responder closes (reported only): {closes}")
for k in ("tracebacks", "vibe_stidle_limit", "stclient_limit", "decoder_failure",
          "chainsync_server_rollbacks", "follower_faults", "haskell_rolled_back_past_intersection",
          "haskell_invalid_roll_forward", "haskell_stmustreply_limit"):
    print(f"{k}: {c[k]}")
n2c = re.findall(r"N2C handshake accepted[^\n]*", vlog)
print(f"N2C handshake accepted lines (reported only): {len(n2c)} {n2c[:1]}")
checks = {
    "pre-captures ok": captures_ok,
    "vibe-relay running": running,
    "keyless start": keyless_start and not forged_start,
    "one dial per Haskell node": bool(outbound) and all(v == 1 for v in outbound.values()),
    "both Haskell nodes dialled vibe": bool(inbound) and all(v >= 1 for v in inbound.values()),
    "no handshake failure": vibe_hs_fail == 0 and haskell_hs_fail == 0,
    "no traceback": c["tracebacks"] == 0,
    "M7.7.4c no StIdle time-out": c["vibe_stidle_limit"] == 0,
    "M7.7.5 no StClient time-out or DecoderFailure": c["stclient_limit"] == 0 and c["decoder_failure"] == 0,
    "follower checks": c["follower_faults"] == 0 and c["chainsync_server_rollbacks"] >= sum(inbound.values()),
    "M7.7.7d legacy-server needles": c["haskell_rolled_back_past_intersection"] == 0
    and c["haskell_invalid_roll_forward"] == 0 and c["haskell_stmustreply_limit"] == 0,
}
failed = [k for k, ok in checks.items() if not ok]
print("n2n both-ways check:", "FAIL " + "; ".join(failed) if failed else "PASS")
json.dump({"verdict": "fail" if failed else "pass", "reason": "; ".join(failed) or "every soak check held",
           "SOAK_START": soak_start, "SOAK_END": soak_end, "checks": checks, **c},
          open(sys.argv[7], "w"), indent=1)
sys.exit(1 if failed else 0)
EOF
exit "$status"
