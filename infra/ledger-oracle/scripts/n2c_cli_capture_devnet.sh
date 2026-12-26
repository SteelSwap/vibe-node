#!/usr/bin/env bash
# n2c_cli_capture_devnet.sh: the N2C traffic of cardano-cli 11.7.0.0 against a
# live cardano-node 11.2.4, for module m7.8.17a (finding N2C-16, the command
# transcripts) and module m7.8.1c (EVID-1, the Haskell half of the cardano-cli
# handshake differential). Through the devnet lock:
#
#   infra/devnet/devnet-run --purpose "cardano-cli N2C capture (m7.8.17a, m7.8.1c)" \
#       --duration 30m -- infra/ledger-oracle/scripts/n2c_cli_capture_devnet.sh
#
# It is one network-less container with a peerless node (no Haskell peers and
# no vibe node), so it can also run on its own with PROJECT and DEVNET_LOG_DIR
# set to scratch values and SKIP_BUILD=1 when vibe-devnet-init:11.2.4 exists.
# The checkout needs vendor/cardano-ledger: its Conway golden tx.cbor is the
# transaction the handshake case submit-wrong-magic reads.
#
# In the devnet-init image it forges a short chain, starts a peerless node on
# it, puts a recording proxy in front of the node's Unix socket and runs every
# cardano-cli command of the oracle through the proxy, then the eight handshake
# cases through a second proxy on /ipc/node.socket
# (infra/ledger-oracle/scripts/n2c_cli_capture.py). Results land in
# $DEVNET_LOG_DIR/$PROJECT-n2c-cli/; copy n2c_cli.jsonl, n2c_cli.meta.json,
# n2c_cli_haskell.json and n2c-cli/ from there to
# tests/conformance/vectors/network/ and run
# tests/conformance/test_n2c_cli_vectors.py and
# tests/conformance/test_n2c_cli_handshake_vectors.py (the latter compares the
# Haskell half with the vibe half, n2c_cli_vibe.json).
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

tx="$PWD/vendor/cardano-ledger/eras/conway/impl/golden/tx.cbor"
[ -f "$tx" ] || {
    echo "n2c_cli_capture_devnet: $tx missing: git submodule update --init vendor/cardano-ledger" >&2
    exit 1
}

image=vibe-devnet-init:11.2.4
base=vibe-node/haskell-oracle:11.2.4
if [ "${SKIP_BUILD:-0}" != 1 ]; then
    docker compose -f infra/devnet/docker-compose.yml build -q devnet-init
fi

out="$DEVNET_LOG_DIR/$PROJECT-n2c-cli"
mkdir -p "$out"
# Keep only the oracle files and the node log; the databases and every key go,
# on success or failure (as n2c_session_capture_devnet.sh does).
cleanup() {
    rm -rf "$out/chain-db" "$out/obs-db" "$out/observer/db" "$out/observer/node.socket" \
        "$out/tmp" "$out/bulk-creds.json" "$out/cli-work"
    [ -d "$out/env" ] && find "$out/env" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
    return 0
}
trap cleanup EXIT

# The image IDs for the meta: devnet-init and the pinned haskell-oracle base it
# is built FROM (its layers must be a prefix of devnet-init's).
image_id=$(docker image inspect --format '{{.Id}}' "$image")
base_id=$(docker image inspect --format '{{.Id}}' "$base" 2>/dev/null || true)
base_layers=$(docker image inspect --format '{{range .RootFS.Layers}}{{.}} {{end}}' "$base" 2>/dev/null || true)
layers=$(docker image inspect --format '{{range .RootFS.Layers}}{{.}} {{end}}' "$image")
from_base=false
if [ -n "$base_layers" ] && [ "${layers#"$base_layers"}" != "$layers" ]; then
    from_base=true
fi
printf '{"image": "%s", "image_id": "%s", "base_image": "%s", "base_image_id": "%s", "built_from_base": %s}\n' \
    "$image" "$image_id" "$base" "$base_id" "$from_base" >"$out/images.json"

# /ipc holds the handshake cases' socket and /tx the transaction they submit:
# the same paths as on the vibe half (tests/conformance/network_oracle/capture_n2c_cli.py).
docker run --rm --name "$PROJECT-n2c-cli" --network none \
    --user "$(id -u):$(id -g)" -e HOME=/tmp \
    --tmpfs /ipc:mode=1777 --tmpfs /tx:mode=1777 \
    -v "$PWD/infra/ledger-oracle/scripts:/scripts:ro" \
    -v "$tx:/in/tx.cbor:ro" -v "$out:/out" \
    "$image" \
    python3 /scripts/n2c_cli_capture.py --out /out --tx-cbor /in/tx.cbor

echo "n2c_cli_capture_devnet: results in $out"
ls "$out"
