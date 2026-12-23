#!/usr/bin/env bash
# run_f_one.sh: the M7.3.6 live check on an activeSlotsCoeff = 1 devnet.
# Run through infra/devnet/devnet-run, e.g.
#   infra/devnet/devnet-run --purpose "M7.3.6 f=1" --duration 20m \
#       -- infra/devnet/scripts/run_f_one.sh
#
# The environment is generated with --active-slots-coeff 1 --slot-length 1
# (DEVNET_INIT_ARGS replaces that). With f = 1 every pool leads every slot;
# 1 s slots leave the Python forger and the 2 Haskell producers a whole second
# per slot. The two Haskell nodes run as pools 1 and 2 and vibe-node as pool 3
# (compose profile `vibe`). Once haskell-node-1 is at block MIN_BLOCKS, it
#
# 1. runs tests/integration/devnet/test_leader_f_one_live.py against
#    haskell-node-1 (a block in every slot; vibe-node's adopted headers are
#    counted from pool 3's cold key, VIBE_DEVNET_VIBE_ISSUER_VK);
# 2. checks vibe-node's own log and state (brief item 3, "forges and
#    validates without a crash"): the container is still running, its log has
#    at least one "Elected leader" and one "Forged block" line and no
#    traceback or "Failed to forge". It reports the elected slots, the gaps
#    between them, and the forged, orphaned and skipped counts.
#
# vibe-node's log goes to $DEVNET_LOG_DIR/$PROJECT.vibe-node.log and the
# summary to $DEVNET_LOG_DIR/$PROJECT.vibe-summary.txt.
# Extra arguments go to pytest.
set -euo pipefail
: "${PROJECT:?run through infra/devnet/devnet-run}"
export DEVNET_INIT_ARGS="${DEVNET_INIT_ARGS:---active-slots-coeff 1 --slot-length 1}"
MIN_BLOCKS="${MIN_BLOCKS:-180}"
TIMEOUT="${TIMEOUT:-900}"
MAGIC="${DEVNET_MAGIC:-42}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")

"${C[@]}" build devnet-init
"${C[@]}" --profile tests build devnet-tests
"${C[@]}" --profile vibe build vibe-node
"${C[@]}" up -d haskell-node-1 haskell-node-2
"${C[@]}" --profile vibe up -d vibe-node

echo "waiting for block >= $MIN_BLOCKS on haskell-node-1 (timeout ${TIMEOUT}s)"
deadline=$((SECONDS + TIMEOUT))
while :; do
    block="$("${C[@]}" exec -T haskell-node-1 cardano-cli query tip --testnet-magic "$MAGIC" \
        --socket-path /data/node.socket 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("block", 0))' 2>/dev/null || echo 0)"
    [ "$block" -ge "$MIN_BLOCKS" ] && break
    [ $SECONDS -lt $deadline ] || { echo "timed out at block $block"; exit 1; }
    sleep 10
done
echo "tip block $block"

# Pool 3's cold verification key: the 32 bytes inside cborHex (5820 || key).
VK="$("${C[@]}" --profile probe run --rm -T probe -c \
    'import json; print(json.load(open("/env/pools-keys/pool3/cold.vkey"))["cborHex"][4:])')"

status=0
"${C[@]}" --profile tests run --rm -T -e VIBE_DEVNET_VIBE_ISSUER_VK="$VK" devnet-tests \
    tests/integration/devnet/test_leader_f_one_live.py -p no:cacheprovider -raP --require-oracles "$@" \
    | tee "$DEVNET_LOG_DIR/$PROJECT.pytest.txt" || status=1

# vibe-node: alive, elected, forging, no crash.
VLOG="$DEVNET_LOG_DIR/$PROJECT.vibe-node.log"
"${C[@]}" --profile vibe logs --no-color --no-log-prefix vibe-node >"$VLOG" 2>&1 || true
running="$(docker inspect -f '{{.State.Running}}' "$("${C[@]}" --profile vibe ps -aq vibe-node)" 2>/dev/null || echo false)"
python3 - "$VLOG" "$running" <<'EOF' | tee "$DEVNET_LOG_DIR/$PROJECT.vibe-summary.txt" || status=1
import re, sys
log, running = open(sys.argv[1], errors="replace").read(), sys.argv[2] == "true"
elected = sorted({int(s) for s in re.findall(r"Elected leader for slot (\d+)", log)})
gaps = [(a, b) for a, b in zip(elected, elected[1:]) if b != a + 1]
counts = {
    "forged": len(re.findall(r"Forged block #\d+ at slot \d+", log)),
    "orphaned": len(re.findall(r"orphaned \(tip changed\)", log)),
    "skipped_behind_peer": len(re.findall(r"Skipping forge at slot", log)),
    "failed_to_forge": len(re.findall(r"Failed to forge block", log)),
    "tracebacks": log.count("Traceback (most recent call last)"),
}
span = f"{elected[0]}..{elected[-1]}" if elected else "none"
print(f"vibe-node running: {running}")
print(f"elected slots: {len(elected)} over {span}; gaps: {len(gaps)} {gaps[:10]}")
print(" ".join(f"{k}={v}" for k, v in counts.items()))
ok = running and elected and counts["forged"] and not counts["failed_to_forge"] and not counts["tracebacks"]
print("vibe-node check:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
EOF
exit "$status"
