#!/bin/sh
# One-time migration of the preview vibe-node to the Haskell database layout
# (M7.2.7, VNODE-480).
#
# Before M7.2.7 the node copied the Mithril download into its own block store
# on first boot (import_mithril_snapshot). Since M7.2.7 --database-path IS a
# Haskell-layout database (immutable/, volatile/, ledger/, protocolMagicId;
# ouroboros-consensus ChainDB/Impl/Args.hs:214-244), opened in place and
# read-write. This script makes that directory once, from the Mithril
# download already on the host. It never downloads anything.
#
# What it does:
#   1. Refuses a non-empty target (exit 1), unless it is already a migrated
#      database (protocolMagicId and immutable/ present: exit 0, nothing done)
#      or the leftover of an interrupted run of this script (the .migrating
#      sentinel, which this script writes before copying into an empty
#      target: the target's contents are then this script's own, and they are
#      removed and copied again).
#   2. Checks the free space at the target against the size of the source
#      (SKIP_SPACE_CHECK=1 skips it, for copy-on-write file systems where a
#      reflink copy takes no space).
#   3. Copies the source with `cp -a --reflink=auto`: a reflink (copy-on-write
#      clone) where the file system supports it, a full copy otherwise.
#   4. Copies the CARRY files from the old vibe data directory, if present
#      there and not in the copy (by default only stake_oracle.json, which the
#      stake-oracle workaround reads from /data; see
#      docs/reference/preview-deployment.md). praos_state.json is NOT carried
#      by default: it is the old deployment's nonce state, not the Mithril
#      tip's, and under VIBE_USE_LEGACY_PRAOS_ORACLE=true it would override the
#      nonce bootstrap the new database is meant to exercise. Add it to CARRY
#      only after checking that its current_epoch is the epoch of the Mithril
#      download's ImmutableDB tip. Nothing else of the old layout is used: its
#      block store and caches belong to a different chain position.
#   5. Writes protocolMagicId (PROTOCOL_MAGIC) if the source had none.
#   6. Flushes and removes the sentinel.
#
# It only reads SRC and OLD (mount them read-only) and never deletes or
# changes the old vibe data. Run it with the node stopped.
#
# Environment (defaults are the container paths of the db-migrate service in
# docker-compose.preview-sync.yml):
#   SRC              the Mithril download directory   (/mithril/db)
#   OLD              the old vibe-layout data dir     (/old)
#   DST              the new database directory       (/data)
#   CARRY            files to carry over from OLD     ("stake_oracle.json")
#   PROTOCOL_MAGIC   written if SRC has no marker     (2, preview)
#   SKIP_SPACE_CHECK 1 to skip the free-space check   (0)
#
# Usage (from infra/preview-deploy): ./run.sh migrate-db
set -eu

SRC="${SRC:-/mithril/db}"
OLD="${OLD:-/old}"
DST="${DST:-/data}"
CARRY="${CARRY-stake_oracle.json}"
PROTOCOL_MAGIC="${PROTOCOL_MAGIC:-2}"
SKIP_SPACE_CHECK="${SKIP_SPACE_CHECK:-0}"
SENTINEL="$DST/.migrating"

log() { echo "migrate-mithril-db: $*"; }
die() { echo "migrate-mithril-db: $*" >&2; exit 1; }

[ -d "$SRC/immutable" ] || die "no immutable/ in source $SRC: not a Mithril download"
mkdir -p "$DST"

if [ -e "$SENTINEL" ]; then
  log "an earlier run was interrupted; removing its partial copy in $DST"
  find "$DST" -mindepth 1 -maxdepth 1 ! -name .migrating -exec rm -rf {} +
elif [ -e "$DST/protocolMagicId" ] && [ -d "$DST/immutable" ]; then
  log "already migrated: $DST holds a database; nothing to do"
  exit 0
elif [ -n "$(ls -A "$DST")" ]; then
  die "refusing a non-empty target $DST that is not a migrated database"
fi

if [ "$SKIP_SPACE_CHECK" != "1" ]; then
  need_kb=$(du -sk "$SRC" | cut -f1)
  free_kb=$(df -Pk "$DST" | awk 'NR == 2 { print $4 }')
  [ "$free_kb" -gt "$need_kb" ] || die \
    "not enough space at $DST: need ${need_kb} KiB, ${free_kb} KiB free (SKIP_SPACE_CHECK=1 on a reflink file system)"
fi

: > "$SENTINEL"
log "copying $SRC into $DST (cp -a --reflink=auto)"
cp -a --reflink=auto "$SRC/." "$DST/"

for f in $CARRY; do
  if [ -e "$OLD/$f" ] && [ ! -e "$DST/$f" ]; then
    cp -a "$OLD/$f" "$DST/$f"
    log "carried $f over from $OLD"
  fi
done

if [ ! -e "$DST/protocolMagicId" ]; then
  printf '%s' "$PROTOCOL_MAGIC" > "$DST/protocolMagicId"
  log "wrote protocolMagicId ($PROTOCOL_MAGIC)"
fi

sync
rm -f "$SENTINEL"
sync
log "done: $(find "$DST/immutable" -name '*.chunk' | wc -l) chunk files in $DST/immutable"
