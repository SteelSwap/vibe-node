#!/usr/bin/env bash
# n2c_cli_devnet.sh: cardano-cli 11.2.4 against a live cardano-node 11.2.4
# over N2C, the Haskell half of the cli differential (module m7.8.1c,
# EVID-1). Run it only through the devnet lock:
#
#   infra/devnet/devnet-run --purpose "m7.8.1c cardano-cli N2C differential" \
#       --duration 20m -- infra/ledger-oracle/scripts/n2c_cli_devnet.sh
#
# In one network-less container of the devnet-init image it forges a short
# chain, starts a peerless node on it, puts the recording relay
# (tests/conformance/network_oracle/unix_tcp_relay.py) on /ipc/node.socket in
# front of the node's socket and runs each case of n2c_cli_capture.py. The
# result lands in $DEVNET_LOG_DIR/$PROJECT-n2c-cli/n2c_cli_haskell.json; copy
# it to tests/conformance/vectors/network/ and run
#
#   uv run pytest tests/conformance/test_n2c_cli_vectors.py -q
#
# to compare it with the vibe half (n2c_cli_vibe.json).
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

tx="$PWD/vendor/cardano-ledger/eras/conway/impl/golden/tx.cbor"
[ -f "$tx" ] || {
    echo "n2c_cli_devnet: $tx missing: git submodule update --init vendor/cardano-ledger" >&2
    exit 1
}

docker compose -f infra/devnet/docker-compose.yml build -q devnet-init
image_id="$(docker image inspect --format '{{.Id}}' vibe-devnet-init:11.2.4)"

out="$DEVNET_LOG_DIR/$PROJECT-n2c-cli"
mkdir -p "$out"
# Keep the result and the node log; the databases and every key go, on
# success or failure (create-env keeps all keys in subdirectories of env/).
cleanup() {
    rm -rf "$out/chain-db" "$out/obs-db" "$out/observer/db" "$out/observer/node.socket" \
        "$out/snapshot" "$out/tmp" "$out/bulk-creds.json" "$out/conns"
    [ -d "$out/env" ] && find "$out/env" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
    return 0
}
trap cleanup EXIT
docker run --rm --name "$PROJECT-n2c-cli" --network none \
    --user "$(id -u):$(id -g)" -e HOME=/tmp -e VIBE_IMAGE_ID="$image_id" \
    --tmpfs /ipc:mode=1777 --tmpfs /tx:mode=1777 \
    -v "$PWD/infra/ledger-oracle/scripts:/scripts:ro" \
    -v "$PWD/tests/conformance/network_oracle/unix_tcp_relay.py:/relay/unix_tcp_relay.py:ro" \
    -v "$tx:/in/tx.cbor:ro" -v "$out:/out" \
    vibe-devnet-init:11.2.4 \
    python3 /scripts/n2c_cli_capture.py --out /out --tx-cbor /in/tx.cbor

echo "n2c_cli_devnet: results in $out"
ls -la "$out"
