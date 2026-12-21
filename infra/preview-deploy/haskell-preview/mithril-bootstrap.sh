#!/usr/bin/env bash
# Bootstrap the preview Haskell relay ChainDB from a certified Mithril
# cardano-db (v2) snapshot, including ancillary files (ledger state +
# last immutable chunk) so the node does not replay from genesis.
# Usage: ./mithril-bootstrap.sh   (logs to ./mithril-bootstrap.log when run via nohup)
set -euo pipefail
DATA_DIR=${PREVIEW_DATA_DIR:-$HOME/cardano-data/preview}
MITHRIL_IMAGE=${MITHRIL_IMAGE:-ghcr.io/input-output-hk/mithril-client:latest}
AGGREGATOR_ENDPOINT=https://aggregator.pre-release-preview.api.mithril.network/aggregator
CFG=https://raw.githubusercontent.com/input-output-hk/mithril/main/mithril-infra/configuration/pre-release-preview
GENESIS_VERIFICATION_KEY=$(curl -fsSL "$CFG/genesis.vkey")
ANCILLARY_VERIFICATION_KEY=$(curl -fsSL "$CFG/ancillary.vkey")

if [ -d "$DATA_DIR/db/immutable" ] && [ -n "$(ls -A "$DATA_DIR/db/immutable" 2>/dev/null)" ]; then
  echo "DB already present at $DATA_DIR/db - refusing to overwrite"; exit 1
fi
mkdir -p "$DATA_DIR"
docker run --rm --name preview-haskell-mithril \
  --user "$(id -u):$(id -g)" \
  -e AGGREGATOR_ENDPOINT="$AGGREGATOR_ENDPOINT" \
  -e GENESIS_VERIFICATION_KEY="$GENESIS_VERIFICATION_KEY" \
  -e ANCILLARY_VERIFICATION_KEY="$ANCILLARY_VERIFICATION_KEY" \
  -v "$DATA_DIR":/app/data \
  -w /app/data \
  "$MITHRIL_IMAGE" \
  cardano-db download latest --backend v2 --include-ancillary --download-dir /app/data
echo "Mithril bootstrap finished: $(du -sh "$DATA_DIR/db")"
