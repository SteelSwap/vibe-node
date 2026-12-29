#!/usr/bin/env bash
# vibe_follows.sh MIN_BLOCK [TIMEOUT_S]: destructive (wipe_volumes = ["relay"]). Shows that vibe-node syncs
# from the Haskell nodes: it starts vibe-relay (the base file's keyless relay, node3's
# topology: both Haskell producers), then polls every 2 s the same N2N chain-sync tip
# question to haskell-node-1, haskell-node-2 and vibe-relay (probe_tip.py). It passes
# once vibe-relay reports the tip a Haskell node reports, at block >= MIN_BLOCK. It
# fails when that has not happened within TIMEOUT_S (default 600), or at once when
# vibe-relay's log shows a block it could not decode (NEEDLES). It removes
# vibe-relay at the end, unless VIBE_FOLLOWS_KEEP=1 and it passed (its log is kept as vibe-relay.log; the step's
# wipe_volumes = ["relay"] gives it a fresh database), so a later step that drives
# vibe-relay, such as killcycle_step.sh, starts it itself.
#
# Why: the M7.0.6 smoke and run_devnet_tests.sh start only the two Haskell nodes,
# and the devnet tests drive vibe's codecs in-process. On main at 2ad6ef36 they
# passed while vibe-node could decode no MsgBlock from a Haskell peer (every
# fetched block "DeserialiseFailure 0 ... expected list len"), so vibe never synced.
#
# The relay comes from the base compose file only (infra/devnet/docker-compose.yml,
# profile vibe-relay, image vibe-devnet-vibe-node built from Dockerfile.vibe-node),
# never from the chaos override, whose vibe-relay is the LazyFS image killcycle.sh
# builds FROM this one. Building needs the long slot; in the short slot the step is
# void. The runner's needle counts cannot see vibe-relay's log (its container is
# gone when the runner reads the logs), so the step greps the log itself.
#
# VIBE_FOLLOWS_KEEP=1 leaves vibe-relay running after a pass (its log so far is
# still kept), for the steps that need a relay synced from both Haskell peers and
# running through the battery (the C2 battery's M7.7.12c checks): list it in the
# step's starts. On a fail or void the relay is removed as without it.
#
# NEEDLES (a |-separated list), VIBE_FOLLOWS_SERVICE (vibe-relay) and
# RELAY_COMPOSE_FILE (above) can be set in the step's env.
. "$(dirname "$0")/lib.sh"
ROOT="$(cd "$(dirname "$0")/../../../.." && pwd)"
min="${1:?usage: vibe_follows.sh MIN_BLOCK [TIMEOUT_S]}" limit="${2:-600}"
case "$min$limit" in *[!0-9]*) finish fail "MIN_BLOCK and TIMEOUT_S must be counts" ;; esac
svc="${VIBE_FOLLOWS_SERVICE:-vibe-relay}"
NEEDLES="${NEEDLES:-DeserialiseFailure|expected list len}"
BASE="$ROOT/infra/devnet/docker-compose.yml"
# The relay's compose files: RELAY_COMPOSE_FILE (the M7.7.12c steps' variable, the
# base file plus docker-compose.relay-alias.yml in the C2 battery) or the base file
# alone, in the battery's project. Never the chaos override's LazyFS relay.
relay_files="${RELAY_COMPOSE_FILE:-$BASE}"
case ":$relay_files:" in
    *chaos*) finish fail "RELAY_COMPOSE_FILE names a chaos file; $svc runs from the base image only" ;;
esac
vc() { COMPOSE_FILE="$relay_files" docker compose --profile vibe-relay "$@"; }
vrunning() { [ -n "$(vc ps -q --status running "$svc" 2>/dev/null)" ]; }

[ "${VIBE_DEVNET_SLOT:-long}" = short ] && finish void "building $svc needs the long slot"
vrunning && finish void "$svc already runs; a step never restarts a running service"

log="$DEVNET_LOG_DIR/$svc.log" tips="$DEVNET_LOG_DIR/tips.json"
keep="${VIBE_FOLLOWS_KEEP:-0}" kept=0
cleanup() {
    vc logs --no-color "$svc" >"$log" 2>&1 || true
    [ "$kept" = 1 ] || vc rm -sf "$svc" >/dev/null 2>&1 || true
}
# finish exits; the trap then keeps the relay's log and removes the relay, on
# every path but a pass with VIBE_FOLLOWS_KEEP=1.
trap cleanup EXIT

vc build "$svc" || finish fail "could not build $svc from the base compose file"
vc up -d --no-deps "$svc" || finish fail "could not start $svc"
m="$(magic)"
deadline=$((SECONDS + limit))
while [ "$SECONDS" -lt "$deadline" ]; do
    if vc logs --no-color "$svc" 2>/dev/null | grep -E -m1 "$NEEDLES" >"$DEVNET_LOG_DIR/needle.txt"; then
        finish fail "$svc logged a block it could not decode: $(cut -c1-300 "$DEVNET_LOG_DIR/needle.txt")"
    fi
    vrunning || finish fail "$svc stopped (see $svc.log)"
    docker compose run --rm -T --no-deps probe /opt/devnet/probe_tip.py "$m" \
        haskell-node-1:3001 haskell-node-2:3001 "$svc:3001" >"$tips" 2>/dev/null || true
    if python3 - "$tips" "$min" "$svc" <<'PY'
import json, sys
try:
    tips = json.load(open(sys.argv[1]))["tips"]
except (OSError, ValueError, KeyError):
    sys.exit(1)
v = tips.get(sys.argv[3], {})
ok = bool(v.get("hash")) and v.get("block_no", 0) >= int(sys.argv[2]) and any(
    tips.get(h, {}).get("hash") == v["hash"] for h in ("haskell-node-1", "haskell-node-2")
)
sys.exit(0 if ok else 1)
PY
    then
        why="$svc follows the Haskell nodes: at a Haskell tip, block >= $min"
        [ "$keep" = 1 ] && kept=1 why="$why; left running"
        finish pass "$why" "$tips"
    fi
    sleep 2
done
finish fail "$svc did not reach a Haskell node's tip at block >= $min within ${limit}s" "$tips"
