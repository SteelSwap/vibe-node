#!/usr/bin/env bash
# smoke.sh: bring up the two Haskell nodes and check the m7.0.6 acceptance.
# Run through infra/devnet/devnet-run (it exports PROJECT, PROFILE, DEVNET_LOG_DIR).
#
# Checks, all answered by the Haskell nodes themselves:
#  1. both nodes reach the same tip (cardano-cli query tip, hash equality);
#  2. both pools forge (blocksCurrent + blocksBefore of `query ledger-state`,
#     keyed by `stake-pool id` of each pool's cold key);
#  3. the slot/epoch the nodes report agree with the generated genesis
#     (slot - slotInEpoch = epoch * epochLength) and the era is Conway;
#  4. the protocol version in the nodes' block headers matches the profile
#     (11.6 for conway and conway-k10, 12.0 for conway-experimental), read over N2N by
#     scripts/probe_header_pv.py.
# testnet-default is informational: checks 3 and 4 are reported, not enforced.
# The result is labelled "run": "haskell-control" (no vibe-node takes part).
set -euo pipefail

: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
MIN_BLOCKS="${MIN_BLOCKS:-20}"
TIMEOUT="${TIMEOUT:-900}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
RESULT="$DEVNET_LOG_DIR/$PROJECT.result.json"

"${C[@]}" build devnet-init
"${C[@]}" up -d haskell-node-1 haskell-node-2
meta="$("${C[@]}" run --rm --no-deps --entrypoint cat probe /env/devnet.json)"
echo "environment: $meta"
magic="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["testnet_magic"])' "$meta")"

cli() { local node=$1; shift; "${C[@]}" exec -T "$node" cardano-cli "$@" --testnet-magic "$magic" --socket-path /data/node.socket; }

echo "waiting for both nodes to agree on a tip with block >= $MIN_BLOCKS (timeout ${TIMEOUT}s)"
deadline=$((SECONDS + TIMEOUT))
tip1="" tip2="" agreed=0
while [ $SECONDS -lt $deadline ]; do
    tip1="$(cli haskell-node-1 query tip 2>/dev/null || true)"
    tip2="$(cli haskell-node-2 query tip 2>/dev/null || true)"
    if python3 - "$tip1" "$tip2" "$MIN_BLOCKS" <<'EOF'
import json, sys
try:
    a, b = json.loads(sys.argv[1]), json.loads(sys.argv[2])
except ValueError:
    sys.exit(1)
sys.exit(0 if a.get("hash") and a["hash"] == b.get("hash") and a.get("block", 0) >= int(sys.argv[3]) else 1)
EOF
    then agreed=1; break; fi
    sleep 2
done
echo "node 1 tip: $tip1"
echo "node 2 tip: $tip2"

pool_ids=()
for i in 1 2; do
    pool_ids+=("$("${C[@]}" exec -T haskell-node-$i cardano-cli conway stake-pool id \
        --cold-verification-key-file /env/pools-keys/pool$i/cold.vkey --output-hex)")
done
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cli haskell-node-1 conway query ledger-state >"$work/ledger.json" 2>/dev/null || echo '{}' >"$work/ledger.json"
probe="$("${C[@]}" run --rm --no-deps probe /opt/devnet/probe_header_pv.py haskell-node-1 3001 "$magic" 20 || echo '{"error": "probe failed"}')"
echo "header probe: $probe"

python3 - "$meta" "$tip1" "$agreed" "$work/ledger.json" "$probe" "$RESULT" "${pool_ids[@]}" <<'EOF'
import json, sys
meta, tip, agreed, probe = (json.loads(a) if a else {} for a in sys.argv[1:4] + sys.argv[5:6])
with open(sys.argv[4]) as fh:
    ledger = json.load(fh)
result_path, pools = sys.argv[6], sys.argv[7:]
profile = meta["profile"]
informational = profile == "testnet-default"

nes = ledger.get("blocksCurrent", {}) or {}  # pool id (hex) -> blocks
before = ledger.get("blocksBefore", {}) or {}
forged = {p: nes.get(p, 0) + before.get(p, 0) for p in pools}
pv = meta["expected_header_protocol_version"]
want = f"pv={pv[0]}.{pv[1]}"
seen = probe.get("seen", {})

checks = {
    "tip_agreement": bool(agreed),
    "both_pools_forge": all(n > 0 for n in forged.values()),
    "slot_epoch_match_genesis": bool(tip)
    and tip["slot"] - tip["slotInEpoch"] == tip["epoch"] * meta["epoch_length"],
    "era_conway": tip.get("era") == "Conway",
    "header_protocol_version": bool(seen) and all(k.endswith(want) for k in seen),
}
enforced = ["tip_agreement", "both_pools_forge"]
if not informational:
    enforced += ["slot_epoch_match_genesis", "era_conway", "header_protocol_version"]
ok = all(checks[c] for c in enforced)
# No vibe-node runs here: the result is a Haskell-only control, labelled so
# that its ok is never read as a verdict on vibe.
result = {
    "run": "haskell-control",
    "profile": profile,
    "ok": ok,
    "checks": checks,
    "enforced": enforced,
    "tip": tip,
    "blocks_forged_by_pool": forged,
    "expected_header_protocol_version": pv,
    "header_probe": probe,
    "environment": meta,
}
with open(result_path, "w") as fh:
    json.dump(result, fh, indent=2)
print(json.dumps(result, indent=2))
sys.exit(0 if ok else 1)
EOF
