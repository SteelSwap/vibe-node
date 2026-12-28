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
#    validates without a crash"). It enforces that the container is still
#    running; that vibe-node was elected in a contiguous run of slots (with
#    f = 1 every checked slot leads, so a gap means the forge loop skipped a
#    slot); that it forged in every elected slot (no "Skipping forge", no
#    "cannot forge"); and that the log has no traceback and no "Failed to
#    forge". It reports, without enforcing, the first checked slot (the forge
#    loop's peer-sync gate, gap entry FORGE-6), orphaned forges (forged but
#    not adopted), forged blocks ChainSel found invalid and asyncio "Task
#    was destroyed" lines.
#    The forge's lines are Haskell's TraceForgeEvent texts, labelled
#    'With label "Cardano", ' (vibe.cardano.forge.trace; ouroboros-consensus
#    tracing/Ouroboros/Consensus/Tracing/Consensus.hs, forHuman);
# 3. reports, without enforcing, the Haskell nodes' trace lines for known
#    vibe-node network defects: UnknownMiniProtocol 10 teardowns (NET-4),
#    InvalidIntersection against vibe-node's chain-sync server (NET-9), and
#    any InvalidBlock trace (docs/specs/gaps/networking.md).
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
# vibe.cardano.forge.trace.for_human_label_creds: 'With label "Cardano", ' + forHuman.
L = re.escape('With label "Cardano", ')
# Elected: checkIsLeader gave a proof. TraceNodeIsLeader, or TraceNodeCannotForge
# when praosCheckCanForge then refused (the old "Elected leader for slot N").
leading = {int(s) for s in re.findall(L + r"Leading slot (\d+)", log)}
cannot_forge = {
    int(s)
    for s in re.findall(L + r"We are the leader in slot (\d+), but we cannot forge because: ", log)
}
elected = sorted(leading | cannot_forge)
gaps = [(a, b) for a, b in zip(elected, elected[1:]) if b != a + 1]
counts = {
    # TraceForgedBlock (the old "Forged block #n at slot s").
    "forged": len(re.findall(L + r"Forged block in slot \d+", log)),
    # TraceDidntAdoptBlock: add_block_inline did not adopt the forged block, where
    # the loop used to log "Forged block #n at slot s orphaned (tip changed)".
    "orphaned": len(re.findall(L + r"Didn't adopt forged block in slot \d+", log)),
    "cannot_forge": len(cannot_forge),
    # FORGE-6 gate 5 is deleted (M7.8.15a): the line should never appear.
    "skipped_behind_peer": len(re.findall(r"Skipping forge at slot", log)),
    # TraceForgedInvalidBlock: ChainSel found the forged block invalid (M7.6.9d).
    "forged_invalid": len(re.findall(L + r"Forged invalid block in slot \d+", log)),
    "failed_to_forge": len(re.findall(r"Failed to forge block", log)),
    "tracebacks": log.count("Traceback (most recent call last)"),
    "asyncio_task_destroyed": log.count("Task was destroyed but it is pending"),
}
span = f"{elected[0]}..{elected[-1]}" if elected else "none"
print(f"vibe-node running: {running}")
print(f"elected slots: {len(elected)} over {span}; gaps: {len(gaps)} {gaps[:10]}")
print(" ".join(f"{k}={v}" for k, v in counts.items()))
ok = (
    running
    and bool(elected)
    and not gaps
    and counts["forged"] == len(elected)
    and not counts["skipped_behind_peer"]
    and not counts["failed_to_forge"]
    and not counts["tracebacks"]
)
print("vibe-node check:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
EOF

# Haskell side: known vibe-node network defects, reported only.
HLOG="$DEVNET_LOG_DIR/$PROJECT.haskell-nodes.log"
"${C[@]}" logs --no-color haskell-node-1 haskell-node-2 >"$HLOG" 2>&1 || true
python3 - "$HLOG" <<'EOF' | tee -a "$DEVNET_LOG_DIR/$PROJECT.vibe-summary.txt"
import sys
lines = open(sys.argv[1], errors="replace").read().splitlines()
def n(*needles):
    return sum(all(x in line for x in needles) for line in lines)
print(
    "haskell trace lines (reported, not enforced):"
    f" unknown_miniprotocol_10={n('UnknownMiniProtocol (MiniProtocolNum 10)')}"
    f" invalid_intersection={n('ChainSync.Client.Exception', 'InvalidIntersection')}"
    f" invalid_block={n('InvalidBlock')}"
)
EOF
exit "$status"
