#!/usr/bin/env bash
# genesis_staking_chain_devnet.sh: a Conway devnet chain whose genesis staking,
# DReps and delegations are in the legacy genesis fields, and db-analyser's
# ledger after its first block (M7.4.18, VNODE-559; finding EPOCH-16). Through
# the devnet lock, in the short slot (no image build: it uses the
# vibe-devnet-init:11.2.4 image already on the host):
#
#   infra/devnet/devnet-run --slot short --purpose "M7.4.18 genesis staking chain" \
#       --duration 10m -- infra/devnet/scripts/genesis_staking_chain_devnet.sh
#
# One network-less container runs infra/devnet/scripts/genesis_staking_chain.py.
# Results land in $DEVNET_LOG_DIR/$PROJECT-genesis-staking/; copy env/,
# immutable/, snapshot/, chain.json, meta.json and images.json from there to
# tests/conformance/vectors/block/devnet-conway-genesis-staking/ and run
# tests/conformance/test_genesis_block0_state.py.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

image=vibe-devnet-init:11.2.4
out="$DEVNET_LOG_DIR/$PROJECT-genesis-staking"
mkdir -p "$out"
cleanup() {
    rm -rf "$out/chain-db" "$out/analyser-db" "$out/bulk-creds.json"
    [ -d "$out/env" ] && find "$out/env" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
    return 0
}
trap cleanup EXIT

image_id=$(docker image inspect --format '{{.Id}}' "$image")
printf '{"image": "%s", "local_image_id_unpinned": "%s"}\n' "$image" "$image_id" >"$out/images.json"

docker run --rm --name "$PROJECT-genesis-staking" --network none \
    --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$out:/out" \
    "$image" \
    python3 /scripts/genesis_staking_chain.py --out /out

echo "genesis_staking_chain_devnet: results in $out"
ls "$out"
