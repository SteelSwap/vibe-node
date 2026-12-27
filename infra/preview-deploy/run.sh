#!/usr/bin/env bash
# vibe-node SYNC-ONLY preview deployment (alongside the Haskell relay in haskell-preview/).
#
# Usage: ./run.sh {config|build|migrate-db|up|logs|ps|down|forge-check|memsample [ARGS...]}
#
# Compose project "preview-sync" -> volumes preview-sync_vibe-preview-db (the
# Haskell-layout database the node runs on, since M7.2.7),
# preview-sync_vibe-preview-data (the old vibe layout, kept, read only by
# migrate-db), preview-sync_mithril-snapshot, preview-sync_preview-genesis.
# Relative paths (./results) resolve against the base file's directory
# (infra/preview-sync/), so results land in <repo>/infra/preview-sync/results.
#
# memsample runs the m7.0.13 memory sampler on this host, in the foreground
# (vibe.tools.oracle.memsampler; host python3 >= 3.10): every 10 s, the
# current RSS and cgroup memory of the vibe-node python process and of the
# Haskell relay's cardano-node, appended to results/memsamples.jsonl.
# Extra ARGS go to `memsampler sample` (for example --duration 259200).
#
# migrate-db (once, at the preview rebuild, node stopped) makes the database:
# infra/preview-sync/scripts/migrate-mithril-db.sh in the db-migrate service
# copies the Mithril download (reflink where supported, else cp -a; never a
# re-download) into the empty vibe-preview-db volume and writes
# protocolMagicId (2) if absent (it carries no file of the old layout unless
# CARRY names one). It is
# idempotent, refuses a non-empty target, and never touches the old volume.
# up refuses to start until migrate-db has run.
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

migrate_db() { dc --profile migrate run --rm --no-deps -T db-migrate; }

require_migrated_db() {
  dc run --rm --no-deps -T --entrypoint /bin/sh vibe-node -c \
    '[ -d /data/immutable ] && [ ! -d /data/immutable/chunks ] && [ -e /data/protocolMagicId ] && [ ! -e /data/.migrating ]' \
    || { echo "no migrated database in the vibe-preview-db volume: run ./run.sh migrate-db first" >&2; exit 1; }
}

case "${1:-}" in
  config)  dc config ;;
  build)   dc build ;;
  migrate-db) migrate_db ;;
  up)      require_migrated_db && dc up -d ;;
  logs)    dc logs -f --tail=200 vibe-node ;;
  ps)      dc ps ;;
  down)    dc down ;;   # never pass -v: the data volumes are expensive to rebuild
  forge-check)
    # Expect "producer=False" in the startup line.
    grep -m2 -E "producer=" < <(dc logs vibe-node 2>&1) || echo "no startup line yet" ;;
  memsample)
    shift
    mkdir -p "$REPO/infra/preview-sync/results"
    PYTHONPATH="$REPO/packages/vibe-tools/src" exec python3 -m vibe.tools.oracle.memsampler sample \
      --node "vibe-node=vibe:$(dc ps -q vibe-node)" \
      --node "haskell-relay=haskell:${HASKELL_RELAY_CONTAINER:-preview-haskell-relay}" \
      --interval 10 --docker-stats --out "$REPO/infra/preview-sync/results/memsamples.jsonl" "$@" ;;
  *) echo "usage: $0 {config|build|migrate-db|up|logs|ps|down|forge-check|memsample [ARGS...]}" >&2; exit 2 ;;
esac
