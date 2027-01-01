#!/usr/bin/env bash
# haskell_needles.sh: passive. Fails on any ExceededTimeLimit, mux error (a
# Network.Mux.Trace Error, shown or displayed, or an SDU timeout trace) or
# Mux.TraceExceptionExit line in haskell-node-1's and haskell-node-2's logs,
# and on a ChainSync.Client.Exception line naming vibe-relay's address (the
# checker is vibe.tools.devnet.haskell_needles on the host's python3; its
# docstring cites the Haskell trace texts). Reports the counts per node and
# needle and the first matching lines.
#
# The window. Every disconnect (a vibe-relay recreate, a producer restart,
# killcycle.sh, n2n_both_ways.sh, rss_per_peer.sh) logs BearerClosed,
# Shutdown or Mux.TraceExceptionExit lines in the Haskell logs, and a recreate
# gives vibe-relay a new address. So the step never reads from BATTERY_START:
#   - LOG_SINCE set: the window is LOG_SINCE to now, with no wait.
#   - LOG_SINCE unset: the step soaks for its own window, HASKELL_NEEDLES_SOAK_S
#     seconds (default 600) from STEP_START with vibe-relay running, then reads
#     STEP_START to now. The manifest's timeout_s must exceed the soak.
# It must run before any state-changing step of the battery, or with LOG_SINCE
# set after the last one. Grouped with other passive steps it is safe: a group
# holds no state-changing step.
#
# Void when vibe-relay is not running for the soak, a node logged nothing in
# the window, vibe-relay has no address, or no line of either log names that
# address (the window shows no connection with vibe). The chain-sync check
# can fire only when a Haskell node runs a chain-sync client against vibe,
# which needs docker-compose.relay-alias.yml in the files vibe-relay was
# started from; without it the pass reason says the check was vacuous.
# Output: haskell-node-N.log, haskell_needles.json.
#
# RELAY_COMPOSE_FILE, when set, is the compose file list vibe-relay was started
# from (the battery's own COMPOSE_FILE may carry an override that replaces
# vibe-relay, such as the chaos file); every docker compose call here, and the
# relay-alias test, use it.
. "$(dirname "$0")/lib.sh"
export COMPOSE_FILE="${RELAY_COMPOSE_FILE:-$COMPOSE_FILE}"
ROOT="$(cd "$(dirname "$0")/../../../.." && pwd)"
export PYTHONPATH="$ROOT/packages/vibe-tools/src${PYTHONPATH:+:$PYTHONPATH}"
out="$DEVNET_LOG_DIR"

if [ -n "${LOG_SINCE:-}" ]; then
    since="$LOG_SINCE"
else
    since="${STEP_START:-}"
    [ -n "$since" ] || finish void "no LOG_SINCE or STEP_START: no window to read"
    running vibe-relay || finish void "vibe-relay is not running: the soak would not show vibe"
    sleep "${HASKELL_NEEDLES_SOAK_S:-600}"
    running vibe-relay || finish void "vibe-relay stopped during the soak"
fi

args=()
for svc in haskell-node-1 haskell-node-2; do
    docker compose logs --no-color --no-log-prefix --since "$since" "$svc" \
        >"$out/$svc.log" 2>>"$out/logs.err" \
        || finish void "docker compose logs $svc failed (logs.err)"
    args+=(--log "$svc=$out/$svc.log")
done
cid="$(docker compose --profile vibe-relay ps -q vibe-relay 2>>"$out/logs.err" || true)"
if [ -n "$cid" ]; then
    for a in $(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$cid"); do
        args+=(--vibe-addr "$a")
    done
fi
case ":${COMPOSE_FILE}:" in
    *docker-compose.relay-alias.yml:*) args+=(--haskell-dials-vibe yes) ;;
    *) args+=(--haskell-dials-vibe no) ;;
esac

python3 -m vibe.tools.devnet.haskell_needles --out "$out/haskell_needles.json" "${args[@]}" || true
[ -s "$out/haskell_needles.json" ] || finish fail "the checker wrote no report"
verdict="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["verdict"])' "$out/haskell_needles.json")"
reason="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["reason"])' "$out/haskell_needles.json")"
finish "$verdict" "$reason" "$out/haskell_needles.json"
