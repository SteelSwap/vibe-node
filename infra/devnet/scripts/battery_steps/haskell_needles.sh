#!/usr/bin/env bash
# haskell_needles.sh: passive. Reads haskell-node-1's and haskell-node-2's logs
# from LOG_SINCE (default BATTERY_START) to now and fails on any
# ExceededTimeLimit, mux error (a Network.Mux.Trace Error, shown or displayed,
# or an SDU timeout trace) or Mux.TraceExceptionExit line, and on a
# ChainSync.Client.Exception line naming vibe-relay's address (the checker is
# vibe.tools.devnet.haskell_needles on the host's python3; its docstring cites
# the Haskell trace texts). Reports the counts per node and needle and the
# first matching lines. Void when a node logged nothing in the window or
# vibe-relay has no address. Output: haskell-node-N.log, haskell_needles.json.
. "$(dirname "$0")/lib.sh"
ROOT="$(cd "$(dirname "$0")/../../../.." && pwd)"
export PYTHONPATH="$ROOT/packages/vibe-tools/src${PYTHONPATH:+:$PYTHONPATH}"
since="${LOG_SINCE:-${BATTERY_START:-}}"
[ -n "$since" ] || finish void "no LOG_SINCE or BATTERY_START: no window to read"
out="$DEVNET_LOG_DIR"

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

python3 -m vibe.tools.devnet.haskell_needles --out "$out/haskell_needles.json" "${args[@]}" || true
[ -s "$out/haskell_needles.json" ] || finish fail "the checker wrote no report"
verdict="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["verdict"])' "$out/haskell_needles.json")"
reason="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["reason"])' "$out/haskell_needles.json")"
finish "$verdict" "$reason" "$out/haskell_needles.json"
