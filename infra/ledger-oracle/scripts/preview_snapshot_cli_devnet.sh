#!/usr/bin/env bash
# preview_snapshot_cli_devnet.sh: cardano-cli 11.7.0.0 queries against an
# 11.2.4 node opened on a preview LedgerDB snapshot (M7.4.19, VNODE-568;
# findings EPOCH-10, LTX-MISS-4). Through the devnet lock, with the seed
# directory (the snapshot, the one ImmutableDB chunk that ends at its tip,
# protocolMagicId and a clean marker; see preview_snapshot_cli.py) already
# copied to the devnet host:
#
#   infra/devnet/devnet-run --purpose "M7.4.19 preview snapshot cardano-cli queries" \
#       --duration 1h -- infra/ledger-oracle/scripts/preview_snapshot_cli_devnet.sh SEED
#
# SEED is the seed directory on the host (relative paths are taken from $HOME).
# It never builds an image: it uses vibe-devnet-init:11.2.4 as found. One
# network-less container. Results land in $DEVNET_LOG_DIR/$PROJECT-preview-cli/;
# copy them back and run `python -m vibe.tools.oracle.preview_snapshot_queries
# freeze` on them (with VIBE_PREVIEW_SNAPSHOT naming the snapshot directory).
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"
seed="${1:?usage: preview_snapshot_cli_devnet.sh SEED}"
case "$seed" in /*) ;; *) seed="$HOME/$seed" ;; esac
[ -d "$seed/db/ledger" ] && [ -d "$seed/db/immutable" ] || {
    echo "preview_snapshot_cli_devnet: $seed is not a seed directory" >&2
    exit 1
}

image=vibe-devnet-init:11.2.4
out="$DEVNET_LOG_DIR/$PROJECT-preview-cli"
mkdir -p "$out"
cleanup() {
    rm -rf "$out/db" "$out/cfg"
    return 0
}
trap cleanup EXIT

image_id=$(docker image inspect --format '{{.Id}}' "$image")
printf '{"image": "%s", "local_image_id_unpinned": "%s"}\n' "$image" "$image_id" >"$out/images.json"

docker run --rm --name "$PROJECT-preview-cli" --network none \
    --memory 24g --memory-swap 24g \
    --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD/infra/ledger-oracle/scripts:/scripts:ro" \
    -v "$PWD/infra/preview-deploy/haskell-preview/config:/cfg:ro" \
    -v "$seed:/seed:ro" -v "$out:/out" \
    "$image" \
    python3 /scripts/preview_snapshot_cli.py --seed /seed --config /cfg --out /out

echo "preview_snapshot_cli_devnet: results in $out"
ls -la "$out"
