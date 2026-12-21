#!/usr/bin/env bash
# vibe-node SYNC-ONLY preview deployment (alongside the Haskell relay in haskell-preview/).
#
# Usage: ./run.sh {config|build|up|logs|ps|down|forge-check}
#
# Compose project "preview-sync" -> volumes preview-sync_vibe-preview-data,
# preview-sync_mithril-snapshot, preview-sync_preview-genesis.
# Relative paths (./results) resolve against the base file's directory
# (infra/preview-sync/), so metrics land in <repo>/infra/preview-sync/results.
#
# The override lives next to this script. VIBE_REPO points at the vibe-node
# checkout whose infra/preview-sync base file and Dockerfile are used; it
# defaults to the checkout this script sits in (infra/preview-deploy -> ../..).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${VIBE_REPO:-$(cd "$HERE/../.." && pwd)}"
BASE="$REPO/infra/preview-sync/docker-compose.preview-sync.yml"
OVERRIDE="$HERE/docker-compose.sync-only.override.yml"

[ -f "$BASE" ] || { echo "base compose file not found: $BASE (set VIBE_REPO)" >&2; exit 1; }

# The override mounts shim/ (the recursion-limit workaround) from next to this script.
export VIBE_SHIM_DIR="$HERE/shim"

dc() { docker compose -p preview-sync -f "$BASE" -f "$OVERRIDE" "$@"; }

case "${1:-}" in
  config)  dc config ;;
  build)   dc build ;;
  up)      dc up -d ;;
  logs)    dc logs -f --tail=200 vibe-node ;;
  ps)      dc ps ;;
  down)    dc down ;;   # never pass -v: the data volumes are expensive to rebuild
  forge-check)
    # Expect "producer=False" in the startup line.
    dc logs vibe-node 2>&1 | grep -m2 -E "producer=" || echo "no startup line yet" ;;
  *) echo "usage: $0 {config|build|up|logs|ps|down|forge-check}" >&2; exit 2 ;;
esac
