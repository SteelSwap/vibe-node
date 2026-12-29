#!/usr/bin/env bash
# set_tag_mutants_devnet.sh: Haskell's answer to ledger snapshots with one CBOR
# set tag retagged (m7.4.3b, VNODE-777). Run it only through the devnet lock; it
# builds nothing, so the short slot fits:
#
#   infra/devnet/devnet-run --purpose 'M7.4.3b set-tag mutants' \
#       --duration 15m -- infra/ledger-oracle/scripts/set_tag_mutants_devnet.sh
#
# set_tag_mutants.py writes the cases (see its docstring): two committed devnet
# snapshots written by cardano-node 11.2.4, each unchanged (the control) and with
# the tag-258 head at every offset where it occurs retagged 259, plus one
# JSON-lines request per case. The pinned ledger oracle (e7) answers them in one
# session: its load_snapshot op runs the LedgerDB V2 in-memory backend's own
# loader, openStateRefFromSnapshot (infra/ledger-oracle/src/LedgerOracle/
# Ledger.hs, loadSnapshotOp), and returns "ok" or the error's show as
# error_text. (db-analyser cannot be asked: its LedgerDB tracer is not printed,
# so a refused snapshot only shows up as a replay from genesis.)
#
# The requests, the answers and results.json (every case's offset and answer,
# and the image ID) go to $DEVNET_LOG_DIR/$PROJECT-set-tag-mutants/;
# tests/conformance/vectors/ledger/set-tag-mutants freezes results.json.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

IMAGE="${VIBE_LEDGER_ORACLE_IMAGE:-vibe-node/ledger-oracle:11.2.4-e7}"
PINNED="sha256:b6c7702c35b4dc253ff974958ed79f6a4be684693264bb46e2522add2fc8c173"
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
chmod -R a+rX "$WORK"  # the oracle may run as another user
cp "$WORK/requests.jsonl" "$OUT/requests.jsonl"

docker run --rm -i --network none -v "$WORK:/work:ro" "$IMAGE" serve \
    < "$WORK/requests.jsonl" > "$OUT/answers.jsonl" 2> "$OUT/oracle.stderr"

python3 infra/ledger-oracle/scripts/set_tag_mutants.py collect "$OUT" "$image_id"
echo "== results: $OUT/results.json"
