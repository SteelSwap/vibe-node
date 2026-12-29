#!/usr/bin/env bash
# gov_set_tag_mutants_devnet.sh: Haskell's answer to M7.4.3b's bad-tag gov-state
# snapshots (m7.4.3b, VNODE-777). Run it only through the devnet lock; it builds
# nothing, so the short slot fits:
#
#   infra/devnet/devnet-run --purpose 'M7.4.3b gov-state tag mutants' \
#       --duration 15m -- infra/ledger-oracle/scripts/gov_set_tag_mutants_devnet.sh
#
# The source is the committed devnet snapshot
# tests/conformance/vectors/ledger/devnet-conway/snapshot/1349_db-analyser (written
# by db-analyser 11.2.4) and its env. gov_set_tag_mutants.py writes one database
# directory per case: the snapshot unchanged (the control), and the snapshot with
# the set tag (258) at each of the four Conway gov-state offsets retagged 259 (the
# mutants test_sqlite_restore.py feeds both restores). Each case then runs
#
#   db-analyser --db CASE --config configuration.yaml --in-mem --verbose \
#       --analyse-from 1349 --count-blocks
#
# in the pinned haskell-oracle image (no network). With no ImmutableDB the replay
# itself has nothing to do; what matters is the LedgerDB's snapshot read, which
# db-analyser traces with --verbose: Haskell's InvalidSnapshot reason for a
# mutant, nothing of the kind for the control. Each case's output (stdout and
# stderr) and exit code go to $DEVNET_LOG_DIR/$PROJECT-gov-tag-mutants/, plus
# results.json (the case, its offset, the exit code, every line naming the
# snapshot, and the image ID).
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

IMAGE="${VIBE_HASKELL_ORACLE_IMAGE:-vibe-node/haskell-oracle:11.2.4}"
PINNED="sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38"
image_id="$(docker image inspect --format '{{.Id}}' "$IMAGE")"
if [ "$image_id" != "$PINNED" ]; then
    echo "gov_tag_mutants: $IMAGE is $image_id, not the pinned $PINNED" >&2
    exit 2
fi

OUT="$DEVNET_LOG_DIR/$PROJECT-gov-tag-mutants"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$OUT"
python3 infra/ledger-oracle/scripts/gov_set_tag_mutants.py make "$WORK"

for case_dir in "$WORK"/cases/*/; do
    name="$(basename "$case_dir")"
    set +e
    docker run --rm --network none --user "$(id -u):$(id -g)" \
        -v "$WORK:/work" --entrypoint db-analyser "$IMAGE" \
        --db "/work/cases/$name" --config /work/env/configuration.yaml \
        --in-mem --verbose --analyse-from 1349 --count-blocks \
        > "$OUT/$name.txt" 2>&1
    echo "$?" > "$OUT/$name.rc"
    set -e
    echo "== $name: exit $(cat "$OUT/$name.rc")"
    grep -i -E "snapshot|Deserialise|tag 25" "$OUT/$name.txt" | head -5 || true
done

python3 infra/ledger-oracle/scripts/gov_set_tag_mutants.py collect "$OUT" "$image_id"
echo "== results: $OUT/results.json"
