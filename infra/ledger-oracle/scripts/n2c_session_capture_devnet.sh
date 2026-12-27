#!/usr/bin/env bash
# n2c_session_capture_devnet.sh: raw LocalTxMonitor and LocalStateQuery
# sessions with a live cardano-node 11.2.4 (module m7.8.2a, VNODE-655).
# Run it only through the devnet lock:
#
#   infra/devnet/devnet-run --purpose "m7.8.2a raw N2C LTM/LSQ sessions" \
#       --duration 20m -- infra/ledger-oracle/scripts/n2c_session_capture_devnet.sh
#
# In one network-less container of the devnet-init image it forges a short
# chain, starts a peerless node on it and drives the sessions over the node's
# Unix socket (infra/ledger-oracle/scripts/n2c_session_capture.py). Results
# land in $DEVNET_LOG_DIR/$PROJECT-n2c-sessions/; copy n2c_sessions.jsonl and
# n2c_sessions.meta.json from there to tests/conformance/vectors/network/ and
# run tests/conformance/test_n2c_session_vectors.py.
#
# With --ltm-mempool (module m7.8.11a) it records only the LocalTxMonitor
# session with transactions in the mempool; copy n2c_ltm_mempool.jsonl and
# n2c_ltm_mempool.meta.json to tests/conformance/vectors/network/ and run
# packages/vibe-cardano/tests/network/n2c/test_local_tx_monitor_server.py.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

docker compose -f infra/devnet/docker-compose.yml build -q devnet-init

out="$DEVNET_LOG_DIR/$PROJECT-n2c-sessions"
mkdir -p "$out"
# Keep only the session files and the node log; the databases and every key
# go, on success or failure (as n2c_submit_devnet.sh does).
cleanup() {
    rm -rf "$out/chain-db" "$out/obs-db" "$out/observer/db" "$out/observer/node.socket" \
        "$out/tmp" "$out/bulk-creds.json"
    [ -d "$out/env" ] && find "$out/env" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
    return 0
}
trap cleanup EXIT
docker run --rm --name "$PROJECT-n2c-sessions" --network none \
    --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD/infra/ledger-oracle/scripts:/scripts:ro" -v "$out:/out" \
    vibe-devnet-init:11.2.4 \
    python3 /scripts/n2c_session_capture.py --out /out "$@"

echo "n2c_session_capture_devnet: results in $out"
ls "$out"
