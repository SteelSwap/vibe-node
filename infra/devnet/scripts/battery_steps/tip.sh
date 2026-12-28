#!/usr/bin/env bash
# tip.sh SERVICE: read-only. `cardano-cli query tip` on a Haskell node's own
# socket (docker compose exec: no container is started); pass when the node
# answers with a Conway tip past block 0. Output: tip.json.
. "$(dirname "$0")/lib.sh"
svc="${1:?usage: tip.sh SERVICE}"
m="$(magic)"
docker compose exec -T "$svc" cardano-cli query tip --testnet-magic "$m" \
    --socket-path /data/node.socket >"$DEVNET_LOG_DIR/tip.json" \
    || finish fail "$svc did not answer query tip" "$DEVNET_LOG_DIR/tip.json"
if python3 -c 'import json, sys; t = json.load(open(sys.argv[1])); sys.exit(0 if t.get("era") == "Conway" and t.get("block", 0) > 0 else 1)' \
    "$DEVNET_LOG_DIR/tip.json"; then
    finish pass "$svc answered query tip (Conway, past block 0)" "$DEVNET_LOG_DIR/tip.json"
fi
finish fail "$svc's tip is not a Conway tip past block 0" "$DEVNET_LOG_DIR/tip.json"
