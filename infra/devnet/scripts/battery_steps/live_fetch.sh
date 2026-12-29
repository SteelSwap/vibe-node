#!/usr/bin/env bash
# live_fetch.sh [CHECKS]: passive. The LIVE-1 / LIVE-10 checks of the M7.7.12c
# cutover over vibe-relay's own log (the node logs to stdout; its INFO fetch
# traces, vibe.cardano.node.n2n_trace), from LOG_SINCE (default BATTERY_START)
# to now. The checker is vibe.tools.devnet.live_fetch on the host's python3:
#   LIVE-1  no slot is asked of two peers while a request for it is still in
#           flight with the first (bulk sync: bfcMaxConcurrencyBulkSync = 1);
#           only requests at least 1000 + LIVE_FETCH_MARGIN_SLOTS (default
#           1000) slots behind the wall-clock slot are judged (the devnet's
#           systemStart and slotLength, from /env/devnet.json), since deadline
#           mode may ask two peers for one block. Void if none is.
#   LIVE-10 every RejectedFetchBatch (MsgNoBlocks) range made in bulk sync is
#           asked of another peer, matched by hash; fail only when the log
#           shows another peer with the blocks (DownloadedHeader, DEBUG) that
#           is never asked. Void if no peer answered MsgNoBlocks in bulk sync,
#           or a refused range has no refetch and no other peer shown to have it.
# Both are void when a fetch or chain-sync trace line does not parse.
# CHECKS is live1, live10 or live1,live10 (the default); the verdict is the
# worst of them (fail over void over pass). Output: vibe-relay.log (docker
# --timestamps), devnet.json, live_fetch.json (the report).
#
# The window. `docker compose logs` returns the current container's log only:
# a vibe-relay recreate (rss_per_peer.sh, n2n_both_ways.sh, a restart) drops
# the bulk-sync evidence before it, and a relay restarted with its DB starts
# near the tip, so LIVE-1 is void. LIVE-1 is void as well when fewer than two
# peers took part (chain-sync FoundIntersection lines in the window). So the
# step must run before any state-changing step of the battery, or with
# LOG_SINCE set after the last one.
#
# RELAY_COMPOSE_FILE, when set, is the compose file list vibe-relay was started
# from (the battery's own COMPOSE_FILE may carry an override that replaces
# vibe-relay, such as the chaos file); every docker compose call here uses it.
. "$(dirname "$0")/lib.sh"
export COMPOSE_FILE="${RELAY_COMPOSE_FILE:-$COMPOSE_FILE}"
ROOT="$(cd "$(dirname "$0")/../../../.." && pwd)"
export PYTHONPATH="$ROOT/packages/vibe-tools/src${PYTHONPATH:+:$PYTHONPATH}"
checks="${1:-live1,live10}"
since="${LOG_SINCE:-${BATTERY_START:-}}"
[ -n "$since" ] || finish void "no LOG_SINCE or BATTERY_START: no window to read"
out="$DEVNET_LOG_DIR"

docker compose --profile vibe-relay logs --no-color --no-log-prefix --timestamps \
    --since "$since" vibe-relay >"$out/vibe-relay.log" 2>"$out/logs.err" \
    || finish void "docker compose logs vibe-relay failed (logs.err)"
[ -s "$out/vibe-relay.log" ] || finish void "vibe-relay logged nothing since $since"
docker compose run --rm -T --no-deps --entrypoint cat probe /env/devnet.json \
    >"$out/devnet.json" 2>>"$out/logs.err" \
    || finish void "cannot read /env/devnet.json (logs.err)"
clock="$(python3 -c 'import json, sys; e = json.load(open(sys.argv[1])); print(e["system_start"], e["slot_length"])' \
    "$out/devnet.json")" || finish void "no system_start or slot_length in /env/devnet.json"
read -r start slot <<<"$clock"

python3 -m vibe.tools.devnet.live_fetch "$out/vibe-relay.log" --out "$out/live_fetch.json" \
    --system-start "$start" --slot-length "$slot" \
    --margin-slots "${LIVE_FETCH_MARGIN_SLOTS:-1000}" --checks "$checks" || true
[ -s "$out/live_fetch.json" ] || finish fail "the checker wrote no report"
verdict="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["verdict"])' "$out/live_fetch.json")"
reason="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["reason"])' "$out/live_fetch.json")"
finish "$verdict" "$reason" "$out/live_fetch.json"
