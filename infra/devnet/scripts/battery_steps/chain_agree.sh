#!/usr/bin/env bash
# chain_agree.sh MIN_BLOCK [TIMEOUT_S]: passive. Waits until haskell-node-1 and
# haskell-node-2 report one tip at block >= MIN_BLOCK (probe_tip.py: the same
# N2N chain-sync question to both), polling every 2 s; fail after TIMEOUT_S
# (default 600). Output: tips.json.
. "$(dirname "$0")/lib.sh"
min="${1:?usage: chain_agree.sh MIN_BLOCK [TIMEOUT_S]}" limit="${2:-600}"
m="$(magic)"
deadline=$((SECONDS + limit))
while [ "$SECONDS" -lt "$deadline" ]; do
    docker compose run --rm -T --no-deps probe /opt/devnet/probe_tip.py "$m" \
        haskell-node-1:3001 haskell-node-2:3001 >"$DEVNET_LOG_DIR/tips.json" 2>/dev/null || true
    if python3 - "$DEVNET_LOG_DIR/tips.json" "$min" <<'PY'
import json, sys
try:
    tips = json.load(open(sys.argv[1]))["tips"]
except (OSError, ValueError, KeyError):
    sys.exit(1)
a, b = tips.get("haskell-node-1", {}), tips.get("haskell-node-2", {})
ok = a.get("hash") and a.get("hash") == b.get("hash") and a.get("block_no", 0) >= int(sys.argv[2])
sys.exit(0 if ok else 1)
PY
    then
        finish pass "both Haskell nodes at one tip, block >= $min" "$DEVNET_LOG_DIR/tips.json"
    fi
    sleep 2
done
finish fail "the Haskell nodes did not agree on a tip at block >= $min within ${limit}s" \
    "$DEVNET_LOG_DIR/tips.json"
