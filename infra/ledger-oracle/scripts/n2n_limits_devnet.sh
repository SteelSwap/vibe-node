#!/usr/bin/env bash
# n2n_limits_devnet.sh: the N2N driver-limits differential (module m7.7.3,
# VNODE-452). Runs n2n_limits_probe.py against haskell-node-1 and vibe-node on
# the devnet's compose network, from the devnet-init image (the `probe`
# service). Run it only through the devnet lock:
#
#   infra/devnet/devnet-run --purpose "m7.7.3 N2N driver-limits differential" \
#       --duration 30m -- infra/ledger-oracle/scripts/n2n_limits_devnet.sh
#
# Results land in $DEVNET_LOG_DIR/$PROJECT-n2n-limits/{haskell,vibe}.json.
# Copy both into tests/conformance/vectors/network/n2n_limits/ and run
#
#   uv run pytest tests/conformance/test_n2n_limits_differential.py
#
# HOLD_S (default 60) is how long each silent case waits.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"
HOLD_S="${HOLD_S:-60}"
WARMUP_S="${WARMUP_S:-90}"

C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" --profile vibe --profile probe)
out="$DEVNET_LOG_DIR/$PROJECT-n2n-limits"
mkdir -p "$out"

"${C[@]}" build -q devnet-init vibe-node
"${C[@]}" run --rm -T devnet-init
MAGIC="$("${C[@]}" run --rm --no-deps --entrypoint cat probe /env/devnet.json \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["testnet_magic"])')"
"${C[@]}" up -d --no-deps haskell-node-1 haskell-node-2 vibe-node
# devnet-run saves the logs and tears the project down.
echo "n2n_limits_devnet: waiting ${WARMUP_S}s for the nodes to listen"
sleep "$WARMUP_S"

for target in haskell-node-1:haskell vibe-node:vibe; do
    host="${target%%:*}" label="${target##*:}"
    "${C[@]}" run --rm -T --no-deps --user "$(id -u):$(id -g)" \
        -v "$PWD/infra/ledger-oracle/scripts:/scripts:ro" -v "$out:/out" \
        probe /scripts/n2n_limits_probe.py --target "$host:3001" --magic "$MAGIC" \
        --label "$label" --hold "$HOLD_S" --out "/out/$label.json"
done

echo "n2n_limits_devnet: results in $out"
ls -la "$out"
