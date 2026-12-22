#!/usr/bin/env bash
# apply_tx_devnet.sh: the live half of the ledger oracle's apply_tx acceptance
# (module m7.0.10). Run it only through the devnet lock:
#
#   infra/devnet/devnet-run --purpose "m7.0.10 apply_tx acceptance" --duration 20m \
#       -- infra/ledger-oracle/scripts/apply_tx_devnet.sh
#
# In one container of the devnet-init image (the pinned 11.2.4 toolbox plus
# python3), with no network, it forges a short chain, stores the ledger
# snapshot at its ImmutableDB tip, builds the 500-transaction corpus and
# submits it to a cardano-node opened on that chain
# (infra/ledger-oracle/scripts/apply_tx_corpus.py "all"). The results land in
# $DEVNET_LOG_DIR/$PROJECT-applytx/; copy that directory back and run
#
#   python -m vibe.tools.oracle.apply_tx_vectors --run <copied dir>
#
# to replay it through the ledger oracle and freeze the vectors.
#
# The container is named $PROJECT-applytx, so the devnet-run teardown sweep
# removes it whatever happens.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

docker compose -f infra/devnet/docker-compose.yml build -q devnet-init

out="$DEVNET_LOG_DIR/$PROJECT-applytx"
mkdir -p "$out"
# Keep what the offline replay needs (and the node log); the databases and
# the keys go, on success or failure (create-env keeps every key in a
# subdirectory of env/; only its top-level genesis and configuration files stay).
cleanup() {
    rm -rf "$out/chain-db" "$out/obs-db" "$out/observer/db" "$out/bulk-creds.json"
    [ -d "$out/env" ] && find "$out/env" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
    return 0
}
trap cleanup EXIT
docker run --rm --name "$PROJECT-applytx" --network none \
    --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD/infra/ledger-oracle/scripts:/scripts:ro" -v "$out:/out" \
    vibe-devnet-init:11.2.4 \
    python3 /scripts/apply_tx_corpus.py all --out /out

echo "apply_tx_devnet: results in $out"
ls -la "$out"
