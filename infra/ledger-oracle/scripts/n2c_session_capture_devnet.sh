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
#
# SKIP_BUILD=1 builds nothing and uses the vibe-devnet-init:11.2.4 image
# already on the host (as n2c_cli_capture_devnet.sh's SKIP_BUILD does), for
# the short slot, which never builds; it refuses (exit 2) before running
# anything if that image is missing. images.json records the image ID either
# way.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

image=vibe-devnet-init:11.2.4
base=vibe-node/haskell-oracle:11.2.4
case "${SKIP_BUILD:-0}" in
    0) docker compose -f infra/devnet/docker-compose.yml build -q devnet-init ;;
    1)
        docker image inspect "$image" >/dev/null 2>&1 || {
            echo "n2c_session_capture_devnet: SKIP_BUILD=1 but $image is not on this host;" \
                 "run once without SKIP_BUILD in the long slot (it builds the image)" >&2
            exit 2
        }
        ;;
    *) echo "n2c_session_capture_devnet: SKIP_BUILD must be 0 or 1, not '$SKIP_BUILD'" >&2; exit 2 ;;
esac

out="$DEVNET_LOG_DIR/$PROJECT-n2c-sessions"
mkdir -p "$out"
# The image IDs for the meta, as n2c_cli_capture_devnet.sh records them:
# devnet-init and the pinned haskell-oracle base it is built FROM (its layers
# must be a prefix of devnet-init's). The evidence gate ties each record to a
# pinned build (tests/conformance/test_evidence_gate.py).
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
    "$image" \
    python3 /scripts/n2c_session_capture.py --out /out "$@"

echo "n2c_session_capture_devnet: results in $out"
ls "$out"
