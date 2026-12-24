#!/usr/bin/env bash
# n2c_handshake_devnet.sh: raw N2C handshake proposals to a live cardano-node
# 11.2.4 (module m7.8.1a, VNODE-654). Run it only through the devnet lock:
#
#   infra/devnet/devnet-run --purpose "m7.8.1a raw N2C handshake capture" \
#       --duration 20m -- infra/ledger-oracle/scripts/n2c_handshake_devnet.sh
#
# In one network-less container of the devnet-init image it forges a short
# chain, starts a peerless node on it and sends each proposal of
# n2c_handshake_capture.py over the node's Unix socket. Results land in
# $DEVNET_LOG_DIR/$PROJECT-n2c-handshake/; copy n2c_handshake.jsonl and
# n2c_handshake.meta.json from there to tests/conformance/vectors/network/ and
# run
#
#   uv run pytest tests/conformance/test_n2c_handshake_vectors.py -q
#
# to compare vibe's pure handshake server with the node, byte for byte.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

docker compose -f infra/devnet/docker-compose.yml build -q devnet-init

out="$DEVNET_LOG_DIR/$PROJECT-n2c-handshake"
mkdir -p "$out"
# Keep the results and the node log; the databases and every key go, on
# success or failure (create-env keeps all keys in subdirectories of env/).
cleanup() {
    rm -rf "$out/chain-db" "$out/obs-db" "$out/observer/db" "$out/observer/node.socket" \
        "$out/snapshot" "$out/tmp" "$out/bulk-creds.json"
    [ -d "$out/env" ] && find "$out/env" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
    return 0
}
trap cleanup EXIT
docker run --rm --name "$PROJECT-n2c-handshake" --network none \
    --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD/infra/ledger-oracle/scripts:/scripts:ro" -v "$out:/out" \
    vibe-devnet-init:11.2.4 \
    python3 /scripts/n2c_handshake_capture.py --out /out

echo "n2c_handshake_devnet: results in $out"
ls -la "$out"
