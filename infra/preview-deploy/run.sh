#!/usr/bin/env bash
# vibe-node SYNC-ONLY preview deployment (alongside the Haskell relay in haskell-preview/).
#
# Usage: ./run.sh {config|build|up|logs|ps|down|forge-check|migrate-db-marker|memsample [ARGS...]}
#
# Compose project "preview-sync" -> volumes preview-sync_vibe-preview-data,
# preview-sync_mithril-snapshot, preview-sync_preview-genesis.
# Relative paths (./results) resolve against the base file's directory
# (infra/preview-sync/), so results land in <repo>/infra/preview-sync/results.
#
# memsample runs the m7.0.13 memory sampler on this host, in the foreground
# (vibe.tools.oracle.memsampler; host python3 >= 3.10): every 10 s, the
# current RSS and cgroup memory of the vibe-node python process and of the
# Haskell relay's cardano-node, appended to results/memsamples.jsonl.
# Extra ARGS go to `memsampler sample` (for example --duration 259200).
#
# up first runs migrate-db-marker: the node refuses a non-empty database
# directory without a protocolMagicId file, as the Haskell node does
# (NoDbMarkerAndNotEmpty, ouroboros-consensus Node/DbMarker.hs). Volumes
# created before the check (M7.2.8) have none, so it writes the preview magic
# (2) once, only if the file is absent. It never changes an existing marker.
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

migrate_db_marker() {
  dc run --rm --no-deps -T --entrypoint /bin/sh vibe-node -c \
    '[ -e /data/protocolMagicId ] || { printf 2 > /data/protocolMagicId && echo "wrote /data/protocolMagicId (2)"; }'
}

case "${1:-}" in
  config)  dc config ;;
  build)   dc build ;;
  up)      migrate_db_marker && dc up -d ;;
  migrate-db-marker) migrate_db_marker ;;
  logs)    dc logs -f --tail=200 vibe-node ;;
  ps)      dc ps ;;
  down)    dc down ;;   # never pass -v: the data volumes are expensive to rebuild
  forge-check)
    # Expect "producer=False" in the startup line.
    dc logs vibe-node 2>&1 | grep -m2 -E "producer=" || echo "no startup line yet" ;;
  memsample)
    shift
    mkdir -p "$REPO/infra/preview-sync/results"
    PYTHONPATH="$REPO/packages/vibe-tools/src" exec python3 -m vibe.tools.oracle.memsampler sample \
      --node "vibe-node=vibe:$(dc ps -q vibe-node)" \
      --node "haskell-relay=haskell:${HASKELL_RELAY_CONTAINER:-preview-haskell-relay}" \
      --interval 10 --docker-stats --out "$REPO/infra/preview-sync/results/memsamples.jsonl" "$@" ;;
  *) echo "usage: $0 {config|build|up|logs|ps|down|forge-check|migrate-db-marker|memsample [ARGS...]}" >&2; exit 2 ;;
esac
