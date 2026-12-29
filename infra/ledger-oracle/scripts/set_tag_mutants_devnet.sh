#!/usr/bin/env bash
# set_tag_mutants_devnet.sh: Haskell's answer to snapshots with one CBOR set tag
# retagged (m7.4.3b, VNODE-777). Run it only through the devnet lock; it builds
# nothing, so the short slot fits:
#
#   infra/devnet/devnet-run --purpose 'M7.4.3b set-tag mutants' \
#       --duration 15m -- infra/ledger-oracle/scripts/set_tag_mutants_devnet.sh
#
# set_tag_mutants.py writes one database per case from the committed chain
# tests/conformance/vectors/block/devnet-conway-tx-chain (its ImmutableDB, its
# env and its snapshot 1462_db-analyser, all from cardano-node 11.2.4): the
# snapshot unchanged (the control), and the snapshot with the tag-258 head at
# each offset where it occurs retagged 259. Each case then runs
#
#   db-analyser --db CASE --config configuration.yaml --in-mem --verbose \
#       --analyse-from 1462 --trace-ledger --num-blocks-to-process 1
#
# in the pinned haskell-oracle image (no network). --trace-ledger starts from a
# ledger state, so the LedgerDB is opened from the snapshot (a --count-blocks run
# never reads it), and --verbose traces that read: a refused snapshot shows
# Haskell's InvalidSnapshot reason. Each
# case's output and exit code go to $DEVNET_LOG_DIR/$PROJECT-set-tag-mutants/,
# with results.json (every case's offset, exit code and output lines, and the
# image ID), which tests/conformance/vectors/ledger/set-tag-mutants freezes.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

IMAGE="${VIBE_HASKELL_ORACLE_IMAGE:-vibe-node/haskell-oracle:11.2.4}"
PINNED="sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38"
image_id="$(docker image inspect --format '{{.Id}}' "$IMAGE")"
if [ "$image_id" != "$PINNED" ]; then
    echo "set_tag_mutants: $IMAGE is $image_id, not the pinned $PINNED" >&2
    exit 2
fi

OUT="$DEVNET_LOG_DIR/$PROJECT-set-tag-mutants"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$OUT"
python3 infra/ledger-oracle/scripts/set_tag_mutants.py make "$WORK"

for case_dir in "$WORK"/cases/*/; do
    name="$(basename "$case_dir")"
    set +e
    docker run --rm --network none --user "$(id -u):$(id -g)" \
        -v "$WORK:/work" --entrypoint db-analyser "$IMAGE" \
        --db "/work/cases/$name" --config /work/env/configuration.yaml \
        --in-mem --verbose --analyse-from 1462 --trace-ledger --num-blocks-to-process 1 \
        > "$OUT/$name.txt" 2>&1
    echo "$?" > "$OUT/$name.rc"
    set -e
    echo "== $name: exit $(cat "$OUT/$name.rc")"
    grep -v TraceImmutableDBEvent "$OUT/$name.txt" | head -3 || true
done

python3 infra/ledger-oracle/scripts/set_tag_mutants.py collect "$OUT" "$image_id"
echo "== results: $OUT/results.json"
