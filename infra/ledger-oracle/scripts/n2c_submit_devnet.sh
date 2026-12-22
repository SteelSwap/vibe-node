#!/usr/bin/env bash
# n2c_submit_devnet.sh: raw N2C MsgSubmitTx of the short-signature
# transactions to a live cardano-node 11.2.4 (module m7.0.10b, VNODE-545).
# Run it only through the devnet lock:
#
#   infra/devnet/devnet-run --purpose "m7.0.10b raw N2C short-signature run" \
#       --duration 20m -- infra/ledger-oracle/scripts/n2c_submit_devnet.sh
#
# In one network-less container of the devnet-init image it forges a short
# chain, starts a peerless node on it and sends each transaction over the
# node's Unix socket (infra/ledger-oracle/scripts/n2c_submit.py). Results land
# in $DEVNET_LOG_DIR/$PROJECT-n2c/; copy that directory back and run
#
#   python -m vibe.tools.oracle.n2c_vectors --run <copied dir>
#
# to replay the controls through the ledger oracle and freeze the vectors.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

docker compose -f infra/devnet/docker-compose.yml build -q devnet-init

out="$DEVNET_LOG_DIR/$PROJECT-n2c"
mkdir -p "$out"
# Keep what the offline replay needs (and the node log); the databases and
# every key go, on success or failure: create-env keeps all keys in
# subdirectories of env/ (pools-keys, utxo-keys, drep-keys, stake-delegators,
# node-data, ...), and only its top-level files (genesis, configuration) stay.
cleanup() {
    rm -rf "$out/chain-db" "$out/obs-db" "$out/observer/db" "$out/observer/node.socket" \
        "$out/tmp" "$out/bulk-creds.json"
    [ -d "$out/env" ] && find "$out/env" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
    return 0
}
trap cleanup EXIT
docker run --rm --name "$PROJECT-n2c" --network none \
    --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD/infra/ledger-oracle/scripts:/scripts:ro" -v "$out:/out" \
    -v "$PWD/tests/conformance/vectors/ledger/apply_tx.jsonl:/in/apply_tx.jsonl:ro" \
    vibe-devnet-init:11.2.4 \
    python3 /scripts/n2c_submit.py --out /out --frozen /in/apply_tx.jsonl

echo "n2c_submit_devnet: results in $out"
ls -la "$out"
